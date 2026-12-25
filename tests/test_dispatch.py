"""PostgreSQL dispatch ownership with real local CPU reservations."""
import json
import os
from pathlib import Path
import select as io_select
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tensorramp import physical_cpu, resources
from tensorramp.dispatch import acknowledged, claim_next
from tensorramp.leases import claim
from tensorramp.local_supervision import _ensure_group, _release_unclaimed, _reserve_in_session
from tensorramp.models import Dispatch, Job, LocalCPUPool, ResourceReservation, SupervisorGroup
from tensorramp.scheduling import reserve_next
from test_preemption import IMAGE, REQUEST, policy_cpu, pytestmark
from test_postgres_integration import client, local_supervisor_process


def _setup(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, service, wait, events, store = policy_cpu
    _, _, _, _, _, staging, logs, _ = local_supervisor_process
    _ensure_group(engine, group, str(store), str(staging), str(logs), "resource-cpu",
                  IMAGE, 2, worker, worker, True)
    return engine, worker, group, submit, service, wait


def test_dispatch_claim_reassignment_and_fenced_ack(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    job = submit(4, 10)
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    gate = Barrier(2)
    def acquire(_):
        gate.wait(timeout=10)
        return claim_next(engine, group, str(uuid4()), 4)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(acquire, range(2)))
    first, = [item for item in results if item is not None]
    assert first['launch_id'] == launch['launch_id'] and first['dispatch_epoch'] == 1
    with Session(engine) as session:
        owner_expiry = session.get(Dispatch, first['dispatch_id']).owner_expires_at
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        with Session(engine) as session:
            if session.scalar(select(func.clock_timestamp())) >= owner_expiry:
                break
        time.sleep(.05)
    else:
        raise AssertionError('dispatch owner did not expire')
    _release_unclaimed(engine, first)
    with Session(engine) as session:
        assert session.get(Dispatch, first['dispatch_id']).state == 'claimed'
    second = claim_next(engine, group, str(uuid4()), 10)
    assert second['dispatch_id'] == first['dispatch_id'] and second['dispatch_epoch'] == 2
    _release_unclaimed(engine, first)
    with Session(engine) as session:
        assert session.get(ResourceReservation, session.get(Dispatch, second['dispatch_id']).reservation_id).state == 'reserved'
    with Session(engine) as session, session.begin():
        assert claim(session, job, worker, 30, launch_id=launch['launch_id'],
                     dispatch_owner=first['dispatch_owner'], dispatch_epoch=1,
                     dispatch_receiver_group=first['receiver_group_id']) is None
    with Session(engine) as session, session.begin():
        assert claim(session, job, worker, 30, launch_id=launch['launch_id'],
                     dispatch_owner=second['dispatch_owner'], dispatch_epoch=2,
                     dispatch_receiver_group=second['receiver_group_id']) == 1
    with Session(engine) as session:
        ack = acknowledged(session, second['dispatch_id'], second['dispatch_owner'], 2)
        assert ack['fencing_token'] == 1
        assert acknowledged(session, second['dispatch_id'], second['dispatch_owner'], 2) == ack
        assert acknowledged(session, second['dispatch_id'], first['dispatch_owner'], 1) is None
        row = session.get(ResourceReservation, session.get(Dispatch, second['dispatch_id']).reservation_id)
        assert row.state == 'claimed' and row.fencing_token == 1
    with Session(engine) as session, session.begin():
        assert resources.cancel_running(session, job, launch['launch_id'], 1)
    assert physical_cpu.reclaim(engine, job, launch['launch_id'], 1)


def test_dispatch_reservation_rollback_and_pending_cancellation(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    job = submit(4, 10)
    with Session(engine) as session:
        transaction = session.begin()
        launch = _reserve_in_session(session, job, group, 20, pool_id=worker, durable_dispatch=True)
        assert session.scalar(select(Dispatch).where(Dispatch.launch_id == launch['launch_id']))
        transaction.rollback()
    with Session(engine) as session:
        assert session.scalar(select(Dispatch).where(Dispatch.job_id == job)) is None
        assert resources.active_for_job(session, job) is None
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    with Session(engine) as session, session.begin():
        assert resources.cancel_pending(session, job, launch['launch_id'])
    with Session(engine) as session:
        dispatch = session.scalar(select(Dispatch).where(Dispatch.job_id == job))
        assert dispatch.state == 'abandoned'
        assert session.get(ResourceReservation, dispatch.reservation_id).state == 'released'
        assert session.get(Job, job).state == 'cancelled'
    assert claim_next(engine, group, str(uuid4()), 4) is None


def test_supervisor_recovers_committed_dispatch_after_owner_loss(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, service, wait = _setup(policy_cpu, local_supervisor_process)
    job = submit(4, 10)
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    code = """import json, os, sys
from sqlalchemy import create_engine
from tensorramp.dispatch import claim_next
engine = create_engine(os.environ['TENSORRAMP_TEST_DATABASE_URL'])
print(json.dumps(claim_next(engine, sys.argv[1], sys.argv[2], 4)), flush=True)
sys.stdin.read()
"""
    process = subprocess.Popen([sys.executable, '-u', '-c', code, group, str(uuid4())],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
    try:
        assert io_select.select([process.stdout], [], [], 15)[0], 'claiming process did not respond'
        first = json.loads(process.stdout.readline())
    finally:
        process.kill()
        process.communicate(timeout=10)
    assert first['launch_id'] == launch['launch_id']
    process = service()
    wait('worker_completed', job_id=job, timeout=45)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with Session(engine) as session:
            row = session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job))
            if row.state == 'released':
                dispatch = session.get(Dispatch, first['dispatch_id'])
                assert dispatch.state == 'acknowledged' and dispatch.epoch == 2
                assert dispatch.fencing_token == 1
                break
        time.sleep(.05)
    else:
        raise AssertionError('physical reservation was not released')
    process.terminate()
    process.wait(timeout=15)


def test_expired_dispatch_at_commit_rolls_back_execution_attempt(policy_cpu, local_supervisor_process):
    import pytest
    from sqlalchemy.exc import IntegrityError
    from tensorramp.models import ExecutionAttempt

    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    job = submit(4, 10)
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    owner = claim_next(engine, group, str(uuid4()), 4)
    with Session(engine) as session:
        owner_expiry = session.get(Dispatch, owner['dispatch_id']).owner_expires_at
    with pytest.raises(IntegrityError, match='dispatch acknowledgement lost authority'):
        with Session(engine) as session, session.begin():
            assert claim(session, job, worker, 30, launch_id=launch['launch_id'],
                         dispatch_owner=owner['dispatch_owner'], dispatch_epoch=owner['dispatch_epoch'],
                         dispatch_receiver_group=owner['receiver_group_id']) == 1
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if session.scalar(select(func.clock_timestamp())) >= owner_expiry:
                    break
                time.sleep(.05)
            else:
                raise AssertionError('dispatch owner did not expire')
    with Session(engine) as session:
        assert session.get(Job, job).state == 'queued'
        assert session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job)) is None
        row = session.get(Dispatch, owner['dispatch_id'])
        assert row.state == 'claimed' and row.epoch == 1
        assert session.get(ResourceReservation, row.reservation_id).state == 'reserved'
    replacement = claim_next(engine, group, str(uuid4()), 10)
    assert replacement['dispatch_epoch'] == 2


def test_dispatch_can_be_delivered_to_an_explicit_equivalent_group(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    receiver = str(uuid4())
    _, _, _, _, _, staging, logs, _ = local_supervisor_process
    _ensure_group(engine, receiver, str(staging/'receiver-store'), str(staging/'receiver-staging'),
                  str(logs/'receiver'), 'resource-cpu', IMAGE, 2, worker, worker, True)
    job = submit(4, 10)
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    with Session(engine) as session, session.begin():
        session.get(SupervisorGroup, receiver).scheduler_poll_until = (
            session.scalar(select(func.clock_timestamp())) + timedelta(seconds=20))
    delivery = claim_next(engine, receiver, str(uuid4()), 10)
    assert delivery['job_id'] == job
    assert delivery['group_id'] == group and delivery['receiver_group_id'] == receiver
    with Session(engine) as session, session.begin():
        assert claim(session, job, worker, 30, launch_id=launch['launch_id'],
                     dispatch_owner=delivery['dispatch_owner'], dispatch_epoch=delivery['dispatch_epoch'],
                     dispatch_receiver_group=group) is None
    with Session(engine) as session, session.begin():
        assert claim(session, job, worker, 30, launch_id=launch['launch_id'],
                     dispatch_owner=delivery['dispatch_owner'], dispatch_epoch=delivery['dispatch_epoch'],
                     dispatch_receiver_group=receiver) == 1
    with Session(engine) as session, session.begin():
        assert resources.cancel_running(session, job, launch['launch_id'], 1)
    assert physical_cpu.reclaim(engine, job, launch['launch_id'], 1)
    with Session(engine) as session, session.begin():
        session.get(SupervisorGroup, receiver).scheduler_pool_id = None


def test_equivalent_supervisor_executes_delivered_dispatch(policy_cpu, local_supervisor_process):
    engine, worker, origin, submit, _, _, = _setup(policy_cpu, local_supervisor_process)
    _, start, wait, _, _, staging, logs, _ = local_supervisor_process
    receiver = str(uuid4())
    store_path, staging_path = staging/'receiver-store', staging/'receiver-staging'
    for path in (store_path, staging_path):
        path.mkdir()
    _ensure_group(engine, receiver, str(store_path), str(staging_path), str(logs),
                  'resource-cpu', IMAGE, 2, worker, worker, True)
    job = submit(4, 10)
    launch = reserve_next(engine, origin, startup_seconds=20, durable_dispatch=True)
    assert launch['job_id'] == job
    service = None
    try:
        service = start(image_id=IMAGE, cpu_worker_id=worker, scheduler_pool_id=worker,
                        concurrency=2, pause=0, group_id_override=receiver,
                        store_override=store_path, staging_override=staging_path,
                        logs_override=logs)
        wait('worker_spawned', job_id=job, timeout=30)
        wait('worker_completed', job_id=job, timeout=45)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            with Session(engine) as session:
                row = session.scalar(select(Dispatch).where(Dispatch.job_id == job))
                reservation = session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job))
                if reservation.state == 'released':
                    assert row.state == 'acknowledged'
                    assert row.group_id == origin and row.receiver_group_id == receiver
                    break
            time.sleep(.05)
        else:
            raise AssertionError('cross-group dispatch did not release its CPU reservation')
    finally:
        if service is not None and service.poll() is None:
            service.terminate()
            service.wait(timeout=15)
        with Session(engine) as session, session.begin():
            receiver_row = session.get(SupervisorGroup, receiver)
            if receiver_row is not None:
                receiver_row.scheduler_pool_id = None


def test_docker_create_identity_publication_crash_is_reconciled(policy_cpu, local_supervisor_process):
    from tensorramp.leases import reconcile_expired

    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    _, _, _, _, store, staging, _, _ = local_supervisor_process
    job = submit(4, 10)
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    owner = claim_next(engine, group, str(uuid4()), 10)
    assert owner and owner['launch_id'] == launch['launch_id']
    with Session(engine) as session, session.begin():
        token = claim(session, job, worker, 6, launch_id=launch['launch_id'],
                      dispatch_owner=owner['dispatch_owner'], dispatch_epoch=owner['dispatch_epoch'],
                      dispatch_receiver_group=group)
    assert token == 1
    code = """import os, sys
from sqlalchemy import create_engine
from tensorramp import physical_cpu
from tensorramp.physical_cpu import ReservedContainerRuntime
engine=create_engine(os.environ['TENSORRAMP_TEST_DATABASE_URL'])
original=physical_cpu._checked
def pause_after_create(result):
    output=original(result)
    if 'create' in result.args:
        print(output, flush=True)
        sys.stdin.read(1)
    return output
physical_cpu._checked=pause_after_create
runtime=ReservedContainerRuntime(sys.argv[1],engine,sys.argv[2],sys.argv[3],sys.argv[4],int(sys.argv[5]))
runtime.launch(workspace=sys.argv[6],staging=sys.argv[7],store=sys.argv[8],env=os.environ,stderr=sys.stderr)
"""
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((str(Path.cwd()/"backend"), str(Path.cwd()/"ml"))),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", code, IMAGE, job, worker, launch['launch_id'],
         str(token), str(Path.cwd()), str(staging), str(store)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment,
    )
    container_name = "tensorramp-cpu-" + launch['launch_id']
    try:
        assert io_select.select([process.stdout], [], [], 30)[0], "Docker create did not return"
        container_id = process.stdout.readline().strip()
        assert len(container_id) == 64
        with Session(engine) as session:
            pool = session.get(LocalCPUPool, worker)
            inspected = physical_cpu._docker_for(pool, "container", "inspect", container_name)
        assert inspected.returncode == 0
        container, = json.loads(inspected.stdout)
        assert container["Id"] == container_id
        assert container["State"]["Status"] == "created"
        assert container["Config"]["Labels"]["org.tensorramp.owner"] == launch["launch_id"]
        process.kill()
        process.communicate(timeout=10)

        with Session(engine) as session:
            expiry = session.get(Job, job).lease_expires_at
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            with Session(engine) as session:
                if session.scalar(select(func.clock_timestamp())) >= expiry:
                    break
            time.sleep(.05)
        else:
            raise AssertionError("execution lease did not expire after create-response crash")
        with Session(engine) as session, session.begin():
            assert reconcile_expired(session, job) == "queued"
        with Session(engine) as session:
            row = session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job))
        assert row.container_id is None and row.runtime_state == "reclaiming"
        reservation_id = row.id
        assert physical_cpu.reclaim(engine, job, launch["launch_id"], token)
        with Session(engine) as session:
            row = session.get(ResourceReservation, reservation_id)
            assert row.state == "released" and row.runtime_state == "terminated"
            assert row.container_id == container_id
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)


def test_scheduler_process_killed_before_dispatch_commit_rolls_back(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    job = submit(4, 10)
    code = """import os, sys
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from tensorramp.local_supervision import _reserve_in_session
engine = create_engine(os.environ['TENSORRAMP_TEST_DATABASE_URL'])
session = Session(engine)
session.begin()
assert _reserve_in_session(session, sys.argv[1], sys.argv[2], 20, pool_id=sys.argv[3], durable_dispatch=True)
print('reservation-flushed', flush=True)
sys.stdin.read()
"""
    process = subprocess.Popen([sys.executable, '-u', '-c', code, job, group, worker],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
    try:
        assert io_select.select([process.stdout], [], [], 15)[0], 'scheduler did not reach uncommitted reservation'
        assert process.stdout.readline().strip() == 'reservation-flushed'
    finally:
        process.kill()
        process.communicate(timeout=10)
    with Session(engine) as session:
        assert session.scalar(select(Dispatch).where(Dispatch.job_id == job)) is None
        assert resources.active_for_job(session, job) is None
        assert session.get(Job, job).state == 'queued'
    assert reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)['job_id'] == job


def test_dispatch_reservation_keeps_tenant_quota_until_release(policy_cpu, local_supervisor_process):
    from tensorramp.admission import configure_tenant, usage
    from tensorramp.models import SupervisedJob

    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    tenant = str(uuid4())
    with Session(engine) as session, session.begin():
        configure_tenant(session, tenant, max_jobs=1, max_cpu_millicores=1000,
                         max_ram_bytes=1024**3, max_gpus=0, max_vram_bytes=0)
    first = submit(4, 10, tenant=tenant)
    second = submit(4, 10, tenant=tenant)
    launch = reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)
    assert launch['job_id'] == first
    owner = claim_next(engine, group, str(uuid4()), 4)
    assert owner is not None
    assert reserve_next(engine, group, startup_seconds=20, durable_dispatch=True) is None
    with Session(engine) as session:
        assert usage(session, tenant)['jobs'] == 1
        assert session.get(SupervisedJob, second).last_admission_reason == 'quota_jobs'
    with Session(engine) as session, session.begin():
        assert resources.cancel_pending(session, first, launch['launch_id'])
    with Session(engine) as session:
        assert usage(session, tenant)['jobs'] == 0
    assert reserve_next(engine, group, startup_seconds=20, durable_dispatch=True)['job_id'] == second

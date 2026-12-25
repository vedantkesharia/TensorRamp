"""Real local ARM64 container execution and PostgreSQL resource accounting."""
import json
import os
import signal
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tensorramp import physical_cpu, resources
from tensorramp.local_supervision import _ensure_group, _reserve, enroll
from tensorramp.leases import reconcile_expired
from tensorramp.models import Job, LocalCPUPool, ResourceReservation, WorkerInventory, ManagedResult
from test_postgres_integration import client, local_supervisor_process, _linux_worker_manifest, pytestmark as database_mark

pytestmark = [database_mark, pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID"),
    reason="local CPU worker image not configured")]
GIB = 1024**3
REQUEST = {"cpu_millicores": 1000, "ram_bytes": GIB}


@pytest.fixture
def pool(client):
    engine = client.app.state.engine
    worker_id = physical_cpu.enroll_pool(engine, 1000, GIB)
    assert physical_cpu.enroll_pool(engine, 1000, GIB) == worker_id
    with Session(engine) as session:
        row = session.get(LocalCPUPool, worker_id)
        report = session.get(WorkerInventory, worker_id).report
        assert row.detected_cpu_millicores >= 1000 and row.detected_ram_bytes >= GIB
        assert report["classification"] == "physical" and not report["devices"]
    return engine, worker_id


def _row(engine, job_id):
    with Session(engine) as session:
        return session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job_id)
            .order_by(ResourceReservation.reserved_at.desc()).limit(1))


def _wait(predicate, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    pytest.fail("Timed out waiting for resource lifecycle")


def test_cpu_pool_concurrent_reservations_and_pending_cancellation(client, pool):
    engine, worker_id = pool
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    specification = _linux_worker_manifest(image, steps=4, checkpoint_every=4).model_dump(mode="json")
    pairs = []
    for _ in range(2):
        job_id = client.post("/jobs", json=specification).json()["id"]
        group_id = str(uuid.uuid4())
        _ensure_group(engine, group_id, "", "", "", "resource-cpu", image, 2, worker_id)
        with Session(engine) as session, session.begin():
            enroll(session, job_id, group_id, cpu_request=REQUEST)
        pairs.append((job_id, group_id))
    gate = Barrier(2)
    def reserve(pair):
        gate.wait(timeout=10)
        return _reserve(engine, *pair, 30)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reserve, pairs))
    try:
        winner, = [item for item in results if item]
        loser = next(pair for pair in pairs if pair[0] != winner["job_id"])
        assert _reserve(engine, *loser, 30) is None
        assert _row(engine, winner["job_id"]).runtime_state == "pending"
        with Session(engine) as session, session.begin():
            assert resources.cancel_pending(session, winner["job_id"], winner["launch_id"])
        assert _row(engine, winner["job_id"]).state == "released"
        assert _reserve(engine, *loser, 30)
    finally:
        for job_id, _ in pairs:
            row = _row(engine, job_id)
            if row and row.state == "reserved":
                with Session(engine) as session, session.begin():
                    resources.cancel_pending(session, job_id, row.launch_id)


def test_resource_cpu_broker_and_supervisor_death(client, pool, local_supervisor_process, monkeypatch):
    engine, worker_id = pool
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    register, start, wait, _, _, _, _, _ = local_supervisor_process
    specification = _linux_worker_manifest(image, steps=12, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    register(job_id, cpu_request=REQUEST)
    service = start(image_id=image, cpu_worker_id=worker_id)
    first = None
    try:
        broker = wait("broker_started", job_id=job_id)
        spawned = wait("worker_spawned", job_id=job_id)
        first = _row(engine, job_id)
        assert first.container_id == spawned["container_id"] and first.fencing_token == 1
        inspect = subprocess.run(["docker", "container", "inspect", first.container_id], capture_output=True, text=True, check=True)
        container, = json.loads(inspect.stdout)
        assert container["HostConfig"]["NanoCpus"] == 10**9
        assert container["HostConfig"]["Memory"] == GIB
        assert container["HostConfig"]["MemorySwap"] == GIB
        limits = subprocess.run(["docker", "exec", first.container_id, "cat", "/sys/fs/cgroup/cpu.max",
            "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.swap.max"], capture_output=True, text=True, check=True)
        cpu_limit, memory_limit, swap_limit = limits.stdout.splitlines()
        quota, period = map(int, cpu_limit.split())
        assert quota == period and int(memory_limit) == GIB and int(swap_limit) == 0
        wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
        os.kill(broker["pid"], signal.SIGKILL)
        service.kill()
        assert service.wait(timeout=10) == -9
        def expire():
            with Session(engine) as session, session.begin():
                return reconcile_expired(session, job_id)
        assert _wait(expire, 15) == "queued"
        assert _row(engine, job_id).state == "claimed"
        assert _row(engine, job_id).runtime_state == "reclaiming"
        # Inject unavailable daemon for the reclaimer only; capacity must remain held.
        with monkeypatch.context() as patch:
            def unavailable(*args):
                raise RuntimeError("fixture: unavailable runtime")
            patch.setattr(physical_cpu, "_remove_owned", unavailable)
            assert not physical_cpu.reclaim(engine, job_id, first.launch_id, 1)
        assert _row(engine, job_id).runtime_state == "quarantined"
        replacement_service = start(image_id=image, cpu_worker_id=worker_id, pause=0)
        replacement = wait("worker_spawned", job_id=job_id, predicate=lambda e: e["fencing_token"] == 2, timeout=45)
        assert replacement["start_step"] == 4 and replacement["container_id"] != first.container_id
        assert not physical_cpu.reclaim(engine, job_id, first.launch_id, 1, broker_cleanup=True)
        wait("worker_completed", job_id=job_id, timeout=45)
        _wait(lambda: _row(engine, job_id).state == "released")
        with Session(engine) as session:
            rows = session.scalars(select(ResourceReservation).where(ResourceReservation.job_id == job_id)).all()
            assert len(rows) == 2 and all(row.runtime_state == "terminated" for row in rows)
            assert session.get(Job, job_id).state == "succeeded"
            assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is not None
        replacement_service.terminate()
        assert replacement_service.wait(timeout=15) == 0
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=15)
        row = _row(engine, job_id)
        if row and row.state == "claimed":
            with Session(engine) as session, session.begin():
                resources.cancel_running(session, job_id, row.launch_id, row.fencing_token)
            physical_cpu.reclaim(engine, job_id, row.launch_id, row.fencing_token)


def test_resource_cpu_running_cancellation(client, pool, local_supervisor_process):
    from tensorramp.admission import configure_tenant, usage
    engine, worker_id = pool
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    register, start, wait, _, _, _, _, group = local_supervisor_process
    tenant = str(uuid.uuid4())
    specification = _linux_worker_manifest(image, steps=12, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    with Session(engine) as session, session.begin():
        configure_tenant(session, tenant, max_jobs=1, max_cpu_millicores=1000, max_ram_bytes=GIB,
            max_gpus=0, max_vram_bytes=0)
        enroll(session, job_id, group, cpu_request=REQUEST, tenant_id=tenant)
    service = start(image_id=image, cpu_worker_id=worker_id)
    try:
        wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
        row = _row(engine, job_id)
        with Session(engine) as session, session.begin():
            assert usage(session, tenant)["jobs"] == 1
            assert not resources.cancel_running(session, job_id, row.launch_id, 2)
            assert resources.cancel_running(session, job_id, row.launch_id, 1)
            assert usage(session, tenant)["jobs"] == 1  # still held until Docker removal
        _wait(lambda: _row(engine, job_id).state == "released")
        with Session(engine) as session:
            assert session.get(Job, job_id).state == "cancelled"
            assert usage(session, tenant)["jobs"] == 0
            assert usage(session, tenant)["remaining_authorized_microusd"] == 0
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=15)
        row = _row(engine, job_id)
        if row and row.state == "claimed":
            with Session(engine) as session, session.begin():
                resources.cancel_running(session, job_id, row.launch_id, row.fencing_token)
            physical_cpu.reclaim(engine, job_id, row.launch_id, row.fencing_token)


def test_resource_cpu_worker_crash_recovers(client, pool, local_supervisor_process):
    engine, worker_id = pool
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    register, start, wait, _, _, _, _, _ = local_supervisor_process
    specification = _linux_worker_manifest(image, steps=12, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    register(job_id, cpu_request=REQUEST)
    service = start(image_id=image, cpu_worker_id=worker_id)
    try:
        wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
        first = _row(engine, job_id)
        assert first.runtime_state == "running"
        # Kill this exact test-owned container, never a reusable host PID.
        subprocess.run(["docker", "container", "kill", "--signal", "KILL", first.container_id],
            capture_output=True, text=True, check=True, timeout=10)
        replacement = wait("worker_spawned", job_id=job_id, predicate=lambda e: e["fencing_token"] == 2, timeout=45)
        assert replacement["start_step"] == 4
        wait("worker_completed", job_id=job_id, timeout=45)
        _wait(lambda: _row(engine, job_id).state == "released")
        with Session(engine) as session:
            assert session.get(Job, job_id).state == "succeeded"
            assert session.get(ResourceReservation, first.id).runtime_state == "terminated"
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=15)
        row = _row(engine, job_id)
        if row and row.state == "claimed":
            with Session(engine) as session, session.begin():
                resources.cancel_running(session, job_id, row.launch_id, row.fencing_token)
            physical_cpu.reclaim(engine, job_id, row.launch_id, row.fencing_token)


def test_claimed_startup_without_runtime_reconciles(client, pool):
    from tensorramp.leases import claim, finish
    engine, worker_id = pool
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    specification = _linux_worker_manifest(image, steps=4, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    group_id = str(uuid.uuid4())
    _ensure_group(engine, group_id, "", "", "", "resource-cpu", image, 1, worker_id)
    with Session(engine) as session, session.begin():
        enroll(session, job_id, group_id, cpu_request=REQUEST)
    launch = _reserve(engine, job_id, group_id, 30)
    with Session(engine) as session, session.begin():
        assert claim(session, job_id, worker_id, 30, launch_id=launch["launch_id"]) == 1
        assert not finish(session, job_id, worker_id, 1)
        assert resources.cancel_running(session, job_id, launch["launch_id"], 1)
    assert _row(engine, job_id).runtime_state == "reclaiming"
    assert physical_cpu.reclaim(engine, job_id, launch["launch_id"], 1)
    assert _row(engine, job_id).state == "released"


def test_resource_cpu_policy_dispatch(client, pool, local_supervisor_process):
    """Run a genuine CPU managed result through the policy-bound service."""
    from tensorramp.models import SchedulingPool, SupervisorGroup, SchedulingEvent
    from tensorramp.scheduling import configure_pool
    engine, worker_id = pool
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    register, start, wait, _, _, _, _, group = local_supervisor_process
    with Session(engine) as session:
        assert session.get(SchedulingPool, worker_id) is None  # never alter an existing policy
    configure_pool(engine, worker_id, ordering="aging")
    job_id = None
    service = None
    try:
        specification = _linux_worker_manifest(image, steps=12, checkpoint_every=4)
        job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
        register(job_id, cpu_request=REQUEST)
        service = start(image_id=image, cpu_worker_id=worker_id, scheduler_pool_id=worker_id, pause=1.5)
        wait("checkpoint_published", job_id=job_id, predicate=lambda e:e["step"]==4, timeout=30)
        first = _row(engine, job_id)
        subprocess.run(["docker", "container", "kill", "--signal", "KILL", first.container_id], capture_output=True, text=True, check=True, timeout=10)
        replacement = wait("worker_spawned", job_id=job_id, predicate=lambda e:e["fencing_token"]==2, timeout=45)
        assert replacement["start_step"]==4
        wait("worker_completed", job_id=job_id, timeout=45)
        _wait(lambda: _row(engine, job_id).state == "released")
        with Session(engine) as session:
            assert session.get(Job, job_id).state == "succeeded"
            assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is not None
            events = session.scalars(select(SchedulingEvent).where(SchedulingEvent.job_id == job_id, SchedulingEvent.kind == "policy_selected")).all()
            assert len(events)==2 and all(event.details["ordering"] == "aging" for event in events)
    finally:
        if service is not None and service.poll() is None:
            service.terminate()
            service.wait(timeout=15)
        # Detach only this test-generated group and policy, after confirmed release.
        # The shared local CPU pool remains intact for subsequent legacy regressions.
        with Session(engine) as session, session.begin():
            active = session.scalars(select(ResourceReservation).where(ResourceReservation.worker_id == worker_id,
                ResourceReservation.state.in_(resources.ACTIVE))).all()
            if not active:
                row = session.get(SupervisorGroup, group)
                if row is not None:
                    row.scheduler_pool_id = None
                    session.flush()
                session.delete(session.get(SchedulingPool, worker_id))

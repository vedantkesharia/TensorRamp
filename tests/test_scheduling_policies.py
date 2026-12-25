"""Real PostgreSQL policy arbitration, using simulated inventory only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select, func, text
from sqlalchemy.orm import Session

from tensorramp import resources
from tensorramp.admission import configure_tenant
from tensorramp.leases import claim, finish
from tensorramp.local_supervision import configure_simulated_group, enroll, _reserve, reserve_next_simulated
from tensorramp.models import Job, ResourceReservation, SchedulingEvent, SchedulingPoolMember, SupervisedJob, SupervisorGroup, WorkerInventory
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.scheduling import CANDIDATE_BATCH_SIZE, add_simulated_worker, configure_pool, reserve_next
from tensorramp.scheduling_policy import QueueEntry, order_key
from test_postgres_integration import client, manifest, pytestmark

GIB = 1024**3


@pytest.fixture
def cluster(client, manifest):
    engine = client.app.state.engine
    worker, model = str(uuid4()), str(uuid4())
    with Session(engine) as session, session.begin():
        resources.report_inventory(session, HardwareInventory(worker_id=worker, execution_environment="policy-fixture",
            architecture="arm64", classification="simulated", health="healthy", generation=1,
            cpu_millicores=4000, ram_bytes=8*GIB, devices=[
                dict(id=worker+"-a", vendor="nvidia", model=model, total_vram_bytes=16*GIB, allocatable_vram_bytes=16*GIB, precisions=["fp16", "bf16"]),
                dict(id=worker+"-b", vendor="nvidia", model=model, total_vram_bytes=8*GIB, allocatable_vram_bytes=8*GIB, precisions=["fp16"])]))
    configure_pool(engine, worker)
    jobs = []
    def group(concurrency=4):
        return configure_simulated_group(engine, str(uuid4()), concurrency, worker)
    def make_job(group_id, *, priority=0, age=0, tenant=None, vram=8, cpu=1000, ram=1, precision="fp16", estimate=0, manifest_priority=0, eligible_delay=0):
        response = client.post("/jobs", json={**manifest, "resources": dict(gpu_count=1, min_vram_bytes=vram*GIB,
            gpu_model=model, precisions=[precision], cpu_millicores=cpu, ram_bytes=ram*GIB, priority=manifest_priority)})
        assert response.status_code == 201, response.text
        jid = response.json()["id"]
        with Session(engine) as session, session.begin():
            now = session.scalar(select(func.clock_timestamp()))
            enroll(session, jid, group_id, base_priority=priority, tenant_id=tenant, estimated_cost_microusd=estimate,
                eligible_at=now+timedelta(seconds=eligible_delay) if eligible_delay else None, retry_base_seconds=0)
            if age:
                # Controlled historical eligible time, still ranked against PostgreSQL clock.
                item = session.get(SupervisedJob, jid)
                item.next_attempt_at = item.eligible_at = now - timedelta(seconds=age)
                item.submitted_at = now - timedelta(seconds=age)
        jobs.append(jid)
        return jid
    yield engine, worker, group, make_job
    with Session(engine) as session, session.begin():
        for jid in jobs:
            row = resources.active_for_job(session, jid)
            if row is None:
                continue
            if row.state == "reserved":
                resources.cancel_pending(session, jid, row.launch_id)
            else:
                resources.cancel_running(session, jid, row.launch_id, row.fencing_token)
        members = select(SchedulingPoolMember.worker_id).where(SchedulingPoolMember.pool_id == worker)
        assert not session.scalars(select(ResourceReservation).where(ResourceReservation.worker_id.in_(members),
            ResourceReservation.state.in_(resources.ACTIVE))).all()


def _finish(engine, launch, worker):
    with Session(engine) as session, session.begin():
        token = claim(session, launch["job_id"], worker, 30, launch_id=launch["launch_id"])
        assert token is not None
        assert finish(session, launch["job_id"], worker, token)


@pytest.fixture
def multi_cluster(cluster):
    engine, anchor, group, job = cluster
    member = str(uuid4())
    with Session(engine) as session, session.begin():
        report = dict(session.get(WorkerInventory, anchor).report)
        report.update(worker_id=member, cpu_millicores=2000, ram_bytes=2*GIB, devices=[
            {**report["devices"][0], "id": member + "-gpu", "total_vram_bytes": 24*GIB,
             "allocatable_vram_bytes": 24*GIB, "precisions": ["fp16", "bf16", "int8"]}])
        resources.report_inventory(session, HardwareInventory.model_validate(report))
    add_simulated_worker(engine, anchor, member)
    return engine, anchor, member, group, job


def test_multi_worker_placement_and_single_machine_capacity(multi_cluster):
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    impossible = job(gid, vram=24, cpu=3000)
    large = job(gid, vram=24, cpu=2000, precision="int8")
    small = job(gid, vram=16, cpu=4000)
    launches = [reserve_next_simulated(engine, gid) for _ in range(2)]
    assert {launch["job_id"] for launch in launches} == {large, small}
    with Session(engine) as session:
        rows = {r.job_id: r for r in session.scalars(select(ResourceReservation).where(
            ResourceReservation.job_id.in_([large, small])))}
        assert (rows[large].worker_id, rows[large].device_id) == (member, member + "-gpu")
        assert rows[small].worker_id == anchor
        assert session.get(SupervisedJob, impossible).launch_id is None
    assert reserve_next_simulated(engine, gid) is None


def test_multi_worker_concurrent_gpu_exclusion(multi_cluster):
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    ids = [job(gid, vram=24, precision="int8") for _ in range(2)]
    gate = Barrier(2)
    def poll(_):
        gate.wait(timeout=10)
        return reserve_next(engine, gid)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(poll, ids))
    assert sum(result is not None for result in results) == 1
    with Session(engine) as session:
        active = list(session.scalars(select(ResourceReservation).where(
            ResourceReservation.job_id.in_(ids), ResourceReservation.state.in_(resources.ACTIVE))))
        assert len(active) == 1 and active[0].worker_id == member
        assert active[0].device_id == member + "-gpu"


def test_multi_worker_concurrent_assignments_use_distinct_workers(multi_cluster):
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    ids = [job(gid, vram=24, precision="int8"), job(gid, vram=16, cpu=4000)]
    gate = Barrier(2)
    def poll(_):
        gate.wait(timeout=10)
        return reserve_next(engine, gid)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(poll, ids))
    assert {result["job_id"] for result in results} == set(ids)
    with Session(engine) as session:
        rows = list(session.scalars(select(ResourceReservation).where(
            ResourceReservation.job_id.in_(ids), ResourceReservation.state.in_(resources.ACTIVE))))
        assert {row.worker_id for row in rows} == {anchor, member}
        assert len({row.device_id for row in rows}) == 2


@pytest.mark.parametrize("cpu,ram", [(3000, 1), (1000, 5)])
def test_multi_worker_cpu_and_ram_do_not_overcommit(multi_cluster, cpu, ram):
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    first = job(gid, cpu=cpu, ram=ram)
    second = job(gid, cpu=cpu, ram=ram)
    assert reserve_next(engine, gid)["job_id"] == first
    assert reserve_next(engine, gid) is None
    with Session(engine) as session:
        rows = list(session.scalars(select(ResourceReservation).where(
            ResourceReservation.job_id.in_([first, second]), ResourceReservation.state.in_(resources.ACTIVE))))
        assert len(rows) == 1 and rows[0].worker_id == anchor


def test_multi_worker_best_fit_compares_devices_across_workers(multi_cluster):
    engine, anchor, member, group, job = multi_cluster
    configure_pool(engine, anchor, placement="best_fit")
    gid = group()
    jid = job(gid, vram=16)
    assert reserve_next(engine, gid)["job_id"] == jid
    with Session(engine) as session:
        row = resources.active_for_job(session, jid)
        assert (row.worker_id, row.device_id) == (anchor, anchor + "-a")


def test_multi_worker_membership_is_exclusive_to_the_pool(multi_cluster):
    engine, anchor, member, _, job = multi_cluster
    add_simulated_worker(engine, anchor, member)
    with pytest.raises(ValueError, match="belongs to another scheduling pool"):
        configure_pool(engine, member)
    unbound = configure_simulated_group(engine, str(uuid4()))
    jid = job(unbound, vram=24)
    assert _reserve(engine, jid, unbound, 30) is None
    with Session(engine) as session:
        assert session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == jid)) is None


@pytest.mark.parametrize("limit", ["quota", "budget"])
def test_multi_worker_global_tenant_limits(multi_cluster, limit):
    engine, anchor, member, group, job = multi_cluster
    tenant = str(uuid4())
    with Session(engine) as session, session.begin():
        configure_tenant(session, tenant, max_jobs=1 if limit == "quota" else 2,
            max_cpu_millicores=6000, max_ram_bytes=10*GIB, max_gpus=3,
            max_vram_bytes=48*GIB, budget_microusd=10 if limit == "budget" else 20)
    gid = group()
    first = job(gid, tenant=tenant, vram=24, estimate=10)
    second = job(gid, tenant=tenant, vram=16, estimate=10)
    gate = Barrier(2)
    def poll(_):
        gate.wait(timeout=10)
        return reserve_next(engine, gid)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(poll, (first, second)))
    assert [result["job_id"] for result in results if result] == [first]
    with Session(engine) as session:
        assert session.get(SupervisedJob, second).last_admission_reason == (
            "quota_jobs" if limit == "quota" else "estimated_budget")


def test_multi_worker_unavailable_launch_is_reassigned_and_fenced(multi_cluster):
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    with Session(engine) as session, session.begin():
        report = session.get(WorkerInventory, anchor).report
        resources.report_inventory(session, HardwareInventory.model_validate(
            {**report, "generation": 2, "health": "unhealthy"}))
    first = job(gid, vram=16)
    launch = reserve_next_simulated(engine, gid)
    assert launch["job_id"] == first
    with Session(engine) as session, session.begin():
        inventory = session.get(WorkerInventory, member)
        report = {**inventory.report, "generation": 2, "health": "unhealthy"}
        resources.report_inventory(session, HardwareInventory.model_validate(report))
        assert claim(session, first, member, 30, launch_id=launch["launch_id"]) is None
        inventory = session.get(WorkerInventory, anchor)
        resources.report_inventory(session, HardwareInventory.model_validate(
            {**inventory.report, "generation": 3, "health": "healthy"}))
    replacement = reserve_next_simulated(engine, gid)
    assert replacement["job_id"] == first and replacement["launch_id"] != launch["launch_id"]
    with Session(engine) as session, session.begin():
        old = session.scalar(select(ResourceReservation).where(
            ResourceReservation.job_id == first, ResourceReservation.launch_id == launch["launch_id"]))
        assert old.state == "released" and old.release_reason == "worker_unavailable"
        active = resources.active_for_job(session, first)
        assert active.worker_id == anchor
        assert claim(session, first, member, 30, launch_id=launch["launch_id"]) is None
        assert claim(session, first, anchor, 30, launch_id=replacement["launch_id"]) is not None


def test_multi_worker_stale_inventory_and_restart(multi_cluster):
    from sqlalchemy import create_engine
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    large = job(gid, vram=24)
    small = job(gid, vram=16)
    with Session(engine) as session, session.begin():
        session.get(WorkerInventory, member).reported_at = session.scalar(
            select(func.clock_timestamp() - text("interval '121 seconds'")))
    restarted = create_engine(engine.url)
    try:
        assert reserve_next_simulated(restarted, gid)["job_id"] == small
        assert reserve_next_simulated(restarted, gid) is None
        with Session(engine) as session:
            assert session.get(SupervisedJob, large).last_admission_reason == "inventory_unavailable"
    finally:
        restarted.dispose()


def test_multi_worker_fair_share_history_and_restart(multi_cluster):
    from sqlalchemy import create_engine
    engine, anchor, member, group, job = multi_cluster
    configure_pool(engine, anchor, ordering="fair_share")
    tenants = [str(uuid4()), str(uuid4())]
    with Session(engine) as session, session.begin():
        for tenant in tenants:
            configure_tenant(session, tenant, max_jobs=2, max_cpu_millicores=6000,
                max_ram_bytes=10*GIB, max_gpus=3, max_vram_bytes=48*GIB)
    gid = group()
    first = job(gid, tenant=tenants[0], vram=24)
    launch = reserve_next(engine, gid)
    assert launch["job_id"] == first
    _finish(engine, launch, member)
    job(gid, tenant=tenants[0], priority=100)
    preferred = job(gid, tenant=tenants[1])
    restarted = create_engine(engine.url)
    try:
        assert reserve_next(restarted, gid)["job_id"] == preferred
    finally:
        restarted.dispose()


def test_multi_worker_transaction_rollback(multi_cluster, monkeypatch):
    engine, anchor, member, group, job = multi_cluster
    gid = group()
    jid = job(gid, vram=24)
    original = resources.allocate
    def fail(*args, **kwargs):
        assert original(*args, **kwargs) is not None
        raise RuntimeError("forced rollback")
    with monkeypatch.context() as patch:
        patch.setattr(resources, "allocate", fail)
        with pytest.raises(RuntimeError, match="forced rollback"):
            reserve_next(engine, gid)
    with Session(engine) as session:
        assert session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == jid)) is None
        assert session.get(SupervisedJob, jid).launch_id is None
    assert reserve_next(engine, gid)["job_id"] == jid


@pytest.mark.parametrize("ordering,expected", [("fifo", "older"), ("priority", "newer"), ("aging", "older")])
def test_durable_ordering_and_trusted_priority(cluster, ordering, expected):
    engine, worker, group, job = cluster
    configure_pool(engine, worker, ordering=ordering, aging_seconds=1, starvation_seconds=5)
    gid = group()
    older = job(gid, priority=0, age=10, manifest_priority=100)
    newer = job(gid, priority=10)
    winner = reserve_next_simulated(engine, gid)
    assert winner["job_id"] == {"older": older, "newer": newer}[expected]
    with Session(engine) as session:
        event = session.scalar(select(SchedulingEvent).where(SchedulingEvent.job_id == winner["job_id"], SchedulingEvent.kind == "policy_selected"))
        assert event.details["ordering"] == ordering
        assert session.get(SupervisedJob, older).base_priority == 0
    _finish(engine, winner, worker)


def test_large_job_drains_pool_without_head_of_line_blocking(cluster):
    engine, worker, group, job = cluster
    configure_pool(engine, worker, ordering="aging", aging_seconds=1, starvation_seconds=5)
    gid = group()
    busy = job(gid, priority=10)
    running = reserve_next(engine, gid)
    assert running["job_id"] == busy
    impossible = job(gid, age=100, vram=40)
    large = job(gid, age=20, vram=16)
    small = job(gid, priority=100)
    # Small job could fit second GPU, but aged large job has a feasible static fit.
    assert reserve_next(engine, gid) is None
    with Session(engine) as session:
        assert session.get(SupervisedJob, impossible).last_admission_reason == "incompatible_inventory"
    _finish(engine, running, worker)
    assert reserve_next(engine, gid)["job_id"] == large
    assert reserve_next(engine, gid)["job_id"] == small


def test_cross_group_policy_contenders_and_no_direct_bypass(cluster):
    engine, worker, group, job = cluster
    configure_pool(engine, worker, ordering="priority")
    first, second = group(), group()
    low = job(first, priority=1, cpu=4000)
    high = job(second, priority=100, cpu=4000)
    # Both supervisors have an active polling lease (no dormant queue can block).
    with Session(engine) as session, session.begin():
        for gid in (first, second):
            session.get(SupervisorGroup, gid).scheduler_poll_until = session.scalar(select(func.clock_timestamp())) + timedelta(seconds=20)
    with pytest.raises(ValueError, match="Policy-bound"):
        _reserve(engine, low, first, 30)
    gate = Barrier(2)
    def poll(gid):
        gate.wait(timeout=5)
        return reserve_next(engine, gid)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(poll, (first, second)))
    winner, = [result for result in results if result]
    assert winner["job_id"] == high
    _finish(engine, winner, worker)
    assert reserve_next(engine, first)["job_id"] == low


def test_peer_activity_counts_include_only_running_and_unexpired_launches(cluster):
    from sqlalchemy import event
    from tensorramp.local_supervision import _active_counts_in_session, _active_in_session

    engine, worker, group, job = cluster
    running_group, reserved_group, expired_group, idle_group = (group() for _ in range(4))
    running = job(running_group)
    reserved = job(reserved_group)
    expired = job(expired_group)
    first = reserve_next(engine, running_group)
    assert first["job_id"] == running
    with Session(engine) as session, session.begin():
        assert claim(session, running, worker, 30, launch_id=first["launch_id"]) is not None
    second = reserve_next(engine, expired_group)
    assert second["job_id"] == expired
    with Session(engine) as session, session.begin():
        session.get(SupervisedJob, expired).launch_expires_at = session.scalar(
            select(func.clock_timestamp() - text("interval '1 second'")))
        session.get(SupervisorGroup, expired_group).scheduler_poll_until = None
        assert resources.release(session, expired, reason="startup_expired", launch_id=second["launch_id"])
    third = reserve_next(engine, reserved_group)
    assert third["job_id"] == reserved
    statements = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    ids = [running_group, reserved_group, expired_group, idle_group]
    with Session(engine) as session:
        now = session.scalar(select(func.clock_timestamp()))
        expected = {gid: _active_in_session(session, gid, now) for gid in ids}
        event.listen(engine, "before_cursor_execute", observe)
        try:
            actual = _active_counts_in_session(session, ids, now)
        finally:
            event.remove(engine, "before_cursor_execute", observe)
    assert {gid: actual.get(gid, 0) for gid in ids} == expected
    assert expected == {running_group: 1, reserved_group: 1, expired_group: 0, idle_group: 0}
    assert len(statements) == 1


def test_fair_share_restart_and_quota_precedence(cluster):
    from sqlalchemy import create_engine
    engine, worker, group, job = cluster
    configure_pool(engine, worker, ordering="fair_share", starvation_seconds=120)
    tenants = [str(uuid4()), str(uuid4())]
    with Session(engine) as session, session.begin():
        for tenant, weight in zip(tenants, (1, 2)):
            configure_tenant(session, tenant, max_jobs=2, max_cpu_millicores=4000, max_ram_bytes=8*GIB,
                max_gpus=2, max_vram_bytes=24*GIB, weight=weight, budget_microusd=1)
    gid = group()
    first = job(gid, tenant=tenants[0])
    launch = reserve_next(engine, gid)
    assert launch["job_id"] == first
    _finish(engine, launch, worker)
    second = job(gid, tenant=tenants[0], priority=100)
    rejected = job(gid, tenant=tenants[1], priority=100, estimate=2)
    preferred = job(gid, tenant=tenants[1])
    restarted = create_engine(engine.url)
    try:
        assert reserve_next(restarted, gid)["job_id"] == preferred
    finally:
        restarted.dispose()
    with Session(engine) as session:
        assert session.get(SupervisedJob, rejected).launch_count == 0
        assert session.get(SupervisedJob, second).launch_count == 0


def test_policy_change_placement_and_future_eligibility(cluster):
    engine, worker, group, job = cluster
    gid = group()
    future = job(gid, priority=100, eligible_delay=60)
    flexible = job(gid)
    assert configure_pool(engine, worker, ordering="priority", placement="best_fit") == 2
    launch = reserve_next(engine, gid)
    assert launch["job_id"] == flexible
    with Session(engine) as session:
        row = session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == flexible))
        assert row.device_id == worker + "-b"
        assert session.get(SupervisedJob, flexible).last_policy_version == 2
        assert session.get(SupervisedJob, future).launch_count == 0


def test_weighted_history_and_policy_transaction_rollback(cluster, monkeypatch):
    engine, worker, group, job = cluster
    configure_pool(engine, worker, ordering="fair_share")
    a,b = str(uuid4()),str(uuid4())
    with Session(engine) as session, session.begin():
        for tenant,weight in ((a,1),(b,2)):
            configure_tenant(session, tenant, max_jobs=2,max_cpu_millicores=4000,max_ram_bytes=8*GIB,
                max_gpus=2,max_vram_bytes=24*GIB,weight=weight)
    gid = group()
    originals = []
    for tenant in (a,b):
        jid = job(gid, tenant=tenant)
        launch = reserve_next(engine, gid)
        assert launch["job_id"] == jid
        _finish(engine,launch,worker)
        originals.append(jid)
    # Exact equal historical usage within the rolling window, no wall-time sleeps.
    with Session(engine) as session, session.begin():
        now = session.scalar(select(func.clock_timestamp()))
        for row in session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_(originals))):
            row.reserved_at = now-timedelta(seconds=30)
            row.released_at = now-timedelta(seconds=20)
    left = job(gid,tenant=a,priority=100)
    right = job(gid,tenant=b)
    original = resources.allocate
    def fail(*args,**kwargs):
        assert original(*args,**kwargs) is not None
        args[0].flush()
        raise RuntimeError("injected policy rollback")
    with monkeypatch.context() as patch:
        patch.setattr(resources,"allocate",fail)
        with pytest.raises(RuntimeError,match="injected policy rollback"):
            reserve_next(engine,gid)
    with Session(engine) as session:
        assert session.get(SupervisedJob,right).last_policy_version is None
        assert not session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_([left,right]))).all()
    assert reserve_next(engine,gid)["job_id"] == right


def test_compatibility_placement_preserves_flexible_device(cluster):
    engine, worker, group, job = cluster
    configure_pool(engine,worker,ordering="priority",placement="compatibility")
    gid=group()
    flexible=job(gid,priority=100,precision="fp16")
    constrained=job(gid,precision="bf16")
    assert reserve_next(engine,gid)["job_id"] == flexible
    assert reserve_next(engine,gid)["job_id"] == constrained
    with Session(engine) as session:
        rows = {r.job_id:r.device_id for r in session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_([flexible,constrained])))}
        assert rows == {flexible:worker+"-b",constrained:worker+"-a"}


def test_starvation_protection_under_continuous_priority_arrivals(cluster):
    engine,worker,group,job=cluster
    configure_pool(engine,worker,ordering="aging",aging_seconds=1,starvation_seconds=5)
    gid=group()
    old=job(gid,priority=0,cpu=4000)
    for index in range(3):
        high=job(gid,priority=100,cpu=4000)
        assert reserve_next(engine,gid)["job_id"]==high
        with Session(engine) as session,session.begin():
            row=session.get(SupervisedJob,old)
            # Fixture advances eligible queue history by two seconds per arrival.
            row.next_attempt_at -= timedelta(seconds=2)
        launch = None
        with Session(engine) as session:
            row=session.scalar(select(ResourceReservation).where(ResourceReservation.job_id==high,ResourceReservation.state=="reserved"))
            launch={"job_id":high,"launch_id":row.launch_id}
        _finish(engine,launch,worker)
    latest=job(gid,priority=100,cpu=4000)
    assert reserve_next(engine,gid)["job_id"]==old
    with Session(engine) as session:
        assert session.get(SupervisedJob,latest).launch_count==0


def test_quota_blocked_aged_job_does_not_drain_other_tenant(cluster):
    engine,worker,group,job=cluster
    configure_pool(engine,worker,ordering="fair_share",aging_seconds=1,starvation_seconds=5)
    tenant=str(uuid4())
    with Session(engine) as session,session.begin():
        configure_tenant(session,tenant,max_jobs=1,max_cpu_millicores=4000,max_ram_bytes=8*GIB,max_gpus=1,max_vram_bytes=16*GIB)
    gid=group()
    running=job(gid,tenant=tenant,vram=16)
    assert reserve_next(engine,gid)["job_id"]==running
    blocked=job(gid,tenant=tenant,age=20,vram=16)
    other=job(gid,vram=8)
    assert reserve_next(engine,gid)["job_id"]==other
    with Session(engine) as session:
        assert session.get(SupervisedJob,blocked).launch_count==0
        selected=session.scalar(select(SchedulingEvent).where(SchedulingEvent.job_id==other,SchedulingEvent.kind=="policy_selected"))
        assert selected.details["blocked_reasons"]["quota_jobs"]==1


def test_policy_failure_retry_preserves_original_identity(cluster):
    engine,worker,group,job=cluster
    configure_pool(engine,worker,ordering="aging",aging_seconds=1,starvation_seconds=10)
    gid=group()
    jid=job(gid,age=3)
    launch=reserve_next(engine,gid)
    with Session(engine) as session,session.begin():
        token=claim(session,jid,worker,30,launch_id=launch["launch_id"])
        item=session.get(SupervisedJob,jid)
        original=item.submitted_at
        age=item.queued_age_us
        session.get(Job,jid).lease_expires_at=session.scalar(select(func.clock_timestamp()-text("interval '1 second'")))
    again=reserve_next_simulated(engine,gid)
    assert again["job_id"]==jid and again["launch_id"]!=launch["launch_id"]
    with Session(engine) as session,session.begin():
        item=session.get(SupervisedJob,jid)
        assert item.submitted_at==original and item.queued_age_us>=age
        assert item.queued_age_us-age<2_000_000
        assert not finish(session,jid,worker,token)
        assert claim(session,jid,worker,30,launch_id=again["launch_id"])==token+1
        assert finish(session,jid,worker,token+1)


def test_delayed_startup_expiry_does_not_accrue_age_while_reserved(cluster):
    from tensorramp.local_supervision import reconcile_simulated_reservations
    engine,worker,group,job=cluster
    configure_pool(engine,worker,ordering="aging")
    gid=group()
    jid=job(gid,age=2)
    launch=reserve_next(engine,gid)
    with Session(engine) as session,session.begin():
        item=session.get(SupervisedJob,jid)
        before=item.queued_age_us
        item.launch_expires_at=session.scalar(select(func.clock_timestamp()-text("interval '30 seconds'")))
    reconcile_simulated_reservations(engine)
    with Session(engine) as session:
        item=session.get(SupervisedJob,jid)
        row=session.scalar(select(ResourceReservation).where(ResourceReservation.launch_id==launch["launch_id"]))
        assert row.state=="released" and item.next_attempt_at>=row.released_at
        assert item.queued_age_us==before
    assert reserve_next(engine,gid)["job_id"]==jid
    with Session(engine) as session:
        assert session.get(SupervisedJob,jid).queued_age_us-before<1_000_000


def test_policy_update_serializes_with_selection(cluster):
    from threading import Event
    from sqlalchemy import event
    from tensorramp.models import SchedulingPool
    engine,worker,group,job=cluster
    gid=group()
    old=job(gid,age=2)
    high=job(gid,priority=100)
    waiting=Event()
    def observe(conn,cursor,statement,parameters,context,executemany):
        if "scheduling_pools" in statement and "FOR UPDATE" in statement:
            waiting.set()
    with ThreadPoolExecutor(max_workers=1) as executor:
        with Session(engine) as session,session.begin():
            pool=session.get(SchedulingPool,worker,with_for_update=True)
            pool.ordering="priority"
            pool.version+=1
            event.listen(engine,"before_cursor_execute",observe)
            try:
                future=executor.submit(reserve_next,engine,gid)
                assert waiting.wait(5)
                assert not future.done()
            finally:
                event.remove(engine,"before_cursor_execute",observe)
        assert future.result(timeout=10)["job_id"]==high
    with Session(engine) as session:
        assert session.get(SupervisedJob,high).last_policy_version==2
        assert session.get(SupervisedJob,old).launch_count==0


def test_unbound_legacy_group_cannot_consume_dedicated_inventory(cluster):
    engine,worker,_,job=cluster
    legacy=configure_simulated_group(engine,str(uuid4()))
    jid=job(legacy)
    assert _reserve(engine,jid,legacy,30) is None
    with Session(engine) as session:
        assert session.scalar(select(ResourceReservation).where(ResourceReservation.job_id==jid)) is None


def test_deterministic_ties_and_deadline():
    from datetime import datetime, timezone
    now=datetime(2026,1,1,tzinfo=timezone.utc)
    first=QueueEntry("a",None,now,10,0,now+timedelta(seconds=20))
    second=QueueEntry("b",None,now,10,0,now+timedelta(seconds=10))
    assert sorted([second,first],key=lambda e:order_key(e,"fifo",1,5,{}))==[first,second]
    assert sorted([first,second],key=lambda e:order_key(e,"priority",1,5,{}))==[second,first]


@pytest.mark.parametrize("ordering", ["fifo", "priority", "fair_share"])
def test_candidate_pages_preserve_feasibility_and_policy_order(cluster, ordering):
    engine, worker, group, job = cluster
    tenant_a, tenant_b = str(uuid4()), str(uuid4())
    if ordering == "fair_share":
        with Session(engine) as session, session.begin():
            for tenant in (tenant_a, tenant_b):
                configure_tenant(session, tenant, max_jobs=100, max_cpu_millicores=4000,
                    max_ram_bytes=8*GIB, max_gpus=100, max_vram_bytes=800*GIB, weight=1)
    configure_pool(engine, worker, ordering=ordering)
    gid = group(concurrency=16)
    if ordering == "fair_share":
        historical = job(gid, tenant=tenant_a)
        launch = reserve_next(engine, gid)
        assert launch["job_id"] == historical
        _finish(engine, launch, worker)
        with Session(engine) as session, session.begin():
            now = session.scalar(select(func.clock_timestamp()))
            row = session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == historical))
            row.reserved_at, row.released_at = now-timedelta(seconds=30), now-timedelta(seconds=20)

    queued = [job(gid, tenant=tenant_a if ordering == "fair_share" else None, vram=40)
              for _ in range(CANDIDATE_BATCH_SIZE + 1)]
    early, late = min(queued), max(queued)
    with Session(engine) as session, session.begin():
        now = session.scalar(select(func.clock_timestamp()))
        for jid in (early, late):
            row = session.get(Job, jid)
            row.specification = {**row.specification, "resources": {
                **row.specification["resources"], "min_vram_bytes": 8*GIB}}
        first = session.get(SupervisedJob, early)
        last = session.get(SupervisedJob, late)
        if ordering == "fifo":
            first.submitted_at = now
            last.submitted_at = now-timedelta(seconds=30)
        elif ordering == "priority":
            first.base_priority, last.base_priority = 1, 100
        else:
            last.tenant_id = tenant_b
            first.base_priority, last.base_priority = 100, 0

    timings = {}
    launch = reserve_next(engine, gid, timings=timings)
    assert launch["job_id"] == late
    assert timings["candidate_rows"] == CANDIDATE_BATCH_SIZE + 1
    assert timings["candidate_pages"] == 2
    _finish(engine, launch, worker)

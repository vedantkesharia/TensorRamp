"""Actual PostgreSQL transactions with explicitly simulated devices."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from sqlalchemy import select, func, text
from sqlalchemy.orm import Session
from tensorramp.resource_contracts import HardwareInventory, ResourceRequirements
from tensorramp.models import ResourceReservation, WorkerInventory, SupervisedJob, Job
from tensorramp.resources import report_inventory, cancel_pending, available_devices
from tensorramp.local_supervision import configure_simulated_group, _reserve, _release_unclaimed, enroll, reserve_next_simulated
from tensorramp.leases import claim, finish, reconcile_expired
from test_postgres_integration import client, manifest, pytestmark

GIB = 1024**3


def test_legacy_partial_inventory_is_not_admitted():
    request = ResourceRequirements(cpu_millicores=1000, ram_bytes=GIB)
    assert available_devices(
        {"worker_id": str(uuid.uuid4()), "classification": "simulated", "health": "healthy"},
        request, [],
    ) == []


@pytest.fixture
def scenario(client, manifest, tmp_path):
    from tensorramp import resources
    engine = client.app.state.engine
    model = str(uuid.uuid4())
    worker = str(uuid.uuid4())
    jobs = []
    base = dict(worker_id=worker, execution_environment="test-simulation", architecture="arm64",
                cpu_millicores=2000, ram_bytes=8*GIB, classification="simulated",
                health="healthy", generation=1,
                devices=[dict(id=str(uuid.uuid4()), vendor="nvidia", model=model,
                    total_vram_bytes=16*GIB, allocatable_vram_bytes=12*GIB, precisions=["fp16", "fp32"])])
    def report(**changes):
        with Session(engine) as s, s.begin():
            report_inventory(s, HardwareInventory.model_validate({**base, **changes}))
    report()
    def job(**changes):
        req = dict(gpu_count=1, min_vram_bytes=8*GIB, gpu_model=model, precisions=["fp16"],
                   cpu_millicores=1000, ram_bytes=2*GIB)
        response = client.post("/jobs", json={**manifest, "resources":{**req, **changes}})
        assert response.status_code == 201, response.text
        jid = response.json()["id"]
        group = str(uuid.uuid4())
        configure_simulated_group(engine, group, 2)
        with Session(engine) as s, s.begin():
            enroll(s, jid, group, retry_base_seconds=0)
        jobs.append(jid)
        return jid, group
    yield engine, worker, base, report, job
    with Session(engine) as session, session.begin():
        for jid in jobs:
            row = resources.active_for_job(session, jid)
            if row is None:
                continue
            if row.state == "reserved":
                assert resources.cancel_pending(session, jid, row.launch_id)
            else:
                assert resources.cancel_running(session, jid, row.launch_id, row.fencing_token)
        assert not session.scalars(select(ResourceReservation).where(
            ResourceReservation.job_id.in_(jobs),
            ResourceReservation.state.in_(resources.ACTIVE))).all()


@pytest.mark.parametrize("changes", [{"min_vram_bytes":13*GIB},{"precisions":["bf16"]},
    {"cpu_millicores":3000},{"ram_bytes":9*GIB}])
def test_incompatible_waits_without_partial_reservation(scenario, changes):
    engine, _, _, _, job = scenario
    jid, group = job(**changes)
    assert reserve_next_simulated(engine, group) is None
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(ResourceReservation).where(ResourceReservation.job_id==jid)) == 0
        assert s.get(SupervisedJob,jid).launch_count == 0


def test_competing_groups_release_and_fencing(scenario):
    engine, worker, _, _, job = scenario
    jobs = [job(),job()]
    gate = Barrier(2)
    def reserve(pair):
        gate.wait(timeout=10)
        return _reserve(engine, *pair, 60)
    with ThreadPoolExecutor(max_workers=2) as pool:
        launches = list(pool.map(reserve,jobs))
    winner, = [x for x in launches if x]
    loser = next(pair for pair in jobs if pair[0]!=winner["job_id"])
    assert reserve_next_simulated(engine, loser[1]) is None
    from sqlalchemy import create_engine
    restarted = create_engine(engine.url)
    try:
        assert reserve_next_simulated(restarted, loser[1]) is None
        with Session(restarted) as s:
            assert s.scalar(select(func.count()).select_from(ResourceReservation).where(
                ResourceReservation.job_id==winner["job_id"], ResourceReservation.state=="reserved"))==1
    finally:
        restarted.dispose()
    with Session(engine) as s, s.begin():
        assert claim(s,winner["job_id"],worker,30,launch_id=str(uuid.uuid4())) is None
        assert claim(s,winner["job_id"],worker,30,launch_id=winner["launch_id"]) == 1
        assert claim(s,winner["job_id"],worker,30,launch_id=winner["launch_id"]) is None
        assert not finish(s,winner["job_id"],str(uuid.uuid4()),1)
        assert not finish(s,winner["job_id"],worker,2)
        assert finish(s,winner["job_id"],worker,1)
        assert not finish(s,winner["job_id"],worker,1)
    assert reserve_next_simulated(engine,loser[1])
    with Session(engine) as s:
        rows=s.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_([p[0] for p in jobs]))).all()
        assert sorted(r.state for r in rows)==["released","reserved"]
        assert len({r.device_id for r in rows})==1


def test_expiration_inventory_and_cancellation(scenario):
    engine, worker, base, report, job = scenario
    jid,group=job()
    launch=reserve_next_simulated(engine,group)
    assert reserve_next_simulated(engine,group) is None
    with pytest.raises(ValueError,match="Conflicting"):
        report(cpu_millicores=3000)
    with pytest.raises(ValueError,match="allocated"):
        report(generation=2,cpu_millicores=3000)
    report()  # exact retransmission has no further effect
    report(generation=2)
    with pytest.raises(ValueError,match="Stale"):
        report()
    with Session(engine) as s,s.begin():
        assert claim(s,jid,worker,30,launch_id=launch["launch_id"])==1
        s.get(Job,jid).lease_expires_at=s.scalar(select(func.clock_timestamp()-text("interval '1 second'")))
    gate=Barrier(2)
    def reconcile(_):
        gate.wait(timeout=10)
        with Session(engine) as s,s.begin():
            return reconcile_expired(s,jid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(reconcile,range(2)))=={None,"queued"}
    replacement=reserve_next_simulated(engine,group)
    assert replacement and replacement["launch_id"]!=launch["launch_id"]
    with Session(engine) as s,s.begin():
        assert claim(s,jid,worker,30,launch_id=launch["launch_id"]) is None
        assert not cancel_pending(s,jid,launch["launch_id"])
        assert cancel_pending(s,jid,replacement["launch_id"])
        assert not cancel_pending(s,jid,replacement["launch_id"])
    with Session(engine) as s:
        assert s.get(Job,jid).state=="cancelled"
        assert all(r.state=="released" for r in s.scalars(select(ResourceReservation).where(ResourceReservation.job_id==jid)))


def test_stale_and_physical_inventory_not_admitted(scenario):
    engine, worker, base, report, job = scenario
    jid,group=job()
    with Session(engine) as s,s.begin():
        s.get(WorkerInventory,worker).reported_at=s.scalar(select(func.clock_timestamp()-text("interval '121 seconds'")))
    assert reserve_next_simulated(engine,group) is None
    physical={**base,"worker_id":str(uuid.uuid4()),"classification":"physical",
              "devices":[{**base["devices"][0],"id":str(uuid.uuid4())}]}
    with Session(engine) as s,s.begin():
        report_inventory(s,HardwareInventory.model_validate(physical))
    assert reserve_next_simulated(engine,group) is None
    report(generation=2)
    launch=reserve_next_simulated(engine,group)
    assert launch
    report(generation=3,health="unhealthy")
    with Session(engine) as s,s.begin():
        assert claim(s,jid,worker,30,launch_id=launch["launch_id"]) is None
    _release_unclaimed(engine,launch)
    assert reserve_next_simulated(engine,group) is None


def test_rollback_and_startup_release(scenario, monkeypatch):
    from tensorramp import resources
    engine, worker, _, _, job=scenario
    jid,group=job()
    original=resources.allocate
    def fail(*args, **kwargs):
        assert original(*args, **kwargs) is not None
        raise RuntimeError("injected transaction failure")
    monkeypatch.setattr(resources,"allocate",fail)
    with pytest.raises(RuntimeError,match="injected"):
        _reserve(engine,jid,group,60)
    monkeypatch.setattr(resources,"allocate",original)
    with Session(engine) as s:
        assert s.get(SupervisedJob,jid).launch_count==0
        assert s.scalar(select(func.count()).select_from(ResourceReservation).where(ResourceReservation.job_id==jid))==0
    launch=reserve_next_simulated(engine,group)
    with Session(engine) as s,s.begin():
        s.get(SupervisedJob,jid).launch_expires_at=s.scalar(select(func.clock_timestamp()-text("interval '1 second'")))
    replacement=reserve_next_simulated(engine,group)
    assert replacement["launch_id"]!=launch["launch_id"]
    _release_unclaimed(engine,launch)
    with Session(engine) as s:
        assert s.get(SupervisedJob,jid).launch_id==replacement["launch_id"]
    _release_unclaimed(engine,replacement)
    _release_unclaimed(engine,replacement)


def test_manifest_validation():
    from pydantic import ValidationError
    for value in ({"gpu_count":2},{"gpu_count":True},{"gpu_count":1},{"gpu_count":0,"min_vram_bytes":1},{"ram_bytes":-1}):
        with pytest.raises(ValidationError):
            ResourceRequirements.model_validate(value)



def test_two_devices_share_worker_cpu_ram_budget(scenario):
    engine, worker, base, report, job = scenario
    report(generation=2, devices=base["devices"] + [{**base["devices"][0], "id":str(uuid.uuid4())}])
    first, second = job(cpu_millicores=1500, ram_bytes=5*GIB), job(cpu_millicores=1500, ram_bytes=5*GIB)
    gate = Barrier(2)
    def place(pair):
        gate.wait(timeout=10)
        return reserve_next_simulated(engine,pair[1])
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(place,(first,second)))
    launch, = [value for value in outcomes if value is not None]
    waiting = next(pair for pair in (first,second) if pair[0]!=launch["job_id"])
    with Session(engine) as s,s.begin():
        assert cancel_pending(s,launch["job_id"],launch["launch_id"])
    assert reserve_next_simulated(engine,waiting[1])


def test_unhealthy_worker_cannot_renew(scenario):
    from tensorramp.leases import renew
    engine, worker, _, report, job = scenario
    jid,group=job()
    launch=reserve_next_simulated(engine,group)
    with Session(engine) as s,s.begin():
        assert claim(s,jid,worker,30,launch_id=launch["launch_id"])==1
        assert renew(s,jid,worker,1,30)
    report(generation=2,health="unhealthy")
    with Session(engine) as s,s.begin():
        assert not renew(s,jid,worker,1,30)
        assert s.scalar(select(ResourceReservation.state).where(ResourceReservation.job_id==jid))=="claimed"



def test_global_device_identity_and_invalid_inventory(scenario):
    from pydantic import ValidationError
    engine, _, base, _, _ = scenario
    bad_device={**base["devices"][0],"allocatable_vram_bytes":17*GIB}
    with pytest.raises(ValidationError):
        HardwareInventory.model_validate({**base,"devices":[bad_device]})
    conflicting={**base,"worker_id":str(uuid.uuid4())}
    with pytest.raises(ValueError,match="another worker"):
        with Session(engine) as s,s.begin():
            report_inventory(s,HardwareInventory.model_validate(conflicting))
    with Session(engine) as s:
        assert s.get(WorkerInventory,conflicting["worker_id"]) is None



def test_exclusive_gpu_even_with_spare_vram(scenario):
    engine, _, _, _, job = scenario
    first, second = job(min_vram_bytes=4*GIB), job(min_vram_bytes=4*GIB)
    launch = reserve_next_simulated(engine, first[1])
    assert launch and reserve_next_simulated(engine, second[1]) is None


def test_inventory_rejects_repeatable_read(scenario):
    engine, _, base, _, _ = scenario
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with pytest.raises(ValueError,match="READ COMMITTED"):
            with Session(conn) as s,s.begin():
                report_inventory(s,HardwareInventory.model_validate({**base,"generation":2}))



def test_other_group_reclaims_expired_simulated_launch(scenario):
    engine, worker, _, _, job=scenario
    first, second=job(),job()
    abandoned=reserve_next_simulated(engine,first[1])
    assert abandoned and reserve_next_simulated(engine,second[1]) is None
    with Session(engine) as s,s.begin():
        s.get(SupervisedJob,first[0]).launch_expires_at=s.scalar(select(func.clock_timestamp()-text("interval '1 second'")))
    replacement=reserve_next_simulated(engine,second[1])
    assert replacement
    with Session(engine) as s,s.begin():
        assert claim(s,first[0],worker,30,launch_id=abandoned["launch_id"]) is None
        assert s.scalar(select(ResourceReservation.state).where(ResourceReservation.job_id==first[0]))=="released"


def test_inventory_refresh_and_claim_lock_order(scenario):
    """A claimant blocked on refresh must not hold the inventory row first."""
    from queue import Queue
    from time import monotonic, sleep
    from tensorramp.models import Worker
    engine, worker, base, _, job = scenario
    jid, group = job()
    launch = reserve_next_simulated(engine, group)
    pid = Queue(maxsize=1)
    def claimant():
        with Session(engine) as session, session.begin():
            pid.put(session.scalar(text("SELECT pg_backend_pid()")))
            return claim(session, jid, worker, 30, launch_id=launch["launch_id"])
    with ThreadPoolExecutor(max_workers=1) as executor:
        with Session(engine) as session, session.begin():
            session.get(Worker, worker, with_for_update=True)
            future = executor.submit(claimant)
            claimant_pid = pid.get(timeout=5)
            deadline = monotonic() + 5
            while not session.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid AND NOT granted)"),
                    {"pid": claimant_pid}):
                assert monotonic() < deadline, "Claim did not wait on refresh lock"
                sleep(0.02)
            # The claim is blocked, so refreshing its inventory in this
            # transaction must succeed rather than deadlock on the FK lock.
            report_inventory(session, HardwareInventory.model_validate({**base, "generation": 2}))
        assert future.result(timeout=10) == 1
    with Session(engine) as session, session.begin():
        assert finish(session, jid, worker, 1)


@pytest.mark.parametrize("operation", ["renew", "report"])
def test_dispatching_to_a_busy_worker_cannot_deadlock(scenario, operation):
    """Admission holds the inventory row and then inserts a dispatch, whose foreign key reads the worker row. A renewal or report of the
    same worker holds the worker row and waits for the inventory row. Seen on 2026-12-30: PostgreSQL broke off the renewal."""
    from queue import Queue
    from time import monotonic, sleep
    from tensorramp.leases import renew
    from tensorramp.models import WorkerInventory
    engine, worker, base, _, job = scenario
    jid, group = job()
    launch = reserve_next_simulated(engine, group)
    with Session(engine) as session, session.begin():
        assert claim(session, jid, worker, 30, launch_id=launch["launch_id"]) == 1
    pid = Queue(maxsize=1)

    def other():
        with Session(engine) as session, session.begin():
            pid.put(session.scalar(text("SELECT pg_backend_pid()")))
            if operation == "renew":
                return renew(session, jid, worker, 1, 30)
            report_inventory(session, HardwareInventory.model_validate({**base, "generation": 2}))
            return True
    with ThreadPoolExecutor(max_workers=1) as executor:
        with Session(engine) as session, session.begin():
            session.get(WorkerInventory, worker, with_for_update=True)
            future = executor.submit(other)
            waiting = pid.get(timeout=5)
            deadline = monotonic() + 5
            while not session.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid AND NOT granted)"), {"pid": waiting}):
                assert monotonic() < deadline, "It did not wait for the inventory row"
                sleep(0.02)
            session.execute(text("SET LOCAL lock_timeout = '500ms'"))
            session.execute(text("SELECT 1 FROM workers WHERE id = :id FOR KEY SHARE"), {"id": worker})  # what the foreign key does
        assert future.result(timeout=10) is True
    with Session(engine) as session, session.begin():
        assert finish(session, jid, worker, 1)


def test_simulated_gpu_reservation_cannot_launch_local_worker(client, scenario, tmp_path, monkeypatch):
    from tensorramp import local_execution
    from tensorramp_ml.training import make_manifest
    engine, worker, base, _, _ = scenario
    specification = make_manifest().model_dump(mode="json")
    specification["resources"] = {"gpu_count": 1, "min_vram_bytes": 8*GIB,
        "precisions": ["fp16"], "gpu_model": base["devices"][0]["model"], "ram_bytes": GIB}
    response = client.post("/jobs", json=specification)
    assert response.status_code == 201, response.text
    jid = response.json()["id"]
    group = configure_simulated_group(engine, str(uuid.uuid4()))
    with Session(engine) as session, session.begin():
        enroll(session, jid, group)
    launch = reserve_next_simulated(engine, group)
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    class NeverLaunch:
        def validate(self):
            pass
        def launch(self, **kwargs):
            pytest.fail("A simulated job reached a real launch boundary")
    monkeypatch.setattr(local_execution, "worker_runtime", lambda *args: NeverLaunch())
    try:
        with pytest.raises(ValueError, match="Simulated resource jobs"):
            local_execution.start_local_worker(engine, job_id=jid, worker_id=worker, store=store,
                staging_root=staging, supervised_launch_id=launch["launch_id"])
        with Session(engine) as session:
            assert session.get(Job, jid).state == "queued"
            assert session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == jid)).state == "reserved"
    finally:
        with Session(engine) as session, session.begin():
            cancel_pending(session, jid, launch["launch_id"])

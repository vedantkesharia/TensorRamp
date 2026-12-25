"""PostgreSQL quota and logical estimated-budget admission across groups."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tensorramp.admission import configure_tenant, usage
from tensorramp.models import ResourceReservation, SchedulingEvent
from tensorramp.resources import report_inventory, cancel_pending
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.local_supervision import configure_simulated_group, enroll, _reserve
from tensorramp.leases import claim, finish
from test_postgres_integration import client, manifest, pytestmark

GIB = 1024**3


@pytest.mark.parametrize("limit,reason", [
    ({"max_jobs": 1}, "quota_jobs"),
    ({"max_cpu_millicores": 1000}, "quota_cpu_millicores"),
    ({"max_ram_bytes": 2*GIB}, "quota_ram_bytes"),
    ({"max_gpus": 1}, "quota_gpus"),
    ({"max_vram_bytes": 8*GIB}, "quota_vram_bytes"),
    ({"budget_microusd": 100}, "estimated_budget"),
])
def test_concurrent_tenant_limits_and_budget(client, manifest, limit, reason):
    engine = client.app.state.engine
    tenant, worker, model = (str(uuid4()) for _ in range(3))
    with Session(engine) as session, session.begin():
        limits = dict(max_jobs=2, max_cpu_millicores=2000, max_ram_bytes=4*GIB,
            max_gpus=2, max_vram_bytes=16*GIB, budget_microusd=1000)
        configure_tenant(session, tenant, **{**limits, **limit})
        report_inventory(session, HardwareInventory(worker_id=worker, execution_environment="fixture",
            architecture="arm64", classification="simulated", health="healthy", generation=1,
            cpu_millicores=2000, ram_bytes=4*GIB, devices=[dict(id=str(uuid4()), vendor="nvidia", model=model,
                total_vram_bytes=8*GIB, allocatable_vram_bytes=8*GIB, precisions=["fp16"]) for _ in range(2)]))
    pairs = []
    for _ in range(2):
        payload = {**manifest, "resources": {"gpu_count":1, "min_vram_bytes":8*GIB, "gpu_model":model,
            "cpu_millicores":1000, "ram_bytes":2*GIB}}
        job_id = client.post("/jobs", json=payload).json()["id"]
        group = configure_simulated_group(engine, str(uuid4()))
        with Session(engine) as session, session.begin():
            enroll(session, job_id, group, tenant_id=tenant, estimated_cost_microusd=100)
        pairs.append((job_id, group))
    gate = Barrier(2)
    def reserve(pair):
        gate.wait(timeout=10)
        return _reserve(engine, *pair, 30)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reserve, pairs))
    winner, = [item for item in results if item]
    loser = next(pair for pair in pairs if pair[0] != winner["job_id"])
    with Session(engine) as session:
        assert usage(session, tenant)["reserved_microusd"] == 100
        event = session.scalar(select(SchedulingEvent).where(SchedulingEvent.job_id == loser[0],
            SchedulingEvent.kind == "admission_rejected"))
        assert event.details["reason"] == reason
    # Releasing an unclaimed launch returns its estimated budget.
    with Session(engine) as session, session.begin():
        assert cancel_pending(session, winner["job_id"], winner["launch_id"])
    second = _reserve(engine, *loser, 30)
    assert second
    with Session(engine) as session, session.begin():
        assert claim(session, loser[0], second["worker_id"], 30, launch_id=second["launch_id"]) == 1
        assert finish(session, loser[0], second["worker_id"], 1)
        assert not finish(session, loser[0], second["worker_id"], 1)
    with Session(engine) as session:
        totals = usage(session, tenant)
        assert totals["jobs"] == totals["reserved_microusd"] == 0
        assert totals["committed_estimate_microusd"] == 100
        assert totals["actual_billed_microusd"] is None
        assert len(session.scalars(select(ResourceReservation).where(ResourceReservation.tenant_id == tenant)).all()) == 2
        kinds = set(session.scalars(select(SchedulingEvent.kind).where(SchedulingEvent.job_id == loser[0])))
        assert {"job_enrolled", "admission_rejected", "resource_admitted", "attempt_claimed", "resource_released"} <= kinds
    if reason == "estimated_budget":
        third = client.post("/jobs", json=payload).json()["id"]
        group = configure_simulated_group(engine, str(uuid4()))
        with Session(engine) as session, session.begin():
            enroll(session, third, group, tenant_id=tenant, estimated_cost_microusd=1)
        assert _reserve(engine, third, group, 30) is None
        with Session(engine) as session:
            assert usage(session, tenant)["remaining_authorized_microusd"] == 0


def test_quota_budget_rollback_is_atomic(client, manifest, monkeypatch):
    from tensorramp import resources
    engine = client.app.state.engine
    tenant, worker, model = (str(uuid4()) for _ in range(3))
    with Session(engine) as session, session.begin():
        configure_tenant(session, tenant, max_jobs=1, max_cpu_millicores=1000,
            max_ram_bytes=GIB, max_gpus=1, max_vram_bytes=GIB, budget_microusd=25)
        report_inventory(session, HardwareInventory(worker_id=worker, execution_environment="fixture", architecture="arm64",
            classification="simulated", health="healthy", generation=1, cpu_millicores=1000, ram_bytes=GIB,
            devices=[dict(id=str(uuid4()), vendor="nvidia", model=model, total_vram_bytes=GIB,
                allocatable_vram_bytes=GIB, precisions=["fp16"])]))
    job_id = client.post("/jobs", json={**manifest, "resources": {"gpu_count": 1, "min_vram_bytes": GIB,
        "gpu_model": model, "ram_bytes": GIB}}).json()["id"]
    group = configure_simulated_group(engine, str(uuid4()))
    with Session(engine) as session, session.begin():
        enroll(session, job_id, group, tenant_id=tenant, estimated_cost_microusd=25)
    original = resources.allocate
    def fail(*args, **kwargs):
        assert original(*args, **kwargs) is not None
        args[0].flush()  # force reservation and scheduling event into the transaction
        raise RuntimeError("fixture rollback")
    with monkeypatch.context() as patch:
        patch.setattr(resources, "allocate", fail)
        with pytest.raises(RuntimeError, match="fixture rollback"):
            _reserve(engine, job_id, group, 30)
    with Session(engine) as session:
        assert usage(session, tenant)["remaining_authorized_microusd"] == 25
        assert usage(session, tenant)["jobs"] == 0
        assert session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job_id)) is None
        assert session.scalar(select(SchedulingEvent).where(SchedulingEvent.job_id == job_id,
            SchedulingEvent.kind == "resource_admitted")) is None
    launch = _reserve(engine, job_id, group, 30)
    assert launch
    with Session(engine) as session, session.begin():
        assert cancel_pending(session, job_id, launch["launch_id"])

"""Control-plane-only exclusive device and CPU/RAM reservations.

All mutation is through trusted local control-plane callers. No GPU launch path.
"""
from datetime import timedelta
from uuid import uuid4, UUID
from sqlalchemy import select, func, text
from sqlalchemy.dialects.postgresql import insert
from pydantic import ValidationError
from .models import Worker, WorkerInventory, GPUDevice, ResourceReservation, Job, SupervisedJob, LocalCPUPool, SchedulingPoolMember
from .resource_contracts import HardwareInventory, ResourceRequirements
from . import admission, oplog, worker_metrics
from .scheduling_policy import device_order

FRESH_SECONDS = 120
ACTIVE = ("reserved", "claimed")


def _require_read_committed(session):
    if session.scalar(text("SHOW transaction_isolation")) != "read committed":
        raise ValueError("Resource admission requires READ COMMITTED")


def report_inventory(session, report: HardwareInventory):
    """Register or monotonically refresh inventory, serialized with admission."""
    _require_read_committed(session)
    if str(UUID(report.worker_id)) != report.worker_id:
        raise ValueError("Worker identity must be a canonical UUID")
    simulated = report.classification == "simulated"
    session.execute(insert(Worker).values(id=report.worker_id, gpu_memory_mb=0,
        simulated=simulated, heartbeat_at=func.clock_timestamp()).on_conflict_do_nothing())
    worker = session.get(Worker, report.worker_id, with_for_update={"key_share": True})
    if worker.simulated != simulated:
        raise ValueError("Conflicting worker classification")
    now = session.scalar(select(func.clock_timestamp()))
    payload = report.model_dump(mode="json")
    session.execute(insert(WorkerInventory).values(worker_id=report.worker_id,
        report=payload, reported_at=now).on_conflict_do_nothing())
    row = session.get(WorkerInventory, report.worker_id, with_for_update=True,
                      populate_existing=True)
    previous = row.report
    if report.generation < previous["generation"]:
        raise ValueError("Stale inventory generation")
    if report.generation == previous["generation"] and payload != previous:
        raise ValueError("Conflicting inventory generation")
    if report.generation > previous["generation"]:
        active = session.scalar(select(func.count()).select_from(ResourceReservation).where(
            ResourceReservation.worker_id == report.worker_id, ResourceReservation.state.in_(ACTIVE)))
        if active and any(_fixed(payload)[k] != _fixed(previous)[k] for k in payload):
            raise ValueError("Cannot change allocated worker inventory")
        row.report, row.reported_at = payload, now
        worker.heartbeat_at = now
    for device in sorted(report.devices, key=lambda d: d.id):
        # Services only refresh known devices. Adding one is a person's decision, and their database role has no right to do it.
        if session.get(GPUDevice, device.id) is None:
            session.execute(insert(GPUDevice).values(id=device.id, worker_id=report.worker_id).on_conflict_do_nothing())
        owner = session.get(GPUDevice, device.id)
        if owner.worker_id != report.worker_id:
            raise ValueError("Device already belongs to another worker")
    session.flush()


def _fixed(report):
    """The part of a report that must not change under a running reservation."""
    return {**report, "generation": 0, "health": "", "devices": [{**device, "availability": ""} for device in report["devices"]]}


def requirements(job):
    value = job.specification.get("resources")
    return ResourceRequirements.model_validate(value) if value is not None else None


def _fresh(row, now, physical=False):
    return (row.report["classification"] == ("physical" if physical else "simulated") and row.report["health"] == "healthy"
            and row.reported_at > now - timedelta(seconds=FRESH_SECONDS))


def _compatible(device, request):
    return (device["availability"] == "available"
            and device["allocatable_vram_bytes"] >= request.min_vram_bytes
            and set(request.precisions) <= set(device["precisions"])
            and (not request.gpu_vendor or request.gpu_vendor == device["vendor"])
            and (not request.gpu_model or request.gpu_model == device["model"]))


def available_devices(report, request, active):
    """Compatible free placements; None is a CPU-only placement."""
    try:
        report = HardwareInventory.model_validate(report).model_dump(mode="json")
    except ValidationError:
        return []
    if (sum(r.cpu_millicores for r in active) + request.cpu_millicores > report["cpu_millicores"]
            or sum(r.ram_bytes for r in active) + request.ram_bytes > report["ram_bytes"]):
        return []
    if not request.gpu_count:
        return [None]
    occupied = {r.device_id for r in active}
    return [device for device in report["devices"] if device["id"] not in occupied and _compatible(device, request)]


def _physical_gpus(row):
    from .gpu_pools import SOURCES
    return row.report["execution_environment"] in SOURCES


def allocate(session, job, launch_id, request, *, cpu_worker_id=None, enrollment=None,
             pool_id=None, placement="first_fit", competing_requests=(), compatibility_demand=None):
    """Called with group/job/enrollment locks held; pool policy holds its pool lock."""
    _require_read_committed(session)
    if cpu_worker_id is not None and session.get(LocalCPUPool, cpu_worker_id) is None:
        raise ValueError("Physical CPU pool not enrolled")
    tenant_id = enrollment.tenant_id if enrollment is not None else None
    estimate = enrollment.estimated_cost_microusd if enrollment is not None else 0
    reason, usage = admission.check(session, tenant_id, request, estimate)
    gpu = cpu_worker_id is not None and request.gpu_count
    if reason:
        if gpu:
            worker_metrics.gpu_admissions.add("quota" if reason.startswith("quota") else reason)
        admission.rejected(session, enrollment, reason, usage=usage)
        return None
    query = select(WorkerInventory)
    if pool_id is not None:
        query = query.join(SchedulingPoolMember, SchedulingPoolMember.worker_id == WorkerInventory.worker_id).where(
            SchedulingPoolMember.pool_id == pool_id)
    elif cpu_worker_id is not None:
        query = query.where(WorkerInventory.worker_id == cpu_worker_id)
    rows = session.scalars(query.order_by(WorkerInventory.worker_id)
                           .with_for_update(of=WorkerInventory).execution_options(populate_existing=True)).all()
    now = session.scalar(select(func.clock_timestamp()))
    anchor = next((row for row in rows if row.worker_id == pool_id), None)
    choices = []
    for row in rows:
        # Dedicated policy inventory cannot be consumed by an unbound group.
        member = session.get(SchedulingPoolMember, row.worker_id)
        if (member.pool_id if member else None) != pool_id:
            continue
        if anchor is not None and row.worker_id != anchor.worker_id and (
                anchor.report["classification"] != "simulated" or
                any(row.report[key] != anchor.report[key] for key in ("execution_environment", "architecture"))):
            continue
        if cpu_worker_id is not None and (row.worker_id != cpu_worker_id or bool(request.gpu_count) != _physical_gpus(row)):
            continue
        if not _fresh(row, now, physical=cpu_worker_id is not None):
            continue
        active = session.scalars(select(ResourceReservation).where(
            ResourceReservation.worker_id == row.worker_id,
            ResourceReservation.state.in_(ACTIVE))).all()
        candidates = available_devices(row.report, request, active)
        if cpu_worker_id is not None and request.gpu_count:
            from .gpu_pools import ready
            candidates = [device for device in candidates if ready(session, device["id"], now)]
        if not candidates:
            continue
        if request.gpu_count:
            for device in candidates:
                demand = (compatibility_demand.get(device["id"], 0) if compatibility_demand is not None
                          else sum(_compatible(device, other) for other in competing_requests if other.gpu_count))
                if placement != "compatibility":
                    demand = 0
                rank = device_order(device, request.min_vram_bytes, placement, demand)
                key = (row.worker_id, *rank) if placement == "first_fit" else (*rank[:-1], row.worker_id, rank[-1])
                choices.append((key, row, device["id"]))
        else:
            choices.append(((row.worker_id,), row, None))
    if choices:
        _, row, device_id = min(choices, key=lambda value: value[0])
        reservation = ResourceReservation(id=str(uuid4()), job_id=job.id, worker_id=row.worker_id,
            device_id=device_id, launch_id=launch_id, cpu_millicores=request.cpu_millicores,
            ram_bytes=request.ram_bytes, vram_bytes=request.min_vram_bytes, state="reserved", reserved_at=now,
            runtime_state="pending" if cpu_worker_id else None, tenant_id=tenant_id, estimated_cost_microusd=estimate)
        session.add(reservation)
        session.flush()
        if enrollment is not None:
            enrollment.last_admission_reason = None
        if gpu:
            worker_metrics.gpu_admissions.add("admitted")
        admission.event(session, job.id, "resource_admitted", reservation,
            cpu_millicores=request.cpu_millicores, ram_bytes=request.ram_bytes,
            device_id=device_id, vram_bytes=request.min_vram_bytes, estimated_cost_microusd=estimate,
            queue_wait_seconds=(now - job.created_at).total_seconds(), prior_tenant_usage=usage)
        return reservation
    if gpu:
        worker_metrics.gpu_admissions.add("no_compatible_capacity")
    if enrollment is not None:
        admission.rejected(session, enrollment, "no_compatible_capacity")
    return None


def active_for_job(session, job_id):
    return session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job_id,
        ResourceReservation.state.in_(ACTIVE)).with_for_update().execution_options(populate_existing=True))


def can_claim(session, job, worker_id, launch_id, now):
    reservation = active_for_job(session, job.id)
    if requirements(job) is None and (reservation is None or reservation.runtime_state is None):
        return reservation is None
    _require_read_committed(session)
    if reservation is None or reservation.state != "reserved" or reservation.worker_id != worker_id or reservation.launch_id != launch_id:
        return False
    if reservation.runtime_state is not None and (reservation.runtime_state != "pending" or session.get(LocalCPUPool, worker_id) is None):
        return False
    row = session.get(WorkerInventory, worker_id, with_for_update=True, populate_existing=True)
    return row is not None and _fresh(row, session.scalar(select(func.clock_timestamp())), physical=reservation.runtime_state is not None)


def can_renew(session, job, worker_id, token):
    reservation = active_for_job(session, job.id)
    if requirements(job) is None and reservation is None:
        return session.get(LocalCPUPool, worker_id) is None
    _require_read_committed(session)
    if (reservation is None or reservation.state != "claimed" or reservation.worker_id != worker_id
            or reservation.fencing_token != token or reservation.runtime_state in ("reclaiming", "quarantined", "terminated")):
        return False
    inventory = session.get(WorkerInventory, worker_id, with_for_update=True, populate_existing=True)
    return inventory is not None and _fresh(inventory, session.scalar(select(func.clock_timestamp())), physical=reservation.runtime_state is not None)


def mark_claimed(session, job_id, attempt):
    reservation = active_for_job(session, job_id)
    if reservation is not None:
        reservation.state = "claimed"
        reservation.attempt_id = attempt.id
        reservation.fencing_token = attempt.fencing_token
    admission.transition(session, job_id, "attempt_claimed", reservation, attempt_id=attempt.id,
                         **({} if reservation is not None else
                            {"worker_id": attempt.worker_id, "fencing_token": attempt.fencing_token}))


def mark_running(session, job, reservation, restore_step, restore_seconds):
    """The workload in the recorded container reported ready; caller has checked its authority."""
    reservation.runtime_state = "running"
    admission.event(session, job.id, "worker_ready", reservation, restore_step=restore_step,
                    restore_seconds=restore_seconds)


def release(session, job_id, *, reason, launch_id=None, token=None):
    """Internal lifecycle operation; caller holds job row lock.

    Physical reservations retain capacity until the owned container is removed.
    """
    row = active_for_job(session, job_id)
    if row is None:
        return False
    if row.state == "reserved":
        if launch_id is None or row.launch_id != launch_id:
            return False
    elif token is None or row.fencing_token != token:
        return False
    if row.runtime_state is not None and row.state == "claimed" and row.runtime_state != "terminated":
        if row.runtime_state not in ("reclaiming", "quarantined"):
            row.runtime_state = "reclaiming"
            admission.event(session, job_id, "reclaim_required", row, reason=reason)
        row.release_reason = reason
        return True
    if row.runtime_state is not None:
        row.runtime_state = "terminated"
    if row.state == "reserved":
        from .models import Dispatch
        dispatch = session.scalar(select(Dispatch).where(Dispatch.reservation_id == row.id).with_for_update())
        if dispatch is not None and dispatch.state in ("pending", "claimed"):
            dispatch.state = "abandoned"
            oplog.stage(session, "dispatch_abandoned", job_id=job_id, dispatch_id=dispatch.id,
                        worker_id=dispatch.worker_id, dispatch_epoch=dispatch.epoch, reason=reason)
    row.state = "released"
    row.released_at = session.scalar(select(func.clock_timestamp()))
    row.release_reason = reason
    # A claimed simulation commits its original estimated cost once; an
    # unclaimed cancellation releases the entire estimate. No billing calls.
    if row.attempt_id is not None:
        row.committed_cost_microusd = row.estimated_cost_microusd
    admission.event(session, job_id, "resource_released", row, reason=reason,
        reserved_seconds=(row.released_at - row.reserved_at).total_seconds(),
        committed_estimate_microusd=row.committed_cost_microusd)
    if reason == "preempted":
        from .preemption import complete_release
        complete_release(session, row)
    session.flush()
    return True


def cancel_pending(session, job_id, launch_id):
    """Cancel only an unclaimed matching launch."""
    job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
    enrolled = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True)
    if job is None or enrolled is None or enrolled.launch_id != launch_id or job.state != "queued":
        return False
    release(session, job_id, reason="cancelled", launch_id=launch_id)
    job.state = "cancelled"
    enrolled.launch_id = enrolled.launch_worker_id = enrolled.launch_expires_at = None
    return True


def cancel_running(session, job_id, launch_id, token):
    """Trusted operator cancellation; retain physical capacity until removal."""
    from .models import ExecutionAttempt
    job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
    row = active_for_job(session, job_id)
    if (job is None or job.state != "running" or row is None or row.launch_id != launch_id
            or row.fencing_token != token or job.lease_token != token):
        return False
    attempt = session.get(ExecutionAttempt, row.attempt_id, with_for_update=True)
    if attempt is None or attempt.state != "running":
        return False
    from .preemption import abort_attempt
    abort_attempt(session, job_id, token, "operator_cancelled")
    release(session, job_id, reason="cancelled", token=token)
    admission.event(session, job_id, "attempt_cancelled", row, attempt_id=attempt.id)
    attempt.state = "cancelled"
    attempt.ended_at = session.scalar(select(func.clock_timestamp()))
    attempt.failure_reason = "cancelled"
    job.state, job.lease_worker_id, job.lease_expires_at = "cancelled", None, None
    return True


def require_runtime_authority(session, job_id, worker_id, token, *, require_physical_cpu=False):
    """Physical training provenance requires a durable container identity."""
    if session.get(LocalCPUPool, worker_id) is None:
        if require_physical_cpu:
            raise ValueError("Enrolled physical CPU runtime required")
        return
    row = active_for_job(session, job_id)
    if (row is None or row.worker_id != worker_id or row.fencing_token != token
            or row.runtime_state != "running" or not row.container_id):
        raise ValueError("Current physical container identity required")

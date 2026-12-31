"""Control-plane side of attempts that a remote agent executes.

The agent operates its own container runtime, so the control plane cannot see it. The rules that follow:
an expired lease ends authority, not execution; only the owning agent's confirmed removal frees capacity; everything
else keeps the reservation occupied and, after a grace period, quarantines it. The caller has authenticated the agent
and holds its row lock in this transaction.
"""
import re
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, true, update
from sqlalchemy.orm import Session

from . import admission, gpu_pools, leases, managed_results, preemption, resources, worker_dispatch, worker_metrics
from .domain import Manifest
from .managed_workloads import CPU_RUNTIME, GPU_RUNTIME
from .models import (Dispatch, GPURelease, Job, LatestCheckpoint, LocalCPUPool, ManagedCheckpoint, ManagedResult,
                     ResourceReservation, SchedulingEvent, SupervisedJob, SupervisorGroup, Worker, WorkerAgent, WorkerIdentity,
                     WorkerInventory)
from .physical_cpu import finish_termination
from .resource_contracts import HardwareInventory
from .worker_checkpoint_transfer import _authorized_attempt
from .worker_runtime import ARCHITECTURES

ENVIRONMENT = "remote-agent-cpu"
HEARTBEAT_FRESH_SECONDS = 10
QUARANTINE_SECONDS = 60
FAILURES = ("workload_failed", "launch_failed", "authority_lost", "agent_restarted", "agent_stopping")
_CONTAINER = re.compile(r"[0-9a-f]{64}")


def enroll_pool(engine, agent_id, *, cpu_millicores, ram_bytes, image_id, store, preemption_capable=False,
                ordering="fifo", devices=(), simulated=False):
    """Operator only. Creates the capacity that this agent may offer and the group that schedules onto it.

    The approved capacity is a ceiling: an agent can report itself unhealthy but never larger. The pool stays
    unhealthy until its agent has reported. `devices` makes it a pool of physical GPUs, see gpu_pools.approved_devices;
    such a pool runs GPU jobs only, one per device, without preemption.
    """
    from .local_supervision import _ensure_group
    from .scheduling import configure_pool
    agent_id, worker_id, group_id = str(UUID(agent_id)), str(uuid4()), str(uuid4())
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("An immutable worker image ID is required")
    if type(cpu_millicores) is not int or type(ram_bytes) is not int or ram_bytes < 6 * 1024**2:
        raise ValueError("Invalid approved capacity")
    if devices and preemption_capable:
        raise ValueError("GPU preemption is disabled until it was verified on real hardware")
    environment = (gpu_pools.SIMULATED_ENVIRONMENT if simulated else gpu_pools.ENVIRONMENT) if devices else ENVIRONMENT
    devices = gpu_pools.approved_devices(devices) if devices else []
    with Session(engine) as session, session.begin():
        # The agent first, as in every request of a running agent. The other order can end in a deadlock with its heartbeat.
        if session.get(WorkerAgent, agent_id, with_for_update=True) is None or session.get(WorkerIdentity, agent_id, with_for_update=True) is None:
            raise ValueError("Unknown remote worker")
        resources.report_inventory(session, HardwareInventory(
            worker_id=worker_id, execution_environment=environment, architecture="x86_64" if devices else "unreported",
            classification="physical", health="unhealthy", devices=devices, cpu_millicores=cpu_millicores, ram_bytes=ram_bytes, generation=1))
        session.add(LocalCPUPool(worker_id=worker_id, daemon_id="agent:" + agent_id, socket="", agent_id=agent_id,
                                 detected_cpu_millicores=cpu_millicores, detected_ram_bytes=ram_bytes))
        session.flush()
        worker_dispatch.bind_inventory(session, agent_id, worker_id)
    configure_pool(engine, worker_id, ordering=ordering, preemption_enabled=preemption_capable)
    # Preemption is considered only while the group may still launch, so it needs a second slot. Capacity limits both.
    _ensure_group(engine, group_id, str(store), "", "", GPU_RUNTIME if devices else CPU_RUNTIME, image_id,
                  len(devices) if devices else 2 if preemption_capable else 1,
                  worker_id, worker_id, preemption_capable)
    return worker_id, group_id


def refresh_capacity(session, agent_id, report):
    """Turn an agent's own report into schedulable health. GPUs count only through gpu_pools.observe."""
    pool = session.scalar(select(LocalCPUPool).where(LocalCPUPool.agent_id == agent_id))
    if pool is None:
        return
    # Worker before inventory, as in report_inventory.
    row = session.get(WorkerInventory, pool.worker_id, populate_existing=True)
    gpus = row.report["execution_environment"] in gpu_pools.SOURCES
    # The first good report settles the processor family; the image of the group is for that one.
    known, reported = row.report["architecture"], ARCHITECTURES.get(report.architecture)
    healthy = (report.health == "healthy" and report.classification == "physical"
               and report.execution_environment == ENVIRONMENT
               and (reported == "amd64" if gpus else reported is not None and known in ("unreported", *(name for name, family in ARCHITECTURES.items() if family == reported)))
               and report.cpu_millicores >= row.report["cpu_millicores"] and report.ram_bytes >= row.report["ram_bytes"])
    pool.detected_cpu_millicores, pool.detected_ram_bytes = report.cpu_millicores, report.ram_bytes
    resources.report_inventory(session, HardwareInventory.model_validate({
        **row.report, "health": "healthy" if healthy else "unhealthy",
        "architecture": report.architecture if healthy and known == "unreported" else known, "generation": row.report["generation"] + 1,
        "devices": gpu_pools.with_availability(session, row.report["devices"], _now(session))}))


def observe_gpus(session, agent_id, report):
    """The agent's view of its GPUs. Takes effect at once, so a device given back can be used again without delay."""
    if gpu_pools.observe(session, agent_id, report):
        worker_id = worker_dispatch.inventory_id(session, agent_id)
        session.get(Worker, worker_id, with_for_update={"key_share": True})
        row = session.get(WorkerInventory, worker_id, with_for_update=True, populate_existing=True)
        # reported_at is not touched: this is not a report about the host.
        row.report = {**row.report, "generation": row.report["generation"] + 1,
                      "devices": gpu_pools.with_availability(session, row.report["devices"], _now(session))}


def _bound(session, agent_id, dispatch_id, authority):
    """The rows of exactly this attempt of this agent, whether or not it still has authority."""
    worker_id = worker_dispatch.inventory_id(session, agent_id)
    locked = worker_dispatch._lock_dispatch(session, dispatch_id, worker_id) if worker_id else None
    if locked is None:
        raise PermissionError("Dispatch unavailable")
    job, item, row, reservation = locked
    if (row.state != "acknowledged" or row.agent_id != agent_id
            or any(getattr(row, name) != value for name, value in authority.items())
            or reservation.worker_id != worker_id or reservation.job_id != job.id
            or reservation.launch_id != row.launch_id or reservation.attempt_id != row.attempt_id
            or reservation.fencing_token != row.fencing_token):
        raise PermissionError("Dispatch unavailable")
    return job, item, row, reservation


def _live(session, agent_id, dispatch_id, authority, *, require_runtime=True):
    names = dict(authority)
    return _authorized_attempt(session, agent_id, dispatch_id, names["owner_id"], names["epoch"],
                               names["reservation_id"], names["launch_id"], names["attempt_id"],
                               names["fencing_token"], require_runtime=require_runtime)


def workload(session, agent_id, dispatch_id, authority):
    """Everything the agent needs to start this attempt. No path, database or storage location."""
    job, _, reservation = _live(session, agent_id, dispatch_id, authority, require_runtime=False)
    group = session.get(SupervisorGroup, session.get(Dispatch, dispatch_id).receiver_group_id)
    latest = session.get(LatestCheckpoint, job.id, populate_existing=True)
    checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id) if latest else None
    return {"job_id": job.id, "worker_id": reservation.worker_id, "manifest": job.specification,
            "image_id": group.image_id, "preemption_capable": group.preemption_capable,
            "cpu_millicores": reservation.cpu_millicores, "ram_bytes": reservation.ram_bytes,
            "gpu": {"uuid": reservation.device_id, "vram_bytes": reservation.vram_bytes} if reservation.device_id else None,
            "checkpoint": {"id": checkpoint.id, "step": checkpoint.step} if checkpoint else None}


def container_created(session, agent_id, dispatch_id, authority, container_id, gpu=None):
    """Record the inert container. The agent may start it only after this has been committed."""
    _, _, reservation = _live(session, agent_id, dispatch_id, authority, require_runtime=False)
    if not _CONTAINER.fullmatch(container_id):
        raise ValueError("Invalid container identity")
    if reservation.runtime_state == "pending":
        gpu_pools.container_created(session, reservation, gpu)
        reservation.runtime_state, reservation.container_id = "created", container_id
        admission.event(session, reservation.job_id, "container_created", reservation, container_id=container_id)
        session.flush()  # a container that already belongs to another reservation fails here
    elif reservation.runtime_state != "created" or reservation.container_id != container_id:
        raise ValueError("Conflicting container identity")


def ready(session, agent_id, dispatch_id, authority, restore_step, restore_seconds, initialization_seconds=None, gpu=None):
    job, _, reservation = _live(session, agent_id, dispatch_id, authority, require_runtime=False)
    if reservation.runtime_state == "created":
        gpu_pools.check_ready(session, reservation, gpu)
        resources.mark_running(session, job, reservation, restore_step, restore_seconds)
        created = session.get(Dispatch, dispatch_id).created_at
        kind = "gpu" if reservation.device_id else "cpu"
        worker_metrics.readiness_seconds.observe((_now(session) - created).total_seconds(), kind)
        if initialization_seconds is not None:
            worker_metrics.initialization_seconds.observe(initialization_seconds, kind)
        if restore_step:
            worker_metrics.restore_seconds.observe(restore_seconds, kind)
    elif reservation.runtime_state != "running":
        raise ValueError("Container is not recorded as created")


def pause(session, agent_id, dispatch_id, authority, checkpoint_id):
    job, _, reservation = _live(session, agent_id, dispatch_id, authority)
    return preemption.accept_checkpoint(session, job.id, reservation.worker_id, authority["fencing_token"], checkpoint_id)


def exited(session, agent_id, dispatch_id, authority, container_id):
    """The agent inspected its own container: it stopped by itself with code 0 after a pause request."""
    job, _, _, reservation = _bound(session, agent_id, dispatch_id, authority)
    if reservation.container_id != container_id:
        raise ValueError("Conflicting container identity")
    return preemption.confirm_termination(session, job.id, reservation.id, authority["fencing_token"], container_id)


def fail(session, agent_id, dispatch_id, authority, reason):
    """End the attempt early. Its capacity stays occupied until the removal is confirmed."""
    if reason not in FAILURES:
        raise ValueError("Unknown failure reason")
    job, _, row, _ = _bound(session, agent_id, dispatch_id, authority)
    return leases.fail_attempt(session, job.id, row.fencing_token, reason) is not None


def report_termination(session, agent_id, dispatch_id, authority, confirmed, container_id, gpu=None):
    """Accept the agent's proof that this attempt's container is gone, or its statement that it cannot prove it.

    For a GPU the same report must also prove, for this device and this host state, that nothing uses the device.
    """
    job, _, row, reservation = _bound(session, agent_id, dispatch_id, authority)
    if container_id is not None and not _CONTAINER.fullmatch(container_id):
        raise ValueError("Invalid container identity")
    if reservation.container_id is not None and container_id != reservation.container_id:
        raise ValueError("Conflicting container identity")
    if reservation.state == "released":
        worker_metrics.terminations.add("repeated")
        return "released"
    if not confirmed:
        worker_metrics.terminations.add("unconfirmed")
        _quarantine(session, reservation)
        return "quarantined"
    if reservation.device_id is None and gpu is not None:
        raise ValueError("This reservation has no GPU")
    leases.fail_attempt(session, job.id, row.fencing_token, "workload_failed")  # no effect unless still running
    since = _reclaim_started(session, reservation)
    kind = "gpu" if reservation.device_id else "cpu"
    if reservation.device_id is not None:
        if session.get(GPURelease, reservation.id) is None and since is not None:
            worker_metrics.termination_seconds.observe((_now(session) - since).total_seconds())
        reservation.container_id = container_id
        if gpu_pools.record_release(session, agent_id, reservation, container_id, gpu).device_confirmed_at is None:
            worker_metrics.terminations.add("device_unconfirmed")
            _quarantine(session, reservation, gpu["reason"])
            return "quarantined"
    reservation.container_id = container_id
    finish_termination(session, job, reservation, row.fencing_token)
    worker_metrics.terminations.add("confirmed")
    if since is not None:
        worker_metrics.reclamation_seconds.observe((_now(session) - since).total_seconds(), kind)
    return reservation.state


def publish_validation(session, agent_id, dispatch_id, authority, checkpoint_id, validation):
    job, _, row, _ = _bound(session, agent_id, dispatch_id, authority)
    return managed_results.publish_final_result(session, job_id=job.id, worker_id=row.worker_id,
                                                token=row.fencing_token, checkpoint_id=checkpoint_id,
                                                validation=validation)


def check_result(session, agent_id, dispatch_id, authority):
    """Before accepting an archive: a current attempt, or a repeat of a result that this attempt already published."""
    job, _, row, _ = _bound(session, agent_id, dispatch_id, authority)
    done = session.scalar(select(ManagedResult.attempt_id).where(ManagedResult.job_id == job.id))
    if done != row.attempt_id:
        _live(session, agent_id, dispatch_id, authority)
    if Manifest.model_validate(job.specification).training_method == "full":
        raise ValueError("This workload has no result archive")
    return agent_id


def publish_bundle(session, agent_id, dispatch_id, authority, checkpoint_id, parent_id, bundle, store):
    job, _, row, _ = _bound(session, agent_id, dispatch_id, authority)
    return managed_results.publish_llm_completion(session, job_id=job.id, worker_id=row.worker_id, token=row.fencing_token,
                                                  checkpoint_id=checkpoint_id, parent_id=parent_id, bundle=bundle, store=store)


def reclamations(session, agent_id):
    """Attempts of this agent that have no authority any more but whose container is not proven gone."""
    worker_id = worker_dispatch.inventory_id(session, agent_id)
    rows = session.execute(select(Dispatch, ResourceReservation).join(
        ResourceReservation, ResourceReservation.id == Dispatch.reservation_id).join(Job, Job.id == Dispatch.job_id).where(
        Dispatch.agent_id == agent_id, Dispatch.worker_id == worker_id, Dispatch.state == "acknowledged",
        ResourceReservation.state == "claimed",
        or_(Job.state != "running", Job.lease_token != Dispatch.fencing_token,
            Job.lease_expires_at <= func.clock_timestamp(),
            ResourceReservation.runtime_state.in_(("reclaiming", "quarantined", "terminated"))))
        .order_by(ResourceReservation.reserved_at).limit(32)).all()
    return [{"dispatch_id": row.id, "container_id": reservation.container_id,
             "voluntary": reservation.release_reason == "preempted",
             "gpu": {"uuid": reservation.device_id} if reservation.device_id else None,
             **{name: getattr(row, name) for name in AUTHORITY}} for row, reservation in rows]


AUTHORITY = ("owner_id", "epoch", "reservation_id", "launch_id", "attempt_id", "fencing_token")


def _now(session):
    return session.scalar(select(func.clock_timestamp()))


def _reclaim_started(session, reservation):
    return session.scalar(select(func.min(SchedulingEvent.occurred_at)).where(
        SchedulingEvent.reservation_id == reservation.id, SchedulingEvent.kind == "reclaim_required"))


def _quarantine(session, reservation, reason=None):
    if reservation.runtime_state not in ("quarantined", "terminated"):
        reservation.runtime_state = "quarantined"
        admission.event(session, reservation.job_id, "resource_quarantined", reservation,
                        **({"reason": reason} if reason else {}))


def reassign(session, job_id, group_id):
    """Operator only. Let another group with the same image run a waiting job, for example after a worker was lost.

    Refused while any reservation is active: a job never starts elsewhere before its last container is proven gone.
    """
    job = session.get(Job, str(UUID(job_id)), with_for_update=True, populate_existing=True)
    item = session.get(SupervisedJob, str(UUID(job_id)), with_for_update=True, populate_existing=True)
    if job is None or item is None or job.state != "queued" or item.launch_id is not None:
        raise ValueError("Only a waiting supervised job can be reassigned")
    if resources.active_for_job(session, job.id) is not None:
        raise ValueError("The previous execution is not confirmed terminated")
    old, new = session.get(SupervisorGroup, item.group_id), session.get(SupervisorGroup, str(UUID(group_id)))
    if new is None or (old.runtime, old.image_id) != (CPU_RUNTIME, new.image_id) or new.runtime != old.runtime:
        raise ValueError("The other group must use the same CPU runtime and image")  # GPU checkpoints are bound to one device
    item.group_id = new.id
    item.next_attempt_at = func.least(SupervisedJob.next_attempt_at, func.clock_timestamp())  # the delay was for the old worker
    admission.event(session, job.id, "job_reassigned", from_group=old.id, to_group=new.id)


def control_step(engine, *, startup_seconds=30, quarantine_seconds=QUARANTINE_SECONDS, only=None, agents=None, enable_gpu=False):
    """One pass over the remote pools, or `only` over the given worker IDs: end expired authority, quarantine unproven capacity, reserve waiting jobs.

    `agents`: only these get new work. The worker server names those it has heard from that speak its protocol: a launch that an
    outdated agent cannot take would cost the job one of its tries. Ending and reclaiming never depend on it.
    GPU jobs keep waiting unless enable_gpu is set. Reclaiming GPUs never depends on it.
    """
    from .local_supervision import reconcile_simulated_reservations
    from .scheduling import reserve_next
    chosen = LocalCPUPool.worker_id.in_(only) if only is not None else true()
    current = WorkerAgent.id.in_(list(agents)) if agents is not None else true()
    with Session(engine) as session:
        workers = list(session.scalars(select(LocalCPUPool.worker_id).join(
            ResourceReservation, ResourceReservation.worker_id == LocalCPUPool.worker_id).where(
            chosen, LocalCPUPool.agent_id.is_not(None), ResourceReservation.state.in_(resources.ACTIVE)).distinct()))
    if workers:
        reconcile_simulated_reservations(engine, worker_ids=workers)
        with Session(engine) as session:
            started = select(func.min(SchedulingEvent.occurred_at)).where(
                SchedulingEvent.reservation_id == ResourceReservation.id,
                SchedulingEvent.kind == "reclaim_required").scalar_subquery()
            overdue = session.execute(select(ResourceReservation.id, ResourceReservation.job_id).where(
                ResourceReservation.worker_id.in_(workers), ResourceReservation.state == "claimed",
                ResourceReservation.runtime_state == "reclaiming",
                started <= func.clock_timestamp() - timedelta(seconds=quarantine_seconds))).all()
        for reservation_id, job_id in overdue:
            with Session(engine) as session, session.begin():
                session.get(Job, job_id, with_for_update=True)
                row = session.get(ResourceReservation, reservation_id, with_for_update=True, populate_existing=True)
                if row.state == "claimed" and row.runtime_state == "reclaiming":
                    _quarantine(session, row)
    with Session(engine) as session:
        # A silent agent gets no new work. Otherwise its unanswered launches would use up a job's attempts.
        waiting = select(SupervisedJob.job_id).join(Job, Job.id == SupervisedJob.job_id).where(
            SupervisedJob.group_id == SupervisorGroup.id, Job.state == "queued").exists()
        found = session.execute(select(SupervisorGroup.id, waiting, SupervisorGroup.scheduler_poll_until).join(
            LocalCPUPool, LocalCPUPool.worker_id == SupervisorGroup.scheduler_pool_id)
            .join(WorkerAgent, WorkerAgent.id == LocalCPUPool.agent_id)
            .join(WorkerIdentity, WorkerIdentity.agent_id == WorkerAgent.id).where(
            chosen, current, SupervisorGroup.runtime.in_((CPU_RUNTIME, GPU_RUNTIME) if enable_gpu else (CPU_RUNTIME,)),
            WorkerIdentity.revoked_at.is_(None), WorkerIdentity.confirmed_at.is_not(None),
            WorkerAgent.heartbeat_at > func.clock_timestamp() - timedelta(seconds=HEARTBEAT_FRESH_SECONDS))).all()
        groups, now = [group for group, queued, _ in found if queued], _now(session)
        idle = [group for group, queued, until in found if not queued and (until is None or until < now + timedelta(seconds=2))]
    if idle:
        # Without a job there is nothing to rank. But whoever wants to submit one must see that these workers are being served.
        with Session(engine) as session, session.begin():
            session.execute(update(SupervisorGroup).where(SupervisorGroup.id.in_(
                select(SupervisorGroup.id).where(SupervisorGroup.id.in_(idle)).order_by(SupervisorGroup.id).with_for_update(skip_locked=True)))
                .values(scheduler_poll_until=func.clock_timestamp() + timedelta(seconds=5)).execution_options(synchronize_session=False))
    return [launch for launch in (reserve_next(engine, group, startup_seconds, durable_dispatch=True)
                                  for group in groups) if launch]

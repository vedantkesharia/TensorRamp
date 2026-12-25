"""Opt-in single-victim cooperative local CPU preemption.

Policy is intentionally conservative. Only strict-priority pools participate.
A successful request can never release a physical reservation on its own.
"""
from datetime import timedelta
from time import perf_counter
from uuid import uuid4

from sqlalchemy import func, select

from . import admission, resources
from .models import (ExecutionAttempt, Job, LatestCheckpoint, ManagedCheckpoint, PreemptionRequest,
                     ResourceReservation, SchedulingEvent, SchedulingPool, SupervisedJob, SupervisorGroup, WorkerInventory)

ACTIVE = ("requested", "stopping", "termination_confirmed")
MIN_PRIORITY_GAP = 20
MIN_RUNTIME_SECONDS = 1
OVERHEAD_FLOOR_SECONDS = 2
REQUEST_SECONDS = 15
COOLDOWN_SECONDS = 10
MAX_PREEMPTIONS = 1


def _now(session):
    return session.scalar(select(func.clock_timestamp()))


def _request_for_attempt(session, job_id, token):
    return session.scalar(select(PreemptionRequest).where(PreemptionRequest.victim_job_id == job_id,
        PreemptionRequest.fencing_token == token).with_for_update().execution_options(populate_existing=True))


def _audit(session, request, kind, reservation=None, **details):
    admission.event(session, request.victim_job_id, kind, reservation, request_id=request.id,
        requester_job_id=request.requester_job_id, policy_version=request.policy_version, **details)


def abort_attempt(session, job_id, token, reason, *, failed=False):
    """Caller owns the victim job lock. Terminal requests are immutable here."""
    request = _request_for_attempt(session, job_id, token)
    if request is None or request.state not in ("requested", "stopping"):
        return False
    request.state = "failed" if failed else "cancelled"
    request.reason, request.completed_at = reason, _now(session)
    _audit(session, request, "preemption_aborted", reason=reason)
    return True


def pending_pool(session, worker_id):
    """Expire unaccepted requests; reserve the pool decision only until deadline."""
    request = session.scalar(select(PreemptionRequest).where(PreemptionRequest.worker_id == worker_id,
        PreemptionRequest.state.in_(ACTIVE)))
    if request is None:
        return False
    now = _now(session)
    if request.state == "requested" and request.deadline_at <= now:
        session.get(Job, request.victim_job_id, with_for_update=True, populate_existing=True)
        abort_attempt(session, request.victim_job_id, request.fencing_token, "request_timeout", failed=True)
        return False
    return request.state in ("requested", "stopping") and request.deadline_at > now


def propose(session, pool, requester_id, group_id, request, active):
    """Caller holds the policy and requester group locks; preview one victim.

    Current requester quotas must already permit admission. A single victim
    must free enough CPU/RAM, independent of any additional future releases.
    """
    started = perf_counter()
    if not pool.preemption_enabled or pool.ordering != "priority" or request.gpu_count:
        return None
    now = _now(session)
    if session.scalar(select(PreemptionRequest.id).where(PreemptionRequest.worker_id == pool.worker_id,
            (PreemptionRequest.state.in_(ACTIVE)) | (PreemptionRequest.requested_at > now-timedelta(seconds=COOLDOWN_SECONDS))).limit(1)):
        return None
    requester_item = session.get(SupervisedJob, requester_id)
    inventory = session.get(WorkerInventory, pool.worker_id)
    if not resources._fresh(inventory, now, physical=True):
        return None
    candidates = []
    for row in active:
        if row.device_id is not None or row.runtime_state != "running" or row.state != "claimed":
            continue
        item = session.get(SupervisedJob, row.job_id)
        group = session.get(SupervisorGroup, item.group_id) if item else None
        if (group is None or not group.preemption_capable or group.scheduler_pool_id != pool.worker_id
                or item.preemptions_completed >= MAX_PREEMPTIONS or item.queued_age_us >= pool.starvation_seconds*1_000_000
                or requester_item.base_priority-item.base_priority < MIN_PRIORITY_GAP):
            continue
        if not resources.available_devices(inventory.report, request, [other for other in active if other.id != row.id]):
            continue
        if session.scalar(select(PreemptionRequest.id).where(PreemptionRequest.attempt_id == row.attempt_id)):
            continue
        latest = session.get(LatestCheckpoint, row.job_id)
        checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id) if latest else None
        ready = session.scalar(select(SchedulingEvent).where(SchedulingEvent.reservation_id == row.id,
            SchedulingEvent.kind == "worker_ready").order_by(SchedulingEvent.id.desc()).limit(1))
        job = session.get(Job, row.job_id)
        if (checkpoint is None or ready is None or checkpoint.attempt_id != row.attempt_id
                or (now-ready.occurred_at).total_seconds() < MIN_RUNTIME_SECONDS
                or (now-checkpoint.created_at).total_seconds() > REQUEST_SECONDS):
            continue
        completed_steps = checkpoint.step-ready.details["restore_step"]
        remaining_steps = job.specification["training_config"]["steps"]-checkpoint.step
        elapsed = (checkpoint.created_at-ready.occurred_at).total_seconds()
        if completed_steps <= 0 or elapsed <= 0 or remaining_steps <= job.specification["checkpoint_config"]["every_steps"]:
            continue
        per_update = elapsed/completed_steps
        remaining = remaining_steps*per_update
        checkpoint_wait = per_update*job.specification["checkpoint_config"]["every_steps"]
        if remaining <= OVERHEAD_FLOOR_SECONDS + checkpoint_wait:
            continue
        candidates.append((item.base_priority, -remaining, row.id, row, checkpoint, remaining, checkpoint_wait))
    if not candidates:
        return None
    _, _, _, victim, checkpoint, remaining, checkpoint_wait = min(candidates)
    # Both jobs are locked in deterministic order. No runtime I/O in this transaction.
    jobs = {job.id: job for job in session.scalars(select(Job).where(Job.id.in_((requester_id, victim.job_id)))
        .order_by(Job.id).with_for_update().execution_options(populate_existing=True))}
    victim_job, requesting = jobs[victim.job_id], jobs[requester_id]
    victim_item = session.get(SupervisedJob, victim.job_id, with_for_update=True, populate_existing=True)
    requester_item = session.get(SupervisedJob, requester_id, with_for_update=True, populate_existing=True)
    now = _now(session)
    if (victim_job.state != "running" or victim_job.lease_token != victim.fencing_token
            or victim_job.lease_worker_id != pool.worker_id or victim_job.lease_expires_at <= now
            or requesting.state != "queued" or requester_item.group_id != group_id
            or requester_item.next_attempt_at > now or requester_item.launch_id is not None
            or victim_item.preemptions_completed >= MAX_PREEMPTIONS):
        return None
    from tensorramp.domain import Manifest
    from tensorramp_ml.spec import validate_manifest
    try:
        validate_manifest(Manifest.model_validate(requesting.specification))
    except ValueError:
        return None
    reason, _ = admission.check(session, requester_item.tenant_id, request, requester_item.estimated_cost_microusd)
    if reason:
        return None
    inventory = session.get(WorkerInventory, pool.worker_id, with_for_update=True, populate_existing=True)
    current = list(session.scalars(select(ResourceReservation).where(ResourceReservation.worker_id == pool.worker_id,
        ResourceReservation.state.in_(resources.ACTIVE)).execution_options(populate_existing=True)))
    if (not resources._fresh(inventory, now, physical=True) or not any(r.id == victim.id and r.runtime_state == "running" and r.fencing_token == victim_job.lease_token for r in current)
            or resources.available_devices(inventory.report, request, current)
            or not resources.available_devices(inventory.report, request, [r for r in current if r.id != victim.id])):
        return None
    now = _now(session)
    if victim_job.lease_expires_at <= now:
        return None
    latest = session.get(LatestCheckpoint, victim.job_id, populate_existing=True)
    if latest is None or latest.checkpoint_id != checkpoint.id:
        return None  # progress changed while waiting; next poll recalculates
    item = PreemptionRequest(id=str(uuid4()), victim_job_id=victim.job_id, requester_job_id=requester_id,
        attempt_id=victim.attempt_id, reservation_id=victim.id, worker_id=pool.worker_id, launch_id=victim.launch_id,
        fencing_token=victim.fencing_token, policy_version=pool.version, state="requested", requested_at=now,
        deadline_at=now+timedelta(seconds=REQUEST_SECONDS), decision={"estimated_remaining_seconds":remaining,
        "overhead_floor_seconds":OVERHEAD_FLOOR_SECONDS,"estimated_checkpoint_wait_seconds":checkpoint_wait,
        "estimated_net_benefit_seconds":remaining-checkpoint_wait-OVERHEAD_FLOOR_SECONDS,"prior_checkpoint_step":checkpoint.step,
        "priority_gap":requester_item.base_priority-victim_item.base_priority,
        "decision_seconds":perf_counter()-started,"estimate_source":"checkpoint_elapsed_per_update"})
    session.add(item)
    session.flush()
    _audit(session, item, "preemption_requested", victim, **item.decision)
    return item.id


def accept_checkpoint(session, job_id, worker_id, token, checkpoint_id):
    """Called only after the existing authoritative publication commits."""
    job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
    request = _request_for_attempt(session, job_id, token)
    now = _now(session)
    if request is None or request.state not in ("requested", "stopping"):
        return None
    if (job.state != "running" or job.lease_worker_id != worker_id or job.lease_token != token
            or job.lease_expires_at <= now or request.worker_id != worker_id):
        return None
    if request.deadline_at <= now:
        abort_attempt(session, job_id, token, "checkpoint_timeout", failed=True)
        return None
    checkpoint = session.get(ManagedCheckpoint, checkpoint_id)
    latest = session.get(LatestCheckpoint, job_id, populate_existing=True)
    row = resources.active_for_job(session, job_id)
    if (checkpoint is None or latest is None or latest.checkpoint_id != checkpoint_id
            or checkpoint.attempt_id != request.attempt_id or checkpoint.fencing_token != token
            or checkpoint.worker_id != worker_id or checkpoint.created_at < request.requested_at
            or checkpoint.step >= job.specification["training_config"]["steps"]
            or row is None or row.id != request.reservation_id or row.runtime_state != "running"):
        return None
    if request.state == "stopping":
        return request.id if request.checkpoint_id == checkpoint_id else None
    # Recheck advisory eligibility before issuing stop. Actual admission still
    # takes tenant/inventory locks after release; no capacity is promised here.
    pool = session.get(SchedulingPool, request.worker_id, populate_existing=True)
    requester = session.get(Job, request.requester_job_id, populate_existing=True)
    item = session.get(SupervisedJob, request.requester_job_id, populate_existing=True)
    if (pool is None or not pool.preemption_enabled or pool.version != request.policy_version
            or requester is None or requester.state != "queued" or item is None or item.launch_id is not None
            or item.next_attempt_at > now):
        abort_attempt(session, job_id, token, "requester_or_policy_changed")
        return None
    from .resource_contracts import ResourceRequirements
    required = ResourceRequirements.model_validate(item.cpu_request)
    reason, _ = admission.check(session, item.tenant_id, required, item.estimated_cost_microusd, lock=False)
    inventory = session.get(WorkerInventory, request.worker_id)
    active = list(session.scalars(select(ResourceReservation).where(ResourceReservation.worker_id == request.worker_id,
        ResourceReservation.state.in_(resources.ACTIVE))))
    if (reason or not resources._fresh(inventory, now, physical=True)
            or not resources.available_devices(inventory.report, required, [other for other in active if other.id != row.id])):
        abort_attempt(session, job_id, token, "requester_no_longer_feasible")
        return None
    request.state = "stopping"
    request.checkpoint_id, request.checkpoint_accepted_at = checkpoint_id, now
    _audit(session, request, "preemption_checkpoint_accepted", row, checkpoint_id=checkpoint_id, step=checkpoint.step)
    return request.id


def confirm_termination(session, job_id, reservation_id, token, container_id):
    """Trusted runtime caller has independently inspected an exited code-zero container.

    Revocation and voluntary accounting precede physical removal. The reservation
    remains active until the separate reclaimer proves removal.
    """
    job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
    request = _request_for_attempt(session, job_id, token)
    if request is None or request.reservation_id != reservation_id:
        return False
    if request.state in ("termination_confirmed", "completed"):
        return True
    now = _now(session)
    if (request.state != "stopping" or request.deadline_at <= now or job.state != "running"
            or job.lease_token != token or job.lease_worker_id != request.worker_id or job.lease_expires_at <= now):
        return False
    row = resources.active_for_job(session, job_id)
    attempt = session.get(ExecutionAttempt, request.attempt_id, with_for_update=True)
    enrollment = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True)
    latest = session.get(LatestCheckpoint, job_id, populate_existing=True)
    if (row is None or row.id != reservation_id or row.container_id != container_id or row.runtime_state != "running"
            or row.fencing_token != token or attempt.state != "running" or latest is None
            or latest.checkpoint_id != request.checkpoint_id or enrollment.preemptions_completed >= MAX_PREEMPTIONS):
        return False
    request.state, request.termination_confirmed_at = "termination_confirmed", now
    request.termination_lease_expires_at = job.lease_expires_at
    attempt.state, attempt.ended_at = "preempted", now
    enrollment.preemptions_completed += 1
    enrollment.launch_id = enrollment.launch_worker_id = enrollment.launch_expires_at = None
    enrollment.next_attempt_at = now
    job.state, job.lease_worker_id, job.lease_expires_at = "queued", None, None
    resources.release(session, job_id, reason="preempted", token=token)
    _audit(session, request, "preemption_termination_confirmed", row, checkpoint_id=request.checkpoint_id,
           container_id=container_id, exit_code=0, proof="owned_container_exited")
    return True


def complete_release(session, row):
    request = _request_for_attempt(session, row.job_id, row.fencing_token)
    if request is not None and request.state == "termination_confirmed" and request.reservation_id == row.id:
        request.state, request.completed_at = "completed", row.released_at
        _audit(session, request, "preemption_completed", row, checkpoint_id=request.checkpoint_id)

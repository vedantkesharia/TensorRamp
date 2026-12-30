"""PostgreSQL transaction primitives for simulated local lease validation.

Caller owns each transaction. No network worker exists yet.
"""
import logging
import uuid
from datetime import timedelta
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert
from .models import Job, Worker, ExecutionAttempt, SupervisedJob
from . import resources, admission, oplog


def supervised_retry_delay(item):
    return min(3600, item.retry_base_seconds * (2 ** min(max(item.launch_count - item.preemptions_completed - 1, 0), 12)))


def register_worker(session, worker_id, gpu_memory_mb, *, simulated):
    if type(gpu_memory_mb) is not int or gpu_memory_mb < 0 or simulated is not True:
        raise ValueError("Only explicitly simulated local workers are supported")
    stmt = insert(Worker).values(id=worker_id, gpu_memory_mb=gpu_memory_mb, simulated=True, heartbeat_at=func.clock_timestamp())
    session.execute(stmt.on_conflict_do_update(index_elements=[Worker.id], set_={
        "gpu_memory_mb": stmt.excluded.gpu_memory_mb, "heartbeat_at": func.clock_timestamp()
    }, where=Worker.simulated.is_(True)))


def claim(session, job_id, worker_id, seconds, *, launch_id=None, dispatch_owner=None, dispatch_epoch=None,
          dispatch_receiver_group=None):
    if type(seconds) is not int or not 1 <= seconds <= 300:
        raise ValueError("Lease duration must be between 1 and 300 seconds")
    # Inventory refresh and renewal both take the worker lock first.
    # Acquire it before job/inventory locks to avoid FK/refresh deadlocks.
    # key_share: the foreign key of a dispatch, inserted under the inventory lock, must not wait for this lock.
    worker = session.get(Worker, worker_id, with_for_update={"key_share": True}, populate_existing=True)
    if worker is None:
        raise ValueError("Unknown worker")
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise ValueError("Unknown job")
    now = session.scalar(select(func.clock_timestamp()))
    supervised = session.get(SupervisedJob, job_id, with_for_update=True)
    if supervised is not None:
        if (launch_id is None or supervised.launch_id != launch_id
                or supervised.launch_worker_id != worker_id or supervised.launch_expires_at is None
                or supervised.launch_expires_at <= now or supervised.next_attempt_at > now
                or job.state != "queued"):
            return None
    elif launch_id is not None:
        return None
    dispatch = None
    if launch_id is not None:
        from .dispatch import authorize
        dispatch, allowed = authorize(session, job, launch_id, dispatch_owner, dispatch_epoch,
                                      dispatch_receiver_group, now)
        if not allowed:
            return None
    if job.state == "running" and job.lease_expires_at is None:
        raise ValueError("Running job has no lease expiry")
    if job.state not in ("queued", "running") or (job.state == "running" and job.lease_expires_at and job.lease_expires_at > now):
        return None
    if job.state == "running":
        _expire_attempt(session, job, now)
        # Clear the expired worker FK in the same update as failure accounting.
        # A renewal may hold that worker row while waiting on this job lock.
        job.execution_failures += 1
        job.state, job.lease_worker_id, job.lease_expires_at = "queued", None, None
    if job.lease_token - (supervised.preemptions_completed if supervised else 0) >= job.max_attempts:
        job.state = "failed"
        job.lease_worker_id = None
        job.lease_expires_at = None
        session.flush()
        oplog.stage(session, "job_failed", job_id=job.id, fencing_token=job.lease_token, reason="attempts_exhausted")
        return None
    if not worker.simulated and launch_id is None:
        return None
    if not resources.can_claim(session, job, worker_id, launch_id, now):
        return None
    now = session.scalar(select(func.clock_timestamp()))
    if supervised is not None and supervised.launch_expires_at <= now:
        return None
    if dispatch is not None and dispatch.owner_expires_at <= now:
        return None
    job.lease_token += 1
    job.lease_worker_id = worker_id
    job.lease_expires_at = now + timedelta(seconds=seconds)
    job.state = "running"
    if not worker.simulated:
        job.managed_result_required = True
    attempt = ExecutionAttempt(id=str(uuid.uuid4()), job_id=job.id, worker_id=worker_id,
                               fencing_token=job.lease_token, state="running")
    session.add(attempt)
    session.flush()
    resources.mark_claimed(session, job.id, attempt)
    if dispatch is not None:
        dispatch.state = "acknowledged"
        dispatch.attempt_id = attempt.id
        dispatch.fencing_token = attempt.fencing_token
        dispatch.acknowledged_at = now
        oplog.stage(session, "dispatch_acknowledged", job_id=job.id, dispatch_id=dispatch.id, worker_id=worker_id,
                    attempt_id=attempt.id, fencing_token=attempt.fencing_token, dispatch_epoch=dispatch.epoch)
    session.flush()
    return job.lease_token


def _expire_attempt(session, job, now, state="expired", reason="lease_expired"):
    attempt = session.scalar(select(ExecutionAttempt).where(
        ExecutionAttempt.job_id == job.id, ExecutionAttempt.fencing_token == job.lease_token,
        ExecutionAttempt.worker_id == job.lease_worker_id,
    ).with_for_update().execution_options(populate_existing=True))
    if attempt is None or attempt.state != "running":
        raise ValueError("Running lease has no matching running attempt")
    attempt.state = state
    attempt.ended_at = now
    attempt.failure_reason = reason
    from .preemption import abort_attempt
    abort_attempt(session, job.id, job.lease_token, reason, failed=True)
    reservation = resources.active_for_job(session, job.id)
    admission.transition(session, job.id, "attempt_" + state, reservation, attempt_id=attempt.id,
                         **({} if reservation is not None else
                            {"worker_id": attempt.worker_id, "fencing_token": attempt.fencing_token}))
    released = resources.release(session, job.id, reason=reason, token=job.lease_token)
    if resources.requirements(job) is not None and not released:
        raise ValueError("Resource attempt has no matching reservation")


def reconcile_expired(session, job_id):
    """Requeue or fail an expired attempt exactly once under the job lock."""
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise ValueError("Unknown job")
    if job.state != "running":
        return None
    now = session.scalar(select(func.clock_timestamp()))
    if job.lease_expires_at is None:
        raise ValueError("Running job has no lease expiry")
    if job.lease_expires_at > now:
        return None
    return _end_attempt(session, job, now, "expired", "lease_expired")


def fail_attempt(session, job_id, token, reason):
    """End the current attempt because its own worker reported the end. Capacity is not freed here."""
    job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
    if job is None or job.state != "running" or job.lease_token != token:
        return None
    return _end_attempt(session, job, session.scalar(select(func.clock_timestamp())), "failed", reason)


def _end_attempt(session, job, now, state, reason):
    job_id = job.id
    _expire_attempt(session, job, now, state, reason)
    supervised = session.get(SupervisedJob, job_id, with_for_update=True)
    job.execution_failures += 1
    job.state = "failed" if job.lease_token - (supervised.preemptions_completed if supervised else 0) >= job.max_attempts else "queued"
    job.lease_worker_id = None
    job.lease_expires_at = None
    if supervised is not None:
        supervised.launch_id = supervised.launch_worker_id = supervised.launch_expires_at = None
        supervised.next_attempt_at = max(session.scalar(select(func.clock_timestamp())),
                                         now + timedelta(seconds=supervised_retry_delay(supervised)))
    session.flush()
    oplog.stage(session, "job_failed" if job.state == "failed" else "job_requeued", job_id=job.id,
                fencing_token=job.lease_token, outcome=job.state, reason=reason)
    return job.state


def renew(session, job_id, worker_id, token, seconds):
    """Renew only a live attempt, using the database clock and job row lock."""
    if type(seconds) is not int or not 1 <= seconds <= 300:
        raise ValueError("Lease duration must be between 1 and 300 seconds")
    if type(token) is not int or token < 1:
        raise ValueError("Invalid fencing token")
    worker = session.scalar(select(Worker).where(Worker.id == worker_id).with_for_update(key_share=True).execution_options(populate_existing=True))
    if worker is None:
        return False
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    now = session.scalar(select(func.clock_timestamp()))
    if (not job or job.state != "running" or job.lease_worker_id != worker_id or
            job.lease_token != token or not job.lease_expires_at or job.lease_expires_at <= now):
        return False
    attempt = session.scalar(select(ExecutionAttempt).where(
        ExecutionAttempt.job_id == job_id, ExecutionAttempt.fencing_token == token,
        ExecutionAttempt.worker_id == worker_id, ExecutionAttempt.state == "running",
    ).with_for_update().execution_options(populate_existing=True))
    if attempt is None:
        return False
    if not resources.can_renew(session, job, worker_id, token):
        return False
    now = session.scalar(select(func.clock_timestamp()))
    if job.lease_expires_at <= now:
        return False
    job.lease_expires_at = max(job.lease_expires_at, now + timedelta(seconds=seconds))
    worker.heartbeat_at = now
    session.flush()
    # Once per heartbeat, so only at DEBUG.
    oplog.stage(session, "lease_renewed", level=logging.DEBUG, job_id=job_id, worker_id=worker_id,
                attempt_id=attempt.id, fencing_token=token)
    return True


def finish(session, job_id, worker_id, token):
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    now = session.scalar(select(func.clock_timestamp()))
    if not job or job.state != "running" or job.lease_worker_id != worker_id or job.lease_token != token or not job.lease_expires_at or job.lease_expires_at <= now:
        return False
    if job.managed_result_required:
        return False
    attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id, ExecutionAttempt.fencing_token == token).with_for_update())
    if attempt is None or attempt.state != "running":
        return False
    from .preemption import abort_attempt
    abort_attempt(session, job.id, token, "normal_completion")
    reservation = resources.active_for_job(session, job.id)
    admission.transition(session, job.id, "attempt_completed", reservation, attempt_id=attempt.id,
                         **({} if reservation is not None else {"worker_id": worker_id, "fencing_token": token}))
    released = resources.release(session, job.id, reason="completed", token=token)
    if resources.requirements(job) is not None and not released:
        return False
    attempt.state = "succeeded"
    attempt.ended_at = now
    job.state = "succeeded"
    job.lease_worker_id = None
    job.lease_expires_at = None
    session.flush()
    return True

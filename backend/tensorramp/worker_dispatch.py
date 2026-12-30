"""Authenticated access to existing local CPU dispatches.

The caller authenticates and holds the agent/credential locks in this transaction.
"""
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select

from . import leases, oplog, worker_metrics
from .dispatch import RUNTIMES
from .models import (Dispatch, ExecutionAttempt, Job, ResourceReservation, SupervisedJob,
                     SupervisorGroup, Worker, WorkerAgent, WorkerAgentBinding,
                     WorkerInventory)
from .worker_auth import authenticate


def bind_inventory(session, agent_id, worker_id):
    """Trusted operator explicitly binds an agent to one scheduler inventory."""
    agent_id, worker_id = str(UUID(agent_id)), str(UUID(worker_id))
    if session.get(WorkerAgent, agent_id, with_for_update=True) is None:
        raise ValueError("Worker agent not enrolled")
    if session.get(WorkerInventory, worker_id, with_for_update=True) is None:
        raise ValueError("Inventory not enrolled")
    existing = session.get(WorkerAgentBinding, agent_id)
    if existing is not None:
        if existing.worker_id != worker_id:
            raise ValueError("Worker binding is immutable")
        return
    session.add(WorkerAgentBinding(agent_id=agent_id, worker_id=worker_id))
    session.flush()


def inventory_id(session, agent_id):
    binding = session.get(WorkerAgentBinding, agent_id, with_for_update=True, populate_existing=True)
    return binding.worker_id if binding else None


def discover(session, agent_id):
    worker_id = inventory_id(session, agent_id)
    if worker_id is None:
        return []
    now = session.scalar(select(func.clock_timestamp()))
    unstarted = and_(
        Job.state == "queued", SupervisedJob.launch_id == Dispatch.launch_id,
        SupervisedJob.launch_worker_id == worker_id, SupervisedJob.launch_expires_at > now,
        ResourceReservation.state == "reserved", ResourceReservation.runtime_state == "pending",
        or_(Dispatch.state == "pending",
            and_(Dispatch.state == "claimed",
                 or_(Dispatch.owner_expires_at <= now, Dispatch.agent_id == agent_id))))
    running = and_(Dispatch.state == "acknowledged", Dispatch.agent_id == agent_id,
                   Job.state == "running", Job.lease_worker_id == worker_id,
                   Job.lease_token == Dispatch.fencing_token, Job.lease_expires_at > now,
                   ResourceReservation.state == "claimed",
                   ResourceReservation.attempt_id == Dispatch.attempt_id)
    rows = session.scalars(select(Dispatch).join(Job, Job.id == Dispatch.job_id)
        .join(SupervisedJob, SupervisedJob.job_id == Dispatch.job_id)
        .join(ResourceReservation, ResourceReservation.id == Dispatch.reservation_id)
        .where(Dispatch.worker_id == worker_id, ResourceReservation.worker_id == worker_id,
               ResourceReservation.launch_id == Dispatch.launch_id, or_(unstarted, running))
        .order_by(Dispatch.created_at, Dispatch.id).limit(32)).all()
    result = []
    for row in rows:
        item = {"dispatch_id": row.id, "state": row.state}
        if row.agent_id == agent_id and row.state in ("claimed", "acknowledged"):
            item.update(owner_id=row.owner_id, epoch=row.epoch,
                        reservation_id=row.reservation_id, launch_id=row.launch_id,
                        receiver_group_id=row.receiver_group_id)
            if row.state == "acknowledged":
                item.update(attempt_id=row.attempt_id, fencing_token=row.fencing_token)
        result.append(item)
    return result


def _lock_dispatch(session, dispatch_id, worker_id):
    probe = session.get(Dispatch, dispatch_id)
    if probe is None or probe.worker_id != worker_id:
        return None
    session.get(Worker, worker_id, with_for_update={"key_share": True}, populate_existing=True)
    job = session.get(Job, probe.job_id, with_for_update=True, populate_existing=True)
    item = session.get(SupervisedJob, probe.job_id, with_for_update=True, populate_existing=True)
    row = session.get(Dispatch, dispatch_id, with_for_update=True, populate_existing=True)
    reservation = session.get(ResourceReservation, row.reservation_id, with_for_update=True, populate_existing=True)
    return job, item, row, reservation


def claim(session, agent_id, dispatch_id, owner_id):
    worker_id = inventory_id(session, agent_id)
    locked = _lock_dispatch(session, dispatch_id, worker_id) if worker_id else None
    if locked is None:
        return None
    job, item, row, reservation = locked
    group = session.get(SupervisorGroup, row.group_id)
    now = session.scalar(select(func.clock_timestamp()))
    if (group is None or group.scheduler_pool_id != worker_id or group.cpu_worker_id != worker_id
            or group.runtime not in RUNTIMES or job.state != "queued" or item is None
            or item.group_id != row.group_id or item.launch_id != row.launch_id
            or item.launch_worker_id != worker_id or item.launch_expires_at is None
            or item.launch_expires_at <= now or reservation.state != "reserved"
            or reservation.worker_id != worker_id or reservation.job_id != row.job_id
            or reservation.launch_id != row.launch_id or reservation.runtime_state != "pending"):
        return None
    if row.state == "claimed" and row.owner_expires_at > now:
        if row.agent_id != agent_id or row.owner_id != owner_id:
            return None
    elif row.state in ("pending", "claimed"):
        row.state, row.agent_id, row.owner_id = "claimed", agent_id, owner_id
        row.receiver_group_id = row.group_id
        row.epoch += 1
        row.owner_expires_at = min(item.launch_expires_at, now + timedelta(seconds=10))
        session.flush()
        oplog.stage(session, "dispatch_claimed", job_id=row.job_id, dispatch_id=row.id, worker_id=worker_id,
                    launch_id=row.launch_id, dispatch_epoch=row.epoch)
    else:
        return None
    return {"dispatch_id": row.id, "job_id": row.job_id, "worker_id": worker_id,
            "reservation_id": row.reservation_id, "launch_id": row.launch_id,
            "owner_id": row.owner_id, "epoch": row.epoch,
            "receiver_group_id": row.receiver_group_id, "owner_expires_at": row.owner_expires_at}


def acknowledge(session, agent_id, dispatch_id, owner_id, epoch, reservation_id, launch_id, lease_seconds=30):
    worker_id = inventory_id(session, agent_id)
    locked = _lock_dispatch(session, dispatch_id, worker_id) if worker_id else None
    if locked is None:
        return None
    job, _, row, reservation = locked
    now = session.scalar(select(func.clock_timestamp()))
    if (row.agent_id != agent_id or row.owner_id != owner_id or row.epoch != epoch
            or row.reservation_id != reservation_id or row.launch_id != launch_id
            or row.worker_id != worker_id):
        return None
    if row.state == "acknowledged":
        if (job.state != "running" or job.lease_worker_id != worker_id
                or job.lease_token != row.fencing_token or job.lease_expires_at <= now
                or reservation.state != "claimed" or reservation.attempt_id != row.attempt_id
                or reservation.fencing_token != row.fencing_token):
            return None
    elif row.state == "claimed":
        token = leases.claim(session, row.job_id, worker_id, lease_seconds, launch_id=row.launch_id,
                             dispatch_owner=owner_id, dispatch_epoch=epoch,
                             dispatch_receiver_group=row.receiver_group_id)
        if token is None:
            return None
        worker_metrics.acknowledgement_seconds.observe((now - row.created_at).total_seconds())
    else:
        return None
    return {"dispatch_id": row.id, "attempt_id": row.attempt_id, "fencing_token": row.fencing_token}


def attach_acknowledged(session, agent_id, dispatch_id, owner_id, epoch, reservation_id,
                        launch_id, receiver_group_id, attempt_id, fencing_token, authorization):
    """Authorize the trusted local broker to launch an API-acknowledged attempt."""
    agent_id, dispatch_id = str(UUID(agent_id)), str(UUID(dispatch_id))
    owner_id, reservation_id = str(UUID(owner_id)), str(UUID(reservation_id))
    launch_id, receiver_group_id = str(UUID(launch_id)), str(UUID(receiver_group_id))
    attempt_id = str(UUID(attempt_id))
    if type(epoch) is not int or epoch < 1 or type(fencing_token) is not int or fencing_token < 1:
        return None
    agent = authenticate(session, authorization)
    if agent is None or agent.id != agent_id:
        return None
    worker_id = inventory_id(session, agent_id)
    locked = _lock_dispatch(session, dispatch_id, worker_id) if worker_id else None
    if locked is None:
        return None
    job, item, row, reservation = locked
    binding = session.get(WorkerAgentBinding, agent_id)
    group = session.get(SupervisorGroup, receiver_group_id)
    attempt = session.get(ExecutionAttempt, attempt_id, with_for_update=True, populate_existing=True)
    now = session.scalar(select(func.clock_timestamp()))
    if (binding is None or binding.worker_id != worker_id or group is None
            or group.runtime != "resource-cpu" or group.cpu_worker_id != worker_id
            or group.scheduler_pool_id != worker_id or item is None
            or row.state != "acknowledged" or row.agent_id != agent_id
            or row.owner_id != owner_id or row.epoch != epoch
            or row.group_id != receiver_group_id or row.receiver_group_id != receiver_group_id
            or row.reservation_id != reservation_id or row.launch_id != launch_id
            or row.attempt_id != attempt_id or row.fencing_token != fencing_token
            or row.worker_id != worker_id or job.state != "running"
            or job.lease_worker_id != worker_id or job.lease_token != fencing_token
            or job.lease_expires_at is None or job.lease_expires_at <= now
            or item.group_id != receiver_group_id or item.launch_id != launch_id
            or item.launch_worker_id != worker_id
            or reservation.state != "claimed" or reservation.runtime_state != "pending"
            or reservation.worker_id != worker_id or reservation.job_id != job.id
            or reservation.launch_id != launch_id or reservation.attempt_id != attempt_id
            or reservation.fencing_token != fencing_token
            or attempt is None or attempt.job_id != job.id or attempt.worker_id != worker_id
            or attempt.fencing_token != fencing_token or attempt.state != "running"):
        return None
    return fencing_token


def renew(session, agent_id, dispatch_id, owner_id, epoch, fencing_token, lease_seconds=30):
    worker_id = inventory_id(session, agent_id)
    locked = _lock_dispatch(session, dispatch_id, worker_id) if worker_id else None
    if locked is None:
        return False
    _, _, row, _ = locked
    if (row.state != "acknowledged" or row.agent_id != agent_id or row.owner_id != owner_id
            or row.epoch != epoch or row.fencing_token != fencing_token):
        return False
    return leases.renew(session, row.job_id, worker_id, fencing_token, lease_seconds)

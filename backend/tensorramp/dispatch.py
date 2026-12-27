"""Durable dispatch ownership for an already reserved local CPU launch."""
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from . import oplog
from .managed_workloads import CPU_RUNTIME, GPU_RUNTIME
from .models import Dispatch, Job, ResourceReservation, SupervisedJob, SupervisorGroup

DISCOVERY_BATCH_SIZE = 64
RUNTIMES = (CPU_RUNTIME, GPU_RUNTIME)  # reservations with a real container behind them


def create(session, job, item, reservation):
    dispatch = Dispatch(id=str(uuid4()), job_id=job.id, group_id=item.group_id,
                        reservation_id=reservation.id, worker_id=reservation.worker_id,
                        launch_id=reservation.launch_id, state="pending", epoch=0)
    session.add(dispatch)
    session.flush()
    oplog.stage(session, "dispatch_created", job_id=job.id, dispatch_id=dispatch.id, reservation_id=reservation.id,
                worker_id=reservation.worker_id, launch_id=reservation.launch_id)
    return dispatch


def claim_next(engine, group_id, owner_id, startup_seconds, *, exclude=()):
    """Claim durable work authorized for this local CPU pool group."""
    group_id, owner_id = str(UUID(group_id)), str(UUID(owner_id))
    with Session(engine) as session:
        receiver = session.get(SupervisorGroup, group_id)
        if (receiver is None or receiver.scheduler_pool_id is None or receiver.cpu_worker_id is None
                or receiver.runtime != "resource-cpu"):
            return None
        worker_id, image_id = receiver.scheduler_pool_id, receiver.image_id
    origin = aliased(SupervisorGroup)
    cursor_time = None
    cursor_id = None
    while True:
        with Session(engine) as session:
            now = session.scalar(select(func.clock_timestamp()))
            query = (
                select(Dispatch.id, Dispatch.created_at)
                .join(origin, origin.id == Dispatch.group_id)
                .where(
                    Dispatch.worker_id == worker_id,
                    Dispatch.state.in_(("pending", "claimed")),
                    or_(Dispatch.state == "pending", Dispatch.owner_expires_at <= now),
                    Dispatch.id.not_in(exclude),
                    origin.scheduler_pool_id == worker_id,
                    origin.cpu_worker_id == worker_id,
                    origin.runtime == "resource-cpu",
                    origin.image_id == image_id,
                )
                .order_by(Dispatch.created_at, Dispatch.id)
                .limit(DISCOVERY_BATCH_SIZE)
            )
            if cursor_time is not None:
                query = query.where(or_(
                    Dispatch.created_at > cursor_time,
                    and_(Dispatch.created_at == cursor_time, Dispatch.id > cursor_id),
                ))
            candidates = session.execute(query).all()
        if not candidates:
            return None
        cursor_time, cursor_id = candidates[-1][1], candidates[-1][0]
        for dispatch_id, _ in candidates:
            with Session(engine) as session, session.begin():
                probe = session.get(Dispatch, dispatch_id)
                if probe is None:
                    continue
                job = session.get(Job, probe.job_id, with_for_update=True, populate_existing=True)
                item = session.get(SupervisedJob, probe.job_id, with_for_update=True, populate_existing=True)
                row = session.get(Dispatch, dispatch_id, with_for_update=True, populate_existing=True)
                reservation = session.get(ResourceReservation, row.reservation_id, with_for_update=True, populate_existing=True)
                source_group = session.get(SupervisorGroup, row.group_id)
                receiver = session.get(SupervisorGroup, group_id)
                now = session.scalar(select(func.clock_timestamp()))
                if row.state not in ("pending", "claimed"):
                    continue
                if (receiver is None or source_group is None
                        or receiver.scheduler_pool_id != row.worker_id or receiver.cpu_worker_id != row.worker_id
                        or receiver.runtime != "resource-cpu" or receiver.image_id != source_group.image_id
                        or source_group.scheduler_pool_id != row.worker_id
                        or source_group.cpu_worker_id != row.worker_id or source_group.runtime != "resource-cpu"):
                    continue
                if (job.state != "queued" or item.group_id != row.group_id
                        or item.launch_id != row.launch_id or item.launch_worker_id != row.worker_id
                        or item.launch_expires_at is None or item.launch_expires_at <= now
                        or reservation.state != "reserved" or reservation.launch_id != row.launch_id
                        or reservation.runtime_state != "pending"):
                    row.state = "abandoned"
                    oplog.stage(session, "dispatch_abandoned", job_id=row.job_id, dispatch_id=row.id,
                                worker_id=row.worker_id, dispatch_epoch=row.epoch, reason="launch_no_longer_current")
                    continue
                if row.state == "claimed" and row.owner_expires_at > now:
                    continue
                row.owner_id = owner_id
                row.agent_id = None
                row.receiver_group_id = group_id
                row.epoch += 1
                row.owner_expires_at = min(item.launch_expires_at, now + timedelta(seconds=max(1, startup_seconds // 2)))
                row.state = "claimed"
                session.flush()
                oplog.stage(session, "dispatch_claimed", job_id=row.job_id, dispatch_id=row.id,
                            worker_id=row.worker_id, launch_id=row.launch_id, dispatch_epoch=row.epoch)
                return {"job_id": row.job_id, "worker_id": row.worker_id, "launch_id": row.launch_id,
                        "group_id": row.group_id, "receiver_group_id": group_id,
                        "launch_count": item.launch_count, "dispatch_id": row.id,
                        "dispatch_owner": owner_id, "dispatch_epoch": row.epoch}
    return None


def authorize(session, job, launch_id, owner_id, epoch, receiver_group_id, now):
    """Validate a dispatch under the already-held job lock before creating an attempt."""
    row = session.scalar(select(Dispatch).where(Dispatch.launch_id == launch_id)
                         .with_for_update().execution_options(populate_existing=True))
    if row is None:
        return None, owner_id is None and epoch is None and receiver_group_id is None
    valid = (row.job_id == job.id and row.state == "claimed" and row.owner_id == owner_id
             and row.epoch == epoch and row.receiver_group_id == receiver_group_id
             and row.owner_expires_at is not None and row.owner_expires_at > now)
    return row, valid


def acknowledged(session, dispatch_id, owner_id, epoch):
    """Return a historical acknowledgement without granting launch authority."""
    row = session.get(Dispatch, dispatch_id, populate_existing=True)
    if (row is None or row.state != "acknowledged" or row.owner_id != owner_id
            or row.epoch != epoch):
        return None
    return {"attempt_id": row.attempt_id, "fencing_token": row.fencing_token}

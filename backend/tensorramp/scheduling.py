"""Pool-scoped arbitration over the existing PostgreSQL launch transaction."""
from collections import Counter, defaultdict
import time
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select, func, or_, text, case
from sqlalchemy.orm import Session

from . import admission, resources
from .models import (Job, LocalCPUPool, ResourceReservation, SchedulingPool, SchedulingPoolMember, SupervisedJob,
                     SupervisorGroup, TenantQuota, WorkerInventory)
from .resource_contracts import ResourceRequirements
from .scheduling_policy import (ORDERINGS, PLACEMENTS, QueueEntry, dominant_score,
                                effective_priority, order_key, protected)

CANDIDATE_BATCH_SIZE = 64


def _policy(*, ordering="fifo", placement="first_fit", aging_seconds=10, starvation_seconds=120, window_seconds=3600, preemption_enabled=False):
    if type(preemption_enabled) is not bool or (preemption_enabled and ordering != "priority"):
        raise ValueError("Cooperative preemption requires strict priority ordering")
    if ordering not in ORDERINGS or placement not in PLACEMENTS:
        raise ValueError("Unknown scheduling policy")
    if (any(type(n) is not int for n in (aging_seconds, starvation_seconds, window_seconds))
            or not 1 <= aging_seconds <= starvation_seconds <= 86400 or not 1 <= window_seconds <= 86400):
        raise ValueError("Invalid scheduling policy interval")
    return dict(ordering=ordering, placement=placement, aging_seconds=aging_seconds, starvation_seconds=starvation_seconds,
                window_seconds=window_seconds, preemption_enabled=preemption_enabled)


def change_policy(session, pool_id, expected_version, **values):
    """Replace the policy of an existing pool if it is still the one the caller saw. Returns (new version, changed names), or None."""
    pool = session.get(SchedulingPool, pool_id, with_for_update=True, populate_existing=True)
    if pool is None:
        raise ValueError("Unknown scheduling pool")
    settings = _policy(**values)
    if settings["preemption_enabled"] and session.get(LocalCPUPool, pool_id) is None:
        raise ValueError("Preemption requires a physical local CPU pool")
    if pool.version != expected_version:
        return None
    changed = {key: (getattr(pool, key), value) for key, value in settings.items() if getattr(pool, key) != value}
    for key, (_, value) in changed.items():
        setattr(pool, key, value)
    if changed:
        pool.version += 1
    session.flush()
    return pool.version, changed


def configure_pool(engine, worker_id, **values):
    """Dedicate one enrolled inventory to a versioned shared scheduling policy."""
    worker_id = str(UUID(worker_id))
    settings = _policy(**values)
    preemption_enabled = settings["preemption_enabled"]
    with Session(engine) as session, session.begin():
        pool = session.get(SchedulingPool, worker_id, with_for_update=True)
        if pool is None:
            inventory = session.get(WorkerInventory, worker_id, with_for_update=True)
            if inventory is None or (inventory.report["classification"] == "physical" and session.get(LocalCPUPool, worker_id) is None):
                raise ValueError("Expected simulated inventory or enrolled local CPU pool")
            membership = session.get(SchedulingPoolMember, worker_id)
            if membership is not None and membership.pool_id != worker_id:
                raise ValueError("Inventory already belongs to another scheduling pool")
            if preemption_enabled and session.get(LocalCPUPool, worker_id) is None:
                raise ValueError("Preemption requires a physical local CPU pool")
            # Concurrent initial configuration is serialized by inventory ownership.
            pool = session.get(SchedulingPool, worker_id, populate_existing=True)
            if pool is None:
                if session.scalar(select(func.count()).select_from(ResourceReservation).where(
                        ResourceReservation.worker_id == worker_id, ResourceReservation.state.in_(resources.ACTIVE))):
                    raise ValueError("Cannot dedicate inventory while reservations are active")
                session.add(SchedulingPool(worker_id=worker_id, version=1, **settings))
                session.flush()
                session.add(SchedulingPoolMember(worker_id=worker_id, pool_id=worker_id))
                return 1
            # Avoid lock inversion with an active scheduler (pool -> inventory).
            if any(getattr(pool, key) != value for key, value in settings.items()):
                raise ValueError("Concurrent initial scheduling configuration; retry update")
            return pool.version
        if preemption_enabled and session.get(LocalCPUPool, worker_id) is None:
            raise ValueError("Preemption requires a physical local CPU pool")
        if any(getattr(pool, key) != value for key, value in settings.items()):
            for key, value in settings.items():
                setattr(pool, key, value)
            pool.version += 1
        return pool.version


def add_simulated_worker(engine, pool_id, worker_id):
    """Dedicate a compatible simulated inventory to an existing simulated pool."""
    pool_id, worker_id = str(UUID(pool_id)), str(UUID(worker_id))
    with engine.connect().execution_options(isolation_level="READ COMMITTED") as connection, \
            Session(bind=connection) as session, session.begin():
        pool = session.get(SchedulingPool, pool_id, with_for_update=True)
        if pool is None:
            raise ValueError("Unknown scheduling pool")
        inventory = session.get(WorkerInventory, worker_id, with_for_update=True, populate_existing=True)
        anchor = session.get(WorkerInventory, pool_id)
        if (inventory is None or anchor.report["classification"] != "simulated"
                or inventory.report["classification"] != "simulated"
                or any(inventory.report[key] != anchor.report[key]
                       for key in ("execution_environment", "architecture"))):
            raise ValueError("Expected compatible simulated inventory")
        membership = session.get(SchedulingPoolMember, worker_id)
        if membership is not None:
            if membership.pool_id != pool_id:
                raise ValueError("Inventory already belongs to another scheduling pool")
            return
        if session.get(SchedulingPool, worker_id) is not None:
            raise ValueError("Inventory is already a scheduling pool")
        if session.scalar(select(func.count()).select_from(ResourceReservation).where(
                ResourceReservation.worker_id == worker_id, ResourceReservation.state.in_(resources.ACTIVE))):
            raise ValueError("Cannot dedicate inventory while reservations are active")
        session.add(SchedulingPoolMember(worker_id=worker_id, pool_id=pool_id))


def _age_us(item, now):
    wait = max(timedelta(0), now - item.next_attempt_at)
    return item.queued_age_us + (wait.days * 86400 + wait.seconds) * 1_000_000 + wait.microseconds


def _scores(session, pool, inventories, now):
    """Rolling dominant resource-time, aggregated by PostgreSQL."""
    start = now - timedelta(seconds=pool.window_seconds)
    interval = func.greatest(
        0,
        func.floor(func.extract(
            "epoch",
            func.least(func.coalesce(ResourceReservation.released_at, now), now)
            - func.greatest(ResourceReservation.reserved_at, start),
        ) * 1_000_000),
    )
    elapsed = interval + case((ResourceReservation.state.in_(resources.ACTIVE), 1_000_000), else_=0)
    rows = session.execute(
        select(
            ResourceReservation.tenant_id,
            func.sum(ResourceReservation.cpu_millicores * elapsed),
            func.sum(ResourceReservation.ram_bytes * elapsed),
            func.sum(case((ResourceReservation.device_id.is_not(None), elapsed), else_=0)),
            func.sum(ResourceReservation.vram_bytes * elapsed),
        )
        .where(
            ResourceReservation.worker_id.in_([inventory.worker_id for inventory in inventories]),
            ResourceReservation.reserved_at <= now,
            or_(ResourceReservation.released_at.is_(None), ResourceReservation.released_at > start),
        )
        .group_by(ResourceReservation.tenant_id)
    ).all()
    capacities = (sum(i.report["cpu_millicores"] for i in inventories),
                  sum(i.report["ram_bytes"] for i in inventories),
                  sum(len(i.report["devices"]) for i in inventories),
                  sum(d["allocatable_vram_bytes"] for i in inventories for d in i.report["devices"]))
    tenants = [tenant for tenant, *_ in rows if tenant is not None]
    weights = dict(session.execute(select(TenantQuota.id, TenantQuota.weight).where(
        TenantQuota.id.in_(tenants))).all()) if tenants else {}
    return {
        tenant: dominant_score([int(value) for value in values], capacities, weights.get(tenant, 1)) / 1_000_000
        for tenant, *values in rows
    }


def _request(job, item, group):
    if group.runtime == "resource-cpu":
        if item.cpu_request is not None and resources.requirements(job) is None:
            return ResourceRequirements.model_validate(item.cpu_request)
        return resources.requirements(job)
    return resources.requirements(job)


def reserve_next(engine, group_id, startup_seconds=30, *, poll_seconds=5, timings=None, durable_dispatch=False):
    """Rank all recently polling groups, reserve only for the winning group's caller.

    A peer's poll lease bounds how long an abandoned supervisor can block order.
    Selection never dispatches a worker from another supervisor's directories.
    """
    from .local_supervision import _active_counts_in_session, _active_in_session, _reserve_in_session
    if type(startup_seconds) is not int or not 1 <= startup_seconds <= 300 or type(poll_seconds) is not int or not 1 <= poll_seconds <= 181:
        raise ValueError("Invalid scheduling timeout")
    with engine.connect().execution_options(isolation_level="READ COMMITTED") as connection, \
            Session(bind=connection) as session, session.begin():
        session.execute(text("SET LOCAL lock_timeout = '5s'"))
        session.execute(text("SET LOCAL statement_timeout = '10s'"))
        group = session.get(SupervisorGroup, group_id)
        if group is None or group.scheduler_pool_id is None:
            raise ValueError("Expected an explicitly policy-bound group")
        lock_start = time.perf_counter_ns()
        pool = session.get(SchedulingPool, group.scheduler_pool_id, with_for_update=True, populate_existing=True)
        evaluation_start = time.perf_counter_ns()
        if timings is not None:
            timings["pool_lock_us"] = (evaluation_start - lock_start) / 1000
        group = session.get(SupervisorGroup, group_id, with_for_update=True, populate_existing=True)
        now = session.scalar(select(func.clock_timestamp()))
        if _active_in_session(session, group_id, now) >= group.concurrency:
            group.scheduler_poll_until = None
            if timings is not None:
                timings["evaluation_us"] = (time.perf_counter_ns() - evaluation_start) / 1000
            return None
        group.scheduler_poll_until = now + timedelta(seconds=poll_seconds)
        session.flush()
        from .preemption import pending_pool, propose
        if pool.preemption_enabled and pending_pool(session, pool.worker_id):
            return None
        inventories = list(session.scalars(select(WorkerInventory).join(
            SchedulingPoolMember, SchedulingPoolMember.worker_id == WorkerInventory.worker_id
        ).where(SchedulingPoolMember.pool_id == pool.worker_id).order_by(WorkerInventory.worker_id)
            .execution_options(populate_existing=True)))
        anchor = next(inventory for inventory in inventories if inventory.worker_id == pool.worker_id)
        inventories = [inventory for inventory in inventories if inventory.worker_id == pool.worker_id or (
            inventory.report["classification"] == "simulated"
            and all(inventory.report[key] == anchor.report[key] for key in ("execution_environment", "architecture")))]
        active = list(session.scalars(select(ResourceReservation).where(
            ResourceReservation.worker_id.in_([inventory.worker_id for inventory in inventories]),
            ResourceReservation.state.in_(resources.ACTIVE))))
        active_by_worker = defaultdict(list)
        for reservation in active:
            active_by_worker[reservation.worker_id].append(reservation)
        peers = list(session.scalars(select(SupervisorGroup).where(
            SupervisorGroup.scheduler_pool_id == pool.worker_id, SupervisorGroup.scheduler_poll_until > now)))
        counts = _active_counts_in_session(session, [peer.id for peer in peers], now)
        groups = {peer.id: peer for peer in peers if counts.get(peer.id, 0) < peer.concurrency}
        scores = _scores(session, pool, inventories, now) if pool.ordering == "fair_share" else {}
        physical = anchor.report["classification"] == "physical"
        static_reports = {inventory.worker_id: {**inventory.report, "devices": [
            {**device, "availability": "available"} for device in inventory.report["devices"]]}
            for inventory in inventories}
        devices = {device["id"]: device for report in static_reports.values() for device in report["devices"]}
        blocked_counts = Counter()
        best_fit = None
        best_protected_busy = None
        best_local_candidate = None
        best_rejected = None
        compatibility_demand = defaultdict(int)
        preemption_candidates = []
        cursor = ""
        candidate_pages = candidate_rows = 0
        while True:
            page = session.execute(
                select(Job, SupervisedJob)
                .join(SupervisedJob, Job.id == SupervisedJob.job_id)
                .where(
                    SupervisedJob.group_id.in_(groups),
                    SupervisedJob.job_id > cursor,
                    Job.state == "queued",
                )
                .order_by(SupervisedJob.job_id)
                .limit(CANDIDATE_BATCH_SIZE)
            ).all()
            if not page:
                break
            candidate_pages += 1
            candidate_rows += len(page)
            cursor = page[-1][1].job_id
            for job, item in page:
                entry = QueueEntry(job.id, item.tenant_id, item.submitted_at, item.base_priority,
                                   _age_us(item, now), item.deadline_at)
                rank = order_key(entry, pool.ordering, pool.aging_seconds, pool.starvation_seconds, scores)
                request = _request(job, item, groups[item.group_id])
                reason = None
                if item.launch_id is not None:
                    if item.launch_expires_at is None:
                        raise ValueError("Invalid launch reservation")
                    if item.launch_expires_at > now:
                        continue
                if item.next_attempt_at > now:
                    reason = "retry_backoff" if item.launch_count else "not_yet_eligible"
                elif any(row.job_id == job.id for row in active):
                    reason = "awaiting_reclaim"
                elif item.launch_count - item.preemptions_completed >= job.max_attempts:
                    # Route exhaustion through the existing lifecycle, only for our group.
                    if item.group_id == group_id:
                        return _reserve_in_session(session, job.id, group_id, startup_seconds, pool_id=pool.worker_id)
                    continue
                elif request is None or (physical and bool(request.gpu_count) != resources._physical_gpus(anchor)) or not any(
                        resources.available_devices(report, request, []) for report in static_reports.values()):
                    reason = "incompatible_inventory"
                elif not any(resources._fresh(inventory, now, physical)
                             and resources.available_devices(inventory.report, request, [])
                             for inventory in inventories):
                    reason = "inventory_unavailable"
                else:
                    reason, _ = admission.check(session, item.tenant_id, request, item.estimated_cost_microusd, lock=False)
                if reason:
                    blocked_counts[reason] += 1
                    if item.group_id == group_id and (best_rejected is None or rank < best_rejected[0]):
                        best_rejected = (rank, job.id, reason)
                    continue
                fits = any(resources._fresh(inventory, now, physical) and
                           resources.available_devices(inventory.report, request, active_by_worker[inventory.worker_id])
                           for inventory in inventories)
                if item.group_id == group_id and (best_local_candidate is None or rank < best_local_candidate[0]):
                    best_local_candidate = (rank, job.id)
                if request.gpu_count:
                    for device in devices.values():
                        if resources._compatible(device, request):
                            compatibility_demand[device["id"]] += 1
                candidate = (rank, entry, item, request, fits)
                if pool.preemption_enabled:
                    preemption_candidates.append(candidate)
                if fits and (best_fit is None or rank < best_fit[0]):
                    best_fit = candidate
                elif (not fits and protected(entry, pool.ordering, pool.starvation_seconds)
                      and (best_protected_busy is None or rank < best_protected_busy[0])):
                    best_protected_busy = candidate
        winner = None
        drain = False
        if pool.preemption_enabled:
            for rank, entry, item, request, fits in sorted(preemption_candidates, key=lambda candidate: candidate[0]):
                if fits:
                    winner = (entry, item, request)
                    break
                if (item.group_id == group_id
                        and propose(session, pool, entry.job_id, group_id, request, active) is not None):
                    return None
                if protected(entry, pool.ordering, pool.starvation_seconds):
                    # Hard-fit and quota-eligible old job: stop backfilling the pool until it fits.
                    drain = True
                    break
        elif best_fit is not None and (
                best_protected_busy is None or best_fit[0] < best_protected_busy[0]):
            _, entry, item, request, _ = best_fit
            winner = (entry, item, request)
        elif best_protected_busy is not None:
            drain = True
        if timings is not None:
            timings["evaluation_us"] = (time.perf_counter_ns() - evaluation_start) / 1000
            timings["candidate_pages"] = candidate_pages
            timings["candidate_rows"] = candidate_rows
        if winner is not None and winner[1].group_id == group_id:
            entry, item, request = winner
            selection = dict(ordering=pool.ordering, placement=pool.placement, policy_version=pool.version,
                effective_priority=effective_priority(entry, pool.aging_seconds) if pool.ordering in ("aging", "fair_share") else entry.priority,
                wait_us=entry.wait_us, fair_share_score=scores.get(entry.tenant_id, 0),
                protected=protected(entry, pool.ordering, pool.starvation_seconds), blocked_reasons=dict(blocked_counts))
            admission_start = time.perf_counter_ns()
            launch = _reserve_in_session(session, entry.job_id, group_id, startup_seconds, pool_id=pool.worker_id,
                placement=pool.placement, compatibility_demand={
                    device_id: demand - int(request.gpu_count and resources._compatible(
                        devices[device_id], request))
                    for device_id, demand in compatibility_demand.items()
                }, selection=selection, durable_dispatch=durable_dispatch)
            if timings is not None:
                timings["admission_us"] = (time.perf_counter_ns() - admission_start) / 1000
            return launch
        local_rejection = best_rejected
        if best_local_candidate is not None:
            candidate_rejection = (best_local_candidate[0], best_local_candidate[1],
                                   "starvation_drain" if drain else "priority_wait")
            if local_rejection is None or candidate_rejection[0] < local_rejection[0]:
                local_rejection = candidate_rejection
        if local_rejection is not None:
            _, jid, reason = local_rejection
            job = session.get(Job, jid, with_for_update=True, populate_existing=True)
            item = session.get(SupervisedJob, jid, with_for_update=True, populate_existing=True)
            if job.state == "queued" and item.launch_id is None:
                admission.rejected(session, item, reason, policy_version=pool.version)
        return None

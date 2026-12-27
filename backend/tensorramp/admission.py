"""Local trusted-operator tenant policies and exact estimated-cost accounting."""
from uuid import UUID
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert

from . import oplog
from .models import TenantQuota, ResourceReservation, SchedulingEvent


def configure_tenant(session, tenant_id, *, max_jobs, max_cpu_millicores, max_ram_bytes,
                     max_gpus, max_vram_bytes, budget_microusd=0, weight=1):
    tenant_id = str(UUID(tenant_id))
    limits = dict(max_jobs=max_jobs, max_cpu_millicores=max_cpu_millicores, max_ram_bytes=max_ram_bytes,
                  max_gpus=max_gpus, max_vram_bytes=max_vram_bytes, budget_microusd=budget_microusd, weight=weight)
    if (any(type(v) is not int or not 0 <= v <= 2**63 - 1 for v in limits.values())
            or not 1 <= max_jobs <= 2**31 - 1 or max_gpus > 2**31 - 1 or not 1 <= weight <= 100):
        raise ValueError("Invalid tenant quota")
    session.execute(insert(TenantQuota).values(id=tenant_id, **limits).on_conflict_do_nothing())
    row = session.get(TenantQuota, tenant_id, with_for_update=True, populate_existing=True)
    if any(getattr(row, k) != v for k, v in limits.items()):
        raise ValueError("Conflicting tenant quota configuration")
    return tenant_id


def usage(session, tenant_id):
    """Ledger totals computed from durable reservations, including quarantined capacity."""
    active = ResourceReservation.state != "released"
    def total(column):
        return func.coalesce(func.sum(column).filter(active), 0)
    values = session.execute(select(func.count().filter(active), total(ResourceReservation.cpu_millicores),
        total(ResourceReservation.ram_bytes), func.count(ResourceReservation.device_id).filter(active),
        total(ResourceReservation.vram_bytes), total(ResourceReservation.estimated_cost_microusd),
        func.coalesce(func.sum(ResourceReservation.committed_cost_microusd), 0))
        .where(ResourceReservation.tenant_id == tenant_id)).one()
    keys = ("jobs", "cpu_millicores", "ram_bytes", "gpus", "vram_bytes", "reserved_microusd", "committed_estimate_microusd")
    result = dict(zip(keys, map(int, values)))
    tenant = session.get(TenantQuota, tenant_id)
    if tenant is None:
        raise ValueError("Unknown tenant quota")
    result["remaining_authorized_microusd"] = (tenant.budget_microusd - result["reserved_microusd"]
        - result["committed_estimate_microusd"])
    result["actual_billed_microusd"] = None
    return result


def check(session, tenant_id, request, estimate, *, lock=True):
    """Caller retains the tenant lock until resource admission commits."""
    if tenant_id is None:
        return None, None
    tenant = session.get(TenantQuota, tenant_id, with_for_update=lock, populate_existing=True)
    if tenant is None:
        raise ValueError("Unknown tenant quota")
    current = usage(session, tenant_id)
    for key, amount, maximum in (("jobs", 1, tenant.max_jobs), ("cpu_millicores", request.cpu_millicores, tenant.max_cpu_millicores),
            ("ram_bytes", request.ram_bytes, tenant.max_ram_bytes), ("gpus", request.gpu_count, tenant.max_gpus),
            ("vram_bytes", request.min_vram_bytes, tenant.max_vram_bytes)):
        if current[key] + amount > maximum:
            return "quota_" + key, current
    remaining = current["remaining_authorized_microusd"]
    if estimate > remaining:
        return "estimated_budget", current
    return None, current


def event(session, job_id, kind, reservation=None, **details):
    if reservation is not None:
        details.update(launch_id=reservation.launch_id, worker_id=reservation.worker_id,
                       fencing_token=reservation.fencing_token, tenant_id=reservation.tenant_id)
    session.add(SchedulingEvent(job_id=job_id, kind=kind,
        reservation_id=reservation.id if reservation else None, details=details))
    oplog.stage(session, kind, job_id=job_id, reservation_id=reservation.id if reservation else None,
                **{name: details[name] for name in oplog.FIELDS + ("fencing_token",)
                   if name in details and name not in ("job_id", "reservation_id")})


def transition(session, job_id, kind, reservation, **details):
    """Audit an attempt change. Jobs without a reservation have no scheduling event, only the log record."""
    if reservation is not None:
        event(session, job_id, kind, reservation, **details)
    else:
        oplog.stage(session, kind, job_id=job_id, **details)


def rejected(session, item, reason, **details):
    # Suppress repetitive polling events; record changes in rejection reason.
    if item.last_admission_reason != reason:
        event(session, item.job_id, "admission_rejected", reason=reason, **details)
        item.last_admission_reason = reason

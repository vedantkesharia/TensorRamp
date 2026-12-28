"""What an administrator may change about the platform: tenants, quotas, budgets, targets, scheduling policies, remote workers.

A quota is a limit on what a tenant may use. It creates no capacity, approves no hardware and skips no check of the scheduler: a job
still needs an approved worker that has room. Every change names the version it was based on, so that two people cannot overwrite each
other, and leaves one audit record per changed value.
"""
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import defer

from . import admission, scheduling, worker_identity
from .console_auth import Refused, audit
from .models import TenantQuota, WorkerIdentity

LIMITS = ("max_jobs", "max_cpu_millicores", "max_ram_bytes", "max_gpus", "max_vram_bytes", "budget_microusd", "weight")
CHANGED = "Somebody changed this at the same time. Look at the new values and try again."


def _name(session, name, tenant_id=None):
    name = " ".join(name.split())
    if not name or not name.isprintable():
        raise Refused(422, "invalid_name", "A tenant needs a readable name")
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('console-tenant-names', 0))"))
    if session.scalar(select(TenantQuota.id).where(TenantQuota.name == name, TenantQuota.id != (tenant_id or ""))):
        raise Refused(409, "name_taken", "Another tenant has this name")
    return name


def create_tenant(session, identity, name, limits):
    name, tenant_id = _name(session, name), str(uuid4())
    admission.configure_tenant(session, tenant_id, **limits)
    session.get(TenantQuota, tenant_id).name = name
    audit(session, identity.account_id, "tenant_created", target=tenant_id, tenant=tenant_id)
    session.flush()
    return {"tenant_id": tenant_id, "version": 1, "notes": _notes(session, tenant_id)}


def change_tenant(session, identity, tenant_id, expected_version, name, limits):
    """New limits count from the next admission on. A job that already runs is never stopped by a smaller quota."""
    row = session.get(TenantQuota, tenant_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise Refused(404, "not_found", "Tenant not found")
    if row.version != expected_version:
        raise Refused(409, "changed_meanwhile", CHANGED)
    wanted = {**limits, "name": _name(session, name, tenant_id)}
    changes = {key: (getattr(row, key), value) for key, value in wanted.items() if getattr(row, key) != value}
    for key, (old, new) in changes.items():
        setattr(row, key, new)
        audit(session, identity.account_id, "tenant_changed", target=tenant_id, tenant=tenant_id,
              reason="name" if key == "name" else f"{key} {old} to {new}"[:64])
    if changes:
        row.version += 1
    session.flush()
    return {"tenant_id": tenant_id, "version": row.version, "notes": _notes(session, tenant_id)}


def _notes(session, tenant_id):
    row, used = session.get(TenantQuota, tenant_id), admission.usage(session, tenant_id)
    notes = []
    if any(used[key] > limit for key, limit in (("jobs", row.max_jobs), ("cpu_millicores", row.max_cpu_millicores), ("ram_bytes", row.max_ram_bytes),
                                               ("gpus", row.max_gpus), ("vram_bytes", row.max_vram_bytes))):
        notes.append("Running jobs use more than the new limit. They continue; new ones wait until there is room again.")
    if row.max_gpus and not row.max_vram_bytes:
        notes.append("GPU jobs need GPU memory in the quota as well.")
    if row.max_gpus:
        notes.append("The GPU quota is only a limit. GPU jobs also need an approved device with a current driver report, and an approved image.")
    return notes


def change_policy(session, identity, pool_id, expected_version, settings):
    try:
        done = scheduling.change_policy(session, pool_id, expected_version, **settings)
    except ValueError as error:
        if str(error).startswith("Unknown"):
            raise Refused(404, "not_found", "Scheduling pool not found") from None
        raise Refused(422, "invalid_policy", str(error)) from None
    if done is None:
        raise Refused(409, "changed_meanwhile", CHANGED)
    version, changed = done
    for key, (old, new) in changed.items():
        audit(session, identity.account_id, "policy_changed", target=pool_id, reason=f"{key} {old} to {new}"[:64])
    return {"pool_id": pool_id, "version": version}


def revoke_worker(session, identity, agent_id):
    """Ends the certificates and the credential of a remote worker at once. Its capacity returns only as the recovery rules allow."""
    row = session.get(WorkerIdentity, agent_id, options=[defer(WorkerIdentity.invitation_hash)])
    if row is None:
        raise Refused(404, "not_found", "Remote worker not found")
    changed = row.revoked_at is None
    if changed:
        worker_identity.revoke(session, agent_id)
        audit(session, identity.account_id, "worker_revoked", target=agent_id)
    return {"agent_id": agent_id, "changed": changed}

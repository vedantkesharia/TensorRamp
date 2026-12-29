"""Answers two questions from the real state: can this platform run a job now, and why does this job wait?

Reads only. A step is done when the registry proves it, never because somebody clicked it away.
"""
from . import database_roles
from .console_queries import FRESH_SECONDS, all_tenants, now, one, rows, shared

SCHEMA = "0035"  # the migration this version of the console was written for
QUIET_SECONDS = 10  # a scheduler that starts a container asks for work a little later than announced
GUIDE = "sh scripts/tensorramp.sh"

_TARGETS = f"""SELECT t.group_id AS id, t.name, t.image_id, t.workloads, t.checked_at, t.approved_at, t.withdrawn_at, g.concurrency, g.image_id AS group_image,
    p.worker_id AS pool_id, p.ordering, p.placement, p.aging_seconds, p.starvation_seconds, p.window_seconds, p.preemption_enabled, p.version AS policy_version,
    CASE WHEN t.withdrawn_at IS NOT NULL THEN 'withdrawn' WHEN t.approved_at IS NULL THEN 'awaiting_approval' ELSE 'approved' END AS state,
    CAST(i.report->>'cpu_millicores' AS bigint) AS cpu_millicores, CAST(i.report->>'ram_bytes' AS bigint) AS ram_bytes, i.reported_at,
    coalesce(i.report->>'health' = 'healthy' AND i.reported_at > now() - interval '{FRESH_SECONDS} seconds', false) AS worker_current,
    coalesce(g.scheduler_poll_until > now() - interval '{QUIET_SECONDS} seconds', false) AS polling, c.detected_cpu_millicores, c.detected_ram_bytes,
    (SELECT count(*) FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE s.group_id = g.id AND j.state = 'running' AND j.lease_expires_at > now()) AS running,
    (SELECT count(*) FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE s.group_id = g.id AND j.state = 'queued') AS queued,
    coalesce(h.cpu, 0) AS reserved_cpu_millicores, coalesce(h.ram, 0) AS reserved_ram_bytes, coalesce(h.quarantined, 0) AS quarantined
  FROM submission_targets t JOIN supervisor_groups g ON g.id = t.group_id LEFT JOIN scheduling_pools p ON p.worker_id = g.scheduler_pool_id
  LEFT JOIN worker_inventories i ON i.worker_id = g.scheduler_pool_id LEFT JOIN local_cpu_pools c ON c.worker_id = g.scheduler_pool_id
  LEFT JOIN LATERAL (SELECT sum(r.cpu_millicores) AS cpu, sum(r.ram_bytes) AS ram, count(*) FILTER (WHERE r.runtime_state = 'quarantined') AS quarantined
    FROM resource_reservations r WHERE r.worker_id = g.scheduler_pool_id AND r.state <> 'released') h ON true"""


def targets(connection):
    """All execution targets with their approval, their service and what of their capacity is taken by any tenant."""
    with all_tenants(connection):
        found = rows(connection, f"SELECT * FROM ({_TARGETS}) q ORDER BY (state = 'withdrawn'), name, id LIMIT 200")
    for row in found:
        row.update({key: int(row[key]) for key in ("reserved_cpu_millicores", "reserved_ram_bytes")}, workloads=sorted(row["workloads"]),
                   service="running" if row["worker_current"] and (row["polling"] or row["running"]) else "stopped",
                   image=row["image_id"].removeprefix("sha256:")[:12], image_changed=row.pop("group_image") != row.pop("image_id"))
    return found


def agents(connection):
    """Remote workers with their own certificates. Local workers have no such identity."""
    return rows(connection, """SELECT i.agent_id AS id, CASE WHEN i.revoked_at IS NOT NULL THEN 'revoked' WHEN i.confirmed_at IS NOT NULL THEN 'active'
            WHEN i.invitation_expires_at > now() THEN 'invited' ELSE 'invitation_expired' END AS state, a.heartbeat_at, i.revoked_at,
        (SELECT count(*) FROM worker_certificates c WHERE c.agent_id = i.agent_id AND c.generation = i.generation AND c.revoked_at IS NULL AND c.not_after > now()) AS certificates,
        (SELECT p.worker_id FROM local_cpu_pools p WHERE p.agent_id = i.agent_id) AS worker_id
      FROM worker_identities i JOIN worker_agents a ON a.id = i.agent_id ORDER BY i.revoked_at IS NOT NULL, a.created_at DESC LIMIT 200""")


def _step(key, title, state, detail, *, required=True, command=None, href=None):
    return {"key": key, "title": title, "state": state, "detail": detail, "required": required, "command": command, "href": href}


def readiness(connection, services, restricted, environment="development"):
    """`services` is the answer of the service probe, `restricted` says whether every database connection has a limited role."""
    guide = GUIDE + (f" --environment {environment}" if environment in ("acceptance", "demo", "restored") else "")
    steps, up = [], {item["name"]: item["status"] == "up" for item in services["services"]}
    revision = one(connection, "SELECT version_num FROM alembic_version")
    steps.append(_step("schema", "Database schema", "done" if revision == SCHEMA else "needed",
                       f"Revision {revision}, as this version expects." if revision == SCHEMA else f"Revision {revision}, but this version needs {SCHEMA}.",
                       command=None if revision == SCHEMA else f"{guide} setup"))
    steps.append(_step("roles", "Restricted database access", "done" if restricted else "attention",
                       "Reading, signing in and changing use three separate accounts with limited rights." if restricted else
                       "The console uses the owner account of the database. It works, but a fault here could reach everything.",
                       required=False, command=None if restricted else f"{guide} setup"))
    tenants = one(connection, "SELECT count(*) FROM tenant_quotas")
    steps.append(_step("tenant", "A tenant with a quota", "done" if tenants else "needed", f"{tenants} configured." if tenants else
                       "Every job belongs to a tenant, whose quota limits how much may run at once.", href="/console/management"))
    stores = one(connection, "SELECT count(*) FROM local_cpu_pools")
    known = targets(connection)
    open_, approved = [row for row in known if row["state"] == "awaiting_approval"], [row for row in known if row["state"] == "approved"]
    current = [row for row in known if row["worker_current"]]
    steps.append(_step("worker", "A worker on this machine", "done" if current else "needed",
                       f"{len(current)} with a current health report." if current else
                       "A worker was set up, but its service does not run." if known or stores else "No capacity of this machine is offered yet.",
                       command=None if current else f"{guide} worker --name \"Local CPU\" --cpu 2 --memory-gib 2"))
    steps.append(_step("target", "An approved execution target", "done" if approved else "needed", f"{', '.join(row['name'] for row in approved[:3])}." if approved else
                       f"\"{open_[0]['name']}\" was checked and waits for your approval." if open_ else "It appears after a worker was set up on this machine.",
                       href="/console/management?view=targets" if known else None))
    ready = [row for row in approved if row["service"] == "running"]
    steps.append(_step("scheduler", "A scheduler that asks for work", "done" if ready else "needed",
                       f"{', '.join(row['name'] for row in ready[:3])} can start jobs now." if ready else
                       "No approved target has a running service. Submitted jobs would wait." if approved else "It runs together with the worker.",
                       command=f"{guide} start" if approved and not ready else None))
    waiting = {}
    for kind, state, count, *_ in shared(connection, "outbox"):
        waiting[state] = waiting.get(state, 0) + count
    undelivered, dead = waiting.get("pending", 0) + waiting.get("leased", 0), waiting.get("dead", 0)
    steps.append(_step("tracking", "Delivery to MLflow", "attention" if dead or not up.get("MLflow") else "done",
                       (f"{dead} results could not be delivered after all attempts. " if dead else "") +
                       (("MLflow is running. " if up.get("MLflow") else "MLflow is stopped; jobs run without it. ")
                        + (f"{undelivered} results wait." if undelivered else "No result waits.")),
                       required=False, command=None if up.get("MLflow") else f"{guide} start", href="/console/observability"))
    monitoring = [name for name in ("Prometheus", "Metrics exporter", "Grafana") if not up.get(name)]
    steps.append(_step("monitoring", "Metrics and alerts", "attention" if monitoring else "done",
                       f"Not available: {', '.join(monitoring)}. Jobs run without monitoring." if monitoring else "Prometheus, the exporter and Grafana answer.",
                       required=False, command=f"{guide} start" if monitoring else None, href="/console/observability"))
    jobs = one(connection, "SELECT count(*) FROM job_submissions")
    steps.append(_step("first_job", "A first job", "done" if jobs else "needed", f"{jobs} submitted in this console." if jobs else
                       "A small generated workload shows the whole path in about a minute.", required=False, href="/console/jobs/new"))
    missing = [row for row in steps if row["required"] and row["state"] != "done"]
    return {"as_of": now(connection), "accepts_jobs": not missing, "missing": len(missing), "steps": steps}


# Why a job waits ------------------------------------------------------------------------------------------------------

_REASONS = {
    "quota_jobs": ("The tenant runs as many jobs as it may", "It starts when another job of this tenant ends, or when an administrator raises the limit."),
    "quota_cpu_millicores": ("The tenant's processor quota is used up", "It starts when running jobs of this tenant end, or when an administrator raises the quota."),
    "quota_ram_bytes": ("The tenant's memory quota is used up", "It starts when running jobs of this tenant end, or when an administrator raises the quota."),
    "quota_gpus": ("The tenant's GPU quota is used up", "It starts when a GPU of this tenant is free again, or when an administrator raises the quota."),
    "quota_vram_bytes": ("The tenant's GPU memory quota is used up", "It starts when a GPU of this tenant is free again, or when an administrator raises the quota."),
    "estimated_budget": ("The tenant's budget does not cover the estimate", "An administrator can raise the budget."),
    "no_compatible_capacity": ("No worker is large enough", "No connected worker has what this job asks for, even when it is idle."),
    "compatible_capacity_busy": ("The worker is busy", "It starts when enough processor time and memory are free on the target."),
    "awaiting_reclaim": ("The last container is still being removed", "Capacity is given out again only when the old container is proven to be gone."),
    "incompatible_inventory": ("The worker does not fit this job", "Its hardware or image does not match what the job needs."),
    "starvation_drain": ("An older job goes first", "The scheduler keeps room for a job that has waited too long."),
    "priority_wait": ("Jobs with a higher priority go first", "It starts when they no longer need the capacity."),
}


def waiting(connection, job_id):
    """Why a queued job has not started, with the numbers behind it. None if it is not waiting for the scheduler."""
    found = rows(connection, """SELECT j.state, s.tenant_id, s.group_id, s.next_attempt_at, s.eligible_at, s.last_admission_reason, s.launch_expires_at > now() AS launching,
        s.next_attempt_at > now() AS later, j.execution_failures, coalesce(s.cpu_request, j.specification->'resources') AS request
        FROM training_jobs j JOIN supervised_jobs s ON s.job_id = j.id WHERE j.id = :id""", id=job_id)
    if not found or found[0]["state"] != "queued":
        return None
    row, reason = found[0], found[0]["last_admission_reason"]
    with all_tenants(connection):
        group = rows(connection, f"""SELECT coalesce(g.scheduler_poll_until > now() - interval '{QUIET_SECONDS} seconds', false) AS polling, i.report->>'health' = 'healthy'
              AND i.reported_at > now() - interval '{FRESH_SECONDS} seconds' AS usable, CAST(i.report->>'cpu_millicores' AS bigint) AS cpu, CAST(i.report->>'ram_bytes' AS bigint) AS ram,
              (SELECT count(*) FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE s.group_id = g.id AND j.state = 'running' AND j.lease_expires_at > now()) AS running,
              coalesce((SELECT sum(r.cpu_millicores) FROM resource_reservations r WHERE r.worker_id = i.worker_id AND r.state <> 'released'), 0) AS held_cpu,
              coalesce((SELECT sum(r.ram_bytes) FROM resource_reservations r WHERE r.worker_id = i.worker_id AND r.state <> 'released'), 0) AS held_ram
            FROM supervisor_groups g LEFT JOIN worker_inventories i ON i.worker_id = coalesce(g.scheduler_pool_id, g.cpu_worker_id) WHERE g.id = :id""", id=row["group_id"])
    group = group[0] if group else None
    if row["launching"]:
        code, title, detail = "starting", "It is starting", "Capacity is reserved and the container is being created."
    elif group is None or not (group["polling"] or group["running"]):
        code, title, detail = "no_scheduler", "No scheduler asks for work on its target", "The service of this target is not running. The job stays in the queue and starts when the service does."
    elif row["later"]:
        code, title = "retry_backoff" if row["execution_failures"] else "not_yet_eligible", "It waits before the next attempt" if row["execution_failures"] else "Its start time has not come"
        detail = "The pause after a failed attempt grows with every failure." if row["execution_failures"] else "The job may not start before this time."
    elif group["usable"] is not True:
        code, title, detail = "inventory_unavailable", "The worker has no current health report", "Nothing starts on a worker that has been silent or unhealthy for two minutes."
    elif reason in _REASONS:
        code, (title, detail) = reason, _REASONS[reason]
    else:
        code, title, detail = "next_round", "It waits for the next scheduler round", "The scheduler looks at the queue several times per second."
    request, fit = row["request"] or {}, []
    quota = rows(connection, """SELECT t.max_jobs, t.max_cpu_millicores, t.max_ram_bytes, count(r.id) AS jobs, coalesce(sum(r.cpu_millicores), 0) AS cpu, coalesce(sum(r.ram_bytes), 0) AS ram
        FROM tenant_quotas t LEFT JOIN resource_reservations r ON r.tenant_id = t.id AND r.state <> 'released' WHERE t.id = :id GROUP BY 1, 2, 3""", id=row["tenant_id"])
    if quota:
        limits = quota[0]
        fit.append({"resource": "jobs", "requested": 1, "quota": limits["max_jobs"], "quota_used": limits["jobs"], "capacity": None, "capacity_reserved": None})
        for name, key, short in (("cpu_millicores", "cpu_millicores", "cpu"), ("ram_bytes", "ram_bytes", "ram")):
            if request.get(key):
                fit.append({"resource": name, "requested": request[key], "quota": limits["max_" + key], "quota_used": int(limits[short]),
                            "capacity": group and group[short], "capacity_reserved": group and int(group["held_" + short])})
    return {"code": code, "title": title, "detail": detail, "until": row["next_attempt_at"] if row["later"] else None, "fit": fit}

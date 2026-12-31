"""Bounded read queries for the console. Every function takes an open read-only connection and changes nothing."""
import base64
import binascii
import hashlib
import json
import re
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import text

from .exporter import FRESH_SECONDS, PARAMETERS, QUERIES, STALE_SECONDS

COUNT_LIMIT = 100_000
JOB_ROWS = 200       # rows per section of a job page
RECOVERY_ROWS = 40   # attempts and checkpoints per job in the recovery list
ACTIVITY_DAYS = 14

# Free-form JSON may hold local paths, model output or identifiers of a machine. None of it belongs in a browser.
_HIDDEN = {"uri", "path", "report_path", "store", "staging", "logs", "socket", "daemon_id", "container_id", "launch_id", "uuid",
           "prediction", "examples", "ids", "indices", "arguments", "command", "environment_variables", "idempotency_key",
           "secret", "secret_hash", "token", "password", "credential", "certificate", "from_group", "to_group", "group_id", "driver"}
_PRIVATE = re.compile(r"(file:|[a-z0-9+]+://[^/\s]*@|(^|[\s=:'\"])(/[\w .-]+){2,}|[A-Za-z]:\\|BEGIN [A-Z ]*PRIVATE KEY)")
_GPU = re.compile(r"GPU-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def public(value):
    """A copy without hidden keys and without strings that look like a local path or a secret. GPUs get their short label."""
    if isinstance(value, dict):
        return {key: public(item) for key, item in value.items() if key not in _HIDDEN}
    if isinstance(value, (list, tuple)):
        return [public(item) for item in value]
    if isinstance(value, str) and _PRIVATE.search(value):
        return "[removed]"
    return _GPU.sub(lambda found: gpu_label(found[0]), value) if isinstance(value, str) else value


class BadCursor(ValueError):
    pass


def _encode(row):
    key = row["sort_key"]
    return base64.urlsafe_b64encode(json.dumps([key.isoformat() if isinstance(key, datetime) else key, row["id"]]).encode()).decode()


def _decode(cursor, key_type):
    try:
        key, last = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if key_type == "timestamptz":
            datetime.fromisoformat(key)
        elif type(key) is not int:
            raise ValueError
        if not isinstance(last, (str, int)):
            raise ValueError
        return key, last
    except (ValueError, TypeError, binascii.Error, UnicodeError):
        raise BadCursor("Invalid cursor") from None


def rows(connection, sql, **values):
    return [dict(row) for row in connection.execute(text(sql), values).mappings()]


def one(connection, sql, **values):
    return connection.execute(text(sql), values).scalar()


def page(connection, sql, *, limit, cursor=None, key_type="timestamptz", id_type="varchar", descending=True, **values):
    """Keyset pagination over a query that yields sort_key and id. The order is total, so no row is skipped or repeated."""
    counted = one(connection, f"SELECT count(*) FROM (SELECT 1 FROM ({sql}) q LIMIT {COUNT_LIMIT + 1}) c", **values)
    where, sign, order = "", "<" if descending else ">", "DESC" if descending else "ASC"
    if cursor:
        key, last = _decode(cursor, key_type)
        where = f"WHERE (q.sort_key, q.id) {sign} (CAST(:cursor_key AS {key_type}), CAST(:cursor_id AS {id_type}))"
        values.update(cursor_key=key, cursor_id=str(last))
    found = rows(connection, f"SELECT * FROM ({sql}) q {where} ORDER BY q.sort_key {order}, q.id {order} LIMIT :page_limit",
                 page_limit=limit + 1, **values)
    more = len(found) > limit
    found = found[:limit]
    return {"items": found, "next_cursor": _encode(found[-1]) if more else None,
            "total": min(counted, COUNT_LIMIT), "total_is_minimum": counted > COUNT_LIMIT, "as_of": now(connection)}


def limit_to(connection, tenants):
    """From here to the end of the transaction every job table is a view with the rows of these tenants. See migration 0034."""
    connection.execute(text("SELECT set_config('search_path', 'tensorramp_console, public', true), set_config('tensorramp.tenants', :tenants, true)"),
                       {"tenants": ",".join(tenants)})


@contextmanager
def all_tenants(connection):
    """For sums over shared hardware only: capacity used by others is not free. Never for rows that name a job or tenant."""
    before = one(connection, "SHOW search_path")
    connection.execute(text("SELECT set_config('search_path', 'public', true)"))
    try:
        yield
    finally:
        connection.execute(text("SELECT set_config('search_path', :path, true)"), {"path": before})


def now(connection):
    return one(connection, "SELECT now()")


# Inference records name no job, so the views of migration 0034 do not limit them: they belong to whoever sees the training result. In front
# of a query, these names stand for the visible rows. For an administrator that is every row.
_TRACKED = """WITH inference_benchmarks AS (SELECT b.* FROM inference_benchmarks b WHERE b.training_result_id IN (SELECT id FROM experiment_results)),
    inference_benchmark_cells AS (SELECT c.* FROM inference_benchmark_cells c WHERE c.benchmark_id IN (SELECT id FROM inference_benchmarks)),
    tracking_outbox AS (SELECT o.* FROM tracking_outbox o WHERE o.job_id IS NOT NULL OR o.result_id IN (SELECT id FROM inference_benchmarks)) """


def shared(connection, name):
    """A query of the metrics exporter, so that console and Prometheus never define a state differently."""
    return [tuple(row) for row in connection.exec_driver_sql((_TRACKED if name == "outbox" else "") + QUERIES[name], PARAMETERS)]


# Jobs -----------------------------------------------------------------------------------------------------------------

# An imported result leaves its job in state "queued" for ever, because nothing ever ran it. It is history, not a queue.
_JOB = f"""SELECT j.id, j.created_at, j.created_at AS sort_key, j.state AS stored_state, j.origin,
    CASE WHEN j.origin = 'imported' THEN 'imported' WHEN j.state = 'queued' AND j.origin = 'unscheduled' THEN 'not_scheduled'
         WHEN j.state = 'running' AND (j.lease_expires_at IS NULL OR j.lease_expires_at <= now() - interval '{STALE_SECONDS} seconds') THEN 'stale'
         WHEN j.state = 'running' AND j.lease_expires_at <= now() THEN 'lease_expired' ELSE j.state END AS status,
    j.specification, j.lease_token, j.lease_expires_at, j.max_attempts, j.execution_failures AS failures,
    s.tenant_id, (SELECT n.name FROM tenant_quotas n WHERE n.id = s.tenant_id) AS tenant_name, s.base_priority AS priority, coalesce(s.preemptions_completed, 0) AS preemptions,
    s.eligible_at, s.deadline_at, s.last_admission_reason
  FROM (SELECT t.*, CASE WHEN t.lease_token > 0 OR x.job_id IS NOT NULL THEN 'managed' WHEN r.job_id IS NOT NULL THEN 'imported'
          ELSE 'unscheduled' END AS origin FROM training_jobs t LEFT JOIN supervised_jobs x ON x.job_id = t.id
        LEFT JOIN (SELECT DISTINCT job_id FROM experiment_results) r ON r.job_id = t.id) j LEFT JOIN supervised_jobs s ON s.job_id = j.id"""


def _job(row, attempts=0, checkpointed=None):
    spec = row["specification"] or {}
    config = spec.get("training_config") or {}
    return {**{key: row[key] for key in ("id", "created_at", "origin", "status", "stored_state", "failures", "max_attempts",
                                         "preemptions", "tenant_id", "tenant_name", "priority")},
            "method": spec.get("training_method"), "model": public(spec.get("model_reference")),
            "dataset": public(spec.get("dataset_reference")), "device": config.get("device"),
            "steps_planned": config.get("steps"), "steps_checkpointed": checkpointed, "attempts": attempts}


def _with_progress(connection, found):
    ids = [row["id"] for row in found]
    if not ids:
        return []
    attempts = {row["job_id"]: row["n"] for row in rows(
        connection, "SELECT job_id, count(*) AS n FROM execution_attempts WHERE job_id = ANY(:ids) GROUP BY 1", ids=ids)}
    steps = {row["job_id"]: row["step"] for row in rows(
        connection, "SELECT job_id, max(step) AS step FROM managed_checkpoints WHERE job_id = ANY(:ids) GROUP BY 1", ids=ids)}
    return [_job(row, attempts.get(row["id"], 0), steps.get(row["id"])) for row in found]


def jobs(connection, *, limit, cursor=None, status=None, origin=None, method=None, search=None, tenant=None, oldest_first=False):
    where, values = [], {}
    for name, value in (("q.status", status), ("q.origin", origin), ("q.specification->>'training_method'", method), ("q.tenant_id", tenant)):
        if value:
            key = f"v{len(values)}"
            where.append(f"{name} = :{key}")
            values[key] = value
    if search:
        escaped = re.sub(r"([\\%_])", r"\\\1", search)
        where.append("(q.id LIKE :prefix OR q.specification->>'model_reference' ILIKE :part OR q.specification->>'dataset_reference' ILIKE :part)")
        values.update(prefix=escaped.lower() + "%", part=f"%{escaped}%")
    sql = f"SELECT * FROM ({_JOB}) q" + (" WHERE " + " AND ".join(where) if where else "")
    result = page(connection, sql, limit=limit, cursor=cursor, descending=not oldest_first, **values)
    return {**result, "items": _with_progress(connection, result["items"])}


def jobs_by_id(connection, ids):
    found = {row["id"]: row for row in rows(connection, f"SELECT * FROM ({_JOB}) q WHERE q.id = ANY(:ids)", ids=list(ids))}
    return _with_progress(connection, [found[key] for key in ids if key in found])


EXPLANATIONS = {
    "managed": "Scheduled and executed by TensorRamp. Attempts, leases and checkpoints below come from its own records.",
    "imported": "Run by hand outside TensorRamp; only its validated results were registered. The stored state is 'queued' because no "
                "TensorRamp worker ever executed it. It does not wait for a worker.",
    "unscheduled": "A stored specification. It was never given to the scheduler and has no execution history."}


def _limited(connection, sql, limit, **values):
    found = rows(connection, f"{sql} LIMIT {limit + 1}", **values)
    return found[:limit], len(found) > limit


def _submission(connection, job_id):
    found = rows(connection, """SELECT s.submitted_at, s.workload, s.retry_of, a.username AS submitted_by, t.name AS target,
        (SELECT r.job_id FROM job_submissions r WHERE r.retry_of = s.job_id ORDER BY r.submitted_at DESC LIMIT 1) AS retried_as
      FROM job_submissions s JOIN console_accounts a ON a.id = s.account_id JOIN submission_targets t ON t.group_id = s.group_id
      WHERE s.job_id = :id""", id=job_id)
    return found[0] if found else None


def _decisions(connection, job_id):
    """Who changed this job through the console. The caller has already found the job, so it may see its history."""
    return rows(connection, """SELECT e.occurred_at, e.action, a.username FROM console_audit_events e LEFT JOIN console_accounts a ON a.id = e.account_id
        WHERE e.target_id = :id AND e.outcome = 'done' ORDER BY e.id LIMIT 50""", id=job_id)


def _files(connection, job_id):
    """Names, sizes and hashes of the accepted final state. The files themselves are not served."""
    found = one(connection, "SELECT c.artifact_manifest FROM managed_results r JOIN managed_checkpoints c ON c.id = r.checkpoint_id WHERE r.job_id = :id", id=job_id)
    return [{"name": item["path"].rsplit("/", 1)[-1], "bytes": item.get("size"), "sha256": item["sha256"]} for item in found or []]


def _delivery(connection, result_id):
    found = rows(connection, "SELECT state, attempts, delivered_at FROM tracking_outbox WHERE result_id = :id", id=result_id)
    return found[0] if found else None


def job_detail(connection, job_id):
    base = rows(connection, f"SELECT * FROM ({_JOB}) q WHERE q.id = :id", id=job_id)
    if not base:
        return None
    row, truncated = base[0], []
    sections = {}
    for name, load in (("attempts", attempts), ("checkpoints", checkpoints), ("reservations", reservations), ("dispatches", dispatches),
                       ("preemptions", preemptions), ("events", events)):
        sections[name], more = load(connection, job_id)
        if more:
            truncated.append(name)
    result = rows(connection, """SELECT r.id, r.job_id, r.attempt_id, r.fencing_token, r.result_sha256, r.created_at, r.result_metadata,
        c.step AS checkpoint_step FROM managed_results r LEFT JOIN managed_checkpoints c ON c.id = r.checkpoint_id WHERE r.job_id = :id""", id=job_id)
    managed = None
    if result:
        found = result[0]
        metadata = found.pop("result_metadata")
        managed = {**found, "metrics": public({key: metadata[key] for key in ("validation", "result") if key in metadata}),
                   "history": [{key: point[key] for key in _POINT if point.get(key) is not None} for point in (metadata.get("result") or {}).get("history") or []],
                   "evaluation": _evaluation((metadata.get("result") or {}).get("evaluation")), "baseline": _evaluation((metadata.get("result") or {}).get("baseline")),
                   "files": _files(connection, job_id), "tracking": _delivery(connection, found["id"])}
    spec = row["specification"] or {}
    return {"job": _with_progress(connection, [row])[0], "as_of": now(connection), "explanation": EXPLANATIONS[row["origin"]],
            "configuration": public(spec), "lease_expires_at": row["lease_expires_at"], "fencing_token": row["lease_token"],
            "eligible_at": row["eligible_at"], "deadline_at": row["deadline_at"], "last_admission_reason": row["last_admission_reason"],
            "submission": _submission(connection, job_id), "decisions": _decisions(connection, job_id),
            **sections, "managed_result": managed, "imported_runs": runs(connection, job_id), "truncated": truncated}


# Execution history ----------------------------------------------------------------------------------------------------

def attempts(connection, job_id, limit=JOB_ROWS):
    """The attempts table has no start time. claimed_at and ready_at come from events and stay null where none was written."""
    return _limited(connection, """SELECT a.id, a.fencing_token, a.state, a.failure_reason, a.worker_id, w.simulated, a.ended_at,
        claimed.occurred_at AS claimed_at, ready.occurred_at AS ready_at, CAST(ready.details->>'restore_step' AS integer) AS restore_step,
        CAST(ready.details->>'restore_seconds' AS double precision) AS restore_seconds, c.first_checkpoint_step, c.last_checkpoint_step
      FROM execution_attempts a LEFT JOIN workers w ON w.id = a.worker_id
      LEFT JOIN LATERAL (SELECT occurred_at FROM scheduling_events e WHERE e.job_id = a.job_id AND e.kind = 'attempt_claimed'
        AND e.details->>'fencing_token' = CAST(a.fencing_token AS text) ORDER BY e.id LIMIT 1) claimed ON true
      LEFT JOIN LATERAL (SELECT occurred_at, details FROM scheduling_events e WHERE e.job_id = a.job_id AND e.kind = 'worker_ready'
        AND e.details->>'fencing_token' = CAST(a.fencing_token AS text) ORDER BY e.id LIMIT 1) ready ON true
      LEFT JOIN LATERAL (SELECT min(step) AS first_checkpoint_step, max(step) AS last_checkpoint_step FROM managed_checkpoints m
        WHERE m.job_id = a.job_id AND m.attempt_id = a.id) c ON true
      WHERE a.job_id = :id ORDER BY a.fencing_token NULLS FIRST, a.id""", limit, id=job_id)


_CHECKPOINT = """SELECT c.id, c.job_id, c.attempt_id, c.step, c.fencing_token, c.parent_id, p.step AS parent_step,
    l.checkpoint_id IS NOT NULL AS is_latest, c.artifact_manifest, c.metadata_sha256, c.created_at, c.created_at AS sort_key
  FROM managed_checkpoints c LEFT JOIN managed_checkpoints p ON p.id = c.parent_id
  LEFT JOIN latest_checkpoints l ON l.job_id = c.job_id AND l.checkpoint_id = c.id"""


def _checkpoint(row):
    files = row["artifact_manifest"] if isinstance(row["artifact_manifest"], list) else []
    sizes = [item.get("size") for item in files if isinstance(item, dict)]
    return {**{key: value for key, value in row.items() if key not in ("artifact_manifest", "sort_key")},
            "files": len(files), "bytes": sum(sizes) if sizes and None not in sizes else None}


def checkpoints(connection, job_id, limit=JOB_ROWS):
    found, more = _limited(connection, f"{_CHECKPOINT} WHERE c.job_id = :id ORDER BY c.step", limit, id=job_id)
    return [_checkpoint(row) for row in found], more


def checkpoint_page(connection, *, limit, cursor=None, job_id=None):
    result = page(connection, _CHECKPOINT + (" WHERE c.job_id = :job" if job_id else ""), limit=limit, cursor=cursor,
                  **({"job": job_id} if job_id else {}))
    return {**result, "items": [_checkpoint(row) for row in result["items"]]}


# The same rules as the exporter's "reservations" query, here for single rows.
_RESERVATION = f"""SELECT r.id, r.job_id, r.worker_id, CASE WHEN w.simulated THEN 'simulated' ELSE 'physical' END AS classification,
    r.state, r.runtime_state, CASE WHEN r.state = 'released' THEN 'released' WHEN r.runtime_state IN ('quarantined', 'reclaiming') THEN r.runtime_state
      WHEN r.state = 'claimed' AND (j.state <> 'running' OR j.lease_token <> r.fencing_token) THEN 'orphaned'
      WHEN r.state = 'reserved' AND (s.launch_id IS DISTINCT FROM r.launch_id OR s.launch_expires_at IS NULL) THEN 'orphaned'
      WHEN r.state = 'reserved' AND s.launch_expires_at > now() THEN 'starting'
      WHEN r.state = 'claimed' AND j.lease_expires_at > now() THEN 'live'
      WHEN coalesce(CASE WHEN r.state = 'claimed' THEN j.lease_expires_at ELSE s.launch_expires_at END, '-infinity')
        > now() - interval '{STALE_SECONDS} seconds' THEN 'overdue' ELSE 'stale' END AS occupancy,
    r.cpu_millicores, r.ram_bytes, r.vram_bytes, r.device_id, r.fencing_token, r.tenant_id, r.reserved_at, r.reserved_at AS sort_key,
    r.released_at, r.release_reason
  FROM resource_reservations r JOIN workers w ON w.id = r.worker_id JOIN training_jobs j ON j.id = r.job_id
  LEFT JOIN supervised_jobs s ON s.job_id = r.job_id"""


def gpu_label(device_id):
    """Recognisable, but not the identity of the card."""
    return None if device_id is None else "gpu-" + hashlib.sha256(device_id.encode()).hexdigest()[:8]


def _reservation(row):
    return {**{key: value for key, value in row.items() if key not in ("device_id", "sort_key")}, "gpu": gpu_label(row["device_id"])}


def reservations(connection, job_id, limit=JOB_ROWS):
    found, more = _limited(connection, f"{_RESERVATION} WHERE r.job_id = :id ORDER BY r.reserved_at, r.id", limit, id=job_id)
    return [_reservation(row) for row in found], more


def reservation_page(connection, *, limit, cursor=None, active=None, classification=None, worker_id=None):
    where, values = [], {}
    if active is not None:
        where.append("r.state <> 'released'" if active else "r.state = 'released'")
    if classification:
        where.append("w.simulated" if classification == "simulated" else "NOT w.simulated")
    if worker_id:
        where.append("r.worker_id = :worker")
        values["worker"] = worker_id
    result = page(connection, _RESERVATION + (" WHERE " + " AND ".join(where) if where else ""), limit=limit, cursor=cursor, **values)
    return {**result, "items": [_reservation(row) for row in result["items"]]}


_DISPATCH = """SELECT d.id, d.job_id, d.worker_id, d.state, d.epoch, d.fencing_token, d.agent_id IS NOT NULL AS remote, d.created_at,
    d.created_at AS sort_key, d.acknowledged_at FROM dispatches d"""


def dispatches(connection, job_id, limit=JOB_ROWS):
    return _limited(connection, f"{_DISPATCH} WHERE d.job_id = :id ORDER BY d.created_at, d.id", limit, id=job_id)


def dispatch_page(connection, *, limit, cursor=None, state=None):
    return page(connection, _DISPATCH + (" WHERE d.state = :state" if state else ""), limit=limit, cursor=cursor,
                **({"state": state} if state else {}))


_PREEMPTION = """SELECT p.id, p.victim_job_id, p.requester_job_id, p.state, p.reason, p.fencing_token, c.step AS checkpoint_step,
    p.requested_at, p.requested_at AS sort_key, p.deadline_at, p.checkpoint_accepted_at, p.termination_confirmed_at, p.completed_at
  FROM preemption_requests p LEFT JOIN managed_checkpoints c ON c.id = p.checkpoint_id"""


def preemptions(connection, job_id, limit=JOB_ROWS):
    return _limited(connection, f"{_PREEMPTION} WHERE p.victim_job_id = :id OR p.requester_job_id = :id ORDER BY p.requested_at, p.id",
                    limit, id=job_id)


def preemption_page(connection, *, limit, cursor=None, state=None):
    return page(connection, _PREEMPTION + (" WHERE p.state = :state" if state else ""), limit=limit, cursor=cursor,
                **({"state": state} if state else {}))


_EVENT = "SELECT e.id, e.id AS sort_key, e.job_id, e.kind, e.occurred_at, e.details FROM scheduling_events e"


def _event(row):
    return {**{key: row[key] for key in ("id", "job_id", "kind", "occurred_at")},
            "details": public({"gpu" if key == "device_id" else key: gpu_label(value) if key == "device_id" else value for key, value in (row["details"] or {}).items() if value is not None})}


def events(connection, job_id, limit=JOB_ROWS):
    found, more = _limited(connection, f"{_EVENT} WHERE e.job_id = :id ORDER BY e.id", limit, id=job_id)
    return [_event(row) for row in found], more


def event_page(connection, *, limit, cursor=None, kind=None, job_id=None):
    where, values = [], {}
    if kind:
        where.append("e.kind = :kind")
        values["kind"] = kind
    if job_id:
        where.append("e.job_id = :job")
        values["job"] = job_id
    result = page(connection, _EVENT + (" WHERE " + " AND ".join(where) if where else ""), limit=limit, cursor=cursor, key_type="bigint",
                  id_type="bigint", **values)
    return {**result, "items": [_event(row) for row in result["items"]]}


# Workers and capacity -------------------------------------------------------------------------------------------------

_USABLE = f"(coalesce(i.report->>'health', '') = 'healthy' AND i.reported_at > now() - interval '{FRESH_SECONDS} seconds')"
_HEARTBEAT = (f"CASE WHEN w.heartbeat_at > now() - interval '{FRESH_SECONDS} seconds' THEN 'fresh' "
              f"WHEN w.heartbeat_at > now() - interval '{STALE_SECONDS} seconds' THEN 'late' ELSE 'historical' END")


def worker_page(connection, *, limit, cursor=None, classification=None, heartbeat=None):
    where, values = [], {}
    if classification:
        where.append("w.simulated" if classification == "simulated" else "NOT w.simulated")
    if heartbeat:
        where.append(f"{_HEARTBEAT} = :heartbeat")
        values["heartbeat"] = heartbeat
    result = page(connection, f"""SELECT w.id, w.heartbeat_at, w.heartbeat_at AS sort_key, w.simulated, {_HEARTBEAT} AS heartbeat, i.report,
        i.reported_at, coalesce({_USABLE}, false) AS usable FROM workers w LEFT JOIN worker_inventories i ON i.worker_id = w.id"""
                  + (" WHERE " + " AND ".join(where) if where else ""), limit=limit, cursor=cursor, **values)
    ids = [row["id"] for row in result["items"]]
    with all_tenants(connection):
        held = {row["worker_id"]: row for row in rows(connection, """SELECT worker_id, sum(cpu_millicores) AS cpu, sum(ram_bytes) AS ram,
            count(device_id) AS gpus, count(*) FILTER (WHERE runtime_state = 'quarantined') AS quarantined FROM resource_reservations
            WHERE state <> 'released' AND worker_id = ANY(:ids) GROUP BY 1""", ids=ids)}
    # Only the validity of a credential leaves the database, never the credential or its hash.
    authority = {row["worker_id"]: row["authority"] for row in rows(connection, """SELECT b.worker_id, CASE WHEN c.revoked_at IS NOT NULL
        THEN 'revoked' WHEN c.expires_at > now() THEN 'valid' ELSE 'expired' END AS authority FROM worker_agent_bindings b
        LEFT JOIN worker_credentials c ON c.worker_id = b.agent_id WHERE b.worker_id = ANY(:ids)""", ids=ids)}
    items = []
    for row in result["items"]:
        report, use = row["report"] or {}, held.get(row["id"], {})
        devices = report.get("devices") or []
        items.append({"id": row["id"], "classification": "simulated" if row["simulated"] else "physical",
                      "environment": public(report.get("execution_environment")), "architecture": report.get("architecture"),
                      "health": report.get("health") or "unreported", "heartbeat": row["heartbeat"], "heartbeat_at": row["heartbeat_at"],
                      "reported_at": row["reported_at"], "usable": row["usable"], "cpu_millicores": report.get("cpu_millicores"),
                      "ram_bytes": report.get("ram_bytes"), "gpus": len(devices),
                      "vram_bytes": sum(item.get("allocatable_vram_bytes") or 0 for item in devices),
                      "reserved_cpu_millicores": int(use.get("cpu") or 0), "reserved_ram_bytes": int(use.get("ram") or 0),
                      "reserved_gpus": use.get("gpus") or 0, "quarantined": use.get("quarantined") or 0,
                      "authority": authority.get(row["id"], "local")})
    return {**result, "items": items}


def capacity(connection):
    with all_tenants(connection):
        return _capacity(connection)


def _capacity(connection):
    inventory = rows(connection, f"""SELECT classification, usable, count(*) AS workers, coalesce(sum(cpu), 0) AS cpu_millicores,
        coalesce(sum(ram), 0) AS ram_bytes, coalesce(sum(gpus), 0) AS gpus, coalesce(sum(vram), 0) AS vram_bytes FROM (
          SELECT CASE WHEN w.simulated THEN 'simulated' ELSE 'physical' END AS classification, {_USABLE} AS usable,
            CAST(i.report->>'cpu_millicores' AS bigint) AS cpu, CAST(i.report->>'ram_bytes' AS bigint) AS ram,
            json_array_length(i.report->'devices') AS gpus,
            (SELECT sum(CAST(d->>'allocatable_vram_bytes' AS bigint)) FROM json_array_elements(i.report->'devices') d) AS vram
          FROM worker_inventories i JOIN workers w ON w.id = i.worker_id) t GROUP BY 1, 2 ORDER BY 1, 2 DESC""")
    occupancy = [{"classification": kind, "occupancy": state, "reservations": count, "cpu_millicores": int(float(cpu or 0) * 1000),
                  "ram_bytes": int(ram or 0), "gpus": gpus, "vram_bytes": int(vram or 0)}
                 for kind, state, count, cpu, ram, gpus, vram in shared(connection, "reservations")]
    observed = rows(connection, f"""SELECT o.device_id, o.source, o.status, o.reason, o.observed_at,
        o.observed_at > now() - interval '{FRESH_SECONDS} seconds' AS fresh, w.simulated FROM gpu_observations o
        JOIN gpu_devices d ON d.id = o.device_id JOIN workers w ON w.id = d.worker_id ORDER BY o.observed_at DESC LIMIT 100""")
    real = [row for row in observed if row["source"] == "nvidia-smi" and row["fresh"] and not row["simulated"] and row["status"] in ("ready", "in_use")]
    return {"as_of": now(connection), "inventory": [{**row, **{key: int(row[key]) for key in ("cpu_millicores", "ram_bytes", "gpus", "vram_bytes")}} for row in inventory],
            "occupancy": sorted(occupancy, key=lambda row: (row["classification"], row["occupancy"])),
            "approved_gpus": [{"label": gpu_label(row["device_id"]), "status": row["status"], "reason": row["reason"], "source": row["source"],
                               "observed_at": row["observed_at"],
                               "classification": "physical" if row["source"] == "nvidia-smi" and not row["simulated"] else "simulated"} for row in observed],
            "gpu_execution": "available" if real else "unavailable",
            "gpu_execution_note": "A physical GPU was observed within the last two minutes." if real else
            "No physical GPU worker is connected. TensorRamp has never run a job on a physical GPU. The GPU experiments shown here were run by hand on Kaggle."}


def tenant_page(connection, *, limit, cursor=None):
    return page(connection, """SELECT t.id, 0 AS sort_key, t.name, t.version, t.weight, t.max_jobs, t.max_cpu_millicores, t.max_ram_bytes, t.max_gpus, t.max_vram_bytes,
        t.budget_microusd, coalesce(u.jobs, 0) AS active_jobs, coalesce(u.cpu, 0) AS active_cpu_millicores, coalesce(u.ram, 0) AS active_ram_bytes,
        coalesce(u.gpus, 0) AS active_gpus, coalesce(u.vram, 0) AS active_vram_bytes, coalesce(u.cost, 0) AS committed_microusd
      FROM tenant_quotas t LEFT JOIN LATERAL (SELECT count(*) FILTER (WHERE r.state <> 'released') AS jobs,
        sum(r.cpu_millicores) FILTER (WHERE r.state <> 'released') AS cpu, sum(r.ram_bytes) FILTER (WHERE r.state <> 'released') AS ram,
        count(r.device_id) FILTER (WHERE r.state <> 'released') AS gpus, sum(r.vram_bytes) FILTER (WHERE r.state <> 'released') AS vram, sum(r.committed_cost_microusd) AS cost
        FROM resource_reservations r WHERE r.tenant_id = t.id) u ON true""", limit=limit, cursor=cursor, key_type="bigint", descending=False)


def pool_page(connection, *, limit, cursor=None):
    return page(connection, """SELECT p.worker_id AS id, w.heartbeat_at, w.heartbeat_at AS sort_key, p.ordering, p.placement, p.version AS policy_version,
        p.aging_seconds, p.starvation_seconds, p.window_seconds, p.preemption_enabled,
        (SELECT count(*) FROM scheduling_pool_members m WHERE m.pool_id = p.worker_id) AS members,
        CASE WHEN w.simulated THEN 'simulated' ELSE 'physical' END AS classification
      FROM scheduling_pools p JOIN workers w ON w.id = p.worker_id""", limit=limit, cursor=cursor)


def _counts(found, *, skip=()):
    total = {}
    for key, count in found:
        if key not in skip:
            total[key] = total.get(key, 0) + count
    return [{"key": key, "count": count} for key, count in sorted(total.items(), key=lambda item: (-item[1], item[0]))]


def queue(connection):
    """Only jobs that the scheduler knows. Imported and unscheduled records are not a queue."""
    return _counts([(row[0], row[1]) for row in shared(connection, "queue")], skip=("unenrolled",))


def _phases(connection):
    result = {name: [0, 0.0] for name in ("checkpoint", "termination", "reclamation")}
    counts = []
    for state, count, _, *sums, _ in shared(connection, "preemption"):
        if state is None:
            continue
        counts.append((state, count))
        if state == "completed":
            for name, seconds in zip(result, sums):
                result[name] = [count, float(seconds or 0)]
    return counts, [{"phase": name, "samples": n, "average_seconds": total / n if n else None} for name, (n, total) in result.items()]


def scheduler_summary(connection):
    found = rows(connection, """SELECT kind, CASE WHEN kind = 'admission_rejected' THEN details->>'reason' END AS reason, count(*) AS n
        FROM scheduling_events GROUP BY 1, 2""")
    states, phases = _phases(connection)
    ready = [row[4] for row in shared(connection, "queue") if row[0] == "ready"]
    waits = rows(connection, """SELECT count(*) AS n, avg(CAST(e.details->>'queue_wait_seconds' AS double precision)) AS average FROM scheduling_events e
        JOIN (SELECT min(id) AS id FROM scheduling_events WHERE kind = 'resource_admitted' GROUP BY job_id) f USING (id)""")[0]
    return {"as_of": now(connection), "queue": queue(connection), "oldest_ready_seconds": float(ready[0]) if ready and ready[0] is not None else None,
            "events": _counts([(row["kind"], row["n"]) for row in found]),
            "rejections": _counts([(row["reason"] or "other", row["n"]) for row in found if row["kind"] == "admission_rejected"]),
            "dispatches": _counts([(row["state"], row["n"]) for row in rows(connection, "SELECT state, count(*) AS n FROM dispatches GROUP BY 1")]),
            "preemptions": _counts(states), "preemption_phases": phases,
            "policies": _counts([(row["ordering"], row["n"]) for row in rows(connection, "SELECT ordering, count(*) AS n FROM scheduling_pools GROUP BY 1")]),
            "polling_groups": one(connection, "SELECT count(*) FROM supervisor_groups WHERE scheduler_poll_until > now()"),
            "first_admission_samples": waits["n"], "first_admission_average_seconds": waits["average"]}


# Recovery -------------------------------------------------------------------------------------------------------------

def _kept(found):
    restored = [item["restore_step"] for item in found if item["restore_step"] is not None and (item["fencing_token"] or 0) > 1]
    return sum(restored) if restored else None


def recovery_page(connection, *, limit, cursor=None, physical_only=False):
    """Managed jobs that needed more than one attempt."""
    result = page(connection, """SELECT j.id, j.created_at AS sort_key FROM training_jobs j JOIN (SELECT a.job_id FROM execution_attempts a
        JOIN workers w ON w.id = a.worker_id """ + ("WHERE NOT w.simulated " if physical_only else "") +
                  "GROUP BY 1 HAVING count(*) > 1) m ON m.job_id = j.id", limit=limit, cursor=cursor)
    items = []
    for job in jobs_by_id(connection, [row["id"] for row in result["items"]]):
        tried, _ = attempts(connection, job["id"], RECOVERY_ROWS)
        items.append({"job": job, "attempts": tried, "checkpoints": checkpoints(connection, job["id"], RECOVERY_ROWS)[0], "kept_updates": _kept(tried)})
    return {**result, "items": items}


def recovery_summary(connection):
    finished = shared(connection, "attempts")
    restores = rows(connection, """SELECT count(*) AS n, avg(CAST(details->>'restore_seconds' AS double precision)) AS average,
        coalesce(sum(CAST(details->>'restore_step' AS bigint)), 0) AS kept FROM scheduling_events
        WHERE kind = 'worker_ready' AND CAST(details->>'restore_step' AS bigint) > 0""")[0]
    claims = rows(connection, """SELECT CASE e.kind WHEN 'attempt_expired' THEN 'lease_expired' ELSE 'preemption' END AS phase, count(*) AS samples,
        avg(extract(epoch FROM n.occurred_at - e.occurred_at)) AS average_seconds FROM scheduling_events e
        CROSS JOIN LATERAL (SELECT c.occurred_at FROM scheduling_events c WHERE c.job_id = e.job_id AND c.id > e.id AND c.kind = 'attempt_claimed'
          ORDER BY c.id LIMIT 1) n WHERE e.kind IN ('attempt_expired', 'preemption_completed') GROUP BY 1 ORDER BY 1""")
    return {"as_of": now(connection), "checkpoints": one(connection, "SELECT count(*) FROM managed_checkpoints"),
            "attempts": _counts([(row[0], row[1]) for row in finished]), "restores": restores["n"],
            "restore_average_seconds": restores["average"], "kept_updates": int(restores["kept"]), "next_claim": claims}


# Imported training experiments ----------------------------------------------------------------------------------------

_STAGES = (("smoke", "smoke"), ("uninterrupted", "control"), ("interrupted", "interrupted"), ("resumed", "resumed"))
_POINT = ("step", "loss", "lr", "seconds", "input_tokens", "supervised_tokens")


def _numbers(value):
    return {key: item for key, item in (value or {}).items() if isinstance(item, (int, float)) and not isinstance(item, bool)}


def _evaluation(value):
    """Totals per held-out split. Single examples and model output stay in the evidence."""
    return {split: _numbers(found.get("summary")) for split, found in (value or {}).items() if isinstance(found, dict) and found.get("summary")}


def _run(row, stage, timing):
    data = row["result_metadata"]
    hardware, memory, speed, sizes = (data.get(key) or {} for key in ("hardware", "memory", "performance", "parameters"))
    validation = _numbers(data.get("validation"))
    saved = data.get("checkpoints") or []  # step numbers, or in the CPU format objects with step and seconds
    measured = [item for item in saved if isinstance(item, dict)]
    versions = {**{key: hardware[key] for key in ("python", "torch", "cuda", "bitsandbytes") if hardware.get(key)}, **(hardware.get("libraries") or {})}
    return {"id": row["id"], "job_id": row["job_id"], "stage": stage, "status": data.get("status"), "starting_step": data.get("starting_step"),
            "final_step": data.get("final_step"), "duration_seconds": data.get("duration_seconds"),
            "restore_seconds": timing.get("restore_seconds", data.get("restore_seconds") if data.get("starting_step") else None),
            "restore_verified": timing.get("restore_verified") or [],
            "checkpoint_steps": [item["step"] if isinstance(item, dict) else item for item in saved],
            "checkpoint_seconds": timing.get("checkpoint_seconds") or [_numbers(item) for item in measured],
            "parent_checkpoint_sha256": data.get("parent_checkpoint_sha256"), "training_seconds": speed.get("training_seconds"),
            "input_tokens": speed.get("input_tokens"), "input_tokens_per_second": speed.get("input_tokens_per_second"),
            "peak_allocated_bytes": memory.get("peak_allocated_bytes"), "peak_reserved_bytes": memory.get("peak_reserved_bytes"),
            "gpu_total_bytes": memory.get("total_bytes"), "trainable_parameters": sizes.get("trainable"), "total_parameters": sizes.get("total"),
            "platform": hardware.get("execution_environment") or hardware.get("os"), "hardware": hardware.get("gpu") or hardware.get("architecture"),
            "gpus_assigned": hardware.get("assigned_gpu_count"), "gpus_used": hardware.get("visible_gpu_count"),
            "runtime": {key: str(public(value)) for key, value in versions.items()},
            "history": [{key: point[key] for key in _POINT if point.get(key) is not None} for point in data.get("history") or []],
            "evaluation": _evaluation(data.get("evaluation")) or ({"validation": validation} if validation else {}),
            "baseline": _evaluation(data.get("baseline")), "result_sha256": row["result_sha256"], "registered_at": row["created_at"]}


def runs(connection, job_id):
    found = rows(connection, """SELECT id, job_id, result_sha256, result_metadata, created_at FROM experiment_results WHERE job_id = :id
        ORDER BY created_at, id LIMIT 50""", id=job_id)
    if not found:
        return []
    comparison = rows(connection, "SELECT * FROM experiment_comparisons WHERE job_id = :id", id=job_id)
    stages, timings = {}, {}
    if comparison:
        stages = {comparison[0][f"{column}_result_id"]: stage for stage, column in _STAGES}
        timings = comparison[0]["comparison_metadata"].get("report", {}).get("timings", {})
    order = {stage: index for index, (stage, _) in enumerate(_STAGES)}
    result = [_run(row, stages.get(row["id"]), timings.get(stages.get(row["id"]), {})) for row in found]
    return sorted(result, key=lambda run: (order.get(run["stage"], 9), run["starting_step"] or 0, run["final_step"] or 0, run["id"]))


_EXPERIMENT = """SELECT j.id, r.registered_at, r.registered_at AS sort_key, r.runs, r.hardware, j.specification, c.id AS comparison_id,
    p.id AS pair_id, CAST(c.comparison_metadata->'report'->>'interruption_step' AS integer) AS interruption_step
  FROM training_jobs j JOIN (SELECT job_id, count(*) AS runs, min(created_at) AS registered_at, (array_agg(result_metadata->'hardware' ORDER BY id))[1] AS hardware
    FROM experiment_results GROUP BY 1) r ON r.job_id = j.id LEFT JOIN experiment_comparisons c ON c.job_id = j.id
  LEFT JOIN experiment_comparison_pairs p ON c.id IN (p.lora_comparison_id, p.qlora_comparison_id)"""


def _experiment(row):
    spec, hardware = row["specification"] or {}, row["hardware"] or {}
    config = spec.get("training_config") or {}
    method = spec.get("training_method")
    gpu = config.get("device") == "cuda"
    name = str(public(spec.get("model_reference") or "unknown")).split("/")[-1]
    return {"job_id": row["id"], "comparison_id": row["comparison_id"], "pair_id": row["pair_id"],
            "title": f"{ {'lora': 'LoRA', 'qlora': 'QLoRA', 'full': 'Full training'}.get(method, method)} · {name}", "method": method,
            "model": public(spec.get("model_reference")), "dataset": public(spec.get("dataset_reference")),
            "scope": "manual_gpu" if gpu else "local_cpu", "hardware": hardware.get("gpu") or hardware.get("architecture"), "runs": row["runs"],
            "steps": config.get("steps"), "interruption_step": row["interruption_step"], "registered_at": row["registered_at"]}


def experiment_page(connection, *, limit, cursor=None, method=None):
    result = page(connection, _EXPERIMENT + (" WHERE j.specification->>'training_method' = :method" if method else ""), limit=limit, cursor=cursor,
                  **({"method": method} if method else {}))
    return {**result, "items": [_experiment(row) for row in result["items"]]}


def experiment_detail(connection, job_id):
    found = rows(connection, f"SELECT * FROM ({_EXPERIMENT}) q WHERE q.id = :id", id=job_id)
    if not found:
        return None
    row = found[0]
    report = (one(connection, "SELECT comparison_metadata->'report' FROM experiment_comparisons WHERE job_id = :id", id=job_id) or {})
    pair = one(connection, "SELECT comparison_metadata->'report'->'limitations' FROM experiment_comparison_pairs WHERE id = :id", id=row["pair_id"])
    return {"experiment": _experiment(row), "configuration": public(row["specification"]), "runs": runs(connection, job_id),
            "loss_absolute_differences": report.get("loss_absolute_differences"),
            "adapter_max_absolute_difference": report.get("adapter_max_absolute_difference"), "limitations": pair or []}


def experiment_pairs(connection, limit=50):
    return [{**{key: row[key] for key in ("id", "lora_job_id", "qlora_job_id", "created_at")}, "quantization": public(row["report"].get("quantization") or {}),
             "limitations": row["report"].get("limitations") or [], "execution_mode": row["report"].get("execution_mode") or "manual"}
            for row in rows(connection, """SELECT p.id, p.created_at, l.job_id AS lora_job_id, q.job_id AS qlora_job_id,
                p.comparison_metadata->'report' AS report FROM experiment_comparison_pairs p JOIN experiment_comparisons l ON l.id = p.lora_comparison_id
                JOIN experiment_comparisons q ON q.id = p.qlora_comparison_id ORDER BY p.created_at DESC, p.id DESC LIMIT :limit""", limit=limit)]


# Accounts and audit, for administrators ------------------------------------------------------------------------------

def account_page(connection, *, limit, cursor=None):
    return page(connection, """SELECT a.id, a.username, a.role, a.created_at, a.created_at AS sort_key, a.disabled_at IS NOT NULL AS disabled,
        a.must_change_password, a.password_changed_at,
        ARRAY(SELECT t.tenant_id FROM console_account_tenants t WHERE t.account_id = a.id ORDER BY 1) AS tenants,
        (SELECT max(s.last_active_at) FROM console_sessions s WHERE s.account_id = a.id) AS last_active_at,
        (SELECT count(*) FROM console_sessions s WHERE s.account_id = a.id AND a.disabled_at IS NULL AND s.ended_at IS NULL AND s.expires_at > now()
           AND s.last_active_at > now() - interval '30 minutes') AS sessions FROM console_accounts a""", limit=limit, cursor=cursor)


def audit_page(connection, *, limit, cursor=None, outcome=None):
    return page(connection, """SELECT e.id, e.id AS sort_key, e.occurred_at, e.origin, e.action, e.outcome, e.reason, a.username, e.target_id,
        coalesce(t.username, g.name, u.name) AS target_name, e.tenant_id, q.name AS tenant_name FROM console_audit_events e
        LEFT JOIN console_accounts a ON a.id = e.account_id LEFT JOIN console_accounts t ON t.id = e.target_id LEFT JOIN submission_targets g ON g.group_id = e.target_id
        LEFT JOIN tenant_quotas u ON u.id = e.target_id LEFT JOIN tenant_quotas q ON q.id = e.tenant_id""" + (" WHERE e.outcome = :outcome" if outcome else ""), limit=limit, cursor=cursor,
                key_type="bigint", id_type="bigint", **({"outcome": outcome} if outcome else {}))


# Tracking, overview, system -------------------------------------------------------------------------------------------

def outbox_groups(connection):
    return [{"kind": kind, "state": state, "count": count, "oldest_seconds": float(age) if state != "delivered" and age is not None else None}
            for kind, state, count, age, *_ in sorted(shared(connection, "outbox"), key=lambda row: row[:2])]


def outbox_page(connection, *, limit, cursor=None, state=None):
    return page(connection, _TRACKED + """SELECT o.id, o.created_at, o.created_at AS sort_key, o.result_kind, o.result_id, o.state, o.attempts,
        o.remote_run_id IS NOT NULL AS has_remote_run, o.delivered_at, o.last_error FROM tracking_outbox o""" + (" WHERE o.state = :state" if state else ""),
                limit=limit, cursor=cursor, **({"state": state} if state else {}))


def overview(connection):
    counts = rows(connection, f"SELECT status AS key, count(*) AS count FROM ({_JOB}) q GROUP BY 1 ORDER BY 2 DESC, 1")
    workers = {}
    for kind, health, beat, count in shared_workers(connection):
        key = f"{kind}_{'available' if health == 'healthy' and beat == 'fresh' else beat}"
        workers[key] = workers.get(key, 0) + count
    days = {}
    for row in rows(connection, f"""SELECT to_char(ended_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS day, state, count(*) AS n FROM execution_attempts
            WHERE ended_at > now() - interval '{ACTIVITY_DAYS} days' GROUP BY 1, 2 ORDER BY 1"""):
        days.setdefault(row["day"], {})[row["state"]] = row["n"]
    recent = jobs(connection, limit=6)["items"]
    return {"as_of": now(connection), "jobs": counts, "queue": queue(connection), "workers": [{"key": k, "count": n} for k, n in sorted(workers.items())],
            "capacity": capacity(connection), "activity": [{"day": day, "outcomes": found} for day, found in days.items()], "activity_days": ACTIVITY_DAYS,
            "latest_attempt_ended_at": one(connection, "SELECT max(ended_at) FROM execution_attempts"),
            "recent_events": event_page(connection, limit=12)["items"], "recent_jobs": recent,
            "recent_recoveries": recovery_page(connection, limit=4)["items"], "recent_experiments": experiment_page(connection, limit=5)["items"],
            "outbox": outbox_groups(connection)}


def shared_workers(connection):
    return [tuple(row.values()) for row in rows(connection, f"""SELECT CASE WHEN w.simulated THEN 'simulated' ELSE 'physical' END AS kind,
        CASE WHEN {_USABLE} THEN 'healthy' ELSE 'other' END AS health, {_HEARTBEAT} AS beat, count(*) AS n
        FROM workers w LEFT JOIN worker_inventories i ON i.worker_id = w.id GROUP BY 1, 2, 3""")]


REGISTRY = ("training_jobs", "execution_attempts", "managed_checkpoints", "managed_results", "experiment_results", "experiment_comparisons",
            "inference_benchmarks", "inference_benchmark_cells", "workers", "tracking_outbox")


def registry(connection):
    return {name: one(connection, f"{_TRACKED}SELECT count(*) FROM {name}") for name in REGISTRY}

"""Read-only Prometheus exporter over PostgreSQL. A separate process that nothing in the control plane depends on.

Each collection is one REPEATABLE READ, READ ONLY transaction, so all values describe the same moment. If any query
fails, no control-plane metric is returned: only the exporter's own metrics, with collection_success 0. A value that does
not exist (for example the age of the oldest queued job when nothing is queued) is left out, never reported as zero.
"""
import argparse
import math
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path

import psycopg

CONNECT_SECONDS = 2
STATEMENT_MS = 2000
COLLECTION_MS = 5000
HARD_LIMIT_SECONDS = 8  # also covers a database that stops answering without closing the connection
MAX_ROWS = 200
MIN_INTERVAL_SECONDS = 1.0  # scrapes closer together than this share one collection
READY_SECONDS = 60.0
MAX_CONNECTIONS = 8
FRESH_SECONDS = 120  # equals resources.FRESH_SECONDS, which the scheduler uses
STALE_SECONDS = 3600  # expired for longer than this is history, not an ongoing recovery

CLASS = ("physical", "simulated")
LEASE = ("live", "overdue", "stale", "missing")
OCCUPANCY = ("starting", "live", "overdue", "stale", "orphaned", "reclaiming", "quarantined")
REASONS = ("quota_jobs", "quota_cpu_millicores", "quota_ram_bytes", "quota_gpus", "quota_vram_bytes", "estimated_budget",
           "no_compatible_capacity", "compatible_capacity_busy", "retry_backoff", "not_yet_eligible", "awaiting_reclaim",
           "incompatible_inventory", "inventory_unavailable", "starvation_drain", "priority_wait")
KINDS = ("job_enrolled", "policy_selected", "resource_admitted", "admission_rejected", "attempt_claimed",
         "attempt_completed", "attempt_expired", "attempt_failed", "attempt_cancelled", "broker_dispatched", "container_created",
         "worker_ready", "reclaim_required", "resource_quarantined", "container_removed", "resource_released",
         "preemption_requested", "preemption_checkpoint_accepted", "preemption_termination_confirmed",
         "preemption_completed", "preemption_aborted", "job_reassigned", "job_cancelled")
QUERY_NAMES = ("jobs", "queue", "active", "events", "admission_wait", "next_claim", "attempts", "reservations",
               "capacity", "workers", "access", "preemption", "outbox", "registry", "console", "backups")
# What people do in the console. An action that is not listed counts as "other"; a name, account or job is never a label.
ACTIONS = {"login": "login", "job_submitted": "job_submitted", "job_cancelled": "job_cancelled", "job_retried": "job_retried",
           **dict.fromkeys(("logout", "logout_everywhere"), "logout"),
           **dict.fromkeys(("account_created", "account_role_changed", "account_tenants_changed", "account_disabled", "account_enabled",
                            "password_reset", "password_changed"), "account_changed"),
           **dict.fromkeys(("tenant_created", "tenant_changed"), "tenant_changed"),
           **dict.fromkeys(("target_checked", "target_approved", "target_withdrawn"), "target_changed"),
           "policy_changed": "policy_changed", "worker_revoked": "worker_revoked"}
REFUSALS = ("authentication", "authorization")

# name: (type, help, {label: allowed values}). "other" collects values this version does not know.
METRICS = {
    # Jobs and scheduler
    "tensorramp_jobs": ("gauge", "Jobs by state.", {"state": ("queued", "running", "succeeded", "failed", "cancelled", "other")}),
    "tensorramp_running_jobs": ("gauge", "Jobs in state running, by lease. overdue: expired up to 1 h ago; stale: longer.", {"lease": LEASE}),
    "tensorramp_execution_failures_total": ("counter", "Failed executions charged to jobs. Voluntary preemptions are not included.", {}),
    "tensorramp_jobs_awaiting_retry": ("gauge", "Queued jobs with at least one failed execution.", {}),
    "tensorramp_queue_jobs": ("gauge", "Queued jobs. unenrolled jobs are records the scheduler never runs.", {"status": ("ready", "deferred", "launching", "unenrolled")}),
    "tensorramp_queue_oldest_age_seconds": ("gauge", "Time since submission of the oldest enrolled queued job. Absent if none.", {}),
    "tensorramp_queue_oldest_ready_seconds": ("gauge", "Longest time an enrolled job has been ready to start. Absent if none.", {}),
    "tensorramp_scheduler_polling_groups": ("gauge", "Pool-bound supervisor groups that polled the scheduler recently.", {}),
    "tensorramp_scheduling_events_total": ("counter", "Committed scheduling events. Only jobs with a reservation or enrollment have them.", {"kind": KINDS + ("other",)}),
    "tensorramp_admission_rejections_total": ("counter", "Changes of a job's rejection reason, not individual polls.", {"reason": REASONS + ("other",)}),
    "tensorramp_queue_blocked_jobs": ("gauge", "Ready queued jobs by the scheduler's latest answer. quota_* means the tenant's limit is used up.", {"reason": REASONS + ("other",)}),
    "tensorramp_execution_targets": ("gauge", "Execution targets of the console by approval.", {"state": ("approved", "awaiting_approval", "withdrawn")}),
    "tensorramp_first_admission_wait_seconds": ("summary", "Time from job creation to its first reservation. No quantiles are available.", {}),
    # Resources
    "tensorramp_reservations": ("gauge", "Unreleased reservations. overdue, stale and orphaned have no live lease behind them.", {"class": CLASS, "occupancy": OCCUPANCY}),
    "tensorramp_reserved_cpu_cores": ("gauge", "CPU held by unreleased reservations. An allocation, not measured use.", {"class": CLASS, "occupancy": OCCUPANCY}),
    "tensorramp_reserved_memory_bytes": ("gauge", "Memory held by unreleased reservations. An allocation, not measured use.", {"class": CLASS, "occupancy": OCCUPANCY}),
    "tensorramp_reserved_gpus": ("gauge", "GPUs held by unreleased reservations.", {"class": CLASS, "occupancy": OCCUPANCY}),
    "tensorramp_reserved_vram_bytes": ("gauge", "GPU memory held by unreleased reservations. An allocation, not measured use.", {"class": CLASS, "occupancy": OCCUPANCY}),
    "tensorramp_capacity_cpu_cores": ("gauge", "Allocatable CPU in worker inventories. usable: healthy and reported within 120 s.", {"class": CLASS, "inventory": ("usable", "unusable")}),
    "tensorramp_capacity_memory_bytes": ("gauge", "Allocatable memory in worker inventories.", {"class": CLASS, "inventory": ("usable", "unusable")}),
    "tensorramp_capacity_gpus": ("gauge", "GPUs in worker inventories.", {"class": CLASS, "inventory": ("usable", "unusable")}),
    "tensorramp_capacity_vram_bytes": ("gauge", "Allocatable GPU memory in worker inventories.", {"class": CLASS, "inventory": ("usable", "unusable")}),
    "tensorramp_host_detected_cpu_cores": ("gauge", "CPU detected by enrolled physical Docker pools.", {"inventory": ("usable", "unusable")}),
    "tensorramp_host_detected_memory_bytes": ("gauge", "Memory detected by enrolled physical Docker pools.", {"inventory": ("usable", "unusable")}),
    # Checkpoints and recovery
    "tensorramp_attempts_running": ("gauge", "Attempts recorded as running, with or without a live lease.", {}),
    "tensorramp_attempts_finished_total": ("counter", "Finished attempts by outcome.", {"outcome": ("succeeded", "expired", "failed", "cancelled", "preempted", "other")}),
    "tensorramp_active_jobs": ("gauge", "Jobs with a live lease, by whether a checkpoint is published.", {"class": CLASS, "checkpoint": ("present", "none")}),
    "tensorramp_active_checkpoint_age_seconds": ("gauge", "Age of the oldest latest checkpoint among jobs with a live lease. Absent if none.", {"class": CLASS}),
    "tensorramp_active_heartbeat_age_seconds": ("gauge", "Longest time since a heartbeat among workers with a live lease. Absent if none.", {"class": CLASS}),
    "tensorramp_checkpoints_published_total": ("counter", "Published managed checkpoints.", {}),
    "tensorramp_next_claim_delay_seconds": ("summary", "Time from the recorded end of an attempt to the next claim of the same job. Not a complete recovery time.", {"after": ("lease_expired", "preemption")}),
    "tensorramp_restore_seconds": ("summary", "Checkpoint restore time measured by the worker (reserved CPU workers only).", {}),
    "tensorramp_restored_updates_total": ("counter", "Optimizer updates kept by restoring a checkpoint, summed over restores.", {}),
    # Preemption
    "tensorramp_preemptions_active": ("gauge", "Preemption requests in progress.", {"state": ("requested", "stopping", "termination_confirmed")}),
    "tensorramp_preemptions_overdue": ("gauge", "Requests past their deadline that are not confirmed as terminated.", {}),
    "tensorramp_preemptions_finished_total": ("counter", "Finished preemption requests.", {"outcome": ("completed", "cancelled", "failed")}),
    "tensorramp_preemption_phase_seconds": ("summary", "Duration of each phase of completed preemptions.", {"phase": ("checkpoint", "termination", "reclamation")}),
    "tensorramp_voluntary_preemptions_total": ("counter", "Voluntary preemptions charged to jobs.", {}),
    # Workers
    "tensorramp_workers": ("gauge", "Registered workers. late: last heartbeat 2 min to 1 h ago; historical: older.", {"class": CLASS, "health": ("healthy", "unhealthy", "unreported"), "heartbeat": ("fresh", "late", "historical")}),
    "tensorramp_worker_credentials": ("gauge", "Worker credentials by status.", {"status": ("valid", "expired", "revoked")}),
    "tensorramp_dispatches": ("gauge", "Dispatches by state.", {"state": ("pending", "claimed", "acknowledged", "abandoned")}),
    # Outbox
    "tensorramp_outbox_events": ("gauge", "Tracking events by kind and state.", {"kind": ("manual", "managed", "inference"), "state": ("pending", "leased", "delivered", "dead")}),
    "tensorramp_outbox_oldest_undelivered_seconds": ("gauge", "Age of the oldest pending or leased event. Absent if none.", {"kind": ("manual", "managed", "inference")}),
    "tensorramp_outbox_undelivered_attempts": ("gauge", "Delivery attempts recorded on events that are not delivered. Requeueing resets them.", {"kind": ("manual", "managed", "inference")}),
    "tensorramp_outbox_delivery_delay_seconds": ("summary", "Time from enqueueing to delivery, including outages. Not the request duration.", {"kind": ("manual", "managed", "inference")}),
    # People in the console, from the audit trail
    "tensorramp_console_actions_total": ("counter", "Actions people completed in the console or its command line.", {"action": tuple(dict.fromkeys(ACTIONS.values())) + ("other",)}),
    "tensorramp_console_refusals_total": ("counter", "Refused attempts. authentication: a wrong name or password; authorization: a signed-in account without the right, or a foreign tenant.", {"kind": REFUSALS}),
    # The nightly backup of a cluster, from what the backup itself writes into the audit trail
    "tensorramp_backup_scheduled": ("gauge", "1 if this deployment makes scheduled backups.", {}),
    "tensorramp_backup_last_success_timestamp_seconds": ("gauge", "Time of the newest complete scheduled backup. Absent if none.", {}),
    "tensorramp_backup_last_failure_timestamp_seconds": ("gauge", "Time of the newest failed scheduled backup. Absent if none.", {}),
    # Registered evidence. History, not live serving.
    "tensorramp_inference_benchmarks": ("gauge", "Registered inference benchmarks. Historical evidence, not live monitoring.", {"evidence_class": ("manual_gpu", "other"), "completeness": ("complete", "partial")}),
    "tensorramp_registry_records": ("gauge", "Registered evidence records.", {"record": ("manual_result", "managed_result", "artifact", "training_comparison", "training_comparison_pair", "inference_cell")}),
}
SELF = {
    "tensorramp_exporter_collection_success": ("gauge", "1 if the latest collection succeeded. If 0, control-plane metrics are absent.", {}),
    "tensorramp_exporter_collections_total": ("counter", "Collections since the exporter started.", {"result": ("success", "failure")}),
    "tensorramp_exporter_failures_total": ("counter", "Failed collections by reason.", {"reason": ("configuration", "connection", "timeout", "privilege", "role", "schema", "other")}),
    "tensorramp_exporter_collection_duration_seconds": ("gauge", "Duration of the latest collection, successful or not.", {}),
    "tensorramp_exporter_query_duration_seconds": ("gauge", "Duration of each query in the latest successful collection.", {"query": QUERY_NAMES}),
    "tensorramp_exporter_last_success_timestamp_seconds": ("gauge", "Unix time of the last successful collection. Absent before the first.", {}),
    "tensorramp_exporter_start_time_seconds": ("gauge", "Unix time at which the exporter started.", {}),
    "tensorramp_exporter_series": ("gauge", "Control-plane series in the latest collection.", {}),
}

_CLASS = "CASE WHEN w.simulated THEN 'simulated' ELSE 'physical' END"
_LEASE = """CASE WHEN {0} IS NULL THEN 'missing' WHEN {0} > now() THEN 'live'
    WHEN {0} > now() - make_interval(secs => %(stale)s) THEN 'overdue' ELSE 'stale' END"""


def _age(column):
    return f"extract(epoch FROM now() - {column})"


QUERIES = {
    "jobs": f"""SELECT CASE WHEN state = ANY(%(job_states)s) THEN state ELSE 'other' END,
            CASE WHEN state = 'running' THEN {_LEASE.format('lease_expires_at')} END,
            count(*), sum(execution_failures) FROM training_jobs GROUP BY 1, 2""",
    "queue": f"""SELECT CASE WHEN s.job_id IS NULL THEN 'unenrolled' WHEN s.launch_expires_at > now() THEN 'launching'
            WHEN s.next_attempt_at > now() THEN 'deferred' ELSE 'ready' END, count(*),
            count(*) FILTER (WHERE j.execution_failures > 0), max({_age('s.submitted_at')}), max({_age('s.next_attempt_at')})
        FROM training_jobs j LEFT JOIN supervised_jobs s ON s.job_id = j.id WHERE j.state = 'queued' GROUP BY 1""",
    "active": f"""SELECT {_CLASS}, CASE WHEN c.id IS NULL THEN 'none' ELSE 'present' END, count(*),
            max({_age('c.created_at')}), max({_age('w.heartbeat_at')})
        FROM training_jobs j JOIN workers w ON w.id = j.lease_worker_id
        LEFT JOIN latest_checkpoints l ON l.job_id = j.id LEFT JOIN managed_checkpoints c ON c.id = l.checkpoint_id
        WHERE j.state = 'running' AND j.lease_expires_at > now() GROUP BY 1, 2""",
    "events": """WITH e AS (SELECT CASE WHEN kind = ANY(%(kinds)s) THEN kind ELSE 'other' END AS kind,
            reason, restore_step, restore_seconds FROM tensorramp_monitoring.scheduling_events)
        SELECT kind, CASE WHEN kind = 'admission_rejected' AND NOT coalesce(reason = ANY(%(reasons)s), false)
            THEN 'other' ELSE reason END, count(*), count(*) FILTER (WHERE restore_step > 0), sum(restore_step),
            sum(restore_seconds) FILTER (WHERE restore_step > 0) FROM e GROUP BY 1, 2""",
    "admission_wait": """SELECT count(*), sum(e.queue_wait_seconds) FROM tensorramp_monitoring.scheduling_events e
        JOIN (SELECT min(id) AS id FROM tensorramp_monitoring.scheduling_events WHERE kind = 'resource_admitted' GROUP BY job_id) f USING (id)""",
    "next_claim": """SELECT CASE e.kind WHEN 'attempt_expired' THEN 'lease_expired' ELSE 'preemption' END, count(*),
            sum(extract(epoch FROM n.occurred_at - e.occurred_at)) FROM tensorramp_monitoring.scheduling_events e
        CROSS JOIN LATERAL (SELECT c.occurred_at FROM tensorramp_monitoring.scheduling_events c WHERE c.job_id = e.job_id AND c.id > e.id
            AND c.kind = 'attempt_claimed' ORDER BY c.id LIMIT 1) n
        WHERE e.kind IN ('attempt_expired', 'preemption_termination_confirmed') GROUP BY 1""",
    "attempts": """SELECT CASE WHEN state = ANY(%(attempt_states)s) THEN state ELSE 'other' END, count(*),
        (SELECT count(*) FROM managed_checkpoints) FROM execution_attempts GROUP BY 1""",
    "reservations": f"""SELECT {_CLASS}, CASE WHEN r.runtime_state = 'quarantined' THEN 'quarantined'
            WHEN r.runtime_state = 'reclaiming' THEN 'reclaiming'
            WHEN r.state = 'claimed' AND (j.state <> 'running' OR j.lease_token <> r.fencing_token) THEN 'orphaned'
            WHEN r.state = 'claimed' THEN {_LEASE.format('j.lease_expires_at')}
            WHEN s.launch_id IS DISTINCT FROM r.launch_id OR s.launch_expires_at IS NULL THEN 'orphaned'
            WHEN s.launch_expires_at > now() THEN 'starting' ELSE {_LEASE.format('s.launch_expires_at')} END, count(*),
            sum(r.cpu_millicores) / 1000.0, sum(r.ram_bytes), count(r.device_id), sum(r.vram_bytes)
        FROM resource_reservations r JOIN workers w ON w.id = r.worker_id JOIN training_jobs j ON j.id = r.job_id
        LEFT JOIN supervised_jobs s ON s.job_id = r.job_id WHERE r.state IN ('reserved', 'claimed') GROUP BY 1, 2""",
    "capacity": f"""SELECT {_CLASS}, CASE WHEN i.health = 'healthy'
            AND i.reported_at > now() - make_interval(secs => %(fresh)s) THEN 'usable' ELSE 'unusable' END,
            sum(i.cpu_millicores) / 1000, sum(i.ram_bytes),
            sum(i.gpus), sum(i.vram_bytes), sum(p.detected_cpu_millicores) / 1000.0, sum(p.detected_ram_bytes)
        FROM tensorramp_monitoring.worker_inventories i JOIN workers w ON w.id = i.worker_id
        LEFT JOIN local_cpu_pools p ON p.worker_id = w.id GROUP BY 1, 2""",
    "workers": f"""SELECT {_CLASS}, CASE WHEN i.worker_id IS NULL THEN 'unreported'
            WHEN i.health = 'healthy' THEN 'healthy' ELSE 'unhealthy' END,
            CASE WHEN w.heartbeat_at > now() - make_interval(secs => %(fresh)s) THEN 'fresh'
            WHEN w.heartbeat_at > now() - make_interval(secs => %(stale)s) THEN 'late' ELSE 'historical' END, count(*)
        FROM workers w LEFT JOIN tensorramp_monitoring.worker_inventories i ON i.worker_id = w.id GROUP BY 1, 2, 3""",
    "access": """SELECT 'credential', CASE WHEN revoked_at IS NOT NULL THEN 'revoked' WHEN expires_at <= now() THEN 'expired'
            ELSE 'valid' END, count(*) FROM worker_credentials GROUP BY 2
        UNION ALL SELECT 'dispatch', state, count(*) FROM dispatches GROUP BY 2
        UNION ALL SELECT 'polling', '', count(*) FROM supervisor_groups WHERE scheduler_poll_until > now()""",
    "preemption": """SELECT state, count(*), count(*) FILTER (WHERE deadline_at <= now()),
            sum(extract(epoch FROM checkpoint_accepted_at - requested_at)),
            sum(extract(epoch FROM termination_confirmed_at - checkpoint_accepted_at)),
            sum(extract(epoch FROM completed_at - termination_confirmed_at)),
            (SELECT coalesce(sum(preemptions_completed), 0) FROM supervised_jobs)
        FROM preemption_requests GROUP BY 1 UNION ALL
        SELECT NULL, 0, 0, 0, 0, 0, (SELECT coalesce(sum(preemptions_completed), 0) FROM supervised_jobs)""",
    "outbox": f"""SELECT result_kind, state, count(*), max({_age('created_at')}), sum(attempts),
            sum(extract(epoch FROM delivered_at - created_at)) FROM tracking_outbox GROUP BY 1, 2""",
    "registry": """SELECT 'benchmark', evidence_class, completeness, count(*) FROM inference_benchmarks GROUP BY 2, 3
        UNION ALL SELECT 'record', 'manual_result', NULL, count(*) FROM experiment_results
        UNION ALL SELECT 'record', 'managed_result', NULL, count(*) FROM managed_results
        UNION ALL SELECT 'record', 'artifact', NULL, count(*) FROM artifacts
        UNION ALL SELECT 'record', 'training_comparison', NULL, count(*) FROM experiment_comparisons
        UNION ALL SELECT 'record', 'training_comparison_pair', NULL, count(*) FROM experiment_comparison_pairs
        UNION ALL SELECT 'record', 'inference_cell', NULL, count(*) FROM inference_benchmark_cells""",
    "console": """SELECT CASE WHEN outcome = 'refused' THEN 'refused' ELSE 'done' END, CASE WHEN outcome = 'refused'
            THEN CASE WHEN action IN ('login', 'password_change') THEN 'authentication' ELSE 'authorization' END
            WHEN action = ANY(%(actions)s) THEN action ELSE 'other' END, count(*) FROM tensorramp_monitoring.console_events GROUP BY 1, 2
        UNION ALL SELECT 'blocked', CASE WHEN s.last_admission_reason = ANY(%(reasons)s) THEN s.last_admission_reason ELSE 'other' END, count(*)
            FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE j.state = 'queued' AND s.last_admission_reason IS NOT NULL
            AND s.next_attempt_at <= now() AND (s.launch_expires_at IS NULL OR s.launch_expires_at <= now()) GROUP BY 2
        UNION ALL SELECT 'target', CASE WHEN withdrawn_at IS NOT NULL THEN 'withdrawn' WHEN approved_at IS NULL THEN 'awaiting_approval'
            ELSE 'approved' END, count(*) FROM submission_targets GROUP BY 2""",
    # The time is in the name of the backup, "backup 20261230T023000Z", so the monitoring role needs no further right.
    "backups": """SELECT action, max(extract(epoch FROM to_timestamp(right(reason, 16), 'YYYYMMDD"T"HH24MISS"Z"') AT TIME ZONE current_setting('TimeZone') AT TIME ZONE 'UTC'))::float
        FROM tensorramp_monitoring.console_events WHERE action IN ('platform_backed_up', 'platform_backup_failed')
        AND reason ~ '^backup 20[0-9]{2}(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3])[0-5][0-9][0-5][0-9]Z$' GROUP BY 1""",
}
PARAMETERS = {"stale": STALE_SECONDS, "fresh": FRESH_SECONDS, "kinds": list(KINDS), "reasons": list(REASONS), "actions": list(ACTIONS),
              "job_states": ["queued", "running", "succeeded", "failed", "cancelled"],
              "attempt_states": ["running", "succeeded", "expired", "failed", "cancelled", "preempted"]}
# A monitoring role can read the listed columns and nothing else. See observability/monitoring_role.sql.
ROLE_CHECK = """SELECT r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls
    OR has_column_privilege('worker_credentials', 'secret_hash', 'SELECT')
    OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'
        AND c.relkind IN ('r', 'p') AND (has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
            OR has_any_column_privilege(c.oid, 'INSERT, UPDATE')))
    FROM pg_roles r WHERE r.rolname = current_user"""


class CollectionError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Samples:
    """Values checked against the declared metrics, so an undeclared name or label value cannot be published."""

    def __init__(self, declared):
        self.declared, self.values = declared, {}

    def set(self, name, value, suffix="", **labels):
        kind, _, allowed = self.declared[name]
        if labels.keys() != allowed.keys() or (suffix != "") != (kind == "summary"):
            raise ValueError(f"Wrong labels for {name}")
        for label, item in labels.items():
            if item not in allowed[label]:
                raise ValueError(f"Undeclared value for {name}")
        value = float(value)
        if not math.isfinite(value):
            raise ValueError(f"Value of {name} is not finite")
        series = self.values.setdefault(name, {})
        key = (suffix, tuple(labels[label] for label in allowed))
        # A row committed just after the transaction's clock was read can look a few microseconds old in the future.
        series[key] = series.get(key, 0.0) + max(value, 0.0)

    def zero(self, *names):
        """Known-empty groups are true zeros: PostgreSQL returns no row for them."""
        for name in names:
            kind, _, allowed = self.declared[name]
            combinations = [()]
            for options in allowed.values():
                combinations = [(*done, option) for done in combinations for option in options]
            for combination in combinations:
                for suffix in ("_sum", "_count") if kind == "summary" else ("",):
                    self.set(name, 0, suffix, **dict(zip(allowed, combination)))

    def summary(self, name, count, total, **labels):
        self.set(name, count, "_count", **labels)
        self.set(name, total or 0, "_sum", **labels)

    def __len__(self):
        return sum(map(len, self.values.values()))


def escape(value, quotes=False):
    value = value.replace("\\", "\\\\").replace("\n", "\\n")
    return value.replace('"', '\\"') if quotes else value


def render(samples):
    lines = []
    for name, series in samples.values.items():
        kind, text, allowed = samples.declared[name]
        lines += [f"# HELP {name} {escape(text)}", f"# TYPE {name} {kind}"]
        for (suffix, labels), value in series.items():
            pairs = ",".join(f'{key}="{escape(item, True)}"' for key, item in zip(allowed, labels))
            number = str(int(value)) if value.is_integer() and abs(value) < 2**53 else repr(value)
            lines.append(f"{name}{suffix}{'{' + pairs + '}' if pairs else ''} {number}")
    return "\n".join(lines) + "\n" if lines else ""


def translate(rows):
    """Turn the query results of one snapshot into samples."""
    s = Samples(METRICS)
    optional = {"tensorramp_queue_oldest_age_seconds", "tensorramp_queue_oldest_ready_seconds",
                "tensorramp_active_checkpoint_age_seconds", "tensorramp_active_heartbeat_age_seconds",
                "tensorramp_outbox_oldest_undelivered_seconds", "tensorramp_backup_last_success_timestamp_seconds",
                "tensorramp_backup_last_failure_timestamp_seconds"}
    s.zero(*(name for name in METRICS if name not in optional))
    for state, lease, count, failures in rows["jobs"]:
        s.set("tensorramp_jobs", count, state=state)
        s.set("tensorramp_execution_failures_total", failures)
        if lease:
            s.set("tensorramp_running_jobs", count, lease=lease)
    submitted, ready = [], []
    for status, count, retries, oldest, waiting in rows["queue"]:
        s.set("tensorramp_queue_jobs", count, status=status)
        s.set("tensorramp_jobs_awaiting_retry", retries)
        if status != "unenrolled":
            submitted.append(oldest)
        if status == "ready":
            ready.append(waiting)
    if submitted:
        s.set("tensorramp_queue_oldest_age_seconds", max(submitted))
    if ready:
        s.set("tensorramp_queue_oldest_ready_seconds", max(ready))
    heartbeats = {}
    for kind, checkpoint, count, age, heartbeat in rows["active"]:
        s.set("tensorramp_active_jobs", count, checkpoint=checkpoint, **{"class": kind})
        heartbeats[kind] = max(heartbeat, heartbeats.get(kind, heartbeat))
        if age is not None:
            s.set("tensorramp_active_checkpoint_age_seconds", age, **{"class": kind})
    for kind, heartbeat in heartbeats.items():
        s.set("tensorramp_active_heartbeat_age_seconds", heartbeat, **{"class": kind})
    for kind, reason, count, restores, updates, seconds in rows["events"]:
        s.set("tensorramp_scheduling_events_total", count, kind=kind)
        if reason is not None:
            s.set("tensorramp_admission_rejections_total", count, reason=reason)
        s.summary("tensorramp_restore_seconds", restores, seconds)
        s.set("tensorramp_restored_updates_total", updates or 0)
    (count, total), = rows["admission_wait"]
    s.summary("tensorramp_first_admission_wait_seconds", count, total)
    for after, count, total in rows["next_claim"]:
        s.summary("tensorramp_next_claim_delay_seconds", count, total, after=after)
    for index, (state, count, checkpoints) in enumerate(rows["attempts"]):
        if state == "running":
            s.set("tensorramp_attempts_running", count)
        else:
            s.set("tensorramp_attempts_finished_total", count, outcome=state)
        if index == 0:
            s.set("tensorramp_checkpoints_published_total", checkpoints)
    for kind, occupancy, count, cpu, memory, gpus, vram in rows["reservations"]:
        labels = {"class": kind, "occupancy": occupancy}
        for name, value in (("reservations", count), ("reserved_cpu_cores", cpu), ("reserved_memory_bytes", memory),
                            ("reserved_gpus", gpus), ("reserved_vram_bytes", vram)):
            s.set("tensorramp_" + name, value, **labels)
    for kind, inventory, cpu, memory, gpus, vram, host_cpu, host_memory in rows["capacity"]:
        labels = {"class": kind, "inventory": inventory}
        for name, value in (("cpu_cores", cpu), ("memory_bytes", memory), ("gpus", gpus), ("vram_bytes", vram)):
            s.set("tensorramp_capacity_" + name, value, **labels)
        s.set("tensorramp_host_detected_cpu_cores", host_cpu or 0, inventory=inventory)
        s.set("tensorramp_host_detected_memory_bytes", host_memory or 0, inventory=inventory)
    for kind, health, heartbeat, count in rows["workers"]:
        s.set("tensorramp_workers", count, health=health, heartbeat=heartbeat, **{"class": kind})
    for source, value, count in rows["access"]:
        if source == "credential":
            s.set("tensorramp_worker_credentials", count, status=value)
        elif source == "dispatch":
            s.set("tensorramp_dispatches", count, state=value)
        else:
            s.set("tensorramp_scheduler_polling_groups", count)
    for state, count, past, checkpoint, termination, reclamation, voluntary in rows["preemption"]:
        if state is None:
            s.set("tensorramp_voluntary_preemptions_total", voluntary)
        elif state in ("requested", "stopping", "termination_confirmed"):
            s.set("tensorramp_preemptions_active", count, state=state)
            if state != "termination_confirmed":
                s.set("tensorramp_preemptions_overdue", past)
        else:
            s.set("tensorramp_preemptions_finished_total", count, outcome=state)
            if state == "completed":
                for phase, total in (("checkpoint", checkpoint), ("termination", termination),
                                     ("reclamation", reclamation)):
                    s.summary("tensorramp_preemption_phase_seconds", count, total, phase=phase)
    oldest = {}
    for kind, state, count, age, attempts, delay in rows["outbox"]:
        s.set("tensorramp_outbox_events", count, kind=kind, state=state)
        if state == "delivered":
            s.summary("tensorramp_outbox_delivery_delay_seconds", count, delay, kind=kind)
        else:
            s.set("tensorramp_outbox_undelivered_attempts", attempts, kind=kind)
        if state in ("pending", "leased"):
            oldest[kind] = max(age, oldest.get(kind, age))
    for kind, age in oldest.items():
        s.set("tensorramp_outbox_oldest_undelivered_seconds", age, kind=kind)
    for source, value, count in rows["console"]:
        if source == "done":
            s.set("tensorramp_console_actions_total", count, action=ACTIONS.get(value, "other"))
        elif source == "refused":
            s.set("tensorramp_console_refusals_total", count, kind=value)
        elif source == "blocked":
            s.set("tensorramp_queue_blocked_jobs", count, reason=value)
        else:
            s.set("tensorramp_execution_targets", count, state=value)
    s.set("tensorramp_backup_scheduled", int(os.environ.get("TENSORRAMP_BACKUPS_SCHEDULED") == "true"))
    for action, moment in rows["backups"]:
        s.set(f"tensorramp_backup_last_{'success' if action == 'platform_backed_up' else 'failure'}_timestamp_seconds", moment)
    for source, value, completeness, count in rows["registry"]:
        if source == "record":
            s.set("tensorramp_registry_records", count, record=value)
        else:
            known = value if value in METRICS["tensorramp_inference_benchmarks"][2]["evidence_class"] else "other"
            s.set("tensorramp_inference_benchmarks", count, evidence_class=known, completeness=completeness)
    return s


def _reason(error):
    if isinstance(error, CollectionError):
        return error.reason
    if isinstance(error, (psycopg.errors.QueryCanceled, psycopg.errors.TransactionTimeout,
                          psycopg.errors.LockNotAvailable, psycopg.errors.ConnectionTimeout)):
        return "timeout"
    if isinstance(error, psycopg.errors.InsufficientPrivilege):
        return "privilege"
    if isinstance(error, (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn)):
        return "schema"
    if isinstance(error, (psycopg.OperationalError, psycopg.InterfaceError, OSError)):
        return "connection"
    return "other"


class Collector:
    def __init__(self, conninfo, *, allow_privileged=False, clock=time.time):
        self._conninfo, self._allow_privileged, self._clock = conninfo, allow_privileged, clock
        self._connection = None
        self._lock = threading.Lock()
        self._finished = None
        self._snapshot = Samples(METRICS)
        self._durations = {}
        self._totals = {"success": 0, "failure": 0}
        self._failures = dict.fromkeys(SELF["tensorramp_exporter_failures_total"][2]["reason"], 0)
        self._last_success, self._elapsed, self._started = None, 0.0, clock()
        self.succeeded = False

    def _connect(self):
        connection = psycopg.connect(self._conninfo, connect_timeout=CONNECT_SECONDS, autocommit=True,
                                     application_name="tensorramp-exporter", prepare_threshold=None)
        try:
            if not self._allow_privileged and connection.execute(ROLE_CHECK).fetchone()[0]:
                raise CollectionError("role")
        except BaseException:
            connection.close()
            raise
        return connection

    def _read(self):
        if self._connection is None or self._connection.closed:
            self._connection = self._connect()
        connection, expired = self._connection, threading.Event()

        def abandon():
            expired.set()
            try:  # wakes a read that no server-side timeout can end
                with socket.socket(fileno=os.dup(connection.fileno())) as duplicate:
                    duplicate.shutdown(socket.SHUT_RDWR)
            except (OSError, psycopg.Error):
                pass

        watchdog = threading.Timer(HARD_LIMIT_SECONDS, abandon)
        watchdog.daemon = True
        watchdog.start()
        rows, durations = {}, {}
        try:
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.execute(f"SET LOCAL transaction_timeout = {COLLECTION_MS}; SET LOCAL lock_timeout = 100; "
                               f"SET LOCAL statement_timeout = {STATEMENT_MS}; SET LOCAL jit = off; "
                               "SET LOCAL max_parallel_workers_per_gather = 0; SET LOCAL search_path = public")
            for name, query in QUERIES.items():
                started = time.perf_counter()
                cursor = connection.execute(query, PARAMETERS)
                rows[name] = cursor.fetchmany(MAX_ROWS + 1)
                if len(rows[name]) > MAX_ROWS:
                    raise CollectionError("other")
                durations[name] = time.perf_counter() - started
            connection.execute("COMMIT")
        except psycopg.Error:
            if expired.is_set():
                raise CollectionError("timeout") from None
            raise
        finally:
            watchdog.cancel()
        return rows, durations

    def collect(self, max_age=MIN_INTERVAL_SECONDS):
        """One collection at a time; callers that arrive meanwhile get its result."""
        with self._lock:
            if self._finished is not None and time.monotonic() - self._finished < max_age:
                return self._page()
            started = time.perf_counter()
            try:
                rows, durations = self._read()
                self._snapshot, self._durations = translate(rows), durations
                self.succeeded, self._last_success = True, self._clock()
                self._totals["success"] += 1
            except Exception as error:
                # The message may contain connection details, so only a bounded reason is kept.
                self._snapshot, self._durations, self.succeeded = Samples(METRICS), {}, False
                self._totals["failure"] += 1
                self._failures[_reason(error)] += 1
                self._disconnect()
            self._elapsed = time.perf_counter() - started
            self._finished = time.monotonic()
            return self._page()

    def _page(self):
        own = Samples(SELF)
        own.set("tensorramp_exporter_collection_success", int(self.succeeded))
        for result, count in self._totals.items():
            own.set("tensorramp_exporter_collections_total", count, result=result)
        for reason, count in self._failures.items():
            own.set("tensorramp_exporter_failures_total", count, reason=reason)
        own.set("tensorramp_exporter_collection_duration_seconds", self._elapsed)
        for query, seconds in self._durations.items():
            own.set("tensorramp_exporter_query_duration_seconds", seconds, query=query)
        if self._last_success is not None:
            own.set("tensorramp_exporter_last_success_timestamp_seconds", self._last_success)
        own.set("tensorramp_exporter_start_time_seconds", self._started)
        own.set("tensorramp_exporter_series", len(self._snapshot))
        return render(own) + render(self._snapshot)

    def _disconnect(self):
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def close(self):
        with self._lock:
            self._disconnect()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, collector):
        self.collector = collector
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        pass  # a scraper that disconnects is not an exporter failure


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    server_version, sys_version = "tensorramp-exporter", ""

    def do_GET(self):
        status, kind = 200, "text/plain; charset=utf-8"
        if self.path == "/metrics":
            body, kind = self.server.collector.collect(), "text/plain; version=0.0.4; charset=utf-8"
        elif self.path == "/healthz":
            body = "ok\n"
        elif self.path == "/readyz":
            self.server.collector.collect(max_age=READY_SECONDS if self.server.collector.succeeded else 1.0)
            status, body = (200, "ready\n") if self.server.collector.succeeded else (503, "database not readable\n")
        else:
            status, body = 404, "not found\n"
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def database_url(environment):
    """The exporter has its own setting and never falls back to the application's credentials."""
    value, path = (environment.get("TENSORRAMP_EXPORTER_DATABASE_URL" + end) for end in ("", "_FILE"))
    if bool(value) == bool(path):
        raise CollectionError("configuration")
    if path:
        value = Path(path).read_text().strip()
    value = value.replace("postgresql+psycopg://", "postgresql://", 1)
    if not re.match(r"postgresql://[^/]+/[^/?]+$", value):
        raise CollectionError("configuration")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9464)
    parser.add_argument("--allow-container-network", action="store_true",
                        help="permit a non-loopback address; only for a private container network")
    parser.add_argument("--allow-privileged-role", action="store_true",
                        help="accept a role that can write; only for tests on a disposable database")
    args = parser.parse_args(argv)
    try:
        if not ip_address(args.host).is_loopback and not args.allow_container_network:
            raise ValueError
        conninfo = database_url(os.environ)
    except CollectionError:
        print("Set exactly one of TENSORRAMP_EXPORTER_DATABASE_URL and TENSORRAMP_EXPORTER_DATABASE_URL_FILE to a "
              "postgresql:// URL without options", file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print("Refused: the address is not loopback, or the credential file is unreadable", file=sys.stderr)
        return 2
    collector = Collector(conninfo, allow_privileged=args.allow_privileged_role)
    server = Server((args.host, args.port), collector)
    print(f"tensorramp exporter listening on {args.host}:{server.server_address[1]}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        collector.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

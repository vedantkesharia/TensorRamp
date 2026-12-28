-- Narrow read-only projections, so the monitoring role never sees tenant, container or device IDs, names or accounts.
-- Applied before monitoring_role.sql. They belong to monitoring, not to the Alembic schema: a migration that changes
-- these tables must drop the schema first (monitoring_role_remove.sql) and apply this file again afterwards.
CREATE SCHEMA IF NOT EXISTS tensorramp_monitoring;
CREATE OR REPLACE VIEW tensorramp_monitoring.scheduling_events AS
SELECT id, job_id, kind, occurred_at,
    CASE WHEN kind = 'admission_rejected' THEN details->>'reason' END AS reason,
    CASE WHEN kind = 'worker_ready' THEN (details->>'restore_step')::numeric END AS restore_step,
    CASE WHEN kind = 'worker_ready' THEN (details->>'restore_seconds')::numeric END AS restore_seconds,
    CASE WHEN kind = 'resource_admitted' THEN (details->>'queue_wait_seconds')::numeric END AS queue_wait_seconds
FROM public.scheduling_events;
CREATE OR REPLACE VIEW tensorramp_monitoring.worker_inventories AS
SELECT worker_id, reported_at, report->>'health' AS health, (report->>'cpu_millicores')::numeric AS cpu_millicores,
    (report->>'ram_bytes')::numeric AS ram_bytes, d.gpus, d.vram_bytes
FROM public.worker_inventories CROSS JOIN LATERAL (
    SELECT count(*) AS gpus, coalesce(sum((x->>'allocatable_vram_bytes')::numeric), 0) AS vram_bytes
    FROM json_array_elements(report->'devices') x) d;
-- What people did in the console, without who did it or to what.
CREATE OR REPLACE VIEW tensorramp_monitoring.console_events AS SELECT action, outcome, reason FROM public.console_audit_events;

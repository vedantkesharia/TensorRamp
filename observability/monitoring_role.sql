-- Least-privilege role for the metrics exporter. It can connect to ONE database and read the columns listed below.
-- Needs explicit approval for a persistent database. Always use scripts/monitoring_role.py: it applies
-- monitoring_views.sql first, records the previous database privileges and stores the password in a private file.
-- Removal: observability/monitoring_role_remove.sql
\set ON_ERROR_STOP on
SELECT current_database() AS this \gset
BEGIN;

SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 3', :'role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \gexec

-- Defaults only: a session can change them. The grants below are the actual restriction.
ALTER ROLE :"role" SET default_transaction_read_only = on;
ALTER ROLE :"role" SET statement_timeout = '2s';
ALTER ROLE :"role" SET transaction_timeout = '10s';
ALTER ROLE :"role" SET lock_timeout = '100ms';
ALTER ROLE :"role" SET idle_in_transaction_session_timeout = '10s';

-- PostgreSQL lets every role connect to every database and create temporary tables there. Take that away on this
-- server and allow this one connection. The application role is a superuser and is not affected. A database created
-- later has the default again.
SELECT format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', datname) FROM pg_database WHERE datallowconn \gexec
GRANT CONNECT ON DATABASE :"this" TO :"role";

GRANT USAGE ON SCHEMA public TO :"role";
-- Exactly the columns the exporter reads. Not granted: credential hashes, job specifications, paths and URIs, payloads,
-- container, tenant and device IDs, accounts, prompts and results. Two JSON columns and the audit trail are read through narrow views only.
GRANT USAGE ON SCHEMA tensorramp_monitoring TO :"role";
GRANT SELECT ON tensorramp_monitoring.scheduling_events, tensorramp_monitoring.worker_inventories,
    tensorramp_monitoring.console_events TO :"role";
GRANT SELECT (id, state, lease_expires_at, lease_worker_id, lease_token, execution_failures) ON training_jobs TO :"role";
GRANT SELECT (job_id, launch_id, launch_expires_at, next_attempt_at, submitted_at, preemptions_completed, last_admission_reason) ON supervised_jobs TO :"role";
GRANT SELECT (id, simulated, heartbeat_at) ON workers TO :"role";
GRANT SELECT (job_id, checkpoint_id) ON latest_checkpoints TO :"role";
GRANT SELECT (id, created_at) ON managed_checkpoints TO :"role";
GRANT SELECT (state) ON execution_attempts TO :"role";
GRANT SELECT (job_id, worker_id, device_id, launch_id, fencing_token, cpu_millicores, ram_bytes, vram_bytes, state, runtime_state) ON resource_reservations TO :"role";
GRANT SELECT (worker_id, detected_cpu_millicores, detected_ram_bytes) ON local_cpu_pools TO :"role";
GRANT SELECT (expires_at, revoked_at) ON worker_credentials TO :"role";
GRANT SELECT (state) ON dispatches TO :"role";
GRANT SELECT (scheduler_poll_until) ON supervisor_groups TO :"role";
GRANT SELECT (approved_at, withdrawn_at) ON submission_targets TO :"role";
GRANT SELECT (state, requested_at, deadline_at, checkpoint_accepted_at, termination_confirmed_at, completed_at) ON preemption_requests TO :"role";
GRANT SELECT (result_kind, state, attempts, created_at, delivered_at) ON tracking_outbox TO :"role";
GRANT SELECT (evidence_class, completeness) ON inference_benchmarks TO :"role";
GRANT SELECT (name) ON inference_benchmark_cells TO :"role";
GRANT SELECT (id) ON experiment_results, managed_results, artifacts, experiment_comparisons, experiment_comparison_pairs TO :"role";

COMMIT;

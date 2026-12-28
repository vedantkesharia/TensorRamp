-- Undo monitoring_role.sql and monitoring_views.sql in the current database. Run through scripts/monitoring_role.py,
-- which can also restore the recorded database privileges exactly.
\set ON_ERROR_STOP on
BEGIN;
DROP OWNED BY :"role";
DROP ROLE :"role";
DROP VIEW IF EXISTS tensorramp_monitoring.scheduling_events, tensorramp_monitoring.worker_inventories, tensorramp_monitoring.console_events;
DROP SCHEMA IF EXISTS tensorramp_monitoring;
COMMIT;

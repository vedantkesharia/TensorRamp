#!/bin/sh
# One backup into a newly installed cluster: restore.sh NAME. Started by scripts/kubernetes_local.py restore, or by hand as in
# docs/BACKUP_AND_RECOVERY.md, while API, worker server, publisher, console and exporter are scaled to 0. Replaces nothing: it refuses when a job or a checkpoint exists.
set -eu
# Wait for the database. A cluster may refuse a new pod's connections until its network rules know the pod.
tries=0
until pg_isready -q -t 2; do
  tries=$((tries + 1))
  [ "$tries" -lt 60 ] || { echo "The database is not reachable" >&2; exit 1; }
  sleep 1
done
# Reachable.
from=/backups/$1
cd "$from"
sha256sum --quiet -c SHA256SUMS
[ "$(psql -qAtc 'SELECT count(*) FROM training_jobs')" = 0 ] || { echo "The database already holds jobs" >&2; exit 1; }
[ -z "$(find /data/store -type f | head -n 1)" ] || { echo "The checkpoint store already holds files" >&2; exit 1; }
# The database stays, with the rights of its accounts; only its empty tables are replaced.
pg_restore --clean --if-exists --no-owner --exit-on-error --single-transaction -d "$PGDATABASE" database.dump
tar -C /data -xf store.tar
# The store is a new directory on a new volume. Nobody who could sign in before the loss still can: people sign in again, workers are enrolled again.
psql -qAt -v ON_ERROR_STOP=1 -v device="$(stat -c %d /data/store)" -v inode="$(stat -c %i /data/store)" -v name="$1" <<'SQL'
BEGIN;
SET LOCAL session_replication_role = replica;
UPDATE snapshot_stores SET device = :device, inode = :inode WHERE root = '/data/store';
UPDATE console_sessions SET ended_at = clock_timestamp(), end_reason = 'restored' WHERE ended_at IS NULL;
UPDATE worker_certificates SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
UPDATE worker_credentials SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
UPDATE worker_identities SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
INSERT INTO console_audit_events (origin, action, outcome, reason) VALUES ('command_line', 'platform_restored', 'done', 'backup ' || :'name');
COMMIT;
SQL
echo "restored $1: $(psql -qAtc 'SELECT count(*) FROM training_jobs') jobs, $(find /data/store -type f | wc -l) files"

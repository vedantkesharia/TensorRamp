#!/bin/sh
# One backup into a newly installed cluster: restore.sh NAME [unproven]. Started by scripts/kubernetes_local.py restore, or by hand as in
# docs/BACKUP_AND_RECOVERY.md, while API, worker server, publisher, console and exporter are scaled to 0. Replaces nothing: it refuses when a job or a checkpoint exists.
# Everything becomes visible in one transaction, together with the end of all sessions and worker identities. Before that the services
# would only see the empty platform, and after a failure or a kill the same command can be repeated.
set -eu
# Wait for the database. A cluster may refuse a new pod's connections until its network rules know the pod.
tries=0
until pg_isready -q -t 2; do
  tries=$((tries + 1))
  [ "$tries" -lt 60 ] || { echo "The database is not reachable" >&2; exit 1; }
  sleep 1
done
# Reachable.
umask 077
stop() { echo "$1" >&2; exit 1; }
name=$1 from=/backups/$1 work=/data/.restoring
case "$name" in *[!0-9TZ]*|"") stop "Not the name of a backup" ;; esac
[ "$(psql -qAtc 'SELECT count(*) FROM training_jobs')" = 0 ] || stop "NOTHING CHANGED: the database already holds jobs"
if [ -d "$work" ]; then  # of an attempt that did not finish: no job is visible, so whatever is in the store came from it
  find /data/store -mindepth 1 -delete
  rm -rf "$work"
fi
[ -z "$(find /data/store -type f | head -n 1)" ] || stop "NOTHING CHANGED: the checkpoint store already holds files"
cd "$from"
if [ "${2:-}" != unproven ]; then
  [ -f SIGNATURE ] || stop "This backup carries no proof of where it comes from"
  made=$(perl -MDigest::SHA=hmac_sha256_hex -e 'local $/; open K, "<", "/key/key" or die; $k = <K>; print hmac_sha256_hex("tensorramp-backup-1\n$ARGV[0]\n" . <STDIN>, $k)' "$name" <SHA256SUMS)
  [ "$made" = "$(cat SIGNATURE)" ] || stop "This backup was not made with the key of this platform, or it was changed or renamed"
fi
case "$(cut -c67- SHA256SUMS | LC_ALL=C sort | tr '\n' ' ')" in
  "database.dump files jobs store.tar "|"database.dump jobs store.tar ") ;;  # the second form: made before 2026-12-31
  *) [ "${2:-}" = unproven ] || stop "The list of files is not complete" ;;
esac
sha256sum --quiet -c SHA256SUMS
# Only plain files and folders below store/, each once.
tar -tvf store.tar | cut -c1 | grep -qv '^[-d]$' && stop "The archive holds something that is not a file or folder"
tar -tf store.tar | grep -Evq '^store(/[A-Za-z0-9._-]+)*/?$' && stop "The archive names a file outside the store"
tar -tf store.tar | grep -Eq '(^|/)\.\.?(/|$)' && stop "The archive names a file outside the store"
[ -z "$(tar -tf store.tar | sort | uniq -d)" ] || stop "The archive holds a file twice"
mkdir "$work"
tar -C "$work" --no-same-owner --no-same-permissions -xf store.tar
[ -d "$work/store" ] || stop "The archive holds no store"
chmod 700 "$work/store"
pg_restore --clean --if-exists --no-owner -f "$work/database.sql" database.dump
# Run inside the transaction with the files that the restored database names.
cat >"$work/finish.sh" <<'SH'
set -eu
cd /data/.restoring/store
if [ -s ../named ]; then sha256sum --quiet --strict -c ../named >&2; fi
while read -r file; do [ -f "$file" ] || { echo "$file: FAILED, not there" >&2; exit 1; }; done <../present  # no hash was recorded for these
find /data/store -depth -type d -empty -delete  # refuses to go on if a file is there after all
mv /data/.restoring/store /data/store
sync
echo true
SH
cat >"$work/after.sql" <<'SQL'
SET LOCAL search_path = public;
-- Everything the database names, as in backup.sh. Backups made before 2026-12-31 were not checked for it.
CREATE TEMPORARY VIEW named AS SELECT uri || '/' || (r->>'path') AS uri, r->>'sha256' AS sha256 FROM managed_checkpoints, json_array_elements(artifact_manifest) r
  UNION SELECT uri, sha256 FROM artifacts UNION SELECT archive_uri, archive_sha256 FROM inference_benchmarks
  UNION SELECT bundle_uri, NULL FROM experiment_comparisons UNION SELECT bundle_uri, NULL FROM experiment_comparison_pairs;
SELECT count(*) = 0 AS inside FROM named WHERE uri !~ '^file:///data/store(/[A-Za-z0-9._-]+)+$' OR uri ~ '/\.\.?(/|$)' OR sha256 !~ '^[0-9a-f]{64}$' \gset
\if :inside
\else
  \warn The backup names a file outside the store
  SELECT 1 / 0;
\endif
\pset tuples_only on
\pset format unaligned
\o /data/.restoring/named
SELECT sha256 || '  ' || substr(uri, length('file:///data/store/') + 1) FROM named WHERE sha256 IS NOT NULL;
\o /data/.restoring/present
SELECT substr(uri, length('file:///data/store/') + 1) FROM named WHERE sha256 IS NULL;
\o
DROP VIEW named;
SET LOCAL session_replication_role = replica;
UPDATE snapshot_stores SET device = :device, inode = :inode WHERE root = '/data/store';
UPDATE console_sessions SET ended_at = clock_timestamp(), end_reason = 'restored' WHERE ended_at IS NULL;
UPDATE worker_certificates SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
UPDATE worker_credentials SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
UPDATE worker_identities SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL;
INSERT INTO console_audit_events (origin, action, outcome, reason) VALUES ('command_line', 'platform_restored', 'done', 'backup ' || :'name');
\set complete `sh /data/.restoring/finish.sh || echo false`
\if :complete
\else
  \warn A file of the store is missing or differs from the database
  SELECT 1 / 0;
\endif
SQL
psql -qAt -1 -v ON_ERROR_STOP=1 -v device="$(stat -c %d "$work/store")" -v inode="$(stat -c %i "$work/store")" -v name="$name" -o /dev/null -f "$work/database.sql" -f "$work/after.sql"
rm -rf "$work"
echo "restored $name: $(psql -qAtc 'SELECT count(*) FROM training_jobs') jobs, $(find /data/store -type f | wc -l) files"

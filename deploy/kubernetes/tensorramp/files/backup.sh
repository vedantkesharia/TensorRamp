#!/bin/sh
# One backup of a cluster: the database first, then the checkpoint files, which never change once they are published. A backup gets
# its name only when it is complete. Environment: PGHOST, PGUSER, PGPASSWORD, PGDATABASE, KEEP. Volumes: /data (read only), /backups,
# /key (the key that proves a backup; it is not on the volume of the backups, so who can change those cannot sign them).
set -eu
# Wait for the database. A cluster may refuse a new pod's connections until its network rules know the pod.
tries=0
until pg_isready -q -t 2; do
  tries=$((tries + 1))
  [ "$tries" -lt 60 ] || { echo "The database is not reachable" >&2; exit 1; }
  sleep 1
done
# Reachable.
stamp=$(date -u +%Y%m%dT%H%M%SZ)
record() { psql -qAt -v ON_ERROR_STOP=1 -c "INSERT INTO console_audit_events (origin, action, outcome, reason) VALUES ('command_line', '$1', 'done', 'backup $stamp')"; }
trap 'code=$?; [ "$code" -eq 0 ] || record platform_backup_failed || true' EXIT
umask 077
sign() { perl -MDigest::SHA=hmac_sha256_hex -e 'local $/; open K, "<", "/key/key" or die; $k = <K>; length $k >= 32 or die "short key"; print hmac_sha256_hex("tensorramp-backup-1\n$ARGV[0]\n" . <STDIN>, $k)' "$1"; }
rm -rf /backups/unfinished-*
new=/backups/unfinished-$stamp
mkdir "$new"
pg_dump --format=custom --no-password --file="$new/database.dump"
pg_restore --list "$new/database.dump" >/dev/null
# Status 1 means that an upload in progress changed or disappeared. Nothing in the database refers to it.
tar -C /data --exclude=store/.worker-staging -cf "$new/store.tar" store || [ $? -eq 1 ]
tar -tf "$new/store.tar" >/dev/null
psql -qAtc 'SELECT count(*) FROM training_jobs' >"$new/jobs"
(cd "$new" && sha256sum database.dump store.tar jobs >SHA256SUMS && sha256sum --quiet -c SHA256SUMS)
sign "$stamp" <"$new/SHA256SUMS" >"$new/SIGNATURE"
sync
mv "$new" "/backups/$stamp"
# Only proven backups count and only they are removed. Jobs are never deleted, so a backup with more jobs than this one is from
# before a loss: it stays until a person decides.
proven=0
for old in $(ls -1d /backups/2* | sort -r); do
  if [ ! -f "$old/SIGNATURE" ] || [ "$(sign "${old##*/}" <"$old/SHA256SUMS")" != "$(cat "$old/SIGNATURE")" ]; then
    echo "not proven, kept: ${old##*/}"
  elif [ "$proven" -lt "$KEEP" ]; then
    proven=$((proven + 1))
  elif [ "$(cat "$old/jobs")" -gt "$(cat "/backups/$stamp/jobs")" ]; then
    echo "has more jobs than today, kept: ${old##*/}"
  else
    rm -rf "$old"
  fi
done
record platform_backed_up
echo "backup $stamp $(du -sk "/backups/$stamp" | cut -f1) KiB, $proven kept"

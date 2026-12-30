#!/bin/sh
# One backup of a cluster: the database first, then the checkpoint files, which never change once they are published. A backup gets
# its name only when it is complete. Environment: PGHOST, PGUSER, PGPASSWORD, PGDATABASE, KEEP. Volumes: /data (read only), /backups.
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
stamp=$(date -u +%Y%m%dT%H%M%SZ)
rm -rf /backups/unfinished-*
new=/backups/unfinished-$stamp
mkdir "$new"
pg_dump --format=custom --no-password --file="$new/database.dump"
pg_restore --list "$new/database.dump" >/dev/null
# Status 1 means that an upload in progress changed or disappeared. Nothing in the database refers to it.
tar -C /data -cf "$new/store.tar" store || [ $? -eq 1 ]
tar -tf "$new/store.tar" >/dev/null
(cd "$new" && sha256sum database.dump store.tar >SHA256SUMS && sha256sum --quiet -c SHA256SUMS)
sync
mv "$new" "/backups/$stamp"
ls -1d /backups/2* | head -n "-$KEEP" | xargs -r rm -rf
echo "backup $stamp $(du -sk "/backups/$stamp" | cut -f1) KiB, $(ls -1d /backups/2* | wc -l) kept"

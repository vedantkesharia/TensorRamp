#!/bin/sh
# One backup of a cluster: the database first, then the checkpoint files, which never change once they are published. A backup gets
# its name only when it is complete: every file that the database names was read back from the archive with the recorded hash. Environment: PGHOST, PGUSER, PGPASSWORD, PGDATABASE, KEEP. Volumes: /data (read only), /backups,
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
new=/backups/unfinished-$stamp
trap 'code=$?; [ "$code" -eq 0 ] || { rm -rf "$new"; record platform_backup_failed || true; }' EXIT
trap 'exit 143' TERM INT
stop() { echo "NO BACKUP: $1" >&2; exit 1; }
umask 077
sign() { perl -MDigest::SHA=hmac_sha256_hex -e 'local $/; open K, "<", "/key/key" or die; $k = <K>; length $k >= 32 or die "short key"; print hmac_sha256_hex("tensorramp-backup-1\n$ARGV[0]\n" . <STDIN>, $k)' "$1"; }
rm -rf /backups/unfinished-*
mkdir "$new"
pg_dump --format=custom --no-password --file="$new/database.dump"
pg_restore -f /dev/null "$new/database.dump"  # reads all of it
# What the database names, asked after the dump and before the archive: rows and files of checkpoints are never removed, so this holds
# everything the dump names, and the archive must hold it too. 64 dashes: a file without a recorded hash, it only has to be there.
named="SELECT uri || '/' || (r->>'path') AS uri, r->>'sha256' AS sha256 FROM managed_checkpoints, json_array_elements(artifact_manifest) r
  UNION SELECT uri, sha256 FROM artifacts UNION SELECT archive_uri, archive_sha256 FROM inference_benchmarks
  UNION SELECT bundle_uri, repeat('-', 64) FROM experiment_comparisons UNION SELECT bundle_uri, repeat('-', 64) FROM experiment_comparison_pairs"
psql -qAt -v ON_ERROR_STOP=1 -c "SELECT uri FROM ($named) n WHERE uri !~ '^file:///data/store(/[A-Za-z0-9._-]+)+\$' OR uri ~ '/\\.\\.?(/|\$)' LIMIT 1" >/tmp/outside
[ ! -s /tmp/outside ] || stop "the database names a file outside the store: $(cat /tmp/outside)"
psql -qAt -v ON_ERROR_STOP=1 -c "SELECT sha256 || '  ' || substr(uri, length('file:///data/') + 1) FROM ($named) n ORDER BY 1" >"$new/files"
# Status 1 means that an upload in progress changed or disappeared. Whether anything that counts is missing is checked below.
tar -C /data --exclude=store/.worker-staging -cf "$new/store.tar" store || [ $? -eq 1 ]
# The restore accepts plain files and folders only.
tar -tvf "$new/store.tar" >/tmp/listed
if cut -c1 /tmp/listed | grep -qv '^[-d]$'; then stop "the store holds something that is not a file or folder"; fi
# shellcheck disable=SC2016  # expanded by the shell that tar starts for each file
tar -xf "$new/store.tar" --to-command='printf "%s  %s\n" "$(sha256sum | cut -c1-64)" "$TAR_FILENAME"' >/tmp/archived
perl -e 'open A, "<", $ARGV[0] or die; while (<A>) { chomp; $has{substr $_, 66} = substr $_, 0, 64 }
  open N, "<", $ARGV[1] or die; while (<N>) { chomp; ($sum, $name) = (substr($_, 0, 64), substr($_, 66));
    print "$name\n" unless exists $has{$name} && ($sum eq "-" x 64 || $sum eq $has{$name}) }' /tmp/archived "$new/files" >/tmp/missing
[ ! -s /tmp/missing ] || stop "$(wc -l </tmp/missing) files that the database names are missing from the backup or differ, first: $(head -n 1 /tmp/missing)"
psql -qAtc 'SELECT count(*) FROM training_jobs' >"$new/jobs"
(cd "$new" && sha256sum database.dump files jobs store.tar >SHA256SUMS && sha256sum --quiet -c SHA256SUMS)
sign "$stamp" <"$new/SHA256SUMS" >"$new/SIGNATURE"
sync
mv "$new" "/backups/$stamp"
# Only backups that are proven, complete and still readable count, and nothing is removed before KEEP of them exist. Jobs are never
# deleted, so a backup with more jobs than this one is from before a loss: it stays until a person decides.
intact() { (cd "$1" && sha256sum --quiet --strict -c "${2:-SHA256SUMS}") >/dev/null 2>&1; }
good=0
for old in $(ls -1d /backups/2* | sort -r); do
  if [ ! -f "$old/SIGNATURE" ] || [ "$(sign "${old##*/}" <"$old/SHA256SUMS")" != "$(cat "$old/SIGNATURE")" ]; then
    echo "not proven, kept: ${old##*/}"
  elif [ "$good" -ge "$KEEP" ]; then
    grep ' jobs$' "$old/SHA256SUMS" >/tmp/count
    if ! intact "$old" /tmp/count || [ "$(cat "$old/jobs")" -gt "$(cat "/backups/$stamp/jobs")" ]; then
      echo "has more jobs than today, or their number is damaged, kept: ${old##*/}"
    else
      rm -rf "$old"
    fi
  elif ! grep -q ' files$' "$old/SHA256SUMS"; then
    echo "from before backups were checked for missing files, does not count, kept for now: ${old##*/}"
  elif ! intact "$old"; then
    echo "damaged, does not count, kept for now: ${old##*/}" >&2
  else
    good=$((good + 1))
  fi
done
record platform_backed_up
echo "backup $stamp $(du -sk "/backups/$stamp" | cut -f1) KiB, $(wc -l <"/backups/$stamp/files") named files found, $good good ones kept"

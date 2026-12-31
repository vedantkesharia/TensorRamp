# Backup and recovery

**Status (2026-12-28 UTC): locally verified** on one Mac: a lost platform with an interrupted CPU job was restored and the job finished with the same result. Another machine: not tried.

## Make a backup

```sh
sh scripts/tensorramp.sh backup                         # asks for a passphrase
sh scripts/tensorramp.sh backup --output /Volumes/DISK/tensorramp-NAME
sh scripts/tensorramp.sh check-backup FOLDER --manifest HASH
```

The platform may keep running. **Write down two things in another place:** the passphrase, and the manifest hash that is printed last. The folder `.local/backups` is on the same disk as the original, so copy backups elsewhere. There is no schedule and nothing is deleted automatically. A file that the database names but that is missing or changed ends the backup.

**Keep a third thing elsewhere: `.local/backup-key`.** It proves that a backup is yours. `check-backup` and `restore` refuse one that it does not prove. It is never written into a backup.

| The backup | Do |
|---|---|
| Made on this machine | Nothing: the key is found |
| Made on another machine | `--key FILE` with its key, or `--manifest HASH` with the hash you wrote down |
| Older than this rule, hash not written down | `--accept-unproven`. **Then nothing shows whether somebody changed it** |

| Included | How |
|---|---|
| Database: jobs, attempts, results, registry, outbox, tenants, accounts, roles, audit trail | `pg_dump`, one snapshot |
| Checkpoints | All of the registered store |
| Registered evidence files | Each one named by the database; `--without-evidence` leaves them out and lists them |
| MLflow | Its database, copied while it runs, and its files |
| Settings | Worker offer, HTTPS, remote workers, mail server |
| Passwords and keys: `.env`, role files, console certificates, Grafana | One file, encrypted with the passphrase (Argon2id, AES-256-GCM). Without a passphrase they are left out |
| Authority of remote workers | Included and encrypted when set up with `remote-workers`; from another folder with `--secret-folder FOLDER` |

**Not included:** Prometheus history, Grafana's own database (dashboards are in Git), logs, alert journal, Docker images, the source code.

`manifest.json` holds the SHA-256 of every file, the number of rows and a hash of every table, the schema revision, and the versions of PostgreSQL and MLflow. **The database, checkpoints and evidence are not encrypted.** The folder is private to your user; put it on an encrypted disk.

**Consistency:** first the database, then the files. So a file may be newer than the database, but none can be missing; if one is, the backup stops. MLflow comes last. At worst a delivery is repeated, and that changes nothing.

## Restore

A restore writes only into the **empty** environment `restored` (ports 3130, 8030, 5130). It never replaces anything. The database gets its final name as the very last step. If a restore is interrupted, even by `kill -9` or a power cut, `start` and `setup` refuse; **the same command repeats it** and first removes what the interrupted one left.

```sh
sh scripts/tensorramp.sh --environment restored restore FOLDER --manifest HASH
sh scripts/tensorramp.sh --environment restored start
```

| Option | Effect |
|---|---|
| none | To look at the data. No worker is set up; the original may go on |
| `--take-over` | The restored platform continues the jobs. **The original must never run again.** Refused while its worker or containers run |
| `--keep-remote-workers` | Remote workers stay valid. Only if none was revoked since the backup |

Afterwards every table is compared with the manifest and every registered file with its recorded hash.

**What a restore changes on purpose:** all sessions end, remote workers need a new invitation, paths are rewritten, and the audit trail gets the entry `platform_restored`.

**What you must repeat:** everything decided after the backup. An account locked later is open again, an old password is valid again, a withdrawn target is approved again.

**On a new machine:** install as in `LINUX_INSTALLATION.md`, then

1. `restore-secrets FOLDER --to NEW_FOLDER` if you need old keys. A new machine works with new passwords; `setup` creates them.
2. `restore`, with `--take-over` if the old machine is gone for good.
3. `worker`, to offer the capacity of the new machine.

**Limit:** the new machine cannot prove that containers of the lost one ended. Jobs that were running there stay held. This is the rule that no capacity is released without proof, not a fault. Submit such jobs again.

## Compatibility

| Backup | Restore |
|---|---|
| Older schema | Migrated forward after the comparison |
| Newer schema than the code | Refused |
| Other MLflow version | The same version or a newer patch of it (2.22.1 to 2.22.5) is accepted; anything else is refused, because MLflow changes its database itself |
| PostgreSQL | Tested with 17 to 17 |
| Kubernetes | Own nightly job, see below |
| AWS experiment | None: it is thrown away after its evidence is copied |

## In a cluster

`backup.enabled` in the chart starts a job every night: `pg_dump`, then the checkpoint store, signed with a key from the secret `tensorramp-backup-key`, on their own volume. A failed run is never shown as a backup.

- **Complete or not at all:** the archive is read back. If a checkpoint or another file that the database names is missing or differs, there is no backup, the alert `TensorRampBackupFailed` fires, and no older backup is removed. **Then act:** the log of the job names the first such file. Get it back from the last good backup.

- **Seven are kept** (`backup.keep`). Only proven, complete ones that can still be read count, and one that holds more jobs than the new one is never removed: an empty database must not push out the good backups. Damaged ones, and signed ones from before 2026-12-31, stay until seven good ones exist, so for a while there can be more than seven: watch the space.
- **Alerts:** `TensorRampBackupFailed`, `TensorRampBackupStale` (last success older than 26 hours), `TensorRampBackupMissing` (switched on, but none for 26 hours).
- **Copy the key too:** `.local/k8s/private/backup-key`. With the cluster its secret is gone, and backups without a key are only accepted with `--accept-unproven`.

 The drill `disaster` runs this job, deletes the volumes of database and checkpoints, installs again and restores.

**Not encrypted, and in the same cluster:** copy the backups out and encrypt them. MLflow, passwords and authorities are not included; in the drill they survived on their own volume and in the private folder.

```sh
kubectl -n tensorramp-control create job backup-now --from=cronjob/backup         # one backup now; its log names it
python scripts/kubernetes_local.py restore --name 20261229T224023Z               # into a newly installed, empty release
```

`restore` stops API, worker server, publisher, console and exporter, runs `files/restore.sh` of the chart in the pod of the backup job, and starts them again **only after a complete restore**. It checks the signature, the exact list of files and every entry of the archive before it unpacks, and **refuses when a job or a checkpoint file exists**. Database, revoked sessions and workers, and the comparison of **every file that the database names** (not only checkpoints; also in older signed backups, and with `--accept-unproven`) are one transaction. An older backup that lacks such a file is refused. After a failure the services stay stopped: repeat the same command. Afterwards all sessions are over and all workers are revoked: sign in again, enroll workers again. Restored targets of old workers stay in the list without a worker.

**Status of these rules (2026-12-30):** tested with the real scripts against PostgreSQL in a container, with interrupted runs and changed backups. **Then in a local cluster:** four substituted backups refused, a restore killed inside its transaction stayed closed and could be repeated. **The check for complete backups (2026-12-31) and the check of every named file at a restore then passed in a local cluster on 2026-12-31:** a missing registered file gave no backup, a recorded failure and an alert, and removed nothing older; an older signed backup without that file was refused and the services stayed stopped. All three backups of development were restored for comparison, 127 of 127 files each, and not changed.

## Measured

| | Development data | Drill: running platform with jobs |
|---|---|---|
| Size | 278 MB, 127 files | 1.06 MB, 34 files, 114 rows |
| Backup | 0.77 s | 1.4 s |
| Restore, whole command | 2.6 s | 2.2 s |
| From restore to finished job | – | 39 s, of which 6 s starting services |
| Result | All tables equal, 127 files equal, 19 MLflow records sent again without change | Job continued at step 15 of 60, same result as an undisturbed run |

Small data on a fast disk with warm caches: expect larger times elsewhere.

**Repeat the drill** (about 90 s, its own database and folders, never development): `.venv/bin/python scripts/recovery_drill.py`. Tests: `tests/test_platform_recovery.py`.

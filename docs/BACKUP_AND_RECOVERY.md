# Backup and recovery

**Status (2026-12-28 UTC): locally verified** on one Mac: a lost platform with an interrupted CPU job was restored and the job finished with the same result. Another machine: not tried.

## Make a backup

```sh
sh scripts/tensorramp.sh backup                         # asks for a passphrase
sh scripts/tensorramp.sh backup --output /Volumes/DISK/tensorramp-NAME
sh scripts/tensorramp.sh check-backup FOLDER --manifest HASH
```

The platform may keep running. **Write down two things in another place:** the passphrase, and the manifest hash that is printed last. The folder `.local/backups` is on the same disk as the original, so copy backups elsewhere. There is no schedule and nothing is deleted automatically.

| Included | How |
|---|---|
| Database: jobs, attempts, results, registry, outbox, tenants, accounts, roles, audit trail | `pg_dump`, one snapshot |
| Checkpoints | All of the registered store |
| Registered evidence files | Each one named by the database; `--without-evidence` leaves them out and lists them |
| MLflow | Its database, copied while it runs, and its files |
| Settings | Worker offer, HTTPS |
| Passwords and keys: `.env`, role files, console certificates, Grafana | One file, encrypted with the passphrase (Argon2id, AES-256-GCM). Without a passphrase they are left out |
| Authority of remote workers | Only with `--secret-folder FOLDER` |

**Not included:** Prometheus history, Grafana's own database (dashboards are in Git), logs, alert journal, Docker images, the source code.

`manifest.json` holds the SHA-256 of every file, the number of rows and a hash of every table, the schema revision, and the versions of PostgreSQL and MLflow. **The database, checkpoints and evidence are not encrypted.** The folder is private to your user; put it on an encrypted disk.

**Consistency:** first the database, then the files. So a file may be newer than the database, but none can be missing; if one is, the backup stops. MLflow comes last. At worst a delivery is repeated, and that changes nothing.

## Restore

A restore writes only into the **empty** environment `restored` (ports 3130, 8030, 5130). It never replaces anything. If it fails, it removes what it created itself.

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
| Other MLflow version | Refused, because MLflow changes its database itself |
| PostgreSQL | Tested with 17 to 17 |
| Kubernetes and AWS installations | **No integration.** Copy the database with `pg_dump` and the volumes by hand. The AWS experiment is thrown away after its evidence is copied |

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

# Observability

Metrics, logs, alerts and dashboards for the local control plane. Decision: `decisions/0033-observability-plan.md`.

| Part | Status |
|---|---|
| Exporter, metrics, restricted database role | **Locally verified** in the running stack and on PostgreSQL 17 |
| JSON logs | **Locally verified**, including real worker containers |
| Prometheus 3.17.0 with 14 alert rules | **Locally verified**: loaded and evaluated. 5 alerts were seen firing and clearing; see "Live drills" |
| Grafana 13.4.1 with 4 dashboards | **Locally verified**: provisioned from files, rendered, all 75 queries run, unchanged after a restart |
| Monitoring role `tensorramp_monitor` in development | Created 2026-12-27 with the user's approval |

## How it works

```text
control plane, workers ──commit──> PostgreSQL ──read-only──> exporter ──scrape──> Prometheus ──> Grafana
          └──after commit──> JSON log lines on standard error
```

- PostgreSQL stays the authority. No job, lease, checkpoint, result or recovery step calls the exporter, waits for it or knows it exists.
- One collection is one `REPEATABLE READ, READ ONLY` transaction with 14 queries, so all values describe the same moment.
- **If any query fails, no control-plane value is published**, only the exporter's own metrics with `collection_success 0`. Missing never looks like zero.
- After a restart everything is rebuilt from PostgreSQL. Only the exporter's own counters restart.
- Scrapes within one second share a result. Limits: 2 s to connect, 2 s per query, 5 s per transaction, 8 s in total even if the server freezes, 200 rows per query, 8 connections.

## Reading the metrics

- **`class`**: `physical` or `simulated`, as the worker registered itself; not an independent proof of hardware. Jobs run directly by the older local broker without a reservation also register as `simulated`.
- **Reserved is not used.** Reservation metrics show what the scheduler has promised. CPU, memory or GPU *utilization* is not measured anywhere.
- **`occupancy`** of an unreleased reservation:

| Value | Meaning |
|---|---|
| `starting`, `live` | Real occupancy: an unexpired launch or lease |
| `overdue` | Expired up to 1 hour ago; recovery should be under way |
| `stale` | Expired more than 1 hour ago. History, such as the three old simulated rows in the test database |
| `orphaned` | The job no longer belongs to this reservation |
| `reclaiming`, `quarantined` | Container removal is in progress, or could not be confirmed |

- **Counters** are counts of rows that are only ever added or reach a final state. Everything that can go down is a gauge.
- **Summaries** have a sum and a count only. Averages are possible; percentiles are not, because no buckets were recorded.
- **Three separate times, never one "recovery time":** expiry to next claim (`next_claim_delay`), restore (`restore_seconds`), and first queue wait (`first_admission_wait`). The time between a crash and the moment its lease expiry is noticed is not recorded.

## Metrics

Exact meanings are in the `HELP` text of each metric. Labels only take values from fixed lists in `exporter.py`; unknown database values become `other`. The series count is about 260 at any database size.

| Metric (prefix `tensorramp_`) | Type | Labels | Source |
|---|---|---|---|
| `jobs` | gauge | `state` | `training_jobs` |
| `running_jobs` | gauge | `lease` | `training_jobs` |
| `execution_failures_total` | counter | – | `training_jobs` |
| `jobs_awaiting_retry` | gauge | – | `training_jobs` |
| `queue_jobs` | gauge | `status` | `training_jobs`, `supervised_jobs` |
| `queue_oldest_age_seconds`, `queue_oldest_ready_seconds` | gauge | – | `supervised_jobs` |
| `scheduler_polling_groups` | gauge | – | `supervisor_groups` |
| `scheduling_events_total` | counter | `kind` | `scheduling_events` |
| `admission_rejections_total` | counter | `reason` | `scheduling_events`; quota and budget reasons included |
| `first_admission_wait_seconds` | summary | – | `scheduling_events` |
| `reservations`, `reserved_cpu_cores`, `reserved_memory_bytes`, `reserved_gpus`, `reserved_vram_bytes` | gauge | `class`, `occupancy` | `resource_reservations` |
| `capacity_cpu_cores`, `capacity_memory_bytes`, `capacity_gpus`, `capacity_vram_bytes` | gauge | `class`, `inventory` | `worker_inventories` |
| `host_detected_cpu_cores`, `host_detected_memory_bytes` | gauge | `inventory` | `local_cpu_pools` |
| `attempts_running` | gauge | – | `execution_attempts` |
| `attempts_finished_total` | counter | `outcome` | `execution_attempts` |
| `active_jobs` | gauge | `class`, `checkpoint` | `training_jobs`, `latest_checkpoints` |
| `active_checkpoint_age_seconds`, `active_heartbeat_age_seconds` | gauge | `class` | `managed_checkpoints`, `workers` |
| `checkpoints_published_total` | counter | – | `managed_checkpoints` |
| `next_claim_delay_seconds` | summary | `after` | `scheduling_events` |
| `restore_seconds`, `restored_updates_total` | summary, counter | – | `scheduling_events` (`worker_ready`) |
| `preemptions_active`, `preemptions_overdue` | gauge | `state`, – | `preemption_requests` |
| `preemptions_finished_total` | counter | `outcome` | `preemption_requests` |
| `preemption_phase_seconds` | summary | `phase` | `preemption_requests` |
| `voluntary_preemptions_total` | counter | – | `supervised_jobs` |
| `workers` | gauge | `class`, `health`, `heartbeat` | `workers`, `worker_inventories` |
| `worker_credentials` | gauge | `status` | `worker_credentials`, dates only |
| `dispatches` | gauge | `state` | `dispatches` |
| `outbox_events` | gauge | `kind`, `state` | `tracking_outbox` |
| `outbox_oldest_undelivered_seconds`, `outbox_undelivered_attempts` | gauge | `kind` | `tracking_outbox` |
| `outbox_delivery_delay_seconds` | summary | `kind` | `tracking_outbox` |
| `inference_benchmarks` | gauge | `evidence_class`, `completeness` | `inference_benchmarks` |
| `registry_records` | gauge | `record` | Result, artifact, comparison and cell tables |
| `queue_blocked_jobs` | gauge | `reason` | Last answer of the scheduler to ready jobs; `quota_*` is a tenant's limit |
| `execution_targets` | gauge | `state` | Targets of the console |
| `console_actions_total` | counter | `action` | Audit trail: logins, submitted, cancelled and repeated jobs, changes to accounts, tenants, targets, policies |
| `console_refusals_total` | counter | `kind` | Audit trail: wrong logins (`authentication`), missing rights (`authorization`) |
| `console_database_up`, `console_service_up` | gauge | `connection`, `service` | Console API itself (`/metrics` on port 8010) |
| `console_responses_total` | counter | `result` | Console API itself, since its start |
| `exporter_collection_success`, `exporter_collection_duration_seconds`, `exporter_last_success_timestamp_seconds`, `exporter_start_time_seconds`, `exporter_series` | gauge | – | Exporter |
| `exporter_query_duration_seconds` | gauge | `query` | Exporter |
| `exporter_collections_total`, `exporter_failures_total` | counter | `result`, `reason` | Exporter |

**Left out when they do not exist:** the oldest-age values when nothing is waiting, and heartbeat and checkpoint age when no job is active.

**Not available, because nothing records it:** scheduler transaction duration, recomputed optimizer updates, crash-to-detection time, attempt start time, MLflow request duration (only in logs), real resource use, live vLLM metrics. Scheduling events exist only for enrolled jobs, so attempts are counted from their own table.

### Worker server

The remote worker server has its own metrics port with the prefix `tensorramp_worker_server_`; see `REMOTE_WORKERS.md`. **Collecting it:** put this into `observability/prometheus/targets/worker-server.json` while a worker server runs, and `[]` afterwards. Prometheus reads the file again by itself.

```json
[{"targets": ["host.docker.internal:9465"], "labels": {"environment": "development"}}]
```

GPU metrics (`gpu_*`) carry the device's UUID and its `source`. Stale values are left out instead of repeated. **Duty cycle** is the share of time in which any kernel ran, as the driver reports it; it is not efficiency. **Reservation utilization** says how much is allocated, not how busy it is.

The exporter code knows the new events `attempt_failed` and `job_reassigned`; the running exporter image was built earlier and counts them as `other` until it is rebuilt.

## Logs

One JSON object per line on standard error. The supervisor's children write to their existing `.stderr` files. `TENSORRAMP_LOG_LEVEL`: `DEBUG`, `INFO` (default), `WARNING`, `ERROR`, `OFF`.

```json
{"timestamp":"…Z","severity":"WARNING","component":"supervisor","event":"attempt_expired","durability":"committed","job_id":"…","attempt_id":"…","worker_id":"…","reservation_id":"…","correlation_id":"…","outcome":"expired","fencing_epoch":1}
```

- **`durability: committed`**: the change is in PostgreSQL. The line is written after the commit and dropped on rollback. **`observed`**: a process saw something, for example that its worker failed; the database may be unchanged.
- A process killed between commit and write loses the line. PostgreSQL is the complete record; the log is not.
- `correlation_id` is the job ID, or the benchmark ID for an inference event. Preemption lines also share `request_id`.
- **Only listed fields with the right format can be written** (`oplog.py`): UUIDs, short names, integers, seconds. Paths, URLs, tokens, prompts and error messages do not fit any field and are dropped.
- Lease renewals appear only at `DEBUG`. Rejections are logged when the reason changes, not on every poll.

| Area | Events |
|---|---|
| Jobs, admission | `job_submitted`, `job_enrolled`, `policy_selected`, `resource_admitted`, `admission_rejected`, `job_requeued`, `job_failed` |
| Dispatch, claim | `dispatch_created`, `dispatch_claimed`, `dispatch_acknowledged`, `dispatch_abandoned`, `broker_dispatched`, `attempt_claimed` |
| Execution | `container_created`, `worker_ready`, `lease_renewed`, `checkpoint_published`, `attempt_completed`, `attempt_expired`, `attempt_cancelled`, `worker_failed`, `worker_outdated` (agent and control plane speak different protocols; `reason` names the older one), `process_failed` |
| Reclamation | `reclaim_required`, `resource_quarantined`, `container_removed` (termination confirmed), `resource_released` |
| Preemption | `preemption_requested`, `preemption_checkpoint_accepted`, `preemption_termination_confirmed`, `preemption_completed`, `preemption_aborted` |
| Results, outbox | `result_registered`, `outbox_enqueued`, `outbox_delivered`, `outbox_delivery_failed`, `outbox_requeued` |
| Database | `control_plane_database_error` |

## Alerts

All thresholds are **provisional**: taken from code timeouts and small local tests, not from production. They are not SLOs. Each rule states its basis in `threshold_basis`.

**Delivery.** Prometheus sends alerts to a small receiver on this machine (port 9095), which writes them to `.local/platform/development/alerts/journal.jsonl`. Show them with `sh scripts/tensorramp.sh alerts`. The charts (rendered, not run) and the AWS experiment (rehearsed offline) have the same receiver.

**E-mail to a person, optional** (2026-12-28; locally verified against a test server with TLS and login, **never with a real mail provider**):

```sh
sh scripts/tensorramp.sh mail --host mail.example.org --from tensorramp@example.org --to you@example.org --username NAME
sh scripts/tensorramp.sh mail --test       # sends one real message
sh scripts/tensorramp.sh mail --off
```

| Subject | Meaning |
|---|---|
| `FIRING` | Look at it |
| `RESOLVED` | It ended, and the data was there to show it |
| `UNKNOWN` | **Not an all-clear:** the alert ended because its data is missing |
| `MONITORING LOST`, `MONITORING BACK` | Prometheus itself is silent, or answers again |

Alerts within 10 seconds share a message, and at most one is sent per minute. If the server refuses, messages wait on disk and are tried again after 30 seconds up to 15 minutes. **If the whole machine is off, no mail comes.** `mail.json` and the password are in `.local/platform/development/mail`, private to your user.

Events in the journal:

| Event | Meaning |
|---|---|
| `firing` | The condition holds |
| `resolved` | It ended, and the source of the data was there to show it |
| `unknown` | Prometheus ended the alert, but its source was gone. Look yourself |
| `monitoring_lost`, `monitoring_back` | Prometheus itself no longer answers, or answers again |

**Added on 2026-12-30:** `TensorRampBackupFailed`, `TensorRampBackupStale`, `TensorRampBackupMissing`, for the nightly backup in Kubernetes. They read `tensorramp_backup_scheduled`, `tensorramp_backup_last_success_timestamp_seconds` and `tensorramp_backup_last_failure_timestamp_seconds`, which come from the audit trail in the database, so monitoring needs no new right. All three start and end in the rule engine, and on 2026-12-30 in a live Prometheus of a local cluster, delivered to the local receiver. For *Missing* the time was shortened to 15 s, for *Stale* the last backup was invented; *Failed* was a real failure. **If the database is down, a failed backup cannot be recorded:** then the alerts for the exporter and, after 26 hours, `Stale` report it. Now 29 rules.

**What was seen** (2026-12-28 UTC). All 26 rules of that day start and end in the rule engine of this Prometheus version with invented series. 19 of them were also delivered live by `scripts/alert_drill.py` from a disposable platform, 18 with start and end, `WorkerServerDown` with its start and `unknown`:

| Cause | Alerts |
|---|---|
| Real fault: a stopped service, a locked database account, wrong logins, an unreachable MLflow | `ExporterDown`, `CollectionFailing`, `SnapshotStale`, `ConsoleDown`, `ConsoleDatabase`, `LoginFailures`, `AccessRefused`, `NoScheduler`, `QuotaBlocksJobs`, `OutboxDead`, `WorkerServerDown`, `AlertDelivery` |
| Constructed: rows changed in the disposable database | `HeartbeatMissing`, `LeaseNotRecovered`, `ExpiredLeaseHoldsReservation`, `PhysicalCapacityStuck`, `JobsFailed`, `OutboxGrowing`, `OutboxOld` |
| Rule engine only | `RepeatedExpiry`, `CheckpointOld`, `PreemptionOverdue`, `JobWaitingLong`, `RemoteAgentSilent`, `GpuQuarantined`, `GpuUnusable` |

The drill shortens the waiting times. The last three have never been live with a remote machine or a GPU. Alerts turned `unknown` whenever the drill took their source away on purpose. `ConsoleDown` fired once more than planned; its cause was not examined further (probably the frozen database, which the console also uses).

| Alert | Condition | For |
|---|---|---|
| `TensorRampExporterDown` | Scrape fails | 1 m |
| `TensorRampCollectionFailing` | Exporter cannot read PostgreSQL | 1 m |
| `TensorRampSnapshotStale` | Last success over 120 s ago | – |
| `TensorRampLeaseNotRecovered` | Running job without a live lease | 2 m |
| `TensorRampExpiredLeaseHoldsReservation` | `overdue` reservation | 2 m |
| `TensorRampPhysicalCapacityStuck` | Physical `stale`, `orphaned`, `quarantined` or `reclaiming` | 5 m |
| `TensorRampHeartbeatMissing` | Live lease, no heartbeat for 60 s | 1 m |
| `TensorRampRepeatedExpiry` | Over 5 expired attempts in 30 m | – |
| `TensorRampJobsFailed` | An attempt ended as failed in 15 m | – |
| `TensorRampCheckpointOld` | Physical job without a checkpoint for 15 m | 5 m |
| `TensorRampPreemptionOverdue` | Past the deadline, not confirmed | 1 m |
| `TensorRampJobWaitingLong` | Ready for over 30 m | 10 m |
| `TensorRampNoScheduler` | Ready jobs, but no scheduler asks for work | 5 m |
| `TensorRampQuotaBlocksJobs` | Jobs held back by a quota or budget | 30 m |
| `TensorRampConsoleDown` | Console API cannot be scraped | 5 m |
| `TensorRampConsoleDatabase` | One of the console's database accounts cannot connect | 1 m |
| `TensorRampLoginFailures` | Over 20 wrong logins in 10 m | – |
| `TensorRampAccessRefused` | Over 20 refused changes in 10 m | – |
| `TensorRampOutboxGrowing` | Over 10 undelivered and rising | 15 m |
| `TensorRampOutboxOld` | Undelivered for over 1 h | 5 m |
| `TensorRampOutboxDead` | Any dead event | – |
| `TensorRampWorkerServerDown` | Configured worker server cannot be scraped | 1 m |
| `TensorRampRemoteAgentSilent` | Silent agent while remote capacity is occupied | 2 m |
| `TensorRampGpuQuarantined` | Physical GPU quarantined | 1 m |
| `TensorRampGpuUnusable` | Approved physical GPU blocked, missing or unobserved | 5 m |
| `TensorRampAlertDelivery` | Prometheus could not hand over an alert in 5 m | 2 m |

The four about worker server, agents and GPUs are from earlier on 2026-12-27 and stay silent while no worker server is configured. The three about agents and GPUs were seen firing only in a throwaway Prometheus with **invented** numbers; `TensorRampWorkerServerDown` has never been seen firing.

- A normal lease expiry clears within seconds and stays below the waiting times.
- Old simulated reservations do not alert.
- `TensorRampHeartbeatMissing` cannot fire with leases of 60 s or less; the lease expires first and `TensorRampLeaseNotRecovered` applies.
- A job that never published a checkpoint has no checkpoint age and does not trigger `TensorRampCheckpointOld`. The dashboards show no separate warning for it.
- **A "resolved" alert during an exporter or database outage means unknown.** Its data is gone, so Prometheus clears it, and waiting times start again afterwards. Seen live. While `TensorRampExporterDown` or `TensorRampCollectionFailing` is active, trust no other alert state.
- Point Prometheus at development, not at the test database: its old rows would raise the queue and outbox alerts permanently.

## Dashboards

Files in `observability/grafana/dashboards/`; the folder and data source are provisioned. **Environment** at the top selects one exporter, so two are never added together. Each dashboard starts with "Is this data current?". If that row is red, nothing below it can be trusted.

1. **Control plane and scheduler**: queue, admission, physical capacity, and separately simulated capacity.
2. **Reliability and recovery**: leases, reclamation, checkpoints, recovery times, preemption.
3. **MLflow and tracking reliability**: outbox backlog, delivery, attempts, exporter cost.
4. **ML evidence and benchmark registry**: counts of registered evidence. Not live serving. Benchmark latencies stay in the API and MLflow.
5. **Remote workers and GPUs**: agents, certificates, refusals, dispatch and transfer times, reclamation, physical GPUs. Empty while no worker server runs. GPU device panels show only what `nvidia-smi` reported, never simulated devices.

6. **Console, access and quotas**: wrong logins, refused changes, actions, why jobs wait, targets, services behind the console. No names, no job IDs.

They are for operators and do not replace the planned frontend.

## Setup

`sh scripts/tensorramp.sh setup` does steps 1 and 2 except the two `docker pull` commands. The steps by hand:

**1. Role.** It can open one database and read 56 columns of 20 tables plus two views. It cannot read credential hashes, job specifications, paths, payloads, or tenant, container and device IDs. It cannot write, create objects or temporary tables, read server files or become another role.

```sh
.venv/bin/python scripts/monitoring_role.py create --database tensorramp_dev --role tensorramp_monitor
```

- The random password goes straight into `.local/observability/tensorramp_monitor-url` (mode 600, ignored by Git). Only the file name is printed.
- **Views:** `scheduling_events.details` and `worker_inventories.report` are JSON with internal IDs. The role reads only the needed fields, through two views in the schema `tensorramp_monitoring` (`observability/monitoring_views.sql`). The schema is not part of Alembic. A migration that changes these two columns must remove the role first and create it again.
- **Server-wide change:** PostgreSQL lets every role connect to every database. The script takes that default away from `PUBLIC` and first records what `PUBLIC` had in `.local/observability/tensorramp-postgres-public-privileges.json`. The application role is a superuser and not affected. A database created later has the default again.
- **Cannot be prevented:** any role that can log in may call advisory-lock functions and see the names of databases and roles. The control plane uses advisory locks for supervisor leadership and outbox delivery, so a stolen monitoring password could block those. The exporter never takes one.

**2. Stack.** Pull the two pinned images once, create a Grafana password, start:

```sh
docker pull prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c
docker pull grafana/grafana:13.4.1@sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7
(umask 077; python3 -c "import secrets;print(secrets.token_urlsafe(24),end='')" > .local/observability/grafana-admin-password)
docker compose -f compose.observability.yaml build exporter
docker compose -f compose.observability.yaml up -d
```

- **Prometheus:** <http://127.0.0.1:9090>, no login. **Grafana:** <http://127.0.0.1:3000>, user `admin`. Copy the password without showing it: `pbcopy < .local/observability/grafana-admin-password`.
- Grafana reads the password file only when its volume is new. A later change needs `grafana cli admin reset-admin-password` or a new volume.
- The services do not restart by themselves after a reboot; run `up -d` again.

**3. Stop**

```sh
docker compose -f compose.observability.yaml down      # keeps metrics and Grafana data
docker compose -f compose.observability.yaml down -v   # also deletes them
```

TensorRamp does not notice either. PostgreSQL belongs to another Compose project and keeps running.

**4. Remove the role and restore the server's privileges exactly**

```sh
.venv/bin/python scripts/monitoring_role.py remove --database tensorramp_dev --role tensorramp_monitor --restore-public
```

The restore gives `PUBLIC` only what was recorded, and refuses while another monitoring role exists.

### Images

| Image | ARM64 digest | Downloaded | On disk (`docker inspect`) | Limit |
|---|---|---:|---:|---|
| `prom/prometheus:v3.17.0` | `sha256:edf14390f821…` | 109.4 MB | 376 MB | 512 MB, 1 CPU |
| `grafana/grafana:13.4.1` | `sha256:01a790ee1bdd…` | 474.7 MB | 1.88 GB | 512 MB, 1 CPU |
| `tensorramp-exporter:local`, on the Python base already present | – | 4.9 MB, 3 hashed wheels | 251 MB, mostly shared base | 128 MB, 0.5 CPU |

### Isolation, checked on the running containers

- Every service: read-only root, no capabilities, no new privileges, no Docker socket, non-root user.
- Ports 9090 and 3000 listen on `127.0.0.1` only. The exporter has no port. Anonymous Grafana access gets 401.
- Prometheus and Grafana cannot reach PostgreSQL. Only the exporter is in the database network.
- **Outgoing traffic is reduced, not blocked.** Public host names do not resolve in the containers and Grafana's reporting, update checks, news and plugin installation are off. A connection to a numeric address still works, because Docker Desktop allows it for any network with published ports; switching off address translation had no effect.
- Anyone who can use this Mac can read Prometheus: it has no login.

## Live drills (2026-12-27)

Real Prometheus, Grafana, worker containers and MLflow 2.22.1; `tests/test_observability_live.py`. **Each drill ran once**, so these are examples, not statistics. Seconds after the failure was caused; alert states polled from Prometheus every 0.5 s. Scrape and rule interval 15 s, normal thresholds unless marked.

| Drill | Visible in Prometheus | Alert fired | Service recovered | Alert cleared |
|---|---:|---:|---:|---:|
| A, B. Worker **and** supervisor killed | 17.9 (lease expired at 6.0) | 146: `LeaseNotRecovered`, `ExpiredLeaseHoldsReservation` | 7.0 s after the new supervisor started | 14.5 s after that start |
| C. Preemption by an urgent job | 16.9 | None, as intended | 16.9: both jobs done | – |
| D. MLflow killed, 4 events waiting | 6.1 | 33: `OutboxDead`, 27 s after the event was given up | Server healthy 2.2 s after its start; backlog delivered 0.3 s later | 15.2 s after delivery |
| D, shortened rule (60 s, 30 s) | – | 106: `DrillAcceleratedOutboxOld` | – | 15.2 s after delivery |
| E. Exporter killed | 11.8 | 83: `ExporterDown` | First good scrape 3.9 s after its start | 14.5 s after its start |
| Database of the exporter frozen | 10.3 | 82: `CollectionFailing`, reason `timeout` | First good collection 10.4 s after it resumed | 15.2 s after it resumed |

- **Alert delay is mostly the rule's waiting time** (1 or 2 minutes) plus up to one scrape and one evaluation. It says nothing about how fast TensorRamp recovers.
- **A, B:** attempts `expired`, then `succeeded`; 4 updates kept, 1 restore, 1 failure counted; reservation released. With a running supervisor a lost worker recovers in seconds and no alert fires, so this drill also killed the supervisor.
- **C:** no failure counted. The short states in between can fall between two scrapes; the log has all of them under one `request_id`.
- **D:** 15 failed attempts, then every event delivered once: 6 events, 6 MLflow runs. The waits between retries were skipped by setting the retry time; every attempt was a real failed connection. Only training events were used. It ran on a throwaway database, because old events in the test database would keep the alert firing.
- **E:** a real container job finished while the exporter was down.
- **Seen firing and clearing:** `LeaseNotRecovered`, `ExpiredLeaseHoldsReservation`, `ExporterDown`, `CollectionFailing`, `OutboxDead`. **Seen firing only,** on old rows of the test database: `JobWaitingLong`, `OutboxOld`. **Never seen firing:** `SnapshotStale`, `PhysicalCapacityStuck`, `HeartbeatMissing`, `RepeatedExpiry`, `CheckpointOld`, `PreemptionOverdue`, `OutboxGrowing`.

**Screenshots** of the drills and of development: [scheduler](images/observability/tensorramp-control-plane.png), [recovery](images/observability/tensorramp-reliability.png), [tracking](images/observability/tensorramp-tracking.png), [evidence](images/observability/tensorramp-evidence.png). The first two show the test database, with its many old rows.

### Running them again

The drill stack is `observability/drill/`: own project name, ports 9091, 3001 and 55440, own volumes, and a throwaway PostgreSQL. It needs a temporary role in the test database, which needs approval.

```sh
export TENSORRAMP_MONITOR_ROLE=tensorramp_monitor_test TENSORRAMP_PROMETHEUS_PORT=9091 TENSORRAMP_GRAFANA_PORT=3001
drill() { docker compose --project-directory . -f compose.observability.yaml -f observability/drill/compose.yaml -p tensorramp-observability-drill "$@"; }
```

1. Create the role `tensorramp_monitor_test` and a password file `.local/observability/drill-db-password`; `drill up -d drill-db`.
2. Migrate `tensorramp_drill` on port 55440 with Alembic. Create the role `tensorramp_monitor_drill` with `--container tensorramp-observability-drill-drill-db-1`; `drill up -d`.
3. Set `TENSORRAMP_LIVE_PROMETHEUS`, `TENSORRAMP_LIVE_GRAFANA`, `TENSORRAMP_LIVE_DRILL_DATABASE_URL` and `TENSORRAMP_LIVE_RESULTS`, and run the test file with a new `--basetemp`.
4. `drill down`; remove the test role without `--restore-public`.

A job in the test database whose lease expired less than an hour ago blocks drill A; wait until it is older.

## Automated drills without Prometheus

Automated in `tests/test_observability.py` and `tests/test_observability_drills.py`. "Condition" means the alert's expression matched one snapshot; waiting times and firing are covered by the live drills above.

| Drill | How | Metrics | Logs | Condition, and what clears it |
|---|---|---|---|---|
| A. Worker dies | Real container killed | Expired attempts +1, failures +1, preemptions +0 | `worker_failed`, `container_removed`, `attempt_expired`, `job_requeued` | None left at the end; the supervisor recovers by itself |
| B. Heartbeat expires | Simulated lease runs out, nobody reconciles | Lease and reservation `overdue` | `attempt_expired`, `job_requeued` | `LeaseNotRecovered`, `ExpiredLeaseHoldsReservation`; cleared by reconciling |
| C. Checkpoint recovery | Same run as A | Restores +1, 4 updates kept, one next-claim delay | Second `attempt_claimed`, `worker_ready`, `result_registered` | – |
| D. Preemption | Real containers, urgent job | Completed +1, voluntary +1, **failures +0**, all three phases | Request to completion under one `request_id` | None left at the end |
| E. MLflow offline | Nothing listens on the port | 3 pending, 3 attempts | `outbox_delivery_failed`, `retry` | `OutboxOld` once two hours old, `OutboxDead` after the last attempt |
| F. Outbox drains | Requeue, scripted MLflow server | 3 delivered, no oldest age | `outbox_requeued`, `outbox_delivered` | Both clear |
| G. Exporter down | Process killed while a job runs | Connection refused | Not checked | The job completes normally. `ExporterDown` is covered live |
| H. Exporter restarts | Killed and started again | All control-plane values identical | – | – |

Also tested: database connection cut, server frozen, slow query, missing table and missing permission. Each gives `collection_success 0`, no control-plane values and the right reason, and works again afterwards. Real MLflow 2.22.1 was used in the previous milestone, not here.

## Cost

Details and method: `BENCHMARKING.md`. On this Mac with the small development database, the three services together use about 3% of one core and 455 MB of memory at most, most of it Grafana. A scrape takes 12 ms (median). With 10,000 jobs it takes 74 ms and with 50,000 jobs 328 ms. No effect on scheduling was visible within the measurement's noise.

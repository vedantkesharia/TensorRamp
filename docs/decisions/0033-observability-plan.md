# Decision 0033: observability with Prometheus and Grafana

## Status

**Accepted 2026-12-26; completed locally 2026-12-27.** All steps are locally verified, including live Prometheus and Grafana. How it works now: `../OBSERVABILITY.md`.

**Decided during implementation**

- **All or nothing:** one failed query withholds every control-plane value. A partial snapshot could look healthy.
- **No percentiles.** PostgreSQL stores no histogram buckets, so durations have only a sum and a count.
- **Attempts are counted from their own table**, not from scheduling events, because jobs without a reservation have no events.
- **Expired reservations are split** into `overdue` (up to 1 hour) and `stale` (older). Old simulated rows are visible but never alert.
- **The exporter refuses a role that can write**, and never uses the application's credentials.
- **Logs are written after commit** through SQLAlchemy session events and drop every field that is not listed.
- **No index, migration or cached total was added.** Cost grows linearly with the event history: about 330–350 ms at 350,000 events. Around several million events the 2-second query limit would be reached; then a stored daily total is the next step.

**Decided while running it live (2026-12-27)**

- **Two JSON columns are read through narrow views**, so the monitoring role never sees tenant, container or device IDs. The views are outside Alembic, because they belong to the role and disappear with it.
- **The server's default database access is recorded before it is removed**, and exactly that is restored. A blanket restore would have given `PUBLIC` a right on `template1` that it never had.
- **Every dashboard query filters by environment.** Otherwise a second exporter would be added to the first.
- **Drills use a separate stack** with the unchanged normal rules. One shortened copy of a rule has its own name and file.
- **Alerts that clear during an exporter outage stay as they are.** Holding them would also delay real recoveries. The runbook explains how to read them.

The rest of this document is the original plan.

## Approach

One small exporter process reads PostgreSQL and serves metrics on loopback. Prometheus scrapes it; Grafana shows it.

- **Why PostgreSQL:** jobs, leases, reservations, checkpoints and outbox events are already recorded there in the same transactions that change them. Counters inside each process would be lost on a restart and could disagree with the database.
- **Read-only:** the exporter uses read-only transactions with a statement timeout and never takes locks. If it stops, nothing else is affected.
- **Bounded labels:** states, kinds and worker classes only. No job, tenant or run IDs, no paths, no prompts.
- **No new Python package:** the Prometheus text format is simple enough to write directly and to check in tests.

## Metrics

| Area | Metrics | Source |
|---|---|---|
| Jobs | Count by state; age of the oldest queued job | `training_jobs` |
| Leases | Live and expired leases of running jobs | `training_jobs` |
| Scheduler | Queue wait; decisions by event type | `scheduling_events` |
| Resources | Reserved against detected CPU, memory and VRAM; reservations by state; **claimed reservations with an expired lease** | `resource_reservations`, inventories |
| Recovery | Attempts by result; time from an expired attempt to the next claim (attempts store no start time, so this comes from events); checkpoint age | `execution_attempts`, `scheduling_events`, `managed_checkpoints` |
| Preemption | Requests by state and duration | `preemption_requests` |
| Workers | Age of the last heartbeat; valid credentials; dispatches by state | `workers`, `worker_credentials`, `dispatches` |
| Outbox | Events by kind and state; age of the oldest pending one; attempts; dead events | `tracking_outbox` |
| Inference evidence | Registered benchmarks by class and completeness | `inference_benchmarks` |
| Exporter | Scrape duration, query errors, time of the last success | itself |

- Simulated and physical workers always carry a `class` label, so simulated capacity is never shown as real.
- Registered Kaggle results are history, not live monitoring. Live vLLM metrics come from vLLM's own `/metrics` endpoint and need a TensorRamp-managed server, which does not exist yet.

## Steps

1. Exporter with a read-only database role, and tests on PostgreSQL: known fixture states must give exact values.
2. Structured JSON log lines for lifecycle events, with job and attempt IDs. IDs belong in logs, not in labels.
3. Prometheus configuration and alert rules: outbox backlog or dead events, expired leases still holding a reservation, missing heartbeats, exporter down.
4. Grafana dashboards as files: control plane, recovery and preemption, outbox and evidence.
5. A failure drill on the test database: kill a worker, stop MLflow, stop the exporter. Each must become visible and then clear.
6. Measure query time and scrape cost, with sample counts.

## Needs approval first

- Downloading the Prometheus and Grafana images; neither is on this machine. Exact versions, sizes and digests must be listed before asking. Steps 1, 2 and 6 need no download.
- A new database role for the exporter.

## Not included

Remote or public access, hosted services, alert delivery outside the machine, tracing, GPU telemetry of managed workers, frontend, Kubernetes.

## Done when

All metrics match known database states in tests, the drill's failures appear and clear, dashboards load from files alone, and a stopped exporter changes nothing in the control plane.

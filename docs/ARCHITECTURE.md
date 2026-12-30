# Architecture

## Two machines (verified on two AWS machines, 2026-12-29; CPU only)

```mermaid
flowchart LR
  subgraph control [Control machine, private address]
    edge[HTTPS console 3443]
    server[Worker server 9443<br/>enrollment 9444, closed after joining]
    db[(PostgreSQL)] --- server
    store[(Checkpoints)] --- server
    watch[MLflow, Prometheus, Grafana<br/>this machine only]
  end
  subgraph worker [Worker machine, no open port]
    agent[Agent: own key and credential] --> job[Training container<br/>no network]
  end
  agent -- mutual TLS, always opened from here --> server
  worker -. HTTPS .-> edge
```

If the connection breaks, the agent ends its container before the lease is over. The control plane then waits for proof and keeps the capacity in quarantine until the worker is back. Measured: `AWS_DISTRIBUTED_PLAN.md`.

**Environments of one installation:** `development` (daily use), `acceptance` (tests), `restored` (a backup beside the original) and `demo` (recordings, `scripts/demo.py`). Each has its own database, ports, files, accounts and monitoring.

## Whom the platform trusts

| Who | Trusted? |
|---|---|
| A user of a tenant | No. Sees and changes only what role and tenant allow |
| An enrolled worker on a trusted machine | For its own jobs only, under a valid lease. A stolen certificate gives no more |
| The administrator of a worker machine | **Yes, by decision of the owner for this release.** Whoever takes over such a machine can falsify the jobs on it and report an end that did not happen, but cannot act for other workers |

Reasons and what protection would need: decision 0044.

## Operation on one machine (migration 0035, 2026-12-27; local)

```
scripts/tensorramp.sh ─ setup: owner account ─ migrations, roles, store
                      └ start
   console API ── console_read / console_auth / console_changes ─┐
   scheduler and supervisor ── scheduler ────────────────────────┼─ PostgreSQL
   publisher ── tracking ── MLflow                               │
   exporter ── tensorramp_monitor ── Prometheus ── Grafana ──────┘
   worker containers: no network, no database account
```

Each service has its own database role with the rights it needs; PostgreSQL refuses the rest. Tenants (name, limits, version) and approvals of targets are managed in the console. Quota, approved capacity and detected capacity are three separate numbers. Details: `CONSOLE_SECURITY.md`, decision 0039.

## Authenticated console (2026-12-28; local)

```
person ─ browser ─ gateway (3100, fixed routes) ─ console API (8010)
                                                    ├─ session, role, CSRF ─ console_accounts, console_sessions
                                                    ├─ read:   read-only transaction ─ tenant views ─ job tables
                                                    └─ change: one transaction ─ enroll / cancel ─ audit
                       scheduler ─ reservation ─ dispatch ─ lease ─ container ─ checkpoint ─ result ─ MLflow   (unchanged)
```

The console adds no way to execute anything. A submission creates the same rows as the command line and waits for the same scheduler; cancelling uses the same fencing and proof of termination. Views in the schema `tensorramp_console` replace the job tables for everybody but administrators, so a query cannot forget the tenant. The job API without login is closed by default. Browser sessions and worker certificates share nothing. Details: `CONSOLE_SECURITY.md`, decision 0038.

## HTTPS, recovery and alert delivery (2026-12-28)

- **Edge:** `frontend/server/edge.ts` ends HTTPS and is the only part that may listen on a private address. Frontend, API, database and monitoring stay on loopback. Its authority (`console_tls.py`) is separate from the workers' (`pki.py`).
- **Recovery:** `scripts/platform_recovery.py` copies the database first, then the files, so no named file is missing. It restores only into an empty environment.
- **Alerts:** Prometheus sends to `alert_receiver.py`, which separates an end from missing data. It writes a file; nothing decides anything because of an alert.

Decision 0040.

**Added the same day (decision 0041):** the receiver may also send e-mail over SMTP; remote workers belong to the one-command platform (`worker-server`, own port, mutual TLS); the CPU training image can be built on x86-64 and ARM64; the charts have console, receiver and nightly backup; MLflow answers only to this machine's names.

## Frontend and reading (2026-12-27; login added 2026-12-28, see above)

The browser talks only to the Next.js server on `127.0.0.1:3100`. Its gateway forwards `GET` for a fixed list of sections to `tensorramp.console_api` on `127.0.0.1:8010`, without cookies or headers. That process has only `GET` routes and read-only PostgreSQL sessions. It checks Prometheus, Grafana and MLflow on loopback and never passes on a login. The job API with `POST /jobs` is a different process and cannot be reached through the frontend. The landing page is built from `evidence_catalogue.json` and needs no database. See `FRONTEND.md` and decision 0037.

## Kubernetes deployment (2026-12-27, extended 2026-12-29; local, CPU only)

```mermaid
flowchart LR
  person([Browser]) -- HTTPS --> console
  subgraph c [Namespace tensorramp-control]
    console[Console: edge, web, API] --> db[(PostgreSQL)]
    server[Worker server] --> db
    server --- store[(Checkpoint volume)]
    mlflow[MLflow and publisher] --> db
    backup[Nightly backup job] -. reads .-> db & store
    backup --> copies[(Backup volume)]
  end
  subgraph w [Namespace tensorramp-workers, one agent per node]
    agent1[Agent, node one] --> pod1[Training pod<br/>no network]
    agent2[Agent, node two] --> pod2[Training pod<br/>no network]
  end
  subgraph m [Namespace tensorramp-monitoring]
    exporter[Exporter] --> prometheus[Prometheus] --> grafana[Grafana]
    prometheus --> alerts[Alert receiver]
  end
  agent1 & agent2 -- mutual TLS --> server
  exporter --> db
  alerts -. SMTP, optional .-> operator([Operator])
```

Every way that is not drawn is closed by network rules. Each service uses its own restricted database account.

Two Helm charts. `tensorramp` holds PostgreSQL, API, worker server, checkpoint volume, MLflow, Prometheus and Grafana in two namespaces, plus the rules of a third namespace for workers. `tensorramp-worker` holds one agent for one node.

| Question | Answered by |
|---|---|
| Which job runs, where, with how much capacity, under which fencing token | **TensorRamp**, in PostgreSQL |
| Is there room on the node; start and stop the one ordered pod; keep services running | **Kubernetes** |
| Did the container end | The node's own report, read by the agent, kept by a finalizer |

`kubernetes_runtime.py` offers the agent the same operations as its Docker runtime. A pod is created with a scheduling gate, its identity is committed, then the gate is removed. Agent and workload share a volume and talk through named pipes. Kubernetes never retries a training pod. A resource quota and an admission policy limit what an agent could do if it were compromised; they never choose work. No schema change. See decision 0036, `KUBERNETES_RUNBOOK.md` and `KUBERNETES_PLAN.md`.

## Native CUDA workers (migration 0033, 2026-12-27; simulated only)

A GPU worker is a remote pool that owns approved devices. The agent on its host observes them with `nvidia-smi` and reports to the control plane, which stores the latest observation per device in `gpu_observations`. A GPU job is admitted only onto an approved, healthy, unused and recently observed device; the reservation names its UUID. The agent creates a container with exactly that device, checks what Docker recorded, and confirms from the host that the container runs on it. Ending a reservation needs a matching row in `gpu_releases`: container gone, no process left, device clear, same runtime generation. A trigger enforces this. Modules: `nvidia.py` (host facts), `gpu_pools.py` (rules and evidence), `cuda_worker.py` (container entry point), `llm_contract.py` (accepted CUDA workload). See `CUDA_WORKER.md` and decision 0035.

## Inference evidence registry (migration 0031, 2026-12-27)

`inference_registry.py` validates a downloaded benchmark archive offline, then writes one benchmark, its cells and one tracking event in a single PostgreSQL transaction. Rows are immutable, and a check at commit keeps the set of cells complete. Raw requests stay in the archive and are addressed by path and SHA-256. The adapter's hash links each benchmark to the training result that produced it. Five read-only routes in the local API serve history, details, cells, comparisons and references. No worker, job, lease or reservation is created: this is manually produced evidence, not managed inference. See decision 0032.

## Manual vLLM experiment (2026-12-26)

A Kaggle notebook calls packaged stage code that starts one loopback vLLM server, samples it from separate processes, benchmarks it and writes one archive. The Mac validates that archive offline. Nothing connects to the scheduler, workers, PostgreSQL or MLflow, and the evidence is `manual_gpu`, never managed. Sessions, plans and archives name their experiment version, so older evidence stays valid. See decisions 0029, 0030 and 0031.

## Synthetic inference benchmark client (2026-12-25)

A standalone, closed-loop streaming client measures a marked loopback fake endpoint. It lives beside the ML modules, reuses their strict contract, canonical JSON and hash helpers, and writes one self-validating JSON report. It has no database, scheduler, worker or MLflow connection, and it refuses non-loopback or unmarked servers. No real inference server is integrated. See `INFERENCE_BENCHMARK.md` and decision 0028.

## Validated manual QLoRA comparison (2026-12-25 UTC)

The manually executed v4 comparison passed the existing method and cross-method evidence validators. It used the explicit 120-minute session-validation cap; general comparison validation and existing registry callers retain the 45-minute default. Runtime assigned/selected GPU UUIDs were checked against the recorded inventory. The evidence reports two assigned T4s and one visible selected GPU. This portable manual experiment does not establish actual Kaggle shutdown/quota usage and does not enable managed CUDA, physical GPU scheduling or remote execution.

## Kaggle QLoRA package recovery (historical v2 preparation; 2026-12-24)

The manual Kaggle comparison remains outside TensorRamp's managed execution and PostgreSQL state machine. Its v2 generator verifies a hash-preserved source archive and per-file manifest before extraction; zero-byte manifest-listed files are valid, while path traversal, symlinks, size/hash mismatch and extracted-only source input are rejected. The Kaggle `.bin` is byte-identical to the local `.zip` but is used because Kaggle previously auto-extracted ZIP uploads. Setup children receive source `PYTHONPATH` at launch. This changes neither worker authority nor execution state.

The v2 notebook preserved the full one-or-two-T4 assignment while exposing one selected UUID, used a Python-version-specific NumPy pin, and failed closed on dependency or NF4 gate errors. Subsequent v4 evidence records Python 3.13/Torch/CUDA/bitsandbytes compatibility, an NF4 gate and a completed QLoRA workload for that reported Kaggle session only. This does not establish future-image compatibility or managed worker/device isolation.

## Authenticated managed LLM execution (local CPU only; 2026-12-24)

The versioned generated random-Qwen CPU-FP32 LoRA fixture now uses tenant/resource admission, durable dispatch, authenticated worker claim/acknowledgement, a fenced attempt, and the existing trusted local Docker CPU runtime. The broker attaches to an acknowledged attempt only after revalidating worker identity and credential, dispatch ownership epoch, reservation, launch and current fencing token. Heartbeats renew that authority. Credentials and PostgreSQL access remain outside the isolated container. Existing manifest, trainer, checkpoint and result contracts are reused; no migration or parallel trainer was introduced.

The managed fixture reserves CPU/RAM and participates in tenant quotas and logical budget settlement. It publishes attempt/fence-bound checkpoints and results; retries restore the latest authoritative optimizer-boundary state under a new fence. A controlled Docker worker kill verified termination before resource release. This is still a local single-host CPU integration, not remote execution or independent physical-host capacity. The general job API remains unauthenticated, worker transport is plaintext loopback, and lease expiry/worker report alone is never termination proof.

The separate legacy macOS sandbox LLM fixture remains available. Resource-backed generic results not covered by the trusted CPU LLM fixture remain rejected. Managed CUDA and QLoRA launches still fail closed. The QLoRA capability validator checks a pinned runtime report, one visible/selected CUDA device, precision, memory estimate, exact NF4 4-bit settings, a matching measured smoke-test record and checkpoint schema version. Its contract tests remain offline fixtures; the manual Kaggle comparison is separate evidence and does not enable managed execution. See `IMPLEMENTATION_STATUS.md` and `QLORA_COMPARISON_EVIDENCE.md`.

## PostgreSQL-authoritative local MLflow tracking

Migration 0029 adds an immutable outbox event in the same PostgreSQL transaction as manual or managed result publication; historical registry rows can be backfilled in bounded batches. A local standard-library REST publisher maps each result to one run in a per-job experiment, tags manual Kaggle/comparison evidence as manual, and records supported config, model/dataset revisions, runtime metadata, metrics, artifact references and managed attempt/fencing lineage. Deterministic event identity and run tags support retries after lost responses; bounded leases, advisory serialization, retry and dead-letter state keep tracking failures outside the authoritative result transaction.

Artifact bytes are referenced, not copied. The outbox and CLI reject non-loopback tracking URIs; no tracking package is a TensorRamp runtime dependency. PostgreSQL remains the source of truth for jobs, attempts, leases, checkpoints and results. A hash-verified Python 3.9/macOS ARM64 wheelhouse is installed only in `.local/mlflow-venv/`. A synthetic event passed loopback retry, duplicate-delivery and same-SQLite-store restart checks. Subsequently, the three immutable results from the original manual Kaggle pilot synchronized to three local MLflow runs with model/config metadata and metrics; repeated publication returned the same run IDs and did not alter PostgreSQL result/artifact rows. This used existing evidence, not new training. Artifact-byte upload/retrieval remains unimplemented; the local MLflow server is stopped. See `MLFLOW_TRACKING.md` and decision 0026.

The manual Kaggle LoRA/QLoRA comparison was executed and validated as a pilot; the exact run-specific compatibility and metrics are in `QLORA_COMPARISON_EVIDENCE.md`. It is not managed execution or a general compatibility guarantee. The fail-closed optional backend pin is bitsandbytes 0.50.0.

## Manual CUDA comparison registry

Migration 0028 adds an immutable comparison record relating four validated manually executed stage results (smoke, uninterrupted, interrupted and resumed) to a distinct experiment identity. The transactional importer revalidates stage evidence, telemetry and archive/directory equivalence, then inserts the identity, result metadata and artifact rows atomically. It creates no execution attempt, worker, lease, reservation or dispatch; the un-supervised job is a registry container, not scheduled work. The original Phase 3 Kaggle pilot remains separate and unchanged. The retained bundle URI points into ignored local storage and is not portable if that bundle is moved or removed. See decision 0024 and `CUDA_COMPARISON_EVIDENCE.md`.

## Paired manual LoRA/QLoRA registry (migration 0030)

`ExperimentComparison` continues to represent one method's four validated stages and method-specific manifest. Additive `ExperimentComparisonPair` links the separately imported LoRA and QLoRA comparison rows and stores their shared report, hardware/session metadata and outer bundle hash/URI. The pair importer rejects mismatched methods, settings, frozen selections, training histories, runtime/UUIDs, session records or archive manifests before creating records. Both method imports, the pair and eight outbox events share one caller-owned PostgreSQL transaction; deterministic identity makes an exact retry idempotent and conflicting metadata fails closed. Pair/method/stage lineage is included in MLflow tags; artifact bytes remain referenced rather than uploaded. This is manual evidence, not a worker/attempt/reservation. See decision 0027 and `QLORA_COMPARISON_EVIDENCE.md`.

## Identity-bound local CPU dispatch (2026-12-22)

An operator binds an agent to a scheduler inventory. The separate loopback worker API offers bounded discovery, claim, acknowledgement and lease renewal through the existing durable local CPU dispatch and job-lease state machine. Identity, worker inventory, reservation, launch, owner epoch, attempt and fence are associated, with commit-time credential/binding checks. Workers can rediscover their own active claim or acknowledged attempt. The original general API is unauthenticated, so this is not a local-user or tenant security boundary. These API operations do not start a worker runtime. Attempt-scoped checkpoint transport is now implemented for authenticated local CPU dispatches (see below); worker termination acknowledgement, independently verified remote reclamation, remote execution and physical GPU scheduling remain unavailable. Existing trusted Docker termination verification and quarantine remain authoritative. See decisions 0023 and 0025.

## Attempt-scoped worker checkpoint transport (local-only)

The worker API accepts bounded checkpoint ZIP uploads and authorized retrievals only for the agent's acknowledged dispatch and current reservation, launch, ownership epoch, running attempt, fencing token and lease. The request authority is checked before transfer and again before publication. Strict manifest-bound file layouts reuse the existing CPU/LLM validators, artifact SHA-256 records and immutable `checkpoints.publish` pointer transaction. A complete staged upload is keyed by attempt, fence and checkpoint ID; matching retries are idempotent and can finish publication after a process restart. Retrieval serves only the requested current authoritative checkpoint from the registered snapshot store. The API does not expose database credentials or arbitrary paths.

This is a local checkpoint-transfer slice, not a worker execution or physical-resource release protocol. The API is plaintext loopback; the general job API remains unauthenticated. It rejects physical-device reservations and cannot be deployed remotely. An authenticated worker assertion or lease expiry is not evidence that a physical runtime ended. Trusted local Docker verification remains required; remote TLS, secure secret delivery, independent termination proof and GPU isolation are prerequisites. No S3 backend or transfer-performance result exists. See decision 0025 for request, staging and crash-recovery semantics.

## Worker identity reporting foundation (partial)

Migration 0025 adds separate worker-agent identities and a single current, expiring credential per identity. Trusted local operator Python functions enroll, rotate and revoke; random bearer secrets are returned only to the caller and stored as SHA-256 digests, with short transactions and row locks serializing authentication against rotation/revocation. A separate loopback-only FastAPI application accepts bounded heartbeat and identity-matching inventory reports, with monotonic inventory generations. This isolated report ledger is **not** scheduler inventory and grants no authority by itself; the later explicit binding and dispatch slice are described above. No remote worker deployment is enabled. The existing development job API remains unauthenticated, so a process able to reach it can still access its jobs; the new application does not establish a local or tenant security boundary. See decisions 0022–0023.

The FastAPI control plane records versioned experiment manifests and jobs in PostgreSQL. The unique idempotency key is enforced by the database; a request hash distinguishes retries from conflicts. The portable ML execution package independently validates the manifest, runs an explicit deterministic CPU loop, and produces immutable checkpoint directories and versioned result bundles. The local importer validates metadata and hashes without Torch and adds result evidence to the existing job and artifact tables in a single transaction. Colab will be manually launched and exchange validated artifacts. Cloud providers remain disabled.

Phase 2 verifies checkpoint integrity and full CPU resumption on a single compatible runtime. Remote publication, authentication, cross-device checkpoint compatibility and a release controller remain future work.

Phase 3 extends the same manifest and registry with LLM result version two. The tokenizer/selection fingerprint, completion-only labels, LoRA/QLoRA settings and baseline/final evidence are validated by reusable ML modules. Checkpoint directories include safetensors adapter and optimizer-boundary state, committed with hashed metadata. A safe bounded ZIP transfer and backend import reuse experiment_results and artifacts. A real pretrained Kaggle GPU pilot was validated at the limited scope described in PHASE_3_KAGGLE_EVIDENCE.md.

Phase 4 uses PostgreSQL row locks, monotonic job-scoped fencing tokens, a deferred commit-time check, immutable managed-checkpoint metadata and an authoritative pointer. An experimental broker runs the real CPU workload in separate isolated processes, relays heartbeats and fenced checkpoint operations, and supports a caller-managed expired-lease reconciliation loop with durable bounded attempts. The broker retains database access. At the original Phase 4 scope, worker resource metadata was simulated. The macOS sandbox enforces specific tested store/network restrictions, but is same-user, macOS-specific and not a production or independently audited untrusted-worker boundary. See decisions/0006-fenced-checkpoints.md and 0007-local-worker-recovery.md for trust, orphans and limitations. No authenticated worker API, automatically installed daemon or remote execution exists.

The worker launch interface selects either the existing macOS sandbox or a restricted local ARM64 Linux CPU container from an explicitly identified local image. NVIDIA and Kubernetes runtimes (*for this local launcher; remote agents have both since 2026-12-27*) still fail closed before claiming. The container has no network, authoritative-store mount, host credentials or Docker socket, runs non-root with a read-only root, dropped capabilities and bounded resources; specific denial tests passed on Docker Desktop Apple Silicon, not native Linux or a comprehensive hostile-code audit. The job-scoped supervisor reports structured events, handles termination and retries transient DB failures a bounded number of times. Real worker/container death, naturally elapsed DB lease expiry, broker SIGKILL and new reconciler/broker processes were tested with exact CPU recovery. Fencing remains essential if an orphan cannot exit promptly. See decisions/0008-worker-runtime-and-supervision.md. No system service is installed, and checkpoint storage is not transactionally coupled to PostgreSQL.

CPU workers publish an immutable managed result and complete the job/attempt in one transaction, with current-lease checks, database triggers and a deferred commit-time expiry guard. An additional API validates completed LLM bundles, persists their metadata and selection, and checks their final adapter/checkpoint hashes against the authoritative snapshot using the same ledger and guards. Identical committed retries are idempotent; stale/conflicting publications fail, and a newer attempt can finish from a prior final checkpoint. This does not yet execute LLMs under a managed worker, retain the input bundle, or prove honest evaluation. Manual imports remain separate; see decisions/0009-managed-results.md.

Explicitly enrolled local snapshot roots use durable reservations, PostgreSQL root/reference coordination, immutable history, bounded dry-run-by-default orphan collection and durable cleanup events. Referenced checkpoints protect recovery readers; committed deletion intents make interrupted cleanup retryable. Legacy untracked files remain untouched. Local files and PostgreSQL are not one atomic storage system; trust assumptions, lock order, failure boundaries and S3 limitations are in decisions/0010-snapshot-lifecycle.md. Future GPU inventory, reservations, quota, budget and preemption design is in decisions/0011-gpu-admission-design.md.

Future MLflow model-version promotion/registry integration remains separate from the implemented local tracking outbox. Planned infrastructure includes vLLM self-hosted serving, local Kubernetes first, then separately approved AWS EC2/S3/ECR and EKS only when justified. Bedrock remains a disabled optional hybrid-inference provider, never a core dependency or silent chargeable fallback. Any future gateway requires explicit failover authorization, capability/availability routing, circuit breakers, quota/cost admission and provider-specific comparable telemetry.

Specialized fault recovery, GPU placement and LLM inference baselines and evidence requirements are in BENCHMARKING.md; no GPU or inference benchmark is implied by the local CPU sample.

Local Phase 4 supervision is now verified at CPU scope: explicitly enrolled groups have durable launch reservations, retry deadlines, persisted capacity/configuration and a group leader, with row-locked admission even if leadership is lost. A project-local watcher restarts its service child; the service restarts brokers after natural lease expiry and uses database checkpoints/results. It does not restart itself after watcher/host death or guarantee termination of a stale physical worker. See decisions/0012-unattended-local-supervision.md. A separate read-only legacy inventory is documented in 0013; no legacy adoption or deletion is enabled.

## Phase 5 simulated resource admission

The optional version-one manifest resource contract preserves historical serialization when absent. PostgreSQL 0013 adds typed worker inventory metadata, globally owned device identities and durable exclusive resource reservations. The existing supervised launch admission transaction now supports explicit simulation groups. It serializes CPU/RAM accounting across group boundaries and enforces exclusive per-device and per-job reservation indexes. Claims link valid launch reservations to attempts/fencing tokens; simulated releases use the matching launch or current attempt token. Physical GPU reports remain inventory-only. Real CPU groups retain their verified legacy path and can explicitly enroll a resource-backed pool, and simulation groups have no GPU execution runtime. See decisions/0014-exclusive-simulated-reservations.md for lock ordering, freshness and trust boundaries.

## Phase 5 local physical CPU and tenant admission

The existing local supervisor now supports an explicitly enrolled `resource-cpu` group bound to one detected local Docker daemon. Typed enrollment requests preserve legacy CPU manifests and the approved image. The prelaunch reservation holds CPU/RAM across groups and claims bind launch, attempt and fencing token. A durable container ID is recorded before start; the broker verifies its daemon and uses requested cgroup limits. Resource states track pending, created, running, reclaiming, quarantined and terminated. The reservation stays active until authority has ended and the owned container has been removed or established absent on the same daemon. Expired authority alone cannot release a physical reservation.

Optional immutable logical tenant ownership adds a tenant-row lock before ordered inventory locks in the admission transaction. Durable reservation rows supply quota and integer estimated-budget accounting; quarantine retains capacity. Only simulations can have nonzero hypothetical estimates. The event ledger captures admission, rejection, launch and runtime transitions, attempt lineage and resource settlement. Existing PostgreSQL is still authoritative, with no new runtime dependencies. Authentication, actual billing and remote GPU allocation remain future work. See [decision 0015](decisions/0015-resource-backed-cpu-and-tenant-admission.md).

## Phase 5 persistent scheduling policies

A versioned scheduling pool dedicates one simulated inventory worker or enrolled local CPU pool to participating supervisor groups. A pool-row lock serializes queue selection across these groups before the existing launch transaction. Jobs retain trusted enrollment priority, original submission, eligibility and optional deadline. PostgreSQL time determines aging and readiness. Tenant weighted dominant resource-time is reconstructed from rolling reservation history including quarantine, and aging protection can drain capacity for an older feasible job. FIFO, strict priority, aging, fair-share and independent device placement are available. Pool-bound groups dispatch only their own winning launches, using a bounded poll readiness lease. Dedicated inventory is unavailable to legacy groups. `resource-cpu` supervision uses the same fenced runtime protocol and confirmed physical reclaim. See decision 0016 for policy semantics, lock order, authorization and limits, and decision 0017 for cooperative preemption design. Physical GPU execution remains disabled.

Peer-group activity is now counted in one grouped PostgreSQL query per arbitration rather than one query per peer. The caller's capacity and final admission are still independently revalidated in the existing transaction. This is not a durable claimable dispatch queue: a peer winner still waits for its own supervisor and an unclaimed launch still follows startup-expiry recovery.

## Phase 5 cooperative CPU preemption

The optional strict-priority CPU policy creates a durable single-victim request under the existing pool and job locks. It uses measured checkpoint progress, conservative priority/overhead/cooldown checks, and requires current quota eligibility plus a complete fit after the one victim releases. A capability-labelled, source-only derived local worker image handles a cooperative pause at the next scheduled nonfinal committed checkpoint. Separate immutable request transitions and deferred commit fencing record checkpoint acceptance, verified exit, voluntary attempt and resource release. The runtime proves the exact owned container exited successfully, then removes it without a forced eviction; uncertain resources remain held. The authoritative checkpoint pointer and all prior resource-time/tenant accounting persist. A fresh fence resumes the requeued workload, with separate failure and bounded preemption accounting. Existing worker images retain their original protocol. See decision 0018 for conditions and failure paths. GPU allocation and preemption remain disabled.

## Local CPU dispatch ownership

Policy-bound local CPU services persist a dispatch with the launch reservation and claim ownership by epoch before starting a broker. Broker execution claims validate the dispatch owner, epoch and database-clock deadline under the job lock, then atomically bind the acknowledgement to the attempt and fencing token. PostgreSQL deferred guards recheck current authority at commit. A pending dispatch can be recovered after owner loss while its original launch reservation remains valid. An acknowledged dispatch does not confer another execution lease on a retry. Actual container termination and physical reservation release remain governed by the existing trusted runtime and quarantine logic. Decision 0019 describes the protocol and its trusted local scope.

The policy selector now streams all queued candidates in stable 64-row job-ID keyset pages and computes the winning policy rank across pages; this page size is not an admission cap. Fair-share history is aggregated in PostgreSQL, compatibility demand is counted per device, and a composite group/job index supports the cursor. This bounds ordinary candidate-row materialization but not total scan work or pool-lock duration when the full queue must be examined. Preemption retains its ordered candidate list to preserve existing proposal semantics. Decision 0020 records limits and correctness conditions.

Durable dispatch discovery can be served by another explicitly pool-bound local CPU group only when worker, runtime and image identities match. The receiver identity is stored and fenced with the ownership epoch and is revalidated by PostgreSQL before execution acknowledgement. A targeted create-response/identity-publication crash test confirms an unrecorded container remains inert, is reconciled by launch name and ownership label, and retains capacity until confirmed removal. Polling remains the correctness fallback; notifications are not required.

## Simulated multi-worker pools

Explicit memberships extend the anchor pool to compatible simulated inventories, with worker-specific CPU/RAM, exclusive devices, health and freshness. A locked admission selects one worker and commits its reservation and launch; tenant quota and logical budget remain global. Rolling resource-time fairness uses nominal capacity across compatible members, not exact dominant-resource fairness. The polling reconciler can release and reassign an unstarted simulated launch from an unhealthy or stale worker. See decision 0021 for lock order, tie-breaking, history scope and limits. Simulated reservations do not provide cross-worker durable delivery or actual execution; physical CPU dispatch remains bound to its original worker. Physical GPU execution, authenticated remote workers and proof of remote resource termination remain unimplemented.

## Observability (2026-12-26)

A separate exporter process reads PostgreSQL in one read-only transaction per scrape and serves Prometheus text on loopback. The control plane never calls it, so its failure affects only visibility. Lifecycle changes are also written as JSON log lines after their transaction commits (`oplog.py`). Prometheus and Grafana run in a separate local Compose project. Only the exporter joins the database network; stopping the project does not affect TensorRamp. A second, temporary project with its own ports, role and volumes is used for drills. See `OBSERVABILITY.md` and decision 0033.

## Remote workers (migration 0032, 2026-12-27)

`remote_server` is a separate process with its own ports. It reuses the worker API routes and adds what a worker without a shared disk or Docker daemon needs: specification, container record, readiness, pause, result, failure, termination. `worker_agent` runs on the worker machine without database access and drives its own Docker.

- `worker_identities` holds one identity per agent and its enrollment generation; `worker_certificates` holds every issued certificate and allows only revocation.
- `local_cpu_pools.agent_id` makes a pool remote. Database triggers then let only that agent claim its dispatches, and check at commit that identity, certificate and credential are still valid.
- Capacity is released only by the owning agent's confirmed removal; otherwise it is quarantined.

Details, trust and limits: `REMOTE_WORKERS.md`.

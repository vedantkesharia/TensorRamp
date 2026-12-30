# Local MLflow tracking integration

## Inference benchmarks (2026-12-27 UTC)

The complete v2 benchmark is delivered to the local MLflow store: experiment `TensorRamp/inference-benchmarks`, parent run `ba10a6b59c294c66995b215dd4456dba`, 9 child runs. The 12 earlier runs are unchanged. The server was stopped afterwards.

| Level | Content |
|---|---|
| Parent, one per benchmark | Model, adapter, GPU, versions, SLOs, workload and archive hashes; startup figures; adapter-to-base ratios |
| Child, one per server, target and concurrency, for example `adapter-c16` | Settings; every metric with **step = repeat**; `.median`, `.min` and `.max`; path and hash of each raw report |

- **To compare runs, use the `.median` metrics.** The plain metric shows only the last repeat in MLflow's table.
- **Tags** separate this from training: `tensorramp.workload_type = inference`, plus evidence class, completeness and the linked training result.
- **Partial benchmarks** carry `tensorramp.completeness = partial`, their metrics start with `partial.`, and incomplete levels are only named.
- One outbox event covers the whole tree. A repeated or interrupted delivery finds existing runs by their event IDs.
- No local paths and no file contents are sent.
- The publisher now skips tags that are already correct and metrics that were never logged. This applies to training events too and does not change the result.

## Paired v4 LoRA/QLoRA evidence synchronization (2026-12-25 UTC)

The validated manual Kaggle v4 comparison was registered as two method-specific comparisons and one shared pair using additive migration 0030. Exactly eight pair-specific outbox events were delivered to the existing loopback MLflow 2.22.1 server. The eight distinct runs were retrieved through the MLflow API and checked for `tensorramp.comparison_pair_id`, `tensorramp.comparison_method`, `tensorramp.comparison_stage`, and `tensorramp.source=manual registry`, plus training/memory metrics and artifact-reference parameters. Duplicate import returned the same registry IDs. All 11 development outbox events are now delivered; the prior three manual Kaggle events remain intact.

MLflow received result metadata, metrics and artifact references, **not artifact bytes**. No artifact upload or retrieval API was called. PostgreSQL remains the source of truth. The local server bound to `127.0.0.1:5105` was stopped after verification; the port was confirmed closed. The full comparison measurements and trust limits are in `QLORA_COMPARISON_EVIDENCE.md`.

TensorRamp's PostgreSQL registry and execution lifecycle remain authoritative. Migration 0029 adds an immutable outbox event in the same transaction that publishes a manual or managed result. The local publisher links one result to one MLflow run under `TensorRamp/<job-id>`, with model/dataset revisions, config, supported runtime data, metrics, artifact references and comparison or attempt/fence lineage. Manual Kaggle evidence is labeled `manual registry`; managed results are labeled `managed execution`. No result bytes are copied into MLflow and no model tensor or optimizer state is deserialized for tracking.

The standard-library REST client and CLI are local-only. The publisher accepts loopback HTTP(S) URIs and rejects credentials/query strings. It does not configure MLflow authentication or establish a local-user isolation boundary; keep the server bound to loopback and do not expose it to other hosts. Outbox events are bounded to 2 MiB; delivery is lease- and advisory-lock-coordinated, uses bounded retries, and dead-letters after 12 attempts or a non-retryable response. A dead event requires explicit operator requeue. MLflow availability never participates in job, attempt, checkpoint or result transactions.

**Login since 2026-12-30.** The local platform and the chart start MLflow behind `mlflow_guard.py` with a password; server and publisher read it from the file named in `TENSORRAMP_MLFLOW_PASSWORD_FILE`. In the browser: user `tensorramp`. A wrong password makes an event wait, it is not given up at once.

**Only looking and publishing pass the guard.** Allowed: the pages, searching and reading experiments, runs and metrics, and the calls of the publisher. Refused with 403, also with the password: artifacts, deleting, model registry, traces, jobs, AI gateway, webhooks. Without this MLflow would read and write files of its own user. In the browser the artifact view of a run therefore stays empty; its files are named in PostgreSQL.

**Delivery is at least once.** A repeated delivery finds the existing run by its event ID. After repeated failures an event is `dead`, raises `TensorRampOutboxDead` and stays in PostgreSQL. Limits: decision 0044.

When an approved local MLflow server is available, set `TENSORRAMP_MLFLOW_TRACKING_URI` to its `127.0.0.1` URL and run:

```sh
.venv/bin/python -m tensorramp.tracking_cli drain --limit 25
.venv/bin/python -m tensorramp.tracking_cli requeue <dead-event-id>
```

Drain backfills historical registry rows in bounded batches before delivery. The CLI uses the database URL from the local TensorRamp environment; do not print or paste `.env` values. Keep the tracking server bound to loopback. Remote tracking and public exposure are unsupported.

## Isolated local server and live verification

**Since 2026-12-30 the pinned version is 2.22.5** (security fix, same database layout); the numbers below are from the first installation.

The project venv is Python 3.9.6 and still has neither `mlflow` nor `mlflow-skinny` installed. A loopback MLflow server/UI requires the full distribution pinned at `mlflow==2.22.1`; `mlflow-skinny` alone is not the selected server/UI dependency. No local MLflow image is needed.

With approval, the Python 3.9/macOS ARM64 wheelhouse was staged at `.local/mlflow-wheelhouse/` and installed offline into `.local/mlflow-venv/`. It contains **76 wheels totaling exactly 155,681,661 file bytes** (155,840,512 filesystem-allocated bytes). The accompanying `.local/mlflow-requirements.lock` pins every package version and SHA-256; all 76 wheel hashes match. The lock is 7,825 bytes with SHA-256 `d89e4e7387d7cc1b1f7f24d98902387abd20cc5ca994fc8b9d983b5d55843faf`. The full package list and per-wheel hashes are in that lock. Largest wheels include `pyarrow==19.0.1` (30,701,112 bytes), `scipy==1.13.1` (30,324,538), and `mlflow==2.22.1` (29,003,480; SHA-256 `d9702186ba15e4537bd49364adc6256f3ccc03b00b79fcef4e3fda231eaf98b8`). `pip check` passed. The isolated venv occupies **527,896 KiB (~515.5 MiB)**; this wheel set is specific to macOS ARM64/Python 3.9 and is not suitable for a different platform or interpreter.

The approved local server test used MLflow 2.22.1 on `127.0.0.1:5105`, a SQLite backend at `.local/mlflow/mlflow.db`, a local artifact root, and artifact serving disabled. The generated synthetic `local-test` outbox event was retried while the server was offline, delivered when it became available, and published repeatedly to verify the same run ID and one visible run. The server was then stopped; after restart against the same SQLite file, a fresh outbox drain recovered the event to the same run. The live run contained the expected lineage, 17 parameters and 7 metrics. The event used synthetic metadata and a placeholder artifact reference: no model training or artifact-byte upload was performed. The SQLite database is 225,280 bytes; the directory is 220 KiB. The test server was stopped after verification.

The project `.venv`, dependencies, Docker images, database schema and development registry were not changed. The isolated environment emitted compatibility warnings for Python 3.9's end-of-life status and urllib3 with the host's LibreSSL 2.8.3; installation, `pip check`, and the tested server API operations succeeded. PostgreSQL remains authoritative, and MLflow remains an optional local tracking destination rather than a TensorRamp runtime dependency.

## Real manual Kaggle evidence synchronization

On 2026-12-24, the local MLflow 2.22.1 server was restarted on `127.0.0.1:5105` against the existing SQLite store and artifact root. The development PostgreSQL URL was guarded in-process as the dedicated loopback `tensorramp_dev` database at migration 0029. Only the original Phase 3 manual Kaggle job (`44fd0e49-03f6-48c4-ba11-d77315a6f89f`) was selected: 3 immutable result records, 18 artifact references, no comparison row and no execution attempts. No untracked-result backfill was run.

All three results were explicitly enqueued as `manual` events and delivered; the interrupted step-1 and step-4 results and completed step-8 result each appeared in a separate MLflow run. The runs contained the expected Qwen model/method lineage, 56 parameters and respectively 79, 46 and 46 metric keys. Each run was republished through the REST client and resolved to the same run ID; deterministic event lookup returned one matching run. The runs were tagged `manual registry` with no attempt/fencing tags. The original result hashes and 18 PostgreSQL artifact rows were rechecked unchanged. Development outbox now has exactly these three additional delivered events; the PostgreSQL result/artifact/comparison registry remains 10/64/1. This is actual registered Kaggle metadata and metric synchronization, not training performed during this session.

**Artifact-byte transfer remains unimplemented.** The publisher logs bounded artifact paths/URIs, sizes and SHA-256 references as MLflow parameters; it does not call MLflow artifact upload/download APIs, copy bytes to the experiment's artifact root, or retrieve them. The 18 registered Kaggle artifact rows were not uploaded to MLflow. PostgreSQL remains authoritative. The prior synthetic event still independently verifies outage/retry, duplicate delivery and same-SQLite-store server restart; this evidence sync did not repeat the restart test. The loopback server was stopped after this verification. No source/artifact upload, external service, package installation, model/data download, GPU, AWS/Bedrock or paid resource was used.

The subsequent full offline regression completed **242 passed, 0 failed, 0 skipped, 20 warnings** using the cached local worker images and workspace-contained temporary storage. The database audit still finds development at migration 0029 with the three manual Kaggle outbox events delivered; no run or artifact bytes were added by that regression. Keep MLflow stopped unless a local verification is explicitly needed.

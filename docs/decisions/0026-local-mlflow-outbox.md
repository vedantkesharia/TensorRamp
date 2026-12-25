# Decision 0026 — synchronize experiment results to local MLflow through an outbox

## Status

Accepted and implemented in migration 0029. The approved Python 3.9/macOS ARM64 wheelhouse was hash-verified and installed into an isolated ignored venv; a live loopback MLflow integration using SQLite passed and its temporary server was stopped afterward.

## Context

TensorRamp's PostgreSQL registry and fenced managed-result transactions are authoritative for jobs, attempts, ownership, checkpoints and publication. A tracking-server outage must not fail a committed result, and retries must not create duplicate runs or alter the original manually registered Kaggle evidence.

## Decision

When a manual result, manual comparison stage or managed result is committed, enqueue one immutable, deterministic tracking event in the same PostgreSQL transaction. Event identity is derived from result kind and result ID; payload and digest are immutable. Migration 0029 adds an indexed PostgreSQL outbox with bounded attempts, worker lease fields, delivery acknowledgement and dead-letter state. Older registry rows can be backfilled in bounded batches.

The local publisher uses only the Python standard library and MLflow's REST API. It accepts loopback HTTP(S) tracking URIs only and is run explicitly by the local CLI. PostgreSQL transactions claim events with `SKIP LOCKED`; an advisory lock serializes publishers. The publisher releases DB transactions during HTTP calls, then acknowledges the same outbox lease in a new transaction. Bounded retries use backoff and eventually dead-letter the event; an operator must explicitly requeue a dead event.

Each result maps to a run in a per-job experiment. Tags distinguish `manual registry` from `managed execution`, and include job/result identity, manifest/model/dataset lineage, artifact-manifest digest, comparison stage when present, and attempt/fencing identity for managed results. Parameters include the training configuration, supported runtime fields and bounded checkpoint/adapter artifact references. Training history, performance and baseline/evaluation summaries are logged as metrics. Artifact bytes are not copied or deserialized; the references point to the existing registered artifacts. Deterministic event tags allow recovery after a lost create response. Existing parameters and metric history are reconciled before repeat writes; conflicting values fail closed.

## Consequences and limits

MLflow is a visualization/tracking destination, never the source of truth for execution state. Temporary MLflow failure leaves the committed result intact and the event pending for bounded retry. The event is bounded to 2 MiB; API request/response sizes and drain batches are bounded. The CLI and implementation are local-only; no remote tracking server, MLflow authentication, local-user isolation, TLS deployment, S3 artifact store or artifact-copy pipeline is enabled. The loopback server must not be exposed as a security boundary.

The current integration logs model/dataset lineage and artifact references, not MLflow Model Registry versions or copied artifacts. Historical Kaggle and comparison results are labeled as manual; they are not represented as managed executions. The supported local Python environment is 3.9.6, so the full server dependency is `mlflow==2.22.1`; `mlflow-skinny` alone does not provide the tracking server/UI and SQL-backed store. After approval, 76 Python 3.9/macOS ARM64 wheels were downloaded to `.local/mlflow-wheelhouse/` (155,681,661 file bytes; 155,840,512 filesystem-allocated bytes). Their hashes are recorded in `.local/mlflow-requirements.lock` (`d89e4e7387d7cc1b1f7f24d98902387abd20cc5ca994fc8b9d983b5d55843faf`). The isolated `.local/mlflow-venv/` installation passed `pip check` and occupies 527,896 KiB (~515.5 MiB). The local loopback server uses SQLite and is stopped when not under test.

## Verification

PostgreSQL tests use a local fake REST server to exercise outage/retry, lost create response, duplicate delivery, simulated publisher restart, transaction rollback, immutable event identity, artifact references, manual lineage, and backfill/requeue behavior. A separate live test delivered a synthetic event through MLflow 2.22.1, verified duplicate delivery and same-run recovery across a restart using the same SQLite store, and found exactly one run. On 2026-12-24, exactly the three existing Phase 3 manual Kaggle result records were explicitly enqueued and delivered to three MLflow runs (56 parameters each, 79/46/46 metric keys); duplicate REST publication returned the same run IDs. No untracked-result backfill ran. Original PostgreSQL result hashes and artifact rows were unchanged, and the runs have manual lineage with no execution attempt/fence. This verifies real registered metadata/metrics synchronization, not new training or artifact-byte transfer. The loopback server is stopped; no model/data download, cloud operation or spending occurred.

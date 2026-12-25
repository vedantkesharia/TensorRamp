# Decision 0027: register matched manual LoRA/QLoRA comparisons as a pair

## Status

Accepted and implemented in migration 0030.

## Context

`ExperimentComparison` represents one training method's smoke, uninterrupted, interrupted and resumed stage results under one job and one method-specific manifest. The validated Kaggle v4 report compares two distinct methods with separate method archives and a shared runtime/session. Flattening the pair into one method record would lose method-specific manifests and result lineage; rewriting the earlier LoRA comparison would corrupt historical evidence.

## Decision

Keep each method registered through the existing `ExperimentComparison` contract, with its own job, manifest, four result records, artifact references, method report and archive hash. Add `ExperimentComparisonPair` to link exactly one LoRA comparison and one QLoRA comparison and persist the shared report/session/hardware metadata, outer bundle hash and local URI. Pair import revalidates the bounded outer archive and manifest, both method archives, per-stage evidence, QLoRA backend/quantization contract, exact method settings, frozen example selections, training histories, runtime identity and session before database writes.

Create both method records, the pair and eight manual tracking-outbox events within the caller's PostgreSQL transaction. Deterministic identities and conflict checks make exact repeat imports idempotent and reject inconsistent lineage. MLflow event metadata adds pair ID, method and stage tags while PostgreSQL stays authoritative. Artifact bytes remain in the validated evidence bundle and are not uploaded to MLflow.

## Consequences and limits

Existing single-method imports and their 45-minute default remain backward-compatible; the v4 pair explicitly validates its recorded 120-minute session. The pair is an imported manual experiment, not a supervised job, worker execution, GPU reservation or independent hardware attestation. SHA-256 manifests provide integrity against included records, not producer authenticity. Local `file://` evidence URIs may become unavailable if the ignored evidence bundle is moved or removed. MLflow run tags/metrics and artifact-reference parameters do not copy artifact bytes.

The original Kaggle pilot and earlier LoRA CUDA comparison remain separate, unchanged registry records. Managed CUDA and remote GPU scheduling remain disabled until encrypted communication, secure credential delivery, complete authorization, exclusive physical-device isolation and independent runtime termination/reclamation are verified.

## Verification

The v4 outer archive and both method archives passed bounded path/size/hash/CRC checks and the existing method and cross-method validators without deserializing `state.pt`. The pair imported transactionally, a rollback-only import restored its prior row counts, and a repeated import returned the same IDs. PostgreSQL tests cover pair/method/stage outbox links and transaction rollback, plus outer-manifest integrity and mismatch rejection. Eight pair-specific MLflow runs were inspected through the local REST API; their lineage, metrics and artifact references were present, with no artifact-byte transfer. See `QLORA_COMPARISON_EVIDENCE.md`, `TESTING.md` and `MLFLOW_TRACKING.md` for current results and exact limitations.

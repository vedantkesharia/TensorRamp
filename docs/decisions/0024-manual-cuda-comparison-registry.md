# Decision 0024: register manually executed CUDA comparisons separately

## Status

Accepted, implemented in migration 0028 and `backend/tensorramp/comparison_import.py`.

## Context

The approved eight-step CUDA comparison was executed manually in Kaggle and passed the safe local artifact validator. Its four stage results must be queryable without rewriting the existing Phase 3 Kaggle pilot or pretending a managed worker performed the run.

## Decision

Register the comparison as a distinct manual experiment identity and attach the smoke, uninterrupted, interrupted and resumed result IDs to one immutable `ExperimentComparison`. The comparison row records the validated report, hardware/session evidence, bundle hash and bundle URI. Composite foreign keys require all four result rows to belong to the same job. A minimal backward-compatible migration adds this table and the referenced composite uniqueness constraint.

The import command revalidates the manifest, stage bundles, comparison report, telemetry and archive-to-directory equivalence before writing. One caller-owned PostgreSQL transaction creates the identity, four result records, artifacts and comparison metadata; deterministic identities and conflict checks make exact retries idempotent and reject differing evidence. The importer creates no execution attempt, worker, lease, reservation or dispatch. The original Phase 3 job and its results/artifacts are unchanged.

The imported job has no supervised scheduling record and is therefore a registry container, not a workload eligible for scheduler dispatch. The comparison bundle uses a local file URI and ignored local artifact storage; moving or deleting that bundle can make the URI unavailable. No claim of independent author verification is made: integrity checks establish internal consistency, not producer identity.

## Verification and limitations

Migration 0028 was checked on the dedicated PostgreSQL test database before development. Integration tests inject a failure after partial result import and verify transaction rollback, then concurrently import the same CPU fixture and verify one idempotent identity. The actual validated Kaggle comparison was imported twice into test PostgreSQL with identical IDs. Neither the database registry nor the importer performs unsafe deserialization of optimizer state.

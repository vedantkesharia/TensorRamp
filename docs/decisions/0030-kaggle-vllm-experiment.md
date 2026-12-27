# Decision 0030: staged Kaggle experiment, result archive and import design

## Status

Accepted for preparation; tested locally with a scripted stand-in for vLLM. Running it needs separate approval. The registry import is a design only.

## Decision

- **Stages, not one script.** Each stage has its own folder and status. A completed stage is verified and skipped; an unfinished one is never reused, and an explicit retry archives it first. This replaces v4's "start again in a fresh session" rule.
- **Keep the preinstalled Torch.** vLLM 0.23.0 needs exactly the Torch version Kaggle ships. The added wheels are hash-locked and installed in a separate environment.
- **Thin notebook.** Logic lives in packaged modules covered by tests. The notebook holds only the gates, the package checks and one call per stage.
- **Reports are unchanged.** p90, input and total token throughput, attainment and cross-cell metrics are computed from the raw records in `inference_analysis.py`, so older reports stay valid.
- **A second server without LoRA.** The matrix sends base requests to a LoRA-enabled server, which hides what enabling LoRA costs. Three single-repetition reference cells and the startup figures show it. They are reported separately and are not part of the frozen matrix.
- **Sustained concurrency rule, fixed beforehand:** all three repeats have no failures and at least 95% SLO attainment. It describes the tested levels, not the GPU's capacity.
- **No averages across server starts.** All matrix cells must come from one server.

## Rejected

- vLLM's own Torch in a full environment: 4 GiB instead of 1.4 GiB for the same version. Kept as the fallback.
- Automatic attention choice: it would pick FlashInfer and compile kernels on the T4.
- Prefix-cache measurements: they need a separate, controlled experiment. Prefix caching stays off.
- Reporting an adapter load time: vLLM does not log one. Only the difference between two single starts is recorded, with its confounders named.

## Import design (not implemented)

> **Superseded in part (2026-12-26):** the "no migration" statement does not provide immutable rows. See the implementation plan in decision 0031.

**No migration is needed.** One archive becomes one manual registry entry, as in decision 0024.

| Item | Design |
|---|---|
| Entry | One container job without a supervised record, and one `experiment_results` row whose hash is the archive SHA-256. IDs derive from that hash, so repeating an import changes nothing |
| Precondition | `validate_archive` passes, status is `complete`, class is `manual_gpu`. Partial archives stay files |
| Metadata | Class, source package hash, model revision, adapter hashes, GPU and versions, SLOs, plan hash, bounded per-level metrics. No per-request rows; the archive keeps them |
| Lineage | The result ID of the registered v4 uninterrupted LoRA run, matched through the adapter checkpoint hash |
| Artifact | One `artifacts` row with the archive's local URI and SHA-256 |
| MLflow | The existing outbox with `result_kind = 'manual'`, in the same transaction. Metrics go in the `performance` section with keys such as `adapter.c16.ttft_ms_p95.median` |
| Needed code | A small importer, and an inference branch in `_tracking_params`, which expects a training manifest |

**Never:** create a worker, attempt, lease or reservation for this evidence, or use `result_kind = 'managed'`. A managed inference run would need its own class and its own decision.

**Reconsider a table** if runs must be queried across archives by concurrency or GPU.

## Consequences and limits

- One session, one T4 and three repetitions show spread, not statistical significance.
- Client and server share the VM's CPUs. Client CPU use is recorded for every cell and flagged above 0.5 cores.
- The evidence is self-reported and can be forged consistently.

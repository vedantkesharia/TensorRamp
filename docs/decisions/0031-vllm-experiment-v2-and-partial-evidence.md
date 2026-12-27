# Decision 0031: vLLM experiment v2 and how partial evidence is represented

## Status

Accepted. Version 2 ran on Kaggle on 2026-12-26 and is complete. The registry part is implemented; see decision 0032.

## Context

The first Kaggle run (v1) worked, but its 120-second cell limit cut off the six adapter cells at concurrency 1 and 4. The adapter was about 3.3 times slower than base, and the time estimate used a base-only pilot. See `VLLM_KAGGLE_EVIDENCE.md`.

## Decision

- **Cell limit 300 s instead of 120 s.** The slowest cells need about 177 s. Prompts, request counts, warmup, order, SLO rule and server arguments are unchanged. The limit is part of the workload hash, so the cells get new IDs and hashes (`base-adapter-v2-…`).
- **v1 stays valid.** Sessions, plans and archives name their version; a missing version means v1. v1 definitions and hashes are kept, and its evidence can be validated but not run again.
- **A second pilot for the adapter.** It sends the pilot's load to the adapter and only predicts cell times. SLOs still come from the base pilot alone.
- **Freeze refuses cells that would not fit:** it stops if any cell is predicted to need more than 80% of its limit. Offline validation repeats this check.
- **Run the whole matrix again.** Cells from two server starts are never combined.

## Rejected

- Fewer requests per cell: it would lose p99 and change what is compared.
- Excluding warmup from the limit: it changes the client's timing behaviour for every workload.
- Accepting cut-off cells as complete, or SLOs based on adapter speed: both weaken the result.

## Registry design for partial evidence (not implemented)

**Corrected on 2026-12-26:** decision 0030 and an earlier version of this text said that no migration is needed. That does not meet the immutability requirement; see the implementation plan below.

| Kind | How it is recognized | Registry | MLflow |
|---|---|---|---|
| Complete real run | `manual_gpu`, archive `complete` | One immutable result with `completeness: complete` | Metrics under `performance.` |
| Valid partial run | `manual_gpu`, archive `partial`, validator passes | Only with an explicit `--allow-partial`. `completeness: partial`, plus the problem list and state of every cell | Tag `completeness=partial`. Only levels where all repeats are complete, under `partial.`. Cut-off levels are listed, not published as metrics |
| Synthetic | `synthetic` | Refused | None |
| Failed or invalid | Validator raises, or no completed cell | Refused; stays a file | None |

- IDs derive from the archive hash, so a later complete run is a new row and never updates the partial one.
- Comparison queries must filter on `completeness = complete`.
- PostgreSQL stays authoritative; the outbox event is written in the same transaction.

**Recommendation:** do not import v1. Implement the importer after a complete v2 archive exists, with v1 as the test case for the partial path.

## Implementation plan

**Implemented on 2026-12-27.** Decision 0032 describes the result and where it differs from this plan.

**Why a small migration is needed**
- `experiment_results` has no database trigger against updates or deletes; `managed_results` and `experiment_comparisons` do.
- A result must belong to a job with a training manifest (`full`, `lora` or `qlora`), and the outbox builds its event from that manifest. An inference run would have to pretend to be a training job.

**Proposed migration 0031, additive only**

| Table | Main content |
|---|---|
| `inference_benchmarks` | ID derived from the archive hash; unique archive hash; experiment version; evidence class (`manual_gpu` only); `completeness` (`complete` or `partial`); source package, plan and evaluation hashes; model revision; adapter hashes; GPU, versions and server arguments; SLOs; problem list; archive URI; link to the v4 LoRA training result |
| `inference_benchmark_levels` | One row per server, target and concurrency: completed and planned repeats, state (`complete` or `cut_off`), and metrics as median, minimum and maximum |

- Both get update/delete triggers like the existing immutable tables.
- The outbox accepts a new `result_kind` of `inference`. Its `job_id` is required today, so it becomes optional for that kind only.
- No worker, attempt, lease, reservation or fake training job is created.

**Steps**
1. Migration and models, applied to the test database first.
2. `inference_import.py` and a CLI: run `validate_archive`; require the expected source and adapter hashes; check that the adapter hash matches the registered v4 checkpoint; write both tables and the outbox event in one transaction. The same archive again changes nothing; conflicting content is refused.
3. Tracking: parameters for model, adapter, GPU, versions, server settings and SLOs; metrics such as `adapter.c16.ttft_ms_p95.median`; tags for completeness, evidence class and lineage. The existing limit of 900 metrics per event applies.
4. A read-only comparison query that uses complete runs only and recomputes ratios from stored levels.

**Metrics stored:** request latency, TTFT and TPOT percentiles; request and token throughput; goodput and SLO attainment; failure and timeout rates; GPU memory and utilization; KV-cache use; waiting requests; client CPU; startup figures. Per-request rows stay in the archive.

**Classification:** `complete` and `partial` as in the table above. Invalid archives never get a row; the CLI reports the reason and exits with an error.

**Tests:** repeated, concurrent and conflicting imports; rollback after a failure between the tables and the outbox; blocked updates and deletes; altered archives; synthetic evidence; missing lineage; v1 as the partial case, in the test database only; one MLflow round trip on loopback.

**Done when:** the complete v2 archive is registered once in development, its event is delivered to local MLflow, stored metrics equal the validator's, existing records are unchanged, and both databases show no drift.

# Where the MLflow runs come from

The development MLflow (`.local/mlflow`) holds **29 runs from 19 delivery records**. PostgreSQL is the authority; MLflow holds copies of metrics and parameters, no files. 28 runs are results of manual experiments. **One is a test record, not a result** (experiment 1). "Finished" in MLflow means that the record is complete; whether the run was interrupted is in the result.

**Counting rule.** Genuine: 28 runs, that is 18 training results and the 10 runs of one vLLM benchmark. **Never count the test record** in a benchmark, portfolio or summary.

- **It names itself:** tags `tensorramp.execution_environment = local-test` and `tensorramp.dataset_revision = fixture-only`. No other run has them.
- **It cannot enter our own numbers:** console, dashboards and evidence catalogue read the PostgreSQL registry, where it does not exist. Take numbers from there, not from MLflow.
- A test fails if its ID appears in any other file of the repository.

| MLflow experiment | Source | Results | Delivered |
|---|---|---:|---|
| 1 | Job `1bc0fae4` of the **test** database: a fixture with invented values, sent while tracking was being built. No delivery record in development | 1 run, 0 of the 19 records | 2026-12-24 |
| 2 | Job `44fd0e49`: first Kaggle LoRA pilot | 3 | 2026-12-24 |
| 3 and 4 | Jobs `bfd52493`, `3d7925a6`: matched LoRA and QLoRA on Kaggle | 8 | 2026-12-25 |
| 5 | vLLM benchmark on Kaggle, one record | 1 (tree of runs) | 2026-12-27 |
| **6** | **Job `da01440b`: first checkpoint experiment on the CPU, 2026-12-20** | **3** | **2026-12-28** |
| **7** | **Job `97d6a804`: LoRA with interruption on a Kaggle T4, imported 2026-12-23** | **4** | **2026-12-28** |

## The seven runs added on 2026-12-28

They were registered before tracking existed and had never been sent. The first start of the new publisher sent them without being asked, because it also looked for old results. That behaviour was removed. **The user decided to keep them: they are genuine results.**

| Result | MLflow run | Stage | Steps | Status |
|---|---|---|---|---|
| `1a2ae35e` | `b0e20749` | CPU, uninterrupted | 0 to 120 | Completed |
| `bebc3a86` | `eee97c89` | CPU, interrupted | 0 to 47 | Interrupted on purpose |
| `47e684b2` | `3ef93132` | CPU, resumed | 47 to 120 | Completed |
| `818340ed` | `118efb4b` | T4, smoke test | 0 to 1 | Stopped on purpose |
| `5c54eeb1` | `18d4523a` | T4, uninterrupted | 0 to 8 | Completed |
| `ba1ecb28` | `d1b123a7` | T4, interrupted | 0 to 4 | Interrupted on purpose |
| `ca90d428` | `7287c268` | T4, resumed | 4 to 8 | Completed |

Evidence: `PHASE_2_EXPERIMENT.md` and `CUDA_COMPARISON_EVIDENCE.md`. The runs keep the date of the result, not of the delivery.

## Repeated delivery changes nothing

**Checked on 2026-12-28** with a copy of the MLflow store and a server of its own: all 19 records were sent again. All 19 found their existing run, no table changed, 29 runs before and after. No registered result is without a record.

It works because the record's ID is derived from the result, is unique in PostgreSQL, and is stored as a tag that the publisher looks for first. Different content for the same record is refused, not overwritten.

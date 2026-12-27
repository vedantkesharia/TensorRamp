# Decision 0032: inference evidence registry and MLflow run hierarchy

## Status

Implemented and locally verified. Follows the plan in decision 0031, with the changes listed below.

## Decision

**Two tables (migration 0031, additive)**
- `inference_benchmarks`: identity, evidence class, completeness, package, plan, archive and adapter hashes, model, hardware, runtime, serving settings, workload, SLOs, and the training result that produced the adapter.
- `inference_benchmark_cells`: one row per measured cell with its summary metrics and the path and SHA-256 of its raw report inside the archive.
- Raw requests stay in the archive. Medians and ratios are computed on reading, by the validator's own code.

**What counts as what**

| Evidence | Handling |
|---|---|
| Complete manual GPU run | Registered; `completeness = complete`, exactly 21 complete cells |
| Valid partial manual run | Refused by default. With `--allow-partial` it is registered as `partial`; it is never compared |
| Synthetic | Refused by the importer and by a database constraint |
| Altered, inconsistent, or from packages that were not reviewed | Refused; nothing is written |
| TensorRamp-managed inference | Does not exist. The database refuses the class until a later decision defines it |

**Guarantees**
- The importer validates a private copy of the whole archive before opening a transaction, so what is validated is what is registered.
- Benchmark, cells and tracking event are committed together.
- The benchmark ID comes from the run (session record and GPU UUIDs) and its completeness. The same archive returns the same ID. A different archive of the same run is refused.
- Triggers block updates, deletes and truncation. A check at commit requires exactly the declared number of cells, so none can be added later.
- The adapter's SHA-256 must match a registered training artifact.

**Tracking**
- `tracking_outbox` gets the kind `inference`, which has no training job. All other kinds still need one.
- One event per benchmark builds one parent run and one child per server, target and concurrency: 10 runs for a complete benchmark. The three repeats are metric steps 1–3; `.median`, `.min` and `.max` are separate metrics.
- Every run has its own fixed event ID, so an interrupted delivery continues without duplicates.
- All inference runs are in the MLflow experiment `TensorRamp/inference-benchmarks`; training runs keep their own experiments.
- MLflow gets hashes and archive names, never local paths or file contents.

**Reading:** five GET routes under `/inference/benchmarks` in the existing local API. They leave out the archive's location and the server machine's folders and environment. Registration is possible only with the operator command.

## Changes from the plan in decision 0031

- Cells are stored instead of levels: repeats must be readable one by one, and levels follow from them.
- The ID comes from the run, not from the archive hash. Otherwise two different archives of one run could both be registered without anyone noticing.

## Rejected

- One MLflow run per repeat or per request: more runs without a better comparison.
- Reusing `experiment_results`: its rows need a training manifest and are not protected against changes.
- A file table: the archive hash already covers every file, and each cell names its report.

## Limits

- The API has no authentication, like the existing job API. Keep it on loopback.
- `archive_uri` points to a local file. If it is moved, the hash still identifies it but the link breaks.
- A second archive exported from the same run after a registered one is refused, even if it differs only in its export time.
- Hashes prove consistency, not who ran the experiment.

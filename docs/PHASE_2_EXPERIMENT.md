# Phase 2 CPU experiment evidence

Executed locally on Darwin 27.2.0 arm64, Python 3.9.6 and PyTorch 2.8.0, CPU only, one thread, deterministic algorithms enabled. No CUDA build is installed. Synthetic nonlinear binary classification uses 4 input features, 24 hidden units, ReLU and dropout 0.15. Dataset seed 23, training seed 42, 256 train examples and 128 validation examples, batch size 32, 120 optimizer steps (15 epochs), Adam initial learning rate 0.02, StepLR every 40 steps with gamma 0.7. Save checkpoints every 40 steps and at each run boundary.

Three independent Python processes ran the uninterrupted experiment, stopped the second experiment at step 47 after checkpoint publication, and restored that checkpoint into new training objects in the third process. This was a controlled interruption at a checkpoint boundary; an abrupt crash during a write was not performed. The comparison command separately restored trusted final checkpoints and compared every loss, LR and batch index, all tensors, optimizer and scheduler state, epoch and cursor, RNG state and held-out evaluation values exactly.

| Measurement | Uninterrupted | Interrupted | Resumed |
|---|---:|---:|---:|
| Starting step | 0 | 0 | 47 |
| Final step | 120 | 47 | 120 |
| First recorded training loss | 0.701528 | 0.701528 | 0.701528 |
| Last recorded batch loss | 0.090244 | 0.139092 | 0.090244 |
| Validation loss | 0.177350 | 0.197728 | 0.177350 |
| Validation accuracy | 92.1875% | 92.96875% | 92.1875% |
| Execution duration (seconds) | 0.321265 | 0.307367 | 0.316974 |
| Checkpoint writes (ms) | 8.948, 1.519, 1.692 | 7.918, 2.178 | 1.665, 1.672 |
| Restore duration (ms) | — | — | 10.584 |

Resumed history includes pre-interruption metrics; duration measures this segment only, including dataset/model initialization, computation, checkpoint writes, validation and artifact hashing before result serialization. It excludes Python process startup and package import. Metrics are single-run correctness evidence, not throughput benchmarks. The higher intermediate validation accuracy is a real observation; the final validation loss improved. Exact equality is limited to the recorded CPU environment and configuration.

Raw manifests, all checkpoints and result histories are in ignored local directory `artifacts/phase2-20261220-004110/` (360 KiB observed). Imported all three results into development job `da01440b-0081-46d1-a4ff-e13388d00a92` with 17 artifact rows. The job stays queued because manual offline result import does not claim orchestration. The result table and artifact metadata persist validated descriptors and hashes, not copies of checkpoint bytes. Keep the local files at their registered paths. No secrets included.

Reproduce with the commands in LOCAL_DEVELOPMENT.md. The results cannot be generalized to CUDA, MPS or a different PyTorch build.

**In MLflow since 2026-12-28:** runs, dates and the check of repeated delivery are in `MLFLOW_PROVENANCE.md`.

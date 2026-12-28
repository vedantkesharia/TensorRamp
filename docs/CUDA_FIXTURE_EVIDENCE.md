# Evidence: the CUDA worker's FP16 job on a real Tesla T4

**Verdict: `passed`, 23 of 23 checks.** Run by hand by the user on Kaggle, 2026-12-28, 04:33 to 04:40 UTC, free. Validated offline the same day.

**This is real GPU evidence for the training program. It is not a TensorRamp-managed run.** No control plane, agent or container was involved. It proves **nothing** about managed scheduling, reservations, container isolation, recovery by a remote worker or giving a GPU back. No managed GPU job has ever run.

## Files

| File, kept unchanged in the ignored folder `output cuda/` | SHA-256 |
|---|---|
| `tensorramp-cuda-fixture-check-v1-20261228T044027Z-complete.zip` (629,398 bytes) | `9769bdfc5876fe6f3856a20125aa43a3c06cde191d72e088a145b8a91498d96f` |
| `cuda-fixture-check-kaggle-v1.ipynb`, executed | `8670dce3517daf4be791b4bc27280d85a34676e1b25488edd42aade4cdc2d7c5` |

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.cuda_fixture_evidence "output cuda/tensorramp-cuda-fixture-check-v1-20261228T044027Z-complete.zip"
```

- The archive's hash is the one the notebook printed. The source package is the reviewed one (`52393dce…`).
- The executed notebook differs from the reviewed one only in the three settings the guide asks for.
- Every stage worked at the first try.
- **Checked a second time without the validator:** a separate script with its own reader for the adapter files reached the same result.

## Result

| Question | Answer |
|---|---|
| Hardware | Tesla T4, 15,360 MiB, driver 580.178.04. Two were assigned, **one was visible to the training** |
| Software | Python 3.12.16, Torch 2.8.0+cu128, CUDA 12.8, **exactly the 69 locked packages** of the worker image; `pip check` clean |
| FP16 stability | No overflow in any run. The loss scale stayed at 65,536 |
| Largest FP16 gradient | 13,072, **5.0 times below the FP16 limit**. The CPU simulation had predicted 13,080 |
| Loss | Finite at every step, 2.6333 to 2.6326 |
| Gradients | All 4 adapter gradients finite at all 12 steps; no infinite value inside the FP16 part |
| Optimizer | 12 updates for every parameter |
| Adapter (112 values) | Changed at every step |
| Frozen weights (2,832 values, 15 tensors) | Hashes identical before and after |
| Checkpoints | 12 per full run, all valid. Restoring took 0.018 s |
| Interruption | Killed with `SIGKILL` after checkpoint 6, exit code -9, no result written |
| Resume | A new process continued at step 6 from exactly that checkpoint and finished step 12 |

**Interrupted against uninterrupted: identical bit by bit.** The adapters are equal after **each** of the 12 steps, and so are all losses, the final random state and all evaluation answers. Largest difference: 0.

**Repeatable:** a second identical run was also equal bit by bit, so the comparison is decisive on this GPU.

**Do not generalise this.** The model is tiny. The earlier run with the real Qwen model was *not* equal bit by bit (`CUDA_COMPARISON_EVIDENCE.md`). It had no repeated run, so the reason is still open.

## Memory and time

| | |
|---|---:|
| Peak allocated by PyTorch | 18.1 MB |
| Peak reserved by PyTorch | 23.1 MB |
| Peak use of the whole device, measured from outside every 0.5 s | 173 MB |
| Reserved for the job by TensorRamp | 4 GiB |

| | Uninterrupted | Repeated | Resumed, 6 steps |
|---|---:|---:|---:|
| Pure training time | 0.33 s | 0.32 s | 0.50 s |
| Input tokens per second | 5,402 | 5,601 | 1,784 |
| Whole process | 9.8 s | 8.7 s | 7.4 s |

- The first step includes the start of CUDA (0.15 s); later steps take 0.015 s (median). That is why the resumed run looks slower.
- **These are not benchmarks.** The model is too small to load a GPU.
- Packages installed in 152 s. The whole experiment took 3 min 18 s after the first cell.

## What it means for the AWS session

| Risk | Now |
|---|---|
| FP16 overflow of the validation job | **Removed** for this job, these packages and a T4 |
| The 69 packages do not install on x86 Linux | **Removed** for the packages. The Docker build around them is still untested |
| Checkpoint and resume fail on CUDA | **Removed** for the training program. Not for the managed path |
| Job needs more GPU memory than reserved | **Removed** |
| Worker silent for longer than the 5 s the agent allows | **Much smaller:** longest silence 0.8 s. A cold disk on AWS can be slower |
| Our agent cannot read a real `nvidia-smi` | **Smaller:** it read driver 580. AWS has 595, and no GPU process was running at that moment |

The remaining risks are in `AWS_GPU_RUNBOOK.md`.

**Not imported** into the PostgreSQL registry or MLflow: it checks the program and is not a training result to compare. The counts there are unchanged.

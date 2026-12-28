# Kaggle check of the CUDA worker's FP16 job

**Status (2026-12-28 UTC): run once by the user, `passed`.** Results: `CUDA_FIXTURE_EVIDENCE.md`. Run it again only if the job, the packages or the worker's training code change. Free, at most 30 minutes.

**What it proves:** the training program of the CUDA worker, unchanged and with the exact packages of its image, works in FP16 on a real Tesla T4 and continues after being killed.

**What it does not prove:** anything TensorRamp manages. There is no control plane, agent or container, so it says **nothing** about GPU scheduling, reservations, container isolation, recovery by a remote worker or giving a GPU back. Those need the AWS session. A pass counts as **GPU-verified by hand**.

## Upload

One file, as a new **private** Kaggle Dataset:

| File | SHA-256 |
|---|---|
| `artifacts/cuda-fixture-check-source-v1.bin` (160 KB) | `52393dce3c5ccade053d0772ca3a3ded549bd51f657878317f085c859a042056` |

Import as a notebook: `notebooks/cuda_fixture_check_kaggle_v1.ipynb`, SHA-256 `cf155c44eb1bd480782f6c116eaf7404baf9e717dff877bdb422fed7006137b1`.

The package holds only source code, the package lock and the job description. No model, adapter, data, key or handoff. Rebuild or compare: `.venv/bin/python scripts/package_cuda_fixture_check.py --check`.

## Run

1. Kaggle → **Create → New Notebook → File → Import Notebook**. Keep it private.
2. Settings: Accelerator **GPU T4 x2**, Internet **On**, Persistence off. **Add Input:** your private Dataset.
3. Start the session and note the time in UTC.
4. In the first code cell set `RUN_CHECK = True`, `APPROVE_DOWNLOADS = True` and `SESSION_STARTED_UTC = "2026-..T..:..:..+00:00"`. Change nothing else.
5. Run the cells one at a time, from top to bottom. If one stops, go to the export cell. Running a cell again repeats only what is unfinished, three tries at most.
6. Download the ZIP and compare its SHA-256 with the one printed.
7. **Run → Stop session.** Check that no session is active.

| Cell | Work | Expected | Limit |
|---|---|---:|---:|
| 1 | List GPUs, select one T4 | seconds | 30 s per command |
| 2 | Download Python 3.12 (31 MB) and 69 packages (4.0 GB) from GitHub and PyPI | about 6 min | 15 min |
| 3 | Four training runs | about 3 min | 4 min each |
| 4 | Look at gradients and frozen weights | under 1 min | 4 min |
| 5 | Export | seconds | 3 min are always kept free |
| | **Together** | **about 10 to 12 min** | **30 min** |

The times are estimates. An earlier session here needed 129 s for 1.4 GB of packages. Training itself takes seconds; loading PyTorch takes most of the time. It needs 20 GB of free disk and stops before the download if there is less.

## What it does

The job is `configs/cuda-validation-job.json`, the same file as in the AWS session: a random Qwen model of one layer, 12 steps, rank 2, seed 42, a checkpoint after every step.

| Stage | Content |
|---|---|
| `reference` | 12 steps without interruption |
| `repeat` | The same again. Shows whether this GPU repeats itself exactly |
| `interrupted` | Killed with `SIGKILL` right after checkpoint 6 |
| `resumed` | New process, continues from that checkpoint to step 12 |
| `observe` | The same trainer in one process; records every gradient, the hashes of all frozen weights and the saved scaler and optimizer states |

- **The first four start `python -m tensorramp_ml.cuda_worker`,** the command of the worker image, and answer it as the agent does. Nothing is reimplemented.
- **Packages:** the image's lock file and the image's install command. Kaggle has Python 3.13, so Python 3.12 is installed in a folder of its own. Kaggle's packages are neither used nor changed.
- **One GPU:** Kaggle assigns two T4s. The worker refuses to run when it sees two, and that check stays. Its processes get `CUDA_VISIBLE_DEVICES` with one UUID and an `nvidia-smi` that is asked about that GPU only, as a container would show it. **This imitates a container's view; it is not isolation.**
- **Differences from AWS:** another driver, no container limits on memory and CPU, a published Python 3.12.16 build instead of the image's own.

## Check the result

Put the ZIP in a folder such as `cuda fixture output/`; Git ignores it.

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.cuda_fixture_evidence "cuda fixture output/NAME.zip"
```

| Verdict | Meaning |
|---|---|
| `passed` | All 23 checks hold. The resumed run ended with exactly the same adapter, losses and random state as the uninterrupted one |
| `passed_not_exact` | All other checks hold, but this GPU did not even repeat an identical run exactly. Equality after a resume then cannot be decided; the differences are reported, without a tolerance |
| `failed` | Anything else, also incomplete evidence |

**Exact or not?** The earlier Qwen run on Kaggle was not equal bit by bit. It had no repeated run, so it stayed open whether the GPU or the resume caused that. The `repeat` stage answers it here. If the GPU repeats itself and the resumed run differs, the check **fails**.

**Needed for a pass:**

| Your question | Evidence |
|---|---|
| Real T4 | Device name, capability 7.5, one visible GPU, UUID among those assigned |
| FP16 stable | No overflow: the scaler counted 12 good updates in a row and kept its scale |
| Finite loss and gradients | Every loss; every gradient, also inside the FP16 part |
| Optimizer, adapter, frozen weights | 12 updates per parameter; the adapter files differ after every step; the hashes of all frozen weights are the same before and after |
| Checkpoints, resume | Each checkpoint checked by hash; the resumed run names the killed run's checkpoint as its origin; same data order and learning rates |
| Memory | At most the 4 GiB that the job reserves |
| Speed | Reported, not judged. For so small a model it says nothing about real training |
| Packages | Exactly the 69 locked versions, no more |

**Two hints for AWS, not part of the verdict:** whether our agent understands this `nvidia-smi`, and the longest silence of the worker. The agent stops a worker that is silent for 5 seconds.

**Never opened offline:** the pickled `state.pt` files. The notebook reads them with PyTorch's restricted loader; the validator only compares their hashes.

## If it fails

| Seen | Then |
|---|---|
| No T4 | Choose GPU T4 x2; the session starts again |
| Unsupported machine | Nothing was downloaded. Export, stop, send the archive for review |
| Package installation fails | Export. **It would probably have failed on AWS as well** |
| FP16 overflow, or a gradient that is not finite | Export. It is a result: do not change the limits; repair before AWS |

**Tested before the run:** all stages except the installation on the CPU with invented GPUs, 12 kinds of changed evidence, and the notebook cells in a Linux container up to the refusal of the wrong machine. The installation, Kaggle and a real GPU followed in the run itself: it took 3 min 18 s instead of the estimated 10 to 12.

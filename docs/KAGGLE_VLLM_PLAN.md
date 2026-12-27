# Kaggle runbook: vLLM base versus adapter

**Status (2026-12-27): done. The user ran v2 and the result is complete.** Export came 40 minutes after the start, with 50 of 90 minutes left. This runbook is kept as history; do not run it again without approval. v1 ran on Kaggle and gave valid partial evidence; see `VLLM_KAGGLE_EVIDENCE.md`. What changed and why: decision 0031. Metric definitions: `INFERENCE_BENCHMARK.md`.

## Files

| File | Bytes | SHA-256 |
|---|---:|---|
| `artifacts/vllm-benchmark-source-v2.bin` (**new upload**) | 212,081 | `2e457c3ec3b2b21e1821b52696bc3266d27c4c02677cdffb461f6475405be8b2` |
| `artifacts/vllm-lora-adapter-v4-step8.bin` (**private weights**, unchanged, already uploaded) | 2,176,940 | `2f11d5ce5b7e6ed001a130b210cc354ba7545f3cb8b376313755e7d9fc147584` |
| `notebooks/vllm_lora_benchmark_kaggle_v2.ipynb` | 14,417 | `d44c9a3b8681bea3301d7b19ae2383f6cf3b617cdfec6f0ccf8b0212d503d2a5` |

- **The existing private Dataset can be reused** as a new version that adds the v2 source file. The version already uploaded is not enough on its own. The old v1 source file may stay.
- The v1 source package and notebook are kept unchanged (source `3fadb2de297b073355ea47a285360fe1c4ac560057052cefc85f2c9946bc7775`).
- Builds are reproducible. Check: `PYTHONPATH=backend:ml .venv/bin/python scripts/package_vllm_benchmark.py --check`.
- Any change to a packaged source file changes the source hash, and the notebook must be rebuilt with it (`--replace`).
- `artifacts/` is ignored by Git. The notebook, generator, lock and validators can be published.

## Compatibility of vLLM 0.23.0

**Confirmed by the v1 run:** the image matched every row below (glibc 2.39, torchvision 0.26.0, torchaudio 2.11.0, Triton 3.6.0), the locked environment installed without a conflict, and our q/v-only adapter loaded and changed the outputs. This does not need to be investigated again unless Kaggle changes its image; the notebook still checks it. The table is the review from before the run.

| Requirement | vLLM 0.23.0 | Kaggle image seen in v4 | Result |
|---|---|---|---|
| Python | 3.10–3.14 in metadata, 3.10–3.13 in the docs | 3.13.16 | Fits |
| Torch | Exactly 2.11.0 | 2.11.0+cu130 | Fits, so the preinstalled build is kept |
| CUDA | Default wheel targets **13.0** (`VLLM_MAIN_CUDA_VERSION`; its test lock uses cu130). The docs text naming 12.9 is outdated | 13.0, driver 580.178.04 | Fits |
| glibc | Wheel needs 2.28; one locked dependency needs 2.34 | Not recorded | Checked before download |
| `torchvision` 0.26.0, `torchaudio` 2.11.0, `triton` 3.6.0 | Exact versions | Not recorded | Checked before download |
| Compute capability | FlashInfer 7.5, FlashAttention 8.0, Triton any | T4 is 7.5 | Triton is set explicitly |
| Precision | bfloat16 needs 8.0 | — | FP16 (`--dtype half`) |
| LoRA on q/v only | Allowed by the source, not stated in the docs | — | Proven only by the adapter check |
| Streaming usage | `stream_options.include_usage` | — | Pilot stops if usage is missing |

**Found during the review**
- vLLM 0.23.0 runs `int()` on `CUDA_VISIBLE_DEVICES`. The GPU UUID used in v4 would crash it. The server gets the PCI-ordered index; the runtime stage confirms that this index is the selected UUID.
- FlashInfer would be chosen automatically on a T4 and compile kernels during startup. Triton attention is named explicitly and the FlashInfer sampler is off.
- vLLM reports usage statistics to an outside server by default. This is disabled.

**Environment:** a separate environment sees the preinstalled Torch and CUDA packages and adds 170 locked wheels (about 1.4 GiB), each pinned to one SHA-256. The preinstalled packages are not changed. The lock was resolved from PyPI metadata, using the versions vLLM itself tests with; all 170 hashes were checked against PyPI. It installed on Kaggle in 152 seconds.

**If a check fails:** stop. Do not change versions in the session. Reviewed alternatives, in order: the same lock plus vLLM's own pinned Torch in a fully isolated environment (about 4 GiB, needs approval), then another 0.2x release that pins Torch 2.11.0.

## Time and session cap

Estimates use the measured v1 times. v1 took 36 minutes from session start to export.

| Phase | v1 measured (min) | v2 estimate (min) | Limit (min) |
|---|---:|---:|---:|
| Session start to first stage | 2.5 | 2.5 | |
| Packages, GPU, environment | 2.6 | 3–10 | 27 |
| Runtime check, client overhead | 1.1 | 1 | 11 |
| Model download and hashes | 0.5 | 0.5–4 | 15 |
| First server start | 3.0 | 3 | 15 |
| Adapter check, two pilots, freeze | 0.5 | 1.5 | 14 |
| 18 cells | 21.5 | **26** | 6.3 per cell |
| Stop, second server, 3 reference cells | 4.0 | 4 | 38 |
| Export | 0.1 | 0.1 | 15 minutes always kept free |
| Download and manual shutdown | not recorded | 2–5 | |
| **Total** | **36** (to export) | **44–58** | |

**Recommended cap: 90 minutes** (1.5 hours), instead of 150. Every stage refuses to start unless its limit plus 15 minutes remain.

**Does 90 minutes hold under these rules?** Checked by running v1's stage times, with the longer adapter cells, through the real limits:

| Case | Result |
|---|---|
| v1 pace | Export at about minute 42 |
| Up to about 21 minutes of delay before the cells | Still complete |
| All cells 30% slower | Still complete at about minute 50 |
| Adapter more than about 35% slower than in v1 | `freeze` stops before the cells, because the slowest cell would pass 80% of its limit |
| Model download, or either server start, takes its full limit | Still complete |
| Installation takes its full 25 minutes | The second server is refused, so the result is partial |
| Every stage takes its full limit (234 minutes) | Does not fit. 90 minutes is not a worst-case guarantee |

**Known gap:** `freeze` checks that the 18 cells fit, but not the second server after them, which must start by minute 60. If `freeze` finishes between about minutes 33 and 40, all 18 cells can complete and the archive is still `partial`. No evidence is damaged, so the package was not changed. Use this rule in step 7 instead:

| Minutes left when `freeze` starts | Do |
|---|---|
| 65 or more | Continue (v1 pace: about 79) |
| 57–64 | Probably completes; continuing risks a partial archive |
| Under 57 | Do not start the cells. Export and stop |

`freeze` itself stops if a cell is predicted to need more than 80% of its 300-second limit, or if the matrix does not fit.

**Keep T4 x2 with one selected GPU.** The v1 run gives no reason to change it, and the same GPU type keeps the runs comparable in kind.

**Confirm in the account before starting:** remaining weekly GPU hours, and that the v1 session is stopped.

## Before the GPU session

0. Check in Kaggle that no session is active and that enough weekly GPU hours remain.
1. Add `vllm-benchmark-source-v2.bin` to the existing **private** Dataset as a new version and keep the adapter file. Do not upload ZIP files: Kaggle unpacks them.
2. Import the **v2** notebook, attach the **new Dataset version**, keep both private, and turn Internet on.
3. **Optional: CPU check first.** v1 already showed that the environment works; repeat this only if Kaggle's image has changed. Accelerator *None*, `MODE = "cpu"`, `APPROVE_DOWNLOADS = True`, `SESSION_STARTED_UTC` set. Run the cells through **4. Client overhead**. This tests packages, the image, the environment and the client without GPU time. Then stop the session. The GPU session has to install again.

## GPU session, cell by cell

| Cell | What it does | Continue only if |
|---|---|---|
| Settings | Set `MODE = "gpu"`, `APPROVE_DOWNLOADS = True` and the real session start. Leave `SESSION_MINUTES = 90`. Verifies both packages before creating folders | "Verified packages" |
| 1 | Checks the adapter, records all GPUs, selects one T4 | Both stages complete |
| 2 | Builds the environment | Complete |
| 3 | Versions, one visible GPU, FP16 kernel | Complete |
| 4 | Client overhead | Complete; a warning is acceptable, each cell is judged by its own client CPU use |
| 5 | Model at the pinned revision, file hashes, prompt token counts | Complete |
| 6 | LoRA-enabled server; adapter check | `adapter-check: complete` |
| 7 | Base pilot, adapter pilot, frozen SLOs, time check per cell | `freeze: complete` **and** at least 65 minutes were left when it started. If it stops, export and do not start the cells |
| 8 | 18 cells | All complete, no `PROBLEMS` |
| 9 | Stops the server | Complete |
| 10 | Server without LoRA, 3 reference cells, stop | Complete |
| 11 | Export | `"status": "complete"` |
| 12 | **Download, then stop the session by hand** | No active session is listed |

**If something stops:** the evidence is kept. Run cell 11 to export it as `partial`. To repeat a stage, put its name in `RETRY` and run the settings cell and that stage again; the old evidence moves to `attempts/`. If the first server dies during the matrix, export and stop: cells from two server starts are not mixed.

## Result archive

`/kaggle/working/tensorramp-vllm-benchmark-v2-<UTC>-<complete|partial>.zip`, expected about 3–10 MB. It holds no weights.

| Content | Where |
|---|---|
| Per-file sizes and SHA-256, status, evidence class | `archive-manifest.json` |
| Recomputed status, problems, warnings, phase times and all metrics | `evaluation.json` |
| Session and package hashes; source file hashes | `session.json`, `SOURCE_MANIFEST.json` |
| Hardware, runtime, model and adapter hashes, prompt token counts | `stages/{inputs,hardware,runtime,model}/` |
| Reports with every request, including failed ones | `stages/{adapter-check,pilot,pilot-adapter,cell-*,base-only-*}/` |
| Frozen SLOs, order and workload hashes | `stages/freeze/plan.json` |
| Startup and shutdown observations | `stages/{serve,stop}-*/` |
| Server log, GPU and server telemetry | `servers/*/` |
| Failed attempts | `attempts/` |

Validate offline, without a GPU or weights:

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.inference_archive <archive.zip>
```

It checks every hash, recomputes all summaries and the status from the raw records, and compares identity, provenance, workloads, plan order and token counts with the pinned values. It proves consistency, not who produced the evidence.

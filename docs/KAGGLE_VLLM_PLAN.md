# Kaggle runbook: vLLM base versus adapter

**Status (2026-12-26): prepared and tested locally only. Not approved to run.** No vLLM server, GPU or model has been used with this code. Metric definitions are in `INFERENCE_BENCHMARK.md`; decisions are in 0029 and 0030.

## Files

| File | Bytes | SHA-256 |
|---|---:|---|
| `artifacts/vllm-benchmark-source-v1.bin` (upload) | 208,508 | `3fadb2de297b073355ea47a285360fe1c4ac560057052cefc85f2c9946bc7775` |
| `artifacts/vllm-lora-adapter-v4-step8.bin` (upload, **private weights**) | 2,176,940 | `2f11d5ce5b7e6ed001a130b210cc354ba7545f3cb8b376313755e7d9fc147584` |
| `notebooks/vllm_lora_benchmark_kaggle_v1.ipynb` | 14,193 | `2de668a528be66ddeab233d73fa62fa8e8b21dc83aa7eff6137a0ed793defd68` |

- Builds are reproducible. Check: `PYTHONPATH=backend:ml .venv/bin/python scripts/package_vllm_benchmark.py --check`.
- Any change to a packaged source file changes the source hash, and the notebook must be rebuilt with it (`--replace`).
- `artifacts/` is ignored by Git. The notebook, generator, lock and validators can be published.

## Compatibility of vLLM 0.23.0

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

**Environment:** a separate environment sees the preinstalled Torch and CUDA packages and adds 170 locked wheels (about 1.4 GiB), each pinned to one SHA-256. The preinstalled packages are not changed. The lock was resolved from PyPI metadata, using the versions vLLM itself tests with; all 170 hashes were checked against PyPI. **It has never been installed.**

**If a check fails:** stop. Do not change versions in the session. Reviewed alternatives, in order: the same lock plus vLLM's own pinned Torch in a fully isolated environment (about 4 GiB, needs approval), then another 0.2x release that pins Torch 2.11.0.

## Time and session cap

These are planning estimates. Only the limits and the 36-minute load bound are enforced.

| Phase | Estimate (min) | Limit (min) |
|---|---:|---:|
| Packages, GPU inventory | 1 | 2 |
| Environment (1.4 GiB download and unpacking) | 3–10 | 25 |
| Runtime check | 1–2 | 7 |
| Client overhead | 1 | 4 |
| Model download, hashes, token counts | 1–4 | 15 |
| First server start (load, compile, graph capture) | 2–6 | 15 |
| Adapter check, pilot, freeze | 2–4 | 11 |
| 18 cells | 15–36 | 36 of load, plus start and end of each cell |
| Stop, second server, 3 reference cells | 5–12 | 29 |
| Export and private download | 3–5 | 15 minutes always kept free |
| Manual shutdown | 1–2 | |
| **Total** | **35–83** | |

**Recommended cap: 150 minutes** (2.5 GPU hours). It covers the high estimate plus about an hour for slow downloads or one repeated stage. The earlier 45-minute cap would not fit. Every stage refuses to start unless its limit plus 15 minutes remain, and `freeze` stops if the pilot shows that the matrix will not fit.

**Confirm in the account before starting:** remaining weekly GPU hours, the maximum session length, and whether T4 x2 is charged differently from one GPU. None of these were checked.

## Before the GPU session

1. Create a **private** Kaggle Dataset with only the two `.bin` files. Do not upload ZIP files: Kaggle unpacks them.
2. Import the notebook, attach the Dataset, keep both private, and turn Internet on.
3. **Recommended: CPU check first.** Accelerator *None*, `MODE = "cpu"`, `APPROVE_DOWNLOADS = True`, `SESSION_STARTED_UTC` set. Run the cells through **4. Client overhead**. This tests packages, the image, the environment and the client without GPU time. Then stop the session. The GPU session has to install again.

## GPU session, cell by cell

| Cell | What it does | Continue only if |
|---|---|---|
| Settings | Set `MODE = "gpu"`, `APPROVE_DOWNLOADS = True` and the real session start. Verifies both packages before creating folders | "Verified packages" |
| 1 | Checks the adapter, records all GPUs, selects one T4 | Both stages complete |
| 2 | Builds the environment | Complete |
| 3 | Versions, one visible GPU, FP16 kernel | Complete |
| 4 | Client overhead | Complete; a warning is acceptable, each cell is judged by its own client CPU use |
| 5 | Model at the pinned revision, file hashes, prompt token counts | Complete |
| 6 | LoRA-enabled server; adapter check | `adapter-check: complete` |
| 7 | Pilot, frozen SLOs, time estimate | Complete |
| 8 | 18 cells | All complete, no `PROBLEMS` |
| 9 | Stops the server | Complete |
| 10 | Server without LoRA, 3 reference cells, stop | Complete |
| 11 | Export | `"status": "complete"` |
| 12 | **Download, then stop the session by hand** | No active session is listed |

**If something stops:** the evidence is kept. Run cell 11 to export it as `partial`. To repeat a stage, put its name in `RETRY` and run the settings cell and that stage again; the old evidence moves to `attempts/`. If the first server dies during the matrix, export and stop: cells from two server starts are not mixed.

## Result archive

`/kaggle/working/tensorramp-vllm-benchmark-v1-<UTC>-<complete|partial>.zip`, expected about 3–10 MB. It holds no weights.

| Content | Where |
|---|---|
| Per-file sizes and SHA-256, status, evidence class | `archive-manifest.json` |
| Recomputed status, problems, warnings, phase times and all metrics | `evaluation.json` |
| Session and package hashes; source file hashes | `session.json`, `SOURCE_MANIFEST.json` |
| Hardware, runtime, model and adapter hashes, prompt token counts | `stages/{inputs,hardware,runtime,model}/` |
| Reports with every request, including failed ones | `stages/{adapter-check,pilot,cell-*,base-only-*}/` |
| Frozen SLOs, order and workload hashes | `stages/freeze/plan.json` |
| Startup and shutdown observations | `stages/{serve,stop}-*/` |
| Server log, GPU and server telemetry | `servers/*/` |
| Failed attempts | `attempts/` |

Validate offline, without a GPU or weights:

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.inference_archive <archive.zip>
```

It checks every hash, recomputes all summaries and the status from the raw records, and compares identity, provenance, workloads, plan order and token counts with the pinned values. It proves consistency, not who produced the evidence.

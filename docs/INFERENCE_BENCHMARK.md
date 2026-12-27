# Inference benchmark client

**Status (2026-12-27): the real vLLM comparison is complete** (run v2). Results: `VLLM_KAGGLE_EVIDENCE.md`. The results shown in this file are synthetic.

## Register and read a result

```sh
# Uses TENSORRAMP_DATABASE_URL. Repeating it changes nothing.
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp.inference_import_cli <archive.zip>
```

A valid partial archive additionally needs `--allow-partial`. Rules: decision 0032.

| Route (GET, local API) | Returns |
|---|---|
| `/inference/benchmarks?completeness=&evidence_class=&limit=` | History, newest first |
| `/inference/benchmarks/{id}` | Identity, hashes, hardware, runtime, serving settings, SLOs |
| `/inference/benchmarks/{id}/cells?server=&target=&concurrency=` | Every repeat with its metrics |
| `/inference/benchmarks/{id}/comparison` | Levels and base-versus-adapter ratios; 409 for partial evidence |
| `/inference/benchmarks/{id}/artifacts` | Names and hashes of the archive, raw reports and adapter |

## Run it

```sh
PYTHONPATH=backend:ml .venv/bin/python scripts/benchmark_inference.py --fake \
  --concurrency 4 --output .local/inference-benchmark/example.json
```

`--requests`, `--warmup` and `--concurrency` override the workload file and change its recorded hash; `prompt_set_sha256` stays the same, so runs at different concurrency can be matched. The output is never overwritten. The exit code is 0 only if the run completed with no failed measured request.

| File | Purpose |
|---|---|
| `configs/inference-synthetic-v1.json` | Fixed workload: 6 prompts, 8 warmup and 200 measured requests, concurrency 4 |
| `ml/tensorramp_ml/inference_spec.py` | Workload, record and report contracts; aggregation; `validate_report` |
| `ml/tensorramp_ml/inference_benchmark.py` | Stream parser, HTTP client, runner |
| `ml/tensorramp_ml/inference_fake_server.py` | Scripted `/v1/models` and `/v1/chat/completions`; runs no model |
| `ml/tensorramp_ml/inference_matrix.py` | Base-versus-adapter prompts, cells, frozen plan and checks |
| `ml/tensorramp_ml/inference_adapter.py` | Adapter export and verification |
| `ml/tensorramp_ml/inference_gpu_sampler.py` | GPU and vLLM metrics sampling to separate files |
| `ml/tensorramp_ml/inference_kaggle.py` | Stages of the Kaggle experiment |
| `ml/tensorramp_ml/inference_analysis.py` | Derived metrics and comparisons |
| `ml/tensorramp_ml/inference_archive.py` | Pinned identity, result archive, offline validation |
| `scripts/package_vllm_benchmark.py` | Builds the two packages and the notebook |
| `scripts/inference_matrix.py` | Pilot, freeze, cell and adapter-check steps |
| `scripts/inference_overhead.py` | Client overhead check with a separate server process |

## What is measured

| Metric | Definition | Status |
|---|---|---|
| Request latency | Before connecting, to the read that completed `[DONE]` | Measured |
| TTFT | Before connecting, to the first read completing non-empty content | Measured |
| Inter-chunk gap | Between successive reads that completed content; coalesced events share one arrival | Measured; **not** inter-token latency |
| Output tokens | Server's final `usage.completion_tokens` | Only if the server reports a valid count |
| TPOT | (last − first content arrival) / (`completion_tokens` − 1) | Only with valid usage, ≥2 tokens and ≥2 arrivals |
| Request throughput | Successes / measured window | Measured |
| Output-token throughput | Reported tokens of successes / window | Only if every success has a count |
| Goodput | Successes meeting every declared SLO, per second and as a fraction of started requests | Only if an SLO is declared and evaluable |
| Client CPU time | User + system time of the client process in the measured phase; marked when it includes an in-process fake server | Measured |
| Inter-token latency, server queue time, GPU memory, KV/prefix cache | — | Unavailable in the report |

- The **window** runs from the first measured start to the last measured end and includes failed requests.
- **Distributions** cover successful measured requests, so timeouts are missing from them. Read them together with the failure counts.
- **Percentiles** use nearest rank and need two expected samples beyond the percentile: p50 ≥ 4, p95 ≥ 40, p99 ≥ 200. This is a reporting floor, not a precision claim.
- **Success** requires HTTP 200, a valid event stream, `finish_reason` `stop` or `length`, non-empty content and `[DONE]`.
- **Failure classes:** `connection_error`, `http_error`, `timeout`, `cancelled`, `malformed_stream`, `interrupted_stream`, `server_error`, `empty_output`, `unapproved_endpoint`. Server error text is not stored.
- **Warmup** finishes before measurement starts. Its records are kept but excluded from the summary.

## Limits of the synthetic evidence

Self-check on 2026-12-25 (Apple M5, in-process fake server scripted for a 10 ms first delay and 2 ms gaps; 200 requests per run, one run per level, no failures):

| Concurrency | Peak in flight | TTFT p50 / p99 ms | Latency p50 / p99 ms | TPOT p50 ms | Requests/s |
|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 14.86 / 15.72 | 53.08 / 53.90 | 2.54 | 18.81 |
| 4 | 4 | 14.30 / 16.64 | 52.86 / 56.29 | 2.57 | 74.54 |
| 16 | 16 | 13.81 / 17.42 | 53.07 / 57.74 | 2.59 | 288.72 |

**These are not serving results.** They show that the client held the requested concurrency and that its latency barely grew up to 16 in this setup. The excess over the scripted delays combines sleep overshoot, connection setup and client/server overhead, which were not separated.

- Fake timings come from scripted sleeps plus macOS scheduling. They say nothing about serving speed.
- Load is closed loop: when the server slows, fewer requests are offered.
- TTFT includes connection setup and any server queueing; the client cannot separate them.
- TPOT is biased low if the first chunk carries several tokens.
- Wire compatibility with a real vLLM 0.23.0 server was confirmed later by the Kaggle run.

See decisions 0028 and 0029 for how synthetic and real-server evidence are kept apart.

## Client overhead

`scripts/inference_overhead.py` runs the fake server in its own process, streams 128 chunks per request (20 ms first delay, 4 ms gaps) and reports client CPU. Mac result, 2026-12-26, one run per level, no failures:

| Concurrency | Requests | TTFT p50 / p95 ms | Latency p50 ms | Client cores | Client CPU ms/request |
|---:|---:|---:|---:|---:|---:|
| 1 | 40 | 29.2 / 29.9 | 663 | 0.02 | 13.2 |
| 4 | 100 | 26.8 / 31.0 | 657 | 0.07 | 11.5 |
| 16 | 160 | 28.8 / 38.2 | 658 | 0.30 | 12.4 |
| 32 | 160 | 32.0 / 44.1 | 668 | 0.60 | 12.6 |

- Median latency barely changes with concurrency, but TTFT p95 rises by about 8 ms at 16 and 14 ms at 32. Do not read differences of that size as server effects.
- The scripted minimum is 528 ms. The rest combines sleep overshoot in the server, transport and client time, which were not separated.
- The client is one Python process, so one core is its ceiling. The command fails above 0.5 mean cores at the planned levels (up to 16). An earlier run applied that limit to 32 as well and failed at 0.52.
- Kaggle's CPUs are different. The notebook runs the same command there. A failure is a warning, because each real cell is judged by its own client CPU use.

## Base versus adapter on vLLM (v1 partial; v2 complete)

**Question:** how do TTFT, TPOT, latency and throughput differ between the base model and our LoRA adapter as concurrency grows, on one T4?

| Item | Setting |
|---|---|
| Server | One **vLLM 0.23.0** process serving both targets; the request's model name selects base or `tensorramp-lora-v4` |
| Arguments | `inference_matrix.server_arguments()`: FP16, 2048-token context, 0.80 memory fraction, prefix caching off, Triton attention, LoRA rank limit 8, `--generation-config vllm` |
| Prompts | Training system message and layout, generated documents, distinct within a cell, identical for both targets |
| Prompt length | Aimed at 512 tokens from character counts. The model stage counts them with the pinned tokenizer and stops outside 384–640; reports must match those counts |
| Output | 128 tokens with `ignore_eos`, temperature 0 |
| Cells | 2 targets × concurrency 1/4/16 × 3 repeats = 18, in one seeded shuffled order |
| Samples | 16 warmup per cell; 200 measured at concurrency 4 and 16, 40 at concurrency 1 (no p99) |
| Time bound | v2: 300 seconds per cell, warmup included; about 26 minutes expected for the 18 cells. v1 used 120 seconds, which cut off the adapter at concurrency 1 and 4 |
| Pilots | One per target at concurrency 4. The base pilot sets the SLOs. The adapter pilot (new in v2) only predicts cell times |
| SLOs | Twice the pilot's p95, frozen in a plan file with the pilot's hash |

**Limits**
- `ignore_eos` output runs past the natural end. It is for timing only, not quality.
- Base requests go through a LoRA-enabled server. Three reference cells on a server without LoRA show the difference; they have one repetition each.
- Load is closed loop. One session on one T4 is not a stable performance estimate.
- `--generation-config vllm` ignores the model repository's sampling defaults, so vLLM text may differ from v4 for that reason too.

### How to run it

The notebook runs every step in order; see `KAGGLE_VLLM_PLAN.md`. `scripts/inference_matrix.py` still offers the single steps and, without `--manual-gpu`, a synthetic rehearsal.

### Metrics added for this experiment

Computed from the raw records and telemetry by `inference_analysis.py`. Reports keep their format.

| Metric | Definition |
|---|---|
| p90 | Same rule as the other percentiles; needs 20 samples |
| Input and total tokens/s | Server-reported prompt tokens, and prompt plus output tokens, of successful requests per second of the window |
| SLO attainment | Requests meeting every SLO / started requests |
| Failure and timeout rate | Per started request |
| Sustained concurrency | Highest tested level where all repeats had no failure and at least 95% attainment |
| Degradation | Median TTFT, TPOT and latency at a level relative to concurrency 1 |
| Adapter relative to base | Ratio of medians per level, and whether the ranges of the repeats overlap |
| GPU memory and utilization | `nvidia-smi` once a second within the measured window. Utilization is the share of time a kernel ran |
| KV-cache use, running and waiting requests, preemptions | vLLM `/metrics` once a second; null if not exposed |
| Startup | Time to ready, plus vLLM's own log figures for loading, KV cache and compilation; null if a line is missing |
| Cost of LoRA support | Startup and memory differences against a second server without LoRA, and base-model speed on both |

**Not available:** inter-token latency (chunks are not tokens), server queue time, adapter load time, and any maximum GPU capacity. Goodput is reported per concurrency level because the load is closed loop.

### Adapter

The v4 uninterrupted LoRA step-8 checkpoint passed its full bundle validation. `state.pt` was hashed but never deserialized. Export: `.local/adapters/tensorramp-lora-v4/` (ignored by Git) with a hash manifest.

| File | Bytes | SHA-256 |
|---|---:|---|
| `adapter_model.safetensors` | 2,175,168 | `02befcabd1466512e15f3f9a17e62c6d3b36bb62edde59984646dc50dae49528` |
| `adapter_config.json` | 819 | `5476f771f2b1f78ebbc9dcf2a8233703225a72889b77cec252893baa6958f895` |

**Loaded and active in vLLM 0.23.0 on a T4** (Kaggle v1: 8 of 8 outputs changed). The table is the review from before that run.

| Check | Adapter | vLLM 0.23.0 | Source |
|---|---|---|---|
| Model | Qwen2.5-0.5B-Instruct, pinned revision | `Qwen2ForCausalLM` listed with LoRA support | Docs |
| Selection | — | Adapter is chosen by the request's `model` | Docs |
| Rank | 8 | 8 is an allowed `max_lora_rank` | Source |
| Tensor names | 96 names, `base_model.model.model.layers.N.self_attn.{q,v}_proj.lora_{A,B}.weight` | Same prefix and suffix are parsed | Source |
| Target modules | `q_proj`, `v_proj` only | Merged into `qkv_proj`; a missing `k_proj` is allowed | Source only |
| Features | No bias, DoRA or extra saved modules | Those three are rejected | Source |

**The docs do not confirm:** a q/v-only adapter on Qwen2, the exact tensor names, FP32 adapter weights on an FP16 server, or this adapter's correctness on a T4. The adapter check covers whether it has an effect.

**Why 0.23.0:** it needs exactly Torch 2.11.0, which Kaggle's image had in v4, and its default wheel targets CUDA 13.0, as that image does. The full compatibility review is in `KAGGLE_VLLM_PLAN.md`. Sources: [installation](https://github.com/vllm-project/vllm/blob/v0.23.0/docs/getting_started/installation/gpu.md), [LoRA](https://github.com/vllm-project/vllm/blob/v0.23.0/docs/features/lora.md), [PyPI](https://pypi.org/project/vllm/0.23.0/).

### Is the adapter applied?

`adapter-check` sends 8 fixed prompts to base, adapter and base again: greedy, up to 64 tokens, natural stop. It passes if base reproduces at least 4 outputs and the adapter changes more than half of those.

**Optional comparison with v4:** all 24 saved held-out outputs differed between baseline and step 8. If the dataset download is approved, regenerate those 24 through vLLM and check that adapter outputs are closer in text to the saved step-8 outputs than to the saved baseline. Treat it as supporting evidence. Exact equality is not expected across engines, and this comparison is not implemented.

### GPU memory

`python -m tensorramp_ml.inference_gpu_sampler --gpu-uuid <UUID> --output <file>` runs `nvidia-smi` every second and writes timestamped lines. Failed samples are recorded as errors, never as values. **vLLM preallocates memory, so used memory mostly shows the 0.80 setting, not what the workload needs.** It also records utilization, and with `--metrics-port` it samples vLLM's `/metrics` instead. Both samplers worked on Kaggle.

### Where it can run

| Option | Fit | Unverified or blocking |
|---|---|---|
| **Kaggle, client and server in one notebook** (recommended) | Traffic stays on loopback, so no inbound networking is needed. T4 x2 sessions, subprocesses and downloads already worked in v4. | vLLM 0.23.0 worked on this image in v1. Client and server also share the VM's CPUs. |
| Colab, same layout | Same loopback design should apply. | GPU type is not guaranteed. The [FAQ](https://research.google.com/colaboratory/faq.html) bars web services unrelated to interactive Colab compute, remote proxies, and (on free runtimes) SSH and distributed workers. A loopback-only server inside a notebook is not named, so confirm it is acceptable first. |
| Mac client, notebook server | Not proposed. | Needs a public tunnel to an unauthenticated server and would measure the internet path. |
| Persistent worker or AWS | Needed for a client on a separate machine, long or repeated runs, stable hardware across sessions, restart tests and any managed worker. | Separate approval, quota, cost and shutdown plan. Managed CUDA prerequisites are still unmet. |

vLLM's documentation lists compute capability 7.0 or higher and names the T4; its [v0.16 page](https://docs.vllm.ai/en/v0.16.0/getting_started/installation/gpu/) lists Python 3.10–3.13. The 0.23.0 docs list 7.5 or higher, which the T4 meets.

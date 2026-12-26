# Inference benchmark client

**Scope (2026-12-25): synthetic only.** The client, workload format, measurement logic and a fake streaming endpoint run on the Mac. No vLLM server, CUDA device or language model has been benchmarked with it.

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
| Inter-token latency, server queue time, GPU memory, KV/prefix cache | — | Unavailable |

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
- Wire compatibility was tested against a script written from the documented format, not against a real vLLM server.

See decision 0028 for the approval gate that blocks real servers.

## Proposed GPU experiment (not approved, not run)

**Question:** how do TTFT, TPOT, latency and throughput of the existing 0.5B model change with concurrency on one T4?

| Item | Proposal |
|---|---|
| Model | `Qwen/Qwen2.5-0.5B-Instruct`, revision `7ae557604adf67be50417f59c2c2f167def9a775`, base weights, FP16 |
| Server | One pinned vLLM version, one visible T4, `--dtype half --max-model-len 2048 --gpu-memory-utilization 0.80`, prefix caching off, bound to `127.0.0.1` |
| Prompts | Two sets, about 128 and 512 prompt tokens, checked with the pinned tokenizer; prompts distinct within a cell |
| Output | `max_tokens` 128 with `ignore_eos`, temperature 0, so every request generates the same length |
| Concurrency | 1, 4, 16 |
| Repeats | 3 per cell, in shuffled order: 2 prompt sets × 3 levels × 3 = 18 cells |
| Samples | 16 warmup per cell; 200 measured at concurrency 4 and 16 (p99 reportable), 40 at concurrency 1 (p95 reportable) |
| Time bound | `max_run_seconds` 120 per cell, so at most 36 minutes of load; a cell that hits it is reported as incomplete |
| Tokens | Server usage, cross-checked: completion must equal 128, prompt count must match the tokenizer |
| GPU memory | `nvidia-smi` used memory sampled every second into a separate file, plus vLLM's KV-cache metric. vLLM preallocates, so device memory mostly shows the 0.80 setting, not need |
| Reported apart | Model load time, first request after load, failures, client CPU use |
| SLOs | Chosen from a separate pilot cell before the measured cells, then frozen |

**First check:** one smoke request must return a usage object. The client sends `stream_options.include_usage`, which the vLLM page reviewed did not describe for chat completions, so support must be confirmed on the pinned version.

**Stop** if vLLM does not install or import, the GPU has under 8 GiB free, the token cross-check fails, or 12 minutes remain. Do not substitute another model or engine.

**Approval needed:** platform, total session cap (120 minutes suggested, as in v4), the pinned vLLM packages and model download, a private upload of the client source, and a $0 cost cap. **Code needed first:** a reviewed non-synthetic evidence class with server provenance, distinct-prompt workload files, and a memory sampler.

### Where it can run

| Option | Fit | Unverified or blocking |
|---|---|---|
| **Kaggle, client and server in one notebook** (recommended) | Traffic stays on loopback, so no inbound networking is needed. T4 x2 sessions, subprocesses and downloads already worked in v4. | vLLM on this image is untested. v4 recorded Python 3.13 and Torch 2.11/CUDA 13.0, and vLLM pins its own Torch, so it needs an isolated environment. Client and server also share the VM's CPUs. |
| Colab, same layout | Same loopback design should apply. | GPU type is not guaranteed. The [FAQ](https://research.google.com/colaboratory/faq.html) bars web services unrelated to interactive Colab compute, remote proxies, and (on free runtimes) SSH and distributed workers. A loopback-only server inside a notebook is not named, so confirm it is acceptable first. |
| Mac client, notebook server | Not proposed. | Needs a public tunnel to an unauthenticated server and would measure the internet path. |
| Persistent worker or AWS | Needed for a client on a separate machine, long or repeated runs, stable hardware across sessions, restart tests and any managed worker. | Separate approval, quota, cost and shutdown plan. Managed CUDA prerequisites are still unmet. |

vLLM's documentation lists compute capability 7.0 or higher and names the T4; its [v0.16 page](https://docs.vllm.ai/en/v0.16.0/getting_started/installation/gpu/) lists Python 3.10–3.13. Recheck the page for the exact version that gets pinned.

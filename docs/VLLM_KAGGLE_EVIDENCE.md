# Kaggle vLLM evidence

Two separate manual runs. Their cells are never combined.

| Run | Validator result | Use |
|---|---|---|
| **v2**, 2026-12-26 22:44 UTC | **Complete:** 18 of 18 matrix cells, 3 of 3 reference cells | The matched base-versus-adapter comparison |
| v1, 2026-12-26 | Partial: 12 of 18 cells | History, and a rough check of repeatability |

# Run v2: complete comparison

**On one Tesla T4, serving our LoRA adapter took 2.6–3.2 times the p95 latency of the base model and gave 31–38% of its throughput**, at concurrency 1, 4 and 16. Real vLLM 0.23.0 served both from one server start. All 2,640 measured requests succeeded.

The evidence class is `manual_gpu`: self-reported and not managed by TensorRamp. The validator proves consistency, not who produced the files.

## Files

Private originals in the Git-ignored folder `vllm output/`, unchanged:

| File | Bytes | SHA-256 |
|---|---:|---|
| `tensorramp-vllm-benchmark-v2-20261226T232400Z-complete.zip` | 3,287,725 | `c07cb1ceefd01dc1bafbfeb69bf1b1894628981d1b06263262c41b99359127e4` |
| `vllm-lora-benchmark-kaggle-v2.ipynb` (executed) | 22,606 | `c37c5da6ba1bf453c008da85d6c7bc507526d891a593f789d5558e0ba84ce674` |

## What was checked

| Check | Result |
|---|---|
| Archive | Every size and hash matches the manifest. The recorded evaluation is reproduced from the raw records |
| Notebook | Prints the same archive hash. Code equals the reviewed notebook except `MODE`, `APPROVE_DOWNLOADS` and `SESSION_STARTED_UTC`. Cells ran once, in order, with no error output and no retry |
| Source package | Session names `2e457c3e…`; its source manifest is identical to the one in our local package |
| Model and adapter | All file hashes match revision `7ae5576…` and the v4 step-8 adapter. vLLM logged the adapter; it changed 8 of 8 outputs, and base reproduced 8 of 8 |
| GPUs | 2 × Tesla T4 assigned (`GPU-bd59ff50…`, `GPU-9ddbc311…`); only the first was visible to Torch and vLLM |
| Runtime | vLLM 0.23.0, Torch 2.11.0+cu130, CUDA 13.0, driver 580.178.04, Python 3.13.16, FP16, Triton attention |
| Plan | SLOs frozen before the first cell from the base pilot: **TTFT 330 ms, latency 1,950 ms, TPOT 14 ms**. Order and workload hashes match |
| Requests | 2,640 measured and 288 warmup requests in the matrix, all successful; every one returned exactly 128 tokens |
| Server identity | All 18 cells, both pilots and the adapter check used server start `lora-1`; the reference cells used `base-1` |
| Shutdown | Both stopped within 1 s, port closed, GPU memory back to 0 MiB |
| Time | Export 40 minutes after the recorded session start |

**Warnings, none affecting a measured window**
- Three failed metrics samples per server: the sampler polls for about 3 s after the server is stopped.
- vLLM logged `EngineDeadError` once per server, in the same second as our stop command.
- vLLM logged that some kernels were compiled at first use. This happened during the adapter check, the adapter pilot's warmup and the first reference cell's warmup.

Not proven: that the Kaggle session was stopped afterwards, and how much quota it used.

## Measurements

**Method:** each cell has 40 measured requests at concurrency 1, or 200 at 4 and 16, after 16 warmup requests. Percentiles are computed per cell from the raw requests. Tables show the **median of three repeats (minimum–maximum)**. Load is closed loop, prompts are 475–479 tokens, output is fixed at 128. "—" means fewer than 200 samples, too few for p99.

### Latency (ms)

| Metric | Base c1 | Adapter c1 | Base c4 | Adapter c4 | Base c16 | Adapter c16 |
|---|---:|---:|---:|---:|---:|---:|
| TTFT p50 | 55 (55–55) | 118 (118–118) | 159 (159–160) | 436 (345–440) | 376 (374–421) | 993 (991–994) |
| TTFT p95 | 57 (57–57) | 121 (119–121) | 164 (163–164) | 445 (414–446) | 530 (528–583) | 1,267 (1,261–1,274) |
| TTFT p99 | — | — | 169 (166–170) | 459 (454–459) | 614 (605–616) | 1,711 (1,704–1,718) |
| TPOT p50 | 6.41 (6.41–6.44) | 21.1 (21.1–21.1) | 6.67 (6.67–6.69) | 21.8 (21.7–22.3) | 11.5 (11.4–11.6) | 30.0 (29.9–30.0) |
| TPOT p95 | 6.52 (6.46–6.54) | 21.2 (21.2–21.2) | 7.28 (7.28–7.30) | 24.1 (23.4–24.1) | 13.8 (13.7–13.8) | 36.0 (36.0–36.1) |
| TPOT p99 | — | — | 7.29 (7.29–7.31) | 24.1 (23.5–24.1) | 13.9 (13.8–13.9) | 36.2 (36.2–36.3) |
| Latency p50 | 870 (869–872) | 2,803 (2,803–2,804) | 1,008 (1,007–1,009) | 3,194 (3,175–3,203) | 1,862 (1,855–1,873) | 4,802 (4,802–4,812) |
| Latency p95 | 884 (874–886) | 2,807 (2,807–2,811) | 1,012 (1,010–1,015) | 3,207 (3,183–3,217) | 1,875 (1,865–1,912) | 4,851 (4,841–4,868) |
| Latency p99 | — | — | 1,018 (1,012–1,020) | 3,221 (3,218–3,229) | 1,946 (1,931–1,950) | 5,422 (5,414–5,436) |
| Inter-chunk p50 | 6.45 | 21.1 | 6.68 | 21.7 | 10.0 | 24.9 |
| Inter-chunk p99 | 13.0 | 42.3 | 13.5 | 43.5 | 69.1 | 274.7 |

Timeouts and failures: 0 in every cell.

### Throughput and SLOs

| Metric | Base c1 | Adapter c1 | Base c4 | Adapter c4 | Base c16 | Adapter c16 |
|---|---:|---:|---:|---:|---:|---:|
| Requests/s | 1.149 | 0.357 | 3.97 | 1.25 | 8.45 (8.41–8.49) | 3.25 (3.25–3.26) |
| Input tokens/s | 547 | 170 | 1,891 | 596 | 4,028 | 1,550 |
| Output tokens/s | 147.1 | 45.7 | 507.8 | 160.2 | 1,082 (1,076–1,087) | 416 (416–417) |
| Total tokens/s | 694 | 216 | 2,398 | 757 | 5,110 | 1,966 |
| Goodput, requests/s | 1.149 | 0 | 3.97 | 0 | 2.87 (2.80–3.11) | 0 |
| SLO attainment | 100% | 0% | 100% | 0% | 34% (33–37) | 0% |

### Adapter relative to base

Ratio of medians. The repeat ranges overlap for none of these.

| Metric | c1 | c4 | c16 |
|---|---:|---:|---:|
| TTFT p95 | 2.13× | 2.71× | 2.39× |
| TPOT p95 | 3.25× | 3.30× | 2.62× |
| Latency p95 | 3.18× | 3.17× | 2.59× |
| Requests/s and output tokens/s | 0.310× | 0.315× | 0.385× |
| Goodput | 0 | 0 | 0 |
| Added time per decoding step (inter-chunk p50) | +14.7 ms | +15.0 ms | +14.9 ms |

### Effect of concurrency

| Relative to concurrency 1 | Base c4 | Base c16 | Adapter c4 | Adapter c16 |
|---|---:|---:|---:|---:|
| Output tokens/s | 3.45× | 7.36× | 3.51× | 9.12× |
| Latency p95 | 1.14× | 2.12× | 1.14× | 1.73× |
| TTFT p95 | 2.89× | 9.34× | 3.68× | 10.5× |

Tail at concurrency 16: TTFT p99 is 1.6 times p50 for base and 1.7 times for the adapter; latency p99 is 1.05 and 1.13 times p50.

### GPU, server and client

| Metric | Result |
|---|---|
| GPU memory, steady and peak | LoRA server 12,413–12,417 MiB; base-only server 12,267–12,271 MiB. This mostly shows the 0.80 setting |
| GPU utilization (any kernel running) | 96–100% in every cell |
| KV-cache use | At most 1.2% |
| Running requests | 1, 4 and 16, as planned |
| Waiting requests | 0 at 1 and 4; up to 6 at 16 in one-second samples |
| Preemptions | 0 |
| Client CPU | 0.006–0.15 cores |

### Cost of enabling LoRA

| Item | Server with LoRA | Without | Difference |
|---|---:|---:|---:|
| Time to ready | 174.8 s | 99.7 s | +75.1 s |
| CUDA graph capture | 55 s | 7 s | +48 s |
| Compilation | 32.3 s | 18.0 s | +14.4 s |
| Device memory when ready | 12,413 MiB | 12,265 MiB | +148 MiB |
| KV cache | 9.46 GiB | 9.91 GiB | −0.45 GiB |
| Base output tokens/s at 1 / 4 / 16 | 147.1 / 507.8 / 1,082 | 151.4 / 508.2 / 1,092 | −2.9% / −0.1% / −1.0% |

One start and one repeat without LoRA, so the small throughput differences are observations only.

## What it shows

- **The adapter costs about 15 ms per decoding step at every concurrency.** That is why its relative cost falls from 3.2 to 2.6 times as the base step gets slower. v1 showed 14.5–14.8 ms.
- **The cause is not established.** The GPU was busy and the client idle, which points to GPU work in vLLM's LoRA path. vLLM logged "Using default LoRA kernel configs". There is no kernel profile.
- **Base sustains concurrency 4** under the frozen SLOs and misses at 16. TTFT is the reason: 392 of 600 requests exceeded 330 ms, 3 exceeded the latency limit and none the TPOT limit.
- **The adapter meets the SLOs at no level.** They come from base speed; every adapter request missed both TPOT and latency. At concurrency 1 its TTFT still passed.
- **No saturation was reached.** From 4 to 16, throughput still rose 2.1 times for base and 2.6 times for the adapter. The limit of the GPU is above what was tested.
- **Throughput and latency repeat closely** (throughput within 1.0%). TTFT at higher concurrency does not: its p50 varied by 22% for the adapter at 4 and 12% for base at 16. Requests run in lockstep groups, so which request waits for the others' prefill differs between repeats.

## v1 and v2 side by side

Separate sessions with slightly different SLOs, so this is a rough repeatability check, not a pooled result. Only levels complete in both are listed.

| Output tokens/s | v1 | v2 | Change |
|---|---:|---:|---:|
| Base c1 | 153.7 | 147.1 | −4.3% |
| Base c4 | 524.0 | 507.8 | −3.1% |
| Base c16 | 1,121.8 | 1,082.0 | −3.5% |
| Adapter c16 | 428.9 | 416.3 | −2.9% |

v2 was about 3–4% slower throughout, more than the spread within a session. Differences of that size between sessions therefore mean nothing. The adapter's relative throughput at 16 was the same: 38.2% and 38.5%.

## Strongest claims this supports

1. A controlled comparison of base and LoRA serving on real vLLM: 18 shuffled cells, three repeats, SLOs frozen beforehand, 2,640 of 2,640 requests successful, and every number recomputable from hashed raw records.
2. A specific finding: a nearly constant cost of about 15 ms per decoding step for a rank-8 adapter on a T4, seen in two sessions.
3. A capacity statement with a rule fixed in advance: base sustains 4 concurrent requests at 508 output tokens/s; at 16, 2.1 times the throughput costs two thirds of the SLO attainment.

**Not supported:** general vLLM or LoRA performance, other GPUs, maximum capacity, output quality, statistical significance, or managed execution by TensorRamp.

## Limits

- One session, one T4 and one server start. Three repeats show spread, not significance.
- Fixed 128-token outputs and near-identical prompt lengths; closed loop, not an arrival rate.
- Client and server shared four CPUs. One-second sampling can miss short peaks.

---

# Run v1: valid partial evidence (2026-12-26)

**Outcome: valid partial evidence.** Real vLLM 0.23.0 served the base model and our LoRA adapter on a Tesla T4. All 34 stages ran. **12 of 18 matrix cells** and **3 of 3** base-only reference cells are complete. The other 6 cells were cut off by our own time limit, so this is **not** a complete matched comparison.

It is a manual, self-reported run (`manual_gpu`), not a TensorRamp-managed one. The validator proves consistency, not who produced the files.

## Files

Private originals in the Git-ignored folder `vllm output/`, unchanged:

| File | Bytes | SHA-256 |
|---|---:|---|
| `tensorramp-vllm-benchmark-v1-20261226T062238Z-partial.zip` | 3,029,047 | `c03cb65e3fa83dcf8ce59fad52a156894c1d430388d3088c8620091ed679b25b` |
| `vllm-lora-benchmark-kaggle-v1.ipynb` (executed) | 22,954 | `c511482bc5d23d69d344b8a67dd99ee63486577bfb5e8463a1a1a98b96f13e1d` |

The ZIP hash equals the one printed in the notebook. The validator checked all sizes and hashes, both package hashes, model and adapter files, provenance, workload hashes, plan order and token counts, and reproduced the recorded evaluation exactly.

## Why it was partial

**Root cause:** each cell had a fixed limit of 120 seconds, including its 16 warmup requests. Adapter requests took about 3.3 times as long as base requests, so all adapter cells at concurrency 1 and 4 needed 157–177 seconds. The client stopped them at 120.0 s (`run_deadline`).

**Why nothing caught it earlier:** the pilot measured only the base model, and the time estimate applied the base speed to both targets. It predicted 17 minutes and did not check single cells against their limit.

| Cell | Target | Concurrency, repeat | Completed | Cancelled by the client | Warmup s |
|---|---|---|---:|---:|---:|
| cell-00 | adapter | 4, r2 | 128 / 200 | 4 | 19.4 |
| cell-01 | adapter | 4, r3 | 136 / 200 | 4 | 12.5 |
| cell-11 | adapter | 4, r1 | 136 / 200 | 4 | 12.5 |
| cell-02 | adapter | 1, r3 | 27 / 40 | 1 | 43.9 |
| cell-06 | adapter | 1, r2 | 27 / 40 | 1 | 43.9 |
| cell-17 | adapter | 1, r1 | 27 / 40 | 1 | 43.9 |

**Ruled out:**
- **Server failures:** every cancelled request had HTTP 200 and was in progress. There were no timeouts, server errors or missing token counts, and no preemption.
- **Dependencies, CUDA, attention backend and adapter loading:** all passed.
- **Client load:** at most 0.17 cores.
- **Session time:** 114 of 150 minutes were left.
- **Export and validation:** they correctly refused to call the run complete.

The "3 failed samples" warnings are the metrics sampler polling for about 3 seconds after each server was stopped. They lie outside every measured window.

## Verified runtime

| Item | Value |
|---|---|
| GPUs | 2 × Tesla T4 (15,360 MiB) assigned; only index 0 visible to the server; driver 580.178.04 |
| Host | 4 CPUs, 33.7 GB memory, glibc 2.39, Python 3.13.16 |
| Software | vLLM 0.23.0, Torch 2.11.0+cu130 (preinstalled), CUDA 13.0, Transformers 5.5.3, Triton 3.6.0 |
| Locked environment | Installed in 152 s, no unmet requirement, preinstalled packages unchanged |
| Server | FP16, Triton attention, 2,048-token context, 0.80 memory fraction, prefix caching off |
| Model | `Qwen/Qwen2.5-0.5B-Instruct` at `7ae5576…`, all file hashes match; prompts of 475–479 tokens |
| Adapter | v4 step-8 LoRA. vLLM logged that it was loaded; it changed 8 of 8 outputs, and base reproduced 8 of 8 |
| Frozen SLOs | TTFT 320 ms, latency 1,930 ms, TPOT 14 ms (twice the base pilot's p95) |
| Shutdown | Both servers stopped within 1 s without force, port closed, memory back to 0 MiB |

Not proven: that the Kaggle session was stopped, and how much quota it used.

## Measurements

Median of three repeats, minimum–maximum in brackets. Output is fixed at 128 tokens; load is closed loop. "—" means too few samples for that percentile.

**† Cut-off cells: descriptive only.** Percentiles cover the requests that finished before the cut-off. Throughput is up to about 4% too low, because tokens of the cancelled requests are not counted.

### Latency (ms)

| Metric | Base c1 | Adapter c1 † | Base c4 | Adapter c4 † | Base c16 | Adapter c16 |
|---|---:|---:|---:|---:|---:|---:|
| TTFT p50 | 52 (52–52) | 117 (117–118) | 154 (154–154) | 427 (425–428) | 364 (363–365) | 868 (865–967) |
| TTFT p95 | 54 (54–55) | — | 159 (158–160) | 436 (434–437) | 507 (507–538) | 1,184 (1,182–1,236) |
| TTFT p99 | — | — | 164 (163–166) | — | 577 (573–579) | 1,654 (1,645–1,657) |
| TPOT p50 | 6.14 | 20.66 | 6.47 | 21.35 | 11.08 | 28.81 |
| TPOT p95 | 6.17 | — | 7.05 | 23.62 | 13.30 | 34.96 |
| Latency p50 | 833 | 2,741 | 976 | 3,139 | 1,795 | 4,661 |
| Latency p95 | 837 | — | 981 | 3,156 | 1,853 | 4,731 |
| Latency p99 | — | — | 985 | — | 1,917 | 5,100 |
| Inter-chunk p50 | 6.17 | 20.67 | 6.48 | 21.26 | 9.72 | 24.36 |
| Inter-chunk p99 | 12.4 | 41.4 | 13.1 | 42.7 | 66.5 | 357.8 |

### Throughput and SLOs

| Metric | Base c1 | Adapter c1 † | Base c4 | Adapter c4 † | Base c16 | Adapter c16 |
|---|---:|---:|---:|---:|---:|---:|
| Requests/s | 1.20 | 0.355 | 4.09 | 1.27 | 8.76 | 3.35 |
| Input tokens/s | 572 | 169 | 1,951 | 603 | 4,177 | 1,597 |
| Output tokens/s | 153.7 | 45.4 | 524.0 | 162.0 | 1,121.8 | 428.9 |
| Total tokens/s | 725 | 214 | 2,475 | 765 | 5,299 | 2,026 |
| Goodput, requests/s | 1.20 | 0 | 4.09 | 0 | 3.12 (2.94–3.37) | 0 |
| SLO attainment | 100% | 0% | 100% | 0% | 35.5% (33.5–38.5) | 0% |
| Request timeouts | 0 | 0 | 0 | 0 | 0 | 0 |
| Client cancellations | 0 | 3 of 84 | 0 | 12 of 412 | 0 | 0 |

### GPU and server

| Metric | Result |
|---|---|
| GPU memory, LoRA server | 12,413–12,417 MiB, flat. This is the 0.80 setting, not what the workload needs |
| GPU utilization (any kernel running) | 98–100% in every cell |
| KV-cache use | At most 1.2% |
| Waiting requests at concurrency 16 | Up to 9 in one-second samples; 0 at 1 and 4 |
| Client CPU | 0.006–0.17 cores |

## What it shows

**Complete at concurrency 16, all six cells valid:** relative to base, the adapter had 2.4 times the TTFT, 2.6 times the TPOT and latency, and 38% of the throughput. The ranges of the repeats do not overlap.

**Observed at 1 and 4, not a completed comparison:** about 3.3 times the latency and 30–31% of the throughput.

- **The extra cost per decoding step is nearly constant.** The adapter adds 14.5–14.8 ms to the median inter-chunk gap at every concurrency, so its relative cost shrinks as the base step gets slower.
- **The cause is not established.** The GPU was busy throughout and the client idle, which points to GPU work in vLLM's LoRA path. vLLM logged "Using default LoRA kernel configs", so untuned kernels on this T4 are possible. No kernel profile exists.
- **The adapter misses the SLOs at every level.** They are derived from base speed, and the adapter exceeds the TPOT and latency limits even alone. This is a valid result, not a reason to change the rule.
- **Base sustains concurrency 4** (at least 95% attainment) and misses at 16, mainly because its TTFT p50 is above 320 ms. Throughput still rose 2.1 times from 4 to 16, so neither target was shown to be saturated.
- **Tail growth from 1 to 16 (base):** TTFT p95 9.3 times, latency p95 2.2 times.

### Cost of enabling LoRA

| Item | Server with LoRA | Without | Difference |
|---|---:|---:|---:|
| Time to ready | 178 s | 105 s | +73 s |
| CUDA graph capture | 57 s | 8 s | +49 s |
| Compilation | 33.1 s | 19.3 s | +13.8 s |
| Model loading | 0.94 GiB | 0.93 GiB | +0.01 GiB |
| KV cache | 9.46 GiB | 9.91 GiB | −0.45 GiB |
| Base output tokens/s at 1 / 4 / 16 | 153.7 / 524.0 / 1,121.8 | 154.9 / 526.7 / 1,133.5 | −0.8% / −0.5% / −1.0% |

One start and one repeat without LoRA, so small differences are observations only. The time to load the adapter itself was not isolated.

## Can it be completed?

*Answered: option C was carried out as run v2 above.*

| Option | Verdict |
|---|---|
| A. Complete it offline | **No.** 224 of the 720 planned adapter requests at concurrency 1 and 4 were never sent and 15 were cut off. Nothing can recompute them |
| B. Run only the 6 missing cells | **No.** They would come from another server start and possibly another GPU. The plan requires one server for the whole matrix |
| C. Fresh full run with the repaired version | **Recommended**, about 45 minutes. See `KAGGLE_VLLM_PLAN.md`. **Needs approval** |

## Limits

- One session, one T4, one server start. Three repeats show spread, not significance.
- Fixed 128-token outputs measure speed, not quality.
- Client and server shared four CPUs.
- Sampling once a second can miss short peaks.

## Check it again

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.inference_archive "vllm output/tensorramp-vllm-benchmark-v1-20261226T062238Z-partial.zip"
```

# Infrastructure benchmarking plan

## Validated matched LoRA/QLoRA pilot (2026-12-25 UTC)

The user's manual v4 Kaggle comparison passed method and paired-evidence validation. It used two assigned Tesla T4s, one selected/visible GPU, the same pinned runtime and workload, eight updates, one seed and eight examples per held-out split. It completed both methods' smoke, uninterrupted, interrupted and resumed stages. The full manifest/archive inventory, per-split quality, evaluation timings, checkpoints, limitations and registry lineage are in `QLORA_COMPARISON_EVIDENCE.md`.


| Uninterrupted control | LoRA | QLoRA | QLoRA relative to LoRA |
|---|---:|---:|---:|
| Training wall time | 7.906 s | 10.708 s | +35.4% |
| Input-token throughput | 3,199.6 tokens/s | 2,362.5 tokens/s | −26.2% |
| Stage duration including evaluation/checkpoints | 124.792 s | 221.044 s | +77.1% |
| Peak allocated / reserved memory | 2.660 / 6.035 GiB | 2.706 / 5.973 GiB | +1.7% / −1.0% |
| Evaluation generation across 24 held-out examples | 113.637 s | 209.513 s | +84.4% |

Relative differences use `100 × (QLoRA − LoRA) / LoRA`; negative means lower QLoRA value. Training duration excludes evaluation; stage duration includes the measured workload's evaluation and checkpoint activity but excludes session setup and downloads. Allocated and reserved memory are distinct PyTorch allocator peaks. Single-run differences are not stable speedup, GPU-utilization, quality or statistical-significance claims. The report records nonzero uninterrupted-versus-resumed adapter/loss differences; exact values and quality metrics are in the evidence document. The recorded notebook finalizer ran with 5,373 seconds left under its supplied start/deadline, but no actual Kaggle shutdown or account quota debit is evidenced.

The pair is registered as two separate method comparisons plus a shared pair row (migration 0030). Eight pair-specific metadata/metric events were verified in the local MLflow server; artifact bytes were not copied. This is manual Kaggle evidence, not managed TensorRamp GPU execution and not an independent hardware attestation.

## Next milestone: bounded vLLM inference benchmark

**Status (2026-12-27): complete.** Run v2 finished all 18 cells on one T4. The adapter had 2.6–3.2 times the base p95 latency and 31–38% of its throughput. Tables and limits: `VLLM_KAGGLE_EVIDENCE.md`. Definitions: `INFERENCE_BENCHMARK.md`.

### What a real GPU session will measure (prepared 2026-12-27, no value exists yet)

No timing from the simulated GPU host is reported anywhere, because it would say nothing about a GPU.

| Measure | Source |
|---|---|
| Admission attempts by outcome | `gpu_admissions_total` |
| Dispatch until the workload is ready; model preparation | `readiness_seconds`, `initialization_seconds` with `resource="gpu"` |
| Reservation utilization, duty cycle | `gpu_reserved_bytes`, `gpu_utilization_ratio` |
| Checkpoint bandwidth, save and restore time | `transfer_bytes_total` over `request_seconds`; `restore_seconds` |
| Failure detection and recovery | Event times in `cuda_validation.py evidence` |
| Preserved and recomputed updates | Restore step against the last step before the failure, same file |
| Container proven gone; GPU free again | `gpu_termination_seconds`, `reclamation_seconds`; exact times in `gpu_releases` |
| Quarantined memory and duration | `gpu_reserved_bytes{state="quarantined"}`, `gpu_quarantine_seconds` |

### Kubernetes on two AWS machines (2026-12-30)

k3s v1.36.6 on two `m7i-flex.large` (2 vCPU, 8 GiB, x86-64); one of them also ran all services. **Not a comparison with the Mac:** other processors, other limits.

| Eight short jobs, four per machine, seconds | Median | Range |
|---|---:|---:|
| Reserved to dispatched | 0.36 | 0.07–0.52 |
| Pod created to workload ready | 3.18 | 2.65–3.78 |
| Workload ready to result registered | 1.42 | 1.06–2.11 |
| Result to capacity free | 0.59 | 0.27–0.85 |

One sample each: pod deleted to capacity free 2.6 s, to the result on the other machine 9.9 s; new installation 31.3 s; restore of 18 jobs and 138 files 52.6 s.

### Local Kubernetes, charts of 2026-12-29 (shown on the landing page and in the console)

The same Mac, versions and limits as in the section below. One run of all twelve drills, `.local/k8s/evidence/`. The services now also include console, alert receiver and restricted accounts. **Not a comparison with 2026-12-27:** code and charts changed in between.

| Eight short jobs, four per node, seconds | Median | Range |
|---|---:|---:|
| Reserved to dispatched | 0.39 | 0.37–0.41 |
| Pod created to workload ready | 1.49 | 1.26–1.89 |
| Workload ready to result registered | 0.83 | 0.47–1.34 |
| Result to capacity free | 0.27 | 0.03–0.71 |

| One sample each | Seconds |
|---|---:|
| Pod deleted to capacity free, to the result on the other node | 3.2, 8.3 |
| Preemption asked to confirmed end, with the wait for the next checkpoint | 3.8 |
| Install until every service is ready, empty database; again with data | 36.1; 10.3 |
| Restore of 9 jobs and 130 files, with stopping and starting the services | 40.6 |

### Local Kubernetes deployment (2026-12-27)

Second of two complete runs on new clusters, `.local/k8s/evidence/`; the first is in `earlier/`. kind 0.33.0, Kubernetes 1.36.4, three node containers in Docker on one arm64 Mac (10 CPUs, 7.7 GiB for Docker). **Real pods, CPU only. No GPU, real or simulated. Nodes are not separate machines, so this says nothing about a real network or cluster.**

**Deployment**, one sample each, in seconds:

| Step | Run 1 | Run 2 |
|---|---:|---:|
| Create the cluster | 25.2 | 26.5 |
| Copy seven images into the nodes | 39.6 | 42.6 |
| Install until every service is ready, empty database | 19.7 | 19.2 |
| Invite, approve, enroll and start one agent (two agents) | 6.9, 7.9 | 6.9, 7.0 |
| Install again after an uninstall, with existing data | 8.3 | 8.0 |

**Eight short jobs**, four per node, 8 steps, no pauses, run 2. Too few for p95. Seconds:

| Step | Median | Range |
|---|---:|---:|
| Reserved to dispatch acknowledged | 0.30 | 0.03–0.56 |
| Pod created to workload ready | 1.60 | 1.40–1.88 |
| Workload ready to result registered | 0.91 | 0.47–1.38 |
| Result to capacity free | 0.33 | 0.04–0.69 |

The agent asks for work every 0.5 s, which explains most of the first and last row. Loading a checkpoint took at most 0.008 s (6 samples).

**Failures**, one sample per run, seconds. Workloads pause 2 to 2.5 s after each checkpoint in these drills, so that a failure can be placed; this is part of the numbers:

| Event | Run 1 | Run 2 |
|---|---:|---:|
| Training pod deleted to capacity released | 2.4 | 2.4 |
| Training pod deleted to result, resumed on the other node | 7.3 | 6.3 |
| Preemption requested to confirmed end | 4.2 | 3.6 |
| Worker server restarted, until ready | 7.4 | 7.7 |
| PostgreSQL restarted, until ready | 3.0 | 3.0 |
| Node frozen to end of authority, 10 s lease | 8.7 | 8.6 |
| Node frozen to quarantine, 8 s limit | 16.8 | 16.9 |
| Node back to proven release | 2.4 | 2.4 |

The defaults are a 30 s lease and a 120 s quarantine limit. Memory after the drills: about 3.1 GiB for the three nodes.

### Remote worker transport and recovery (2026-12-27)

`scripts/measure_remote_worker.py`, 79 seconds, one run, nothing else active. arm64 Mac with 10 CPUs, Python 3.9.6, LibreSSL 2.8.3, TLS 1.2 (ECDHE-ECDSA-AES256-GCM-SHA384), throwaway PostgreSQL 17, loopback only. Raw data: `.local/remote-worker/measure.json`. **This says nothing about a real network.**

**Existing loopback HTTP against mutual TLS.** Same client code, same 25 KB checkpoint archive, same runtime check, alternating blocks after a warm-up. Client and servers shared one Python process. The TLS side also checks the certificate in the database. Milliseconds:

| Operation | Samples each | HTTP p50 / p95 | TLS p50 / p95 | Added at p50 |
|---|---:|---:|---:|---:|
| New connection | 100 | 0.34 / 0.50 | 1.72 / 1.96 | 1.38 |
| Request without a login (404) | 300 | 0.22 / 0.26 | 0.28 / 0.31 | 0.06 |
| Heartbeat (login check) | 300 | 2.62 / 2.97 | 3.17 / 3.48 | 0.55 |
| Lease renewal (login and fencing) | 300 | 7.28 / 8.30 | 8.13 / 8.99 | 0.85 |
| Checkpoint upload | 60 | 19.73 / 22.21 | 21.40 / 24.02 | 1.67 |
| Checkpoint download | 60 | 9.72 / 10.73 | 10.68 / 11.86 | 0.96 |

- p99 with 300 samples: heartbeat 4.43 against 4.45 ms, renewal 10.0 against 11.14 ms.
- **Bulk upload of 64 MiB, 5 samples each:** 4,028 against 152 MiB/s. Encryption in this Python setup is the limit for large files; 152 MiB/s is still faster than a 1 Gbit/s network.
- Over TLS the login check costs about 2.9 ms and fencing with renewal about 5 ms more. Most of the time is database work, not encryption.
- Repeated uploads of the same checkpoint are measured. They run the full transfer, unpacking and hash check, but not a new publication.

**Real lifecycle** with separate processes and a CPU container: 8 cycles, lease 6 s, agent and control loop every 0.2 s, 0.6 s pause per checkpoint. Too few samples for p95. Seconds:

| Step | Samples | Median | Range |
|---|---:|---:|---:|
| Dispatch to acknowledgement | 16 | 0.40 | 0.16–0.54 |
| Submission to workload ready | 8 | 1.37 | 1.29–1.46 |
| Container killed to failure recorded | 6 | 0.59 | 0.58–0.63 |
| Failure recorded to confirmed release | 6 | 0.18 | 0.17–0.20 |
| Release to next attempt ready | 6 | 1.28 | 1.25–1.39 |
| Loading the checkpoint in the worker | 6 | 0.003 | 0.003–0.003 |
| Next attempt ready to completion, 8 steps | 6 | 1.64 | 1.62–1.69 |
| Completion to confirmed release | 6 | 0.18 | 0.17–0.19 |
| Silent agent to expired lease | 2 | – | 5.11–5.17 |

Detecting a silent agent depends on the lease length, here 6 s; the default is 30 s.

### Live monitoring stack (2026-12-27)

`scripts/measure_live_stack.py` on the running development stack: 60 seconds, scrape and rule interval 15 s, small database (5 jobs), no dashboard open. Docker Desktop with 10 CPUs and 8.3 GB on an arm64 Mac; the idle drill stack ran at the same time.

| Service | CPU, share of one core | Process memory (median) | With file cache (maximum) |
|---|---:|---:|---:|
| Exporter | 1.0% | 28 MB | 35 MB |
| Prometheus | 0.7% | 52 MB | 71 MB |
| Grafana | 1.3% | 284 MB | 350 MB |

- **Scrape seen by Prometheus**, 65 scrapes: p50 11.7 ms, p95 23.2 ms, maximum 36.6 ms. Collection inside the exporter: p50 7.7 ms, p95 14.6 ms.
- **Volume:** 262 series and 23.6 kB per scrape; 1,247 series in Prometheus including its own; about 77 samples per second.
- **Storage:** 480 KiB after 13 minutes, 1.27 MB after about 43 minutes. This is the uncompacted log, too short for a forecast. Limits: 7 days or 512 MB.
- **Alert timing:** `OBSERVABILITY.md`, "Live drills".

### Observability overhead (2026-12-26, repeated 2026-12-27)

The table shows the repeated run, with the narrow monitoring views in place. The first run, without them, gave medians of 15.4, 73.2 and 353 ms; one run each does not show whether the views change anything.

`scripts/measure_observability.py`, about one minute. Disposable PostgreSQL 17 in memory in Docker Desktop, arm64 Mac with 10 CPUs, exporter on Python 3.9 with the restricted role. One client, no pause, result sharing switched off. The history is generated: per job one reservation, attempt, checkpoint, outbox event and seven scheduling events, including one expiry; 20 workers.

| Finished jobs | Events | Scrapes | p50 | p95 | p99 | Queries, sum of medians | Exporter CPU per scrape |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 7,000 | 100 | 14.9 ms | 17.0 ms | 18.0 ms | 10.7 ms | 4.0 ms |
| 10,000 | 70,000 | 100 | 74.1 ms | 75.7 ms | 76.4 ms | 68.4 ms | 5.6 ms |
| 50,000 | 350,000 | 50 | 328 ms | 334 ms | 339 ms (maximum) | 322 ms | 6.0 ms |

- **Fixed cost:** 262 series and 23.7 kB at every size; 17 round trips per collection; about 49 MB of memory.
- **Growth is linear in the event history.** `next_claim`, `events` and `admission_wait` read all scheduling events and take about 87% of the query time at the largest size. In this data every job has an expiry, which is the worst case for `next_claim`.
- **Start to first successful scrape** at 10,000 jobs: 388 ms median, 395 ms maximum, 5 starts.

| Admission plus claim, 240 each, 10,000 jobs | p50 | p95 | p99 |
|---|---:|---:|---:|
| Exporter idle | 21.0 ms | 23.5 ms | 29.4 ms |
| Scraped once per second (12 scrapes) | 21.3 ms | 23.2 ms | 25.8 ms |
| Logs off | 22.7 ms | 24.6 ms | 27.6 ms |
| Logs on, written to `/dev/null` | 22.9 ms | 24.9 ms | 30.6 ms |

**Reading:** any effect on scheduling is below the noise of this test. That is not proof of zero: one simulated worker, one scheduler, few scrapes, no disk latency. Prometheus and Grafana were not part of this comparison.

**Found on the way, not changed:** for groups without a scheduling pool, `resources.allocate` runs one membership query per registered inventory. With 1,000 inventories, admission took about 325 ms instead of 21 ms.

### Inference registry timings (2026-12-27)

One Mac with PostgreSQL in local Docker, client and server on the same machine. Times include opening a session and committing. These are local figures for this data size, not a performance claim.

| Operation | n | Median ms | Min–max ms |
|---|---:|---:|---:|
| Validate the 3.3 MB archive and derive its rows | 10 | 536 | 522–545 |
| Import transaction (benchmark, 21 cells, event) | 30 | 9.6 | 9.1–23.7 |
| Duplicate import | 30 | 2.2 | 2.1–2.8 |
| Comparison query, recomputed from cells | 30 | 1.8 | 1.7–2.9 |
| History query, 76 rows | 30 | 1.1 | 1.0–1.9 |
| MLflow delivery of 10 runs, clean | 5 | 298 | 290–322 |
| MLflow recovery after the server was killed | 1 | 399 | — |

**Concurrent import:** 5 rounds with 8 clients each; exactly one record per round, and all clients got the same ID.

Repeat: `PYTHONPATH=backend:ml .venv/bin/python scripts/measure_inference_registry.py <archive.zip>` with the test database URL set. The MLflow times come from the live check described in `TESTING.md`.

**Status (2026-12-25): the Mac-local preparation below is implemented with synthetic evidence only; no vLLM or CUDA serving result exists.** Exact metric definitions, limits and the concrete GPU proposal are in `INFERENCE_BENCHMARK.md`, which takes precedence over the outline here.

**Mac-local preparation:** implement a streaming OpenAI-compatible benchmark client, explicit request/event schema and local fake endpoint. Test event-order validation, tokenizer/server token-count reconciliation, failure handling, concurrency, percentile and throughput calculations, and SLO/goodput aggregation with synthetic fixtures. Do not download model weights, install vLLM or treat fake-server timings as performance results.

**Separately approved CUDA phase:** pin the vLLM/runtime/model revision and verify T4 compatibility before launch. Use one selected GPU visible to the process; predeclare fixed prompt and output-length distributions, arrival mode, concurrency levels and SLOs. Record a fixed warmup separately from measured requests, cold model-load time separately, and prefix/KV cache state explicitly. Timestamp request start, first nonempty generated token, each generated token and completion with a monotonic clock. Define TTFT as first generated token minus request start; TPOT for at least two generated tokens as `(last_token_time - first_token_time) / (output_tokens - 1)`, and report inter-token latency distribution separately. Report end-to-end latency, request/s, output tokens/s, failures and goodput (successful requests meeting predeclared SLOs divided by offered requests). Cross-check output token counts against the pinned tokenizer or server usage fields. Sample NVML device/process memory and vLLM KV-cache statistics at a documented interval, distinguishing them from framework allocator peaks. Preserve raw events and repeat runs with variability; do not infer utilization or cost from a notebook run alone.

Encrypted worker communication, secure credential delivery, complete job/tenant authorization, verified exclusive-device isolation, and independent physical termination/reclamation remain prerequisites for managed CUDA workers. No further CPU scheduler simulations are part of this milestone.

## Pre-run matched eight-step QLoRA duration estimate (historical; superseded by v4 evidence)

The user requests a fresh personal free Kaggle T4 x2 session capped at 120 minutes/$0, with one T4 visible and the original matched eight-step workload unchanged. The prior partial evidence yields these rough **planning ranges**, not guarantees: setup/source/dependencies/NF4 gate 8–15 minutes; both preparations 2–5; LoRA and QLoRA baselines 2–4 and 4–6; each smoke 1–3; QLoRA uninterrupted/interrupted/resumed 4–8/1–3/4–8; LoRA uninterrupted/interrupted/resumed 3–5/1–3/3–5. Together with a 12-minute validation/export/download/shutdown reserve, the rough sum is 46–80 minutes. Network, cache, runtime, model load, evaluation generation lengths and Kaggle availability may vary; no statistical bound or completion promise is implied.

Supporting observations: prior setup reached the gate after approximately 10.9 elapsed minutes including manual debugging; LoRA/QLoRA baseline generation alone took 93.7/178.8 seconds; completed LoRA uninterrupted/interrupted/resumed workload bodies took 123.50/7.09/119.69 seconds, excluding subprocess/model initialization; QLoRA uninterrupted timed out after 187 seconds without a result. Export and manual shutdown durations were not measured. See `KAGGLE_QLORA_PLAN.md` for exact artifacts, preserved old evidence, single-session comparability requirements, uncertainty, timeouts and manual steps. No new GPU experiment or download occurred during preparation.

## Historical partial manual QLoRA session (v3; superseded by validated v4)

The user supplied a manual Kaggle recovery ZIP and executed notebook. Five individual LLM bundles passed existing hash/schema/lineage checks without loading optimizer state: QLoRA smoke (0→1); LoRA smoke (0→1), uninterrupted (0→8), interrupted (0→4), and resumed (4→8). The resumed parent hash matches the interrupted checkpoint. QLoRA uninterrupted timed out after 187 seconds; its step-4 and step-8 checkpoints independently pass metadata/hash validation, but no final result or telemetry exists. No QLoRA interrupted/resumed stages or validated cross-method comparison exist. Hashes establish consistency, not source authentication. Details, hashes and recovery limitations are in `KAGGLE_QLORA_PLAN.md`.

The notebook reports two assigned Tesla T4s and one visible selected GPU, Python 3.13.16, Torch 2.11.0+cu130, CUDA 13.0 and bitsandbytes 0.50.0. The logged NF4 kernel gate passed after a manual output-parsing workaround. The QLoRA one-update smoke reports peak allocated/reserved **2,752,147,968 / 4,622,123,008 bytes**, **1.842 s** training, **1,740.2 input tokens/s**, and loss **0.228159**; its final evaluation was not performed. Recorded LoRA uninterrupted/resumed peaks were **2,855,806,464 / 6,480,199,680** and **2,773,165,056 / 4,724,883,456 bytes**, respectively, with training **7.646 / 4.011 s** and total workload **123.50 / 119.69 s**. LoRA uninterrupted test split (8 examples): valid JSON **0.5**, schema compliance **0.125**, exact match **0**, field accuracy **0.2639**; resumed: **0.5 / 0.125 / 0 / 0.2361**. QLoRA baseline mean generation time was **8.11 / 7.26 / 6.97 s/example** on test/validation/unseen; this was baseline evaluation, not post-training evidence.

These are single-run, self-reported pilot observations, not controlled throughput or quality comparisons. The earlier saved notebook shows a source-mount correction, JSON workaround, baseline/resume fix, stage-by-stage retries and manual partial export. Recorded remaining time decreased from 11.1 minutes after LoRA resume to 2.3 minutes at export; the notebook cannot prove actual shutdown or account quota debit. For a fresh review, v3 retains eight updates and the original splits, fixes the reported setup issues and prioritizes full QLoRA stages, but a 45-minute completion is unproven. A four-example-per-split alternative would change selection and quality comparability and is not implemented. No new GPU session, downloads, uploads or spending occurred during local review.

## Local MLflow outbox (not a performance benchmark)

The PostgreSQL outbox and standard-library REST publisher have focused integration coverage against a fake MLflow-compatible HTTP server and a real local MLflow 2.22.1 server. The focused fake-server run passed **8 tests, 0 failures, 3 warnings in 15.00s**. The approved 76-wheel Python 3.9/macOS ARM64 dependency set was installed offline into an isolated venv; `pip check` passed and its measured footprint is **527,896 KiB (~515.5 MiB)**. The actual loopback test verified retry, duplicate idempotency, and same-run recovery across a server restart using SQLite. This was not a performance benchmark: no tracking latency, throughput or artifact-byte transfer is claimed.

On 2026-12-24, three already-registered manual Kaggle results (step-1 interrupted, step-4 interrupted and completed step-8) were synchronized to three local MLflow runs without backfilling other results. The runs each recorded 56 parameters and 79/46/46 metric keys. Repeated publication returned the same run IDs. This verifies real registered experiment metadata/metrics transport; it is not new training or a latency/throughput measurement. Artifact references were logged, but artifact bytes were not uploaded or retrieved. See `MLFLOW_TRACKING.md` and decision 0026.

At this historical v3 evidence checkpoint, no complete matched comparison had been validated. That partial session was later superseded by the completed manual v4 comparison, whose full validated metrics and limits are in `QLORA_COMPARISON_EVIDENCE.md`. The v3 notebook and its source package remain historical; the v4 results do not guarantee compatibility on a future session. A two-T4 session remains a two-GPU allocation; account quota debit is not inferred.

## Authenticated managed LLM recovery (local Docker CPU, 2026-12-24)

One instrumented PostgreSQL/API/worker integration sample used the generated, randomly initialized tiny-Qwen CPU fixture. The uninterrupted reference completed three optimizer updates. The managed worker was killed after its step-2 checkpoint, its exact Docker runtime was confirmed terminated, the lease was reconciled, and a new authenticated dispatch restored step 2 under fencing token 2 and completed step 3. Adapter, optimizer, scheduler, scaler, RNG, cursor/sampler progress and history matched the uninterrupted reference. Values below are one local lifecycle observation, not a repeated performance benchmark.

| Metric | Measured |
|---|---:|
| Submission to resource reservation | 2.438 s |
| Reservation to durable dispatch | 0.0020 s |
| Dispatch to worker-ready | 1.769 s |
| Worker initialization | 0.201 s |
| Training duration (resumed final segment) | 0.00857 s |
| Input-token throughput (tiny CPU fixture) | 17,270.9 tokens/s |
| Checkpoint serialization total | 0.1762 s |
| Checkpoint publication total | 0.06275 s |
| Final authoritative checkpoint payload | 22,627 bytes |
| Recovery checkpoint copy | 0.00140 s |
| Checkpoint restore call | 0.00426 s |
| Recovery wall time after explicit reconciliation | 2.604 s |
| Optimizer updates preserved / recomputed | 2 / 0 |
| Completion to confirmed resource reclamation | 0.329 s |

Recovery wall time begins after the test explicitly expired and reconciled the failed attempt; it excludes failure suspicion/detection. The first worker was deliberately killed, so this is not failure-detection latency. Submission/admission and publication timings include local process, filesystem and PostgreSQL effects. No separately isolated orchestration overhead, cancellation latency, remote transfer latency, GPU metric or independent-host capacity was measured. Do not compare this tiny CPU fixture throughput numerically with the separate physical-T4 comparison.

## Managed local CPU LLM fixture (2026-12-23 UTC)

Two controlled process-level correctness samples used the generated, randomly initialized tiny Qwen fixture on the local macOS CPU sandbox. The job completed three optimizer updates; the recovery test explicitly expired/reconciled attempt 1 after step 2, started a new process under fence 2, restored the step-2 checkpoint and completed step 3. Both are single-run test observations, not a CPU throughput benchmark or a comparison with CUDA.

| Metric | Uninterrupted managed run | Step-2 recovery run |
|---|---:|---:|
| Submission to initial dispatch | 0.0533 s | Not reported (the job was already submitted) |
| Attempt dispatch to worker-ready | 4.4183 s | 4.4781 s |
| Worker initialization interval | 0.8166 s | 0.7771 s |
| Training-step wall time | 0.0507 s | 0.0523 s (step 3 only) |
| Input-token throughput | 8,752.54 tokens/s | 2,831.93 tokens/s (step 3 only) |
| Checkpoint serialization | 0.0166 s total | 0.0087 s |
| Snapshot publication | 0.0557 s total | 0.0338 s |
| Final checkpoint payload | 22,540 bytes | 22,604 bytes |
| Restore call / recovery copy | 0 / <0.001 ms | 0.00505 / 0.00266 s |
| Checkpoint overhead | 58.76% | 44.87% |
| Updates preserved / recomputed after recovery | — | 2 / 0 |
| Recovery completion from explicit expiry/reconcile to success | — | 4.9139 s |
| Peak GPU memory | Not applicable | Not applicable |

Checkpoint overhead is `(checkpoint serialization + broker publication) / (training-step wall time + serialization + publication)`. Snapshot publication includes local snapshot/hash/metadata work and PostgreSQL commit. Recovery completion starts immediately before starting the replacement local service, **after the test explicitly expired and reconciled the lease**; it excludes failure suspicion/detection and is not normal failure-to-recovery latency. The update counts are derived from the validated checkpoint step and managed result's starting/final steps. No resource reservation was created, so no physical reclamation latency is available. CPU memory and GPU utilization were not measured.

The single-run wall timings and throughput are sensitive to interpreter startup, CPU contention, fixture size, serialization and evaluation. On validation, test and unseen splits, both the base and fine-tuned random fixture had 0 valid JSON, 0 schema compliance, 0 exact match and 0 field accuracy across two examples per split; this is lifecycle evidence, not model-quality evidence. PEFT emitted its generated-model configuration warning. The SDPA sliding-window warning appeared during execution; its effect was not isolated. Hugging Face tokenizer fork warnings were also observed. These results validate lifecycle instrumentation and checkpoint handoff only; they do not establish production performance, managed CUDA/QLoRA execution, GPU memory requirements, or a speedup over any baseline.

## Manually executed CUDA comparison (2026-12-23)

The approved Kaggle T4 x2 comparison was manually completed and its evidence passed archive, provenance, checkpoint-lineage and result validation. Only one selected T4 was visible to PyTorch; two physical T4s were allocated. Detailed measurements, formulas, evaluation results, warnings and limits are in [`CUDA_COMPARISON_EVIDENCE.md`](CUDA_COMPARISON_EVIDENCE.md). The measured A/B runs each completed eight optimizer updates; the control input-token throughput was 3,423.75 tokens/s versus 3,209.41 tokens/s combined across the interrupted/resumed stages. Restore-call latency was 0.4163 s, not end-to-end recovery time. Both paths saved about 0.223 s of checkpoints; measured adapter divergence was nonzero. This is an eight-step pilot, not production-scale performance, GPU utilization, deterministic recovery or model-quality evidence. No additional GPU run was started.

Identity-bound local dispatch and attempt-scoped checkpoint transfer are correctness slices, not performance benchmarks. PostgreSQL tests now cover authenticated bounded transfer, concurrency, integrity, fencing and restart recovery with generated CPU artifacts; the transfer tests stub physical-runtime authority and establish no Docker termination or remote security claim. No transfer throughput benchmark or remote worker execution was run. The separate matched CUDA comparison is documented from the user's validated manual Kaggle run, not managed TensorRamp execution.

The existing single-worker seeded simulations and PostgreSQL measurements below are preserved. They do not establish multi-worker GPU execution, physical GPU utilization or savings.

## Heterogeneous multi-worker simulation (2026-12-22)

`PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/benchmark_multiworker_simulation.py --output artifacts/benchmarks/multiworker-policy-matrix-2026-12-22.json` ran 30 policy evaluations on six identical matched 80-job traces: seeds 11, 42 and 101 under the existing low and high-bursty generators. Three simulated workers have CPU/RAM capacities 8 cores/32 GiB, 4/16 and 4/16, with exclusive 40/12, 24 and 16 GiB devices respectively and different FP16/BF16 capabilities. Shared tenant quota, priority/deadline, rolling weighted resource-time, starvation protection and per-worker CPU/RAM checks are modeled. Worker `a` is unavailable at simulated seconds 80–90; running workloads there are requeued from zero. The same predefined outage and trace are used across policies. This standalone discrete simulation calls shared pure policy functions but does **not** exercise the PostgreSQL scheduler, dispatch, a GPU or checkpoints.

Each row averages six per-trace statistics; percentile columns average per-trace percentiles, not pooled percentiles. Entitlement deviation is the L1 difference between dominant resource-time shares and tenant weights while all tenants have queued demand. Stranded VRAM integrates unused VRAM on occupied devices; incompatible idle VRAM counts idle devices where no queued request matches static worker/device capabilities, not CPU/RAM currently in use. The outage takes precedence over completion at its boundary. The raw artifact retains inputs, attempt intervals/outcomes, per-worker and per-tenant resource-time, job outcomes and host decision timing.

| Ordering / placement | Completed | Mean / p50 / p95 / p99 wait (simulated s) | Deadline % | Stranded / incompatible idle (GiB-h) | Entitlement L1 | Outage requeues |
|---|---:|---|---:|---|---:|---:|
| FIFO / first fit | 480/480 | 87.20 / 64.83 / 204.17 / 232.17 | 50.62 | 3.706 / 1.595 | 0.595 | 8 |
| FIFO / best fit | 480/480 | 81.45 / 63.00 / 192.50 / 227.83 | 51.67 | 2.940 / 1.296 | 0.569 | 7 |
| FIFO / compatibility | 480/480 | 81.45 / 63.00 / 192.50 / 227.83 | 51.67 | 2.940 / 1.296 | 0.569 | 7 |
| Priority / first fit | 480/480 | 70.06 / 58.67 / 193.00 / 241.67 | 54.17 | 3.474 / 1.482 | 0.370 | 9 |
| Fair share / compatibility | 480/480 | 99.05 / 90.50 / 223.50 / 254.50 | 49.79 | 3.166 / 0.873 | 0.516 | 4 |

Across all 2,400 simulated completions and 2,790 attempts, no leaks or overcommit violations were reported by this model. Outage requeue counts differ because policy choices place different jobs on the affected worker. This small, nonrepresentative sample shows trade-offs, not a general policy ranking, actual GPU utilization, physical savings or database performance.

Host-side simulated decision p50/p95/p99 in microseconds, averaged over runs, were 48.92/130.37/151.72 for FIFO first-fit, 47.85/132.99/149.28 for FIFO best-fit, 47.37/133.64/154.18 for FIFO compatibility, 43.11/128.85/166.19 for priority first-fit and 88.03/166.53/191.51 for fair-share compatibility. These include the independent simulator's ranking and placement, not PostgreSQL transactions, and are not comparable to the database contention benchmarks below.

## Unattended local CPU supervision

Two controlled worker-SIGKILL samples are retained in `artifacts/benchmarks/unattended-supervision-cpu-2026-12-20.json`: failure to reconciliation 5.70–5.78 s, reconciliation to replacement spawn 1.31–1.44 s and failure to completion 12.76–12.77 s. Four optimizer updates were retained in each 12-step run; a competing supervisor was denied leadership and final state matched an uninterrupted reference. A separate two-job sample completed both jobs, with the unaffected job finishing 3.34 s after the fault and the failed job recovering in 11.51 s. These controlled tests include a six-second lease, one-second retry base and deliberate 1.5-second checkpoint pauses. They are not workload-independent reliability rates, no-supervision overhead comparisons, GPU savings or production benchmarks.

## Snapshot lifecycle sample

One isolated CPU correctness-test sample is preserved in `artifacts/benchmarks/snapshot-gc-local-cpu-2026-12-20.json`: checkpoint staging 0.000850 s, publication including staging and DB commit 0.01898 s, dry run 0.00771 s, and deletion of one 25,203-byte orphan 0.00981 s. Two referenced snapshots totaled 50,086 bytes, so this single failed publication added about 50.3% to those snapshots' storage before cleanup. Timings include local filesystem and database effects, with no repeats or production representativeness. No controlled concurrent-publication overhead, recovery-reader overhead, matched restart-from-zero comparison or GPU savings were measured. A killed collector can leave reclaimed-byte accounting incomplete.

These are planned experiments, not performance claims. The current evidence is one local CPU correctness-test sample in `artifacts/benchmarks/local-cpu-recovery-2026-12-20.json`. It records the actual event payloads, workload, environment and limitations. Four published optimizer updates were retained after broker death; the resumed final state and validation exactly matched an uninterrupted CPU reference. In that sample failure to reconciliation was 6.032 s with a 6 s lease, reconciliation to replacement spawn 0.783 s, staging copy 0.000980 s, restore 0.00318 s, and failure to completion 9.444 s. The last measurement includes deliberate test pauses and stale-worker checks. No restart-from-zero timing, variance, GPU time or savings was measured; these numbers are not a speedup claim.

A separate pre-managed-result Linux-container correctness sample is in `artifacts/benchmarks/linux-container-cpu-recovery-2026-12-20.json`: four retained updates, failure-to-reconciliation 6.077 s with a six-second lease, reassignment 0.242 s after reconciliation, staging copy 0.00224 s, restore 0.00311 s, and failure-to-completion 7.126 s including test operations. Its resumed state and validation matched an uninterrupted reference in the same Linux image. The macOS and Linux workloads produced different dataset fingerprints; these samples are not a platform comparison. Process CPU time during training calls includes all threads and can exceed wall time. Neither sample measures a speedup or GPU savings.

The worker reports cumulative process CPU and wall time during `train_step` calls, checkpoint serialization time and restore time. The broker reports fenced publication and recovery-copy durations. Local supervisor events include process/attempt identity, checkpoint and step; an external consumer must drain and persist the JSON lines. Events are operational telemetry, not trusted evidence of honest worker computation. Time within each process is monotonic; PostgreSQL timestamps determine lease ownership and expiry. The test driver measures cross-process elapsed intervals with its own monotonic clock.

## Fault-tolerant training

Compare checkpoint recovery with restart-from-zero using the same workload, hardware, software, seeds, failure schedule and completed-work target. Include no-failure controls and account for checkpoint serialization, transfer, publication and restoration. Record completed and recomputed optimizer updates, process CPU time on CPU, and measured GPU-seconds only when actual GPU instrumentation and authorization exist. Calculate useful-work fraction as useful updates divided by all executed updates, and compare total consumed compute and completion time, not merely work present at a checkpoint. Include failures before any checkpoint and immediately after one.

Record failure-to-detection, expiry-to-reconciliation, reconciliation-to-reassignment, restore duration, failure-to-completion, checkpoint overhead, successful jobs/attempts and retry exhaustion. State whether failure time is injected, observed, or inferred; report heartbeat interval, lease duration, polling and queueing. Repeat randomized controlled failure schedules, identify failed/censored runs and show distributions. A checkpoint step is a count of retained updates, not proof of GPU-hours saved.

## GPU scheduling and allocation

On identical seeded heterogeneous job traces compare FIFO, first fit, best fit, VRAM-aware admission, priority-aware scheduling and checkpoint-aware preemption against explicitly defined policies. Collect queue wait and completion-time distributions, throughput, GPU idle time and measured utilization, reserved versus used VRAM, stranded VRAM, resource fairness, deadline/SLO attainment and GPU-hours per completed workload. Record allocation sampling intervals, memory accounting and preemption/checkpoint costs. Evaluate heterogeneous device sizes and resource demands; quantify starvation and constraint violations. Clearly label simulations, their assumptions, and actual GPU experiments separately. Physical GPU scheduling and GPU-utilization measurements are future work for the reservation scheduler. The earlier Kaggle pilot evidence has its own separately documented scope.

## LLM inference

On identical model revision, tokenizer, hardware, input/output token distributions, request arrivals, quality constraints and software versions, compare supported vLLM configurations for batching, quantization, prefix caching and allocation. Measure time to first token, time per output token, inter-token latency, SLO-constrained goodput, output tokens per GPU-second, sustainable concurrency, KV-cache utilization, prefix-cache hit rate, memory per active workload and cost per million output tokens only with real cost evidence. Report workload-specific percentiles and confidence/variance, throughput and failure rates; include correctness/quality changes for optimizations and clear warm-up/cache conditions. These workloads and metrics are not implemented or measured yet.

## Reproducibility and evidence

Preserve raw per-run events, manifests, workload generator/configuration and seeds; identify source/model/dataset revisions, hardware, OS, drivers and package versions. Define clocks and units, boundaries, instrumentation overhead, sampling and missing-data treatment. Use repeat runs, sample counts, distributions and variability; report all runs and failure cases rather than selecting favorable percentages. Record whether each result is measured, simulated or estimated. Do not equate CPU seconds with GPU savings or extrapolate costs without validated prices. Never publish private artifacts or run cloud/GPU experiments without separate approval.

## Phase 5 seeded simulated placement sample

Run `.venv/bin/python scripts/benchmark_simulated_scheduler.py --seed 42 --count 80 --output artifacts/benchmarks/NEW.json` to generate an independent trace and results. The trace contains 80 jobs with arrival seconds, 3–14 second durations, per-job VRAM/CPU/RAM requirements, FP16/BF16 requests, priority classes, deadlines and 16 injected one-time failures. Both policies use the identical trace; a failure releases the purely simulated device halfway through its first attempt and restarts the workload from zero. FIFO scans waiting jobs in arrival/ID order, skipping incompatible/unavailable placements. First fit chooses stable device order. Best fit selects least unused VRAM among compatible idle devices. No API, database or real device execution is timed by this standalone simulator.

Definitions: admission rate = ever placed / submitted; successful placement = completed / submitted; wait = first placement minus arrival; throughput = completed / simulated elapsed hours. Exclusive device-hours accumulate assigned simulated seconds / 3600, and reserved VRAM GiB-hours integrate requested capacity during allocation. Stranded VRAM is allocated-device capacity minus reserved bytes integrated over occupied time. Incompatible idle VRAM is the sum of idle-device capacity when a queue exists and that device fits none of its requests (also considers CPU/RAM and precision). Jain fairness is applied to per-priority admission fractions, not GPU time or latency. Deadline attainment = jobs finished by their synthetic deadline / submitted. Decision timing is host perf_counter duration for candidate selection only; checks include unsuccessful placement attempts. Leaks = still allocated at termination; violations = double occupation or incompatible placement.

Seed 42, heterogeneous non-capacity-sorted order (40/12/24/16 GiB): first-fit and best-fit both completed 80/80 with 16 injected failures, zero leaks/overcommit. Mean queue wait 76.575/76.600 simulated seconds, maximum 182 each; 247 simulated seconds elapsed, throughput 1165.99 simulated jobs/h, exclusive device-hours 0.209722, reserved VRAM 3.675556 GiB-h, stranded VRAM 1.761111/1.734444 GiB-h, incompatible idle VRAM 0.757778 GiB-h each, deadline attainment 28.75% both, Jain admission index 1.0 both. 6222/6224 checks with single-run mean host decision overhead 0.240/0.301 microseconds. Raw trace: artifacts/benchmarks/simulated-gpu-placement-heterogeneous-order-2026-12-20.json. The preceding capacity-ordered trace gave identical placement for both policies, preserved separately in simulated-gpu-placement-2026-12-20.json. The results are a limited toy simulation and do not imply physical utilization, total scheduler DB overhead, statistically significant improvements, or GPU-hour savings. Production scheduling only implements first fit; the alternative exists solely in this simulation.

## Phase 5 benchmark expansion plan

Preserve both seed-42 raw traces and their original metrics. The following experimental matrix will use identical trace inputs for each policy and retain every run. Choose seeds before running (e.g. 11, 23, 42, 57, 101); use low, near-capacity and oversubscribed offered load measured as total requested device-time divided by available device-time over the arrival window. Vary burstiness, short versus long jobs, capacity and VRAM request distributions, precision compatibility, zero/low/high failure frequency and deadline/priority classes. Include intentionally fragmented workloads where small jobs compete with large memory requests, plus a representative mixed trace and quota-constrained tenants with distinct demand. Document the generator, parameters, retry behavior, and any legitimately available anonymized trace provenance. Do not tune the trace after observing a preferred policy.

- Simulation: report mean/p50/p95/p99 first-placement wait, makespan, completion throughput, deadline attainment, resource-time reserved by tenant/priority, stranded and incompatible idle capacity using the existing definitions, fairness across equal entitlement and demand, decision overhead, leaks and overcommit. Report distributions over seeds and include failures and censoring.
- PostgreSQL admission: time actual concurrent reservation and quota transactions from request through commit, including lock wait, rejection, rollback and retry. Measure throughput and latency percentiles by concurrency level and contention. Track active reservations and committed logical estimates before and after controlled failures. The durable `scheduling_events` timestamps provide arrival-to-admission and authority-to-reclamation intervals; elapsed worker compute and restore times come from worker events. Record instrumentation overhead.
- Physical CPU: use approved Docker image, identical resource requests, actual cgroup constraints, checkpoint interval and fault timing. Record confirmed container-removal latency, recovery duration, steps retained and peak resource measurements separately from logical reservations. Use repeated matched restart-from-zero controls before claiming checkpoint savings. Local CPU results cannot establish GPU performance.
- Approved physical GPU later: measure GPU-memory and compute telemetry, failure-to-recovery, training recomputation avoided, model quality and actual inference TTFT/TPOT/goodput. Public price research and explicit cost authorization precede paid experiments, with measured usage and billed costs tracked separately.

No new simulation comparison or hardware performance benchmark was executed in the current correctness milestone.

### Actual local CPU correctness samples (2026-12-21)

Measured the two controlled recovery jobs in the final 137-test regression using database `scheduling_events` timestamps and worker-reported checkpoint restore duration. Both used the approved ARM64 Linux CPU image, one CPU quota, 1 GiB RAM, swap disabled, 12 optimizer updates with a checkpoint every four, six-second lease, and the same generated dataset. Both preserved four updates and recovered from step 4 to 12. The final held-out validation loss was 0.45342618227005005 and accuracy 0.78125 over 128 examples for each. Prior exact CPU-state equivalence tests also ran; these two new samples compare completion step and measured validation only.

| Controlled fault | Restore (s) | Expiry detected to ready (s) | Expiry detected to completion (s) | Container removal relative to expiry (s) |
| --- | ---: | ---: | ---: | ---: |
| Broker + supervisor killed, runtime unavailability injected | 0.003393 | 2.439056 | 2.740446 | +0.858637 |
| Worker container SIGKILL, broker cleanup | 0.003044 | 2.381250 | 5.948541 | -4.121837 |

Raw durable event lineage in `tensorramp_test` job IDs `1a1a85c8-a100-40e0-928e-0d21a8786356` and `22cb638c-0915-4642-af56-db5ede987576`. The expiry clock starts at the `attempt_expired` audit event, not fault injection. The negative removal interval reflects verified removal before lease expiry, with capacity held until authority ended. Different deliberate checkpoint acknowledgement pauses affect completion time, so the rows are correctness samples, not a comparative performance benchmark. All eight physical reservations from the final run were released. No new simulated placement comparison, real GPU performance or monetary savings measured.

## Persistent policy matrix (2026-12-21)

The original seed-42 80-job artifacts remain unchanged. New `scripts/benchmark_scheduler_policies.py` predeclares seeds 11, 23, 42, 57, 101 and three arrival scenarios (600 s low load, 230 s moderate load, 60 s high bursty load). Each has 80 synthetic jobs with identical input traces across all six policies. Mean offered device loads (requested no-failure GPU-seconds divided by four devices times arrival-window seconds) are 0.46, 1.17 and 4.36. Durations mix 3–10 and 15–35 seconds, with tenant weights 1/2/3 and distinct hard CPU/RAM/GPU/VRAM quotas. Four devices are 40/12/24/16 GiB with heterogeneous precision support, shared 12 CPU cores and 64 GiB RAM. VRAM requests span 4–40 GiB, CPU 1000–4000 millicores, RAM 4–16 GiB. Priority classes are 0/20/60/100, synthetic deadlines are shorter for high priority, failure rates predeclared at 5/15/25% with one retry restarting from zero at the midpoint. Policy settings for all traces are age increment 5 simulated seconds, protection at 45 seconds, history window 120 seconds. Workloads and failed jobs are unchanged across policies. The simulator calls the same pure ordering, dominant-score and device-ranking functions used in the PostgreSQL policy; its time advance, capacity and failure logic are an independent discrete simulation.

Run `.venv/bin/python scripts/benchmark_scheduler_policies.py --output artifacts/benchmarks/NEW.json`. Raw `artifacts/benchmarks/scheduler-policy-matrix-2026-12-21.json` preserves all 15 traces, 90 policy runs, per-job outcomes, allocation attempts, metrics and host timings. All 7,200 workload executions completed across repeated policy evaluations, and 1,026 failed attempts were injected across those runs. Zero leaks or overcommit violations were observed. These are simulated seconds and capacity, with no actual GPU allocation or billing.

Each number below is the arithmetic mean of the respective run statistic over 15 matched runs, including per-run percentiles rather than a pooled latency distribution. Wait is arrival to first placement. Retry-inclusive cumulative wait, individual class deadline rates, per-tenant resource-time and raw event intervals are also retained. Starvation count is jobs accumulating at least 45 seconds of eligible waiting across queue spells, including protected jobs that eventually ran. Excess duration sums eligible waiting beyond that threshold. The protected order prevents indefinite priority bypass conditional on eventual capacity and eligibility. The count is an operational threshold metric rather than proof of indefinite starvation.

| Ordering + placement | Mean wait (s) | p50 (s) | p95 (s) | p99 (s) | Deadline attainment | Makespan (s) | Jobs/hour (simulated) |
|---|---:|---:|---:|---:|---:|---:|---:|
| FIFO + first fit | 77.560 | 60.600 | 197.333 | 222.533 | 43.08% | 488.733 | 609.699 |
| FIFO + best fit | 74.867 | 61.400 | 188.333 | 220.733 | 44.25% | 482.600 | 616.795 |
| Strict priority + first fit | 72.337 | 45.067 | 209.200 | 293.000 | 53.17% | 490.533 | 606.370 |
| Aging + first fit | 123.610 | 118.733 | 261.467 | 284.800 | 34.83% | 555.267 | 524.894 |
| Fair share + first fit | 125.600 | 118.800 | 265.067 | 288.733 | 34.83% | 558.733 | 520.575 |
| Fair share + compatibility | 102.245 | 100.733 | 222.933 | 254.867 | 36.75% | 523.267 | 560.356 |

| Policy | Jobs above starvation threshold | Stranded VRAM (GiB-h) | Incompatible idle VRAM (GiB-h) | Mean host decision (µs) | Contested entitlement L1 deviation |
|---|---:|---:|---:|---:|---:|
| FIFO + first fit | 41.13 | 3.363 | 1.497 | 34.013 | .482 |
| FIFO + best fit | 40.20 | 2.936 | 1.337 | 33.537 | .487 |
| Strict priority + first fit | 32.53 | 3.374 | 1.528 | 34.290 | .425 |
| Aging + first fit | 49.47 | 3.847 | .726 | 48.839 | .490 |
| Fair share + first fit | 49.93 | 3.874 | .701 | 76.420 | .509 |
| Fair share + compatibility | 48.80 | 3.135 | .691 | 71.910 | .452 |

Stranded VRAM integrates unused capacity on exclusive occupied devices. Incompatible idle VRAM integrates idle device capacity when queued jobs exist and none match the device's VRAM/precision; shared CPU/RAM and quota contention are accounted separately in admission. Tenant resource-time integrates requested CPU/RAM/GPU/VRAM quantities over occupied intervals. For intervals when all tenants have queued demand, normalize each tenant's cumulative resource-time by cluster capacity, take its dominant dimension and divide by the sum of tenants' dominant values. Compare those shares to normalized tenant weights; the reported L1 deviation sums absolute deviations. The raw weighted Jain index uses weight-normalized dominant resource-time over the entire finite trace, and is approximately identical across these policies because all jobs and identical failed attempts complete. That metric cannot establish fair temporal access by itself. Host decision time includes simulated quota checks, ranking and placement, with no database call.

Strict priority improved aggregate deadline attainment and high-priority (100) attainment to 81.5% versus 35.8% FIFO, with worse low-priority attainment (38.5% versus 50.5%) and a longer p99 tail. The protection/drain policies can hold idle resources while a large old job waits for a compatible reservation to end; that trade-off increased mean wait and makespan in these traces. Compatibility placement improved fair-share mean wait and stranded VRAM relative to its first-fit version, and reduced contested entitlement deviation, but strict priority still had lower mean deviation on these workloads. No universally superior policy, actual GPU utilization or economic benefit is established. Detailed scenario and priority results are in the raw file. No traces were tuned after observing the results.

### Real PostgreSQL scheduling and admission latency

`HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/benchmark_postgres_scheduler.py --output artifacts/benchmarks/NEW.json` executes real reservation transactions on migrated dedicated `tensorramp_test`. The database guard restricts loopback port 55439 and test database name. Fresh simulated inventories/groups/jobs/tenants per case, no worker launches. Compare FIFO/first-fit and fair-share/compatibility, 1/4/8 concurrent requests, 12 pending jobs, two repeats in each of three scenarios (12 devices unrestricted, 2 devices, or 12 devices and one tenant limited to 2 jobs). Each request includes connection checkout, policy locking, queue/tenant/resource reads, admission and commit. The client measures latency through return from commit. Pool-row lock-query latency includes local SQL/network time plus lock waiting, and is not an isolated server-side wait statistic. Evaluation timing includes queries and Python policy ranking, admission timing includes allocator calls. Setup, fixture submission and post-run cleanup are excluded. Actual hardware is Apple Silicon ARM64 macOS 27.3, reported 10 CPU cores, Python 3.9.6, PostgreSQL 17.12 Docker Desktop, SQLAlchemy 2.0.40 and psycopg 3.2.9. Same local infrastructure; no additional package or image downloads.

The first one-shot protocol (`postgres-policy-matrix-2026-12-21.json`) issued one poll per group in each burst, 36 cases/432 transactions, 89 admitted and 343 returned no launch. Even ample-capacity pools underfilled when a different peer won selection and its one poll had already finished. The policy intentionally dispatches only for the winning group's caller, so a one-shot caller cannot guarantee full placement. Rather than altering workloads or discarding the sample, a second protocol repeated polls of unadmitted groups until no progress in a full round or all groups were admitted. Run the same command with `--poll-mode until_stalled`. Raw `postgres-policy-polling-matrix-2026-12-21.json` contains 36 cases/1,093 transactions, 192 successful and 901 no-launch responses, with all 144 feasible jobs in the ample-capacity cases and all 48 capacity- or quota-limited eligible placements admitted (12 or 2 per case respectively). Both protocols had zero leaks/overcommit, zero transaction failures. All benchmark-owned reservations were cancelled after measurements. Each raw sample records timing and whether admitted; the rejection label is the job's last recorded rejection reason after its run, not a per-poll audit label.

Continuing-poll protocol sample for ample inventory, combining two repeats per policy and concurrency, in milliseconds. Percentiles are nearest-rank over actual transaction samples. Pool lock and evaluation columns are measured component p95s. All 24 feasible jobs per cell were reserved, and sample count includes unsuccessful polls.

| Ordering | Concurrency | Samples | p50 | p95 | p99 | Pool lock query p95 | Evaluation p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| FIFO | 1 | 24 | 19.93 | 26.66 | 45.29 | 0.48 | 18.75 |
| FIFO | 4 | 104 | 32.92 | 68.64 | 75.51 | 49.06 | 16.24 |
| FIFO | 8 | 91 | 53.80 | 141.90 | 163.66 | 111.73 | 17.35 |
| Fair share | 1 | 56 | 16.15 | 24.11 | 25.74 | 0.46 | 16.94 |
| Fair share | 4 | 115 | 34.14 | 69.78 | 84.37 | 51.07 | 17.29 |
| Fair share | 8 | 87 | 56.99 | 145.68 | 168.72 | 116.41 | 18.30 |

At eight concurrent pollers, device and tenant contention cases also show p95 transaction latencies of approximately 144–154 ms and pool-lock query p95 of 117–124 ms. The pool row is a correctness coordination point and a throughput bottleneck; repeated deferrals amplify transaction count. Actual raw results preserve per-case throughput, evaluation, admission and lock component distributions, failure counts and capacity checks. These are host PostgreSQL reservation/control-plane measurements with simulated inventory. They do not measure scheduling actual GPU jobs or physical utilization. Future work should reduce redundant peer polling and queue scans while preserving the tested atomic admission and authority invariants.

#### Final-code repeat

After hardening launch-expiry timing, integer-microsecond history summation, and retry eligibility after delayed reclamation, the same continuing-poll protocol was repeated with unchanged workloads and bounds. Raw `artifacts/benchmarks/postgres-policy-polling-final-2026-12-21.json` contains 36 cases, 1,048 transactions, 192 admissions, 856 no-launch responses, zero leaks, zero overcommit and zero transaction failures. Every feasible slot filled in all cases. The earlier two raw files are retained. The following final-code measurements pool two repeats within each ample-inventory cell, in milliseconds.

| Ordering | Concurrency | Samples | p50 | p95 | p99 | Pool lock query p95 | Evaluation p95 | Requests/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| FIFO | 1 | 24 | 19.46 | 25.71 | 45.70 | 0.44 | 16.99 | 49.3 |
| FIFO | 4 | 75 | 34.66 | 69.99 | 88.96 | 50.01 | 17.21 | 63.7 |
| FIFO | 8 | 97 | 57.24 | 145.81 | 171.96 | 112.89 | 18.44 | 59.0 |
| Fair share | 1 | 56 | 16.14 | 23.86 | 25.63 | 0.47 | 16.42 | 58.6 |
| Fair share | 4 | 96 | 36.57 | 72.97 | 82.72 | 53.42 | 17.15 | 62.5 |
| Fair share | 8 | 95 | 58.18 | 142.40 | 180.73 | 116.91 | 18.30 | 57.6 |

Final-code eight-poller device-contention p95 was 141.12/148.29 ms (FIFO/fair share), and tenant-contention p95 145.80/152.53 ms. Every device/tenant-limited case admitted exactly two jobs per repeat. Poll counts and latency vary with concurrent call order. Repeated admission deferrals and lock serialization remain measurable engineering costs. These runs measure the control plane with simulated resources, with no physical GPU scheduling or monetary consumption.

### Peer activity batching (2026-12-22 UTC)

The same unchanged `--poll-mode until_stalled` script was run immediately before and after replacing per-peer activity reads with one grouped query per arbitration. Raw before and after samples are `artifacts/benchmarks/postgres-contention-copilot-before-2026-12-22.json` and `artifacts/benchmarks/postgres-contention-copilot-peer-batching-2026-12-22.json`; the prior baseline remains unchanged. Each run has 36 cases and 192 admissions; before/after had 1,060/1,027 transactions, 868/835 no-launch responses and zero reported leaks or overcommit violations. All feasible slots filled. Two repeats per cell remain too few to establish a reliable performance improvement; concurrent ordering varies.

Ample-inventory samples, pooled over two repeats, milliseconds (nearest rank):

| Policy | Pollers | Before p50/p95/p99 | After p50/p95/p99 | Before/after transactions per admission |
|---|---:|---:|---:|---:|
| FIFO | 1 | 23.29/33.40/35.79 | 19.72/27.30/32.51 | 1.000/1.000 |
| FIFO | 8 | 54.88/142.91/162.35 | 61.37/152.93/185.18 | 4.042/3.792 |
| Fair share | 1 | 16.59/24.23/26.94 | 18.15/29.16/30.90 | 2.333/2.333 |
| Fair share | 8 | 65.01/159.54/204.17 | 51.62/137.59/155.19 | 3.708/3.583 |

Eight-poller lock-query p95 before/after was 113.28/116.53 ms FIFO and 126.11/107.38 ms fair share; that client-side measure includes query overhead, not just server lock wait. FIFO p95 and p99 worsened in this repeat while fair share improved; neither result establishes a general speedup. Candidate queries, dispatch delay and server-side lock wait were not instrumented. Read-only EXPLAIN ANALYZE on a completed generated case found indexed pool/group and job lookups, but zero remaining queued candidates: it does not characterize a populated candidate queue or justify an index. No bounded candidate scan, dispatch queue or notification mechanism was implemented.

## Cooperative CPU preemption comparisons (2026-12-22 UTC)

The earlier 80-job and 90-run GPU inventory simulations and real PostgreSQL policy latency artifacts remain preserved. This milestone uses a single physical local CPU slot and a separate synthetic timing model. No GPU operation, additional paid cost or GPU-hour estimate is involved.

### Predeclared modeled comparison

`.venv/bin/python scripts/benchmark_preemption_simulation.py --output artifacts/benchmarks/NEW.json` generates five fixed seeds 11/23/42/57/101, 30 paired traces per seed, and all three strategies on each identical trace. Each models one long job (32/48/64/96 updates), an urgent job (4/8/12 updates), checkpoint interval 4/8, per-update time .05/.1/.2/.3 seconds and arrival after an update within the middle 20–80% of the long job. Modeled start .8 s, stop .2 s, checkpoint .25 s and restore .05 s are explicit assumptions; each modeled urgent deadline includes its own service duration plus three seconds. Nonpreemptive runs the long job first. Restart-zero interrupts immediately at the arrival optimizer boundary and repeats completed updates after urgent completion. Cooperative waits for the periodic checkpoint and avoids an interruption when the remaining work is too short relative to the assumed costs. These assumptions are held constant and are independent of the actual CPU measurements. Resource-time charges the continuously occupied one-slot timeline including modeled setup/stop.

Raw `artifacts/benchmarks/preemption-simulation-2026-12-22.json` contains all 150 paired workload traces, 450 outcomes, per-case resource-time, deadline and work-count data, and distributions. All cases complete both jobs. The model has one exclusive slot and sequential intervals, with no physical worker launch.

| Mode | Mean urgent wait (modeled s) | p95 urgent wait | Urgent deadline attainment | Mean low completion | Mean makespan | Mean recomputed updates |
|---|---:|---:|---:|---:|---:|---:|
| Nonpreemptive | 5.680 | 13.45 | 26.67% | 12.029 | 14.675 | 0 |
| Restart zero | .200 | .20 | 100.00% | 21.224 | 21.224 | 29.307 |
| Cooperative | 1.697 | 4.00 | 84.00% | 14.331 | 15.277 | 0 |

Cooperative interrupted/resumed 86 of 150 traces and preserved mean 19.173 updates over the entire trace set (including the 64 cases without interruption). Restart-zero interrupted all 150, with re-execution from zero. Faster urgent response under immediate restart trades against larger recomputation and low-job completion cost. The heuristic chooses a subset of beneficial cases; the simulation cannot establish actual hardware savings or guarantee deadline attainment.

### Actual controlled CPU experiments

The new local image `sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6` derives from the approved original image solely by replacing the worker protocol source. CPU limits are one CPU, 1 GiB RAM, swap disabled on ARM64 Docker Desktop, with real local PostgreSQL authority. The matched experiments use the deterministic synthetic MLP, long job 32 updates, urgent job 4, periodic checkpoint every 4, and deliberate 1.5 s broker checkpoint acknowledgement pauses for controlled arrival/fault timing. The urgent workload is submitted after observing victim step 8. Actual API submission timestamps reflect runtime variability. Both jobs use the same logical tenant with quota sufficient for both requests, and actual pool capacity permits one at a time. Urgent deadline threshold eight seconds from actual job arrival was fixed for the matched comparison protocol. Six-second leases and .1-second heartbeat/polling. The exact interrupted/resumed or restarted final CPU state and validation match the uninterrupted same-image reference. The checkpoint and actual termination clocks come from PostgreSQL events, and worker restore/publication durations come from trusted broker events.

The nonpreemptive control disables preemption with identical priority ordering and workload. The restart-zero control uses an explicit test-owned cancellation at the next observed step 12 checkpoint, preserves that job's evidence and submits a separate identical new job to train from zero. There is no forced scheduler eviction path. Cooperative requests are authorized by the actual pool scheduler, stop at the next eligible nonfinal periodic checkpoint and resume the same job. The stress variant kills and restarts the supervisor after the request, with the existing broker continuing. Separate process tests inject timeout, normal completion/cancellation races, broker death, checkpoint rollback and independently recovered exit proof. These are correctness and timing experiments with deliberately introduced checkpoint pauses; the modeled and measured results must remain separate from actual GPU preemption or economic savings.

The raw measured results are in `artifacts/benchmarks/preemption-cpu-2026-12-22.json`. The collector `scripts/collect_cpu_preemption_metrics.py` reads the recorded comparison events and verifies their dedicated PostgreSQL test lineage, successful final results, released reservations and nonoverlapping exclusive allocations. There are 13 actual comparison samples: one exploratory sample before the final commit guard, three matched samples per mode and three cooperative supervisor-restart samples. The matched summary excludes the exploratory and supervisor-restart samples. One set of four comparisons was collected from the first complete regression, whose unrelated stale-lease test failed; those four comparisons themselves passed and are retained with their original stage label.

| Actual CPU mode (n=3 each) | Mean urgent queue wait (s), range | Urgent deadlines met (8 s) | Mean low completion (s) | Mean makespan (s) | CPU slot reserved time (s) | Recomputed optimizer updates |
|---|---:|---:|---:|---:|---:|---:|
| Nonpreemptive | 11.459 [11.262–11.660] | 0/3 | 15.022 | 18.418 | 18.397 | 0 |
| Restart zero | 1.552 [1.461–1.636] | 3/3 | 23.521 | 23.521 | 23.486 | 12 |
| Cooperative | 3.365 [3.303–3.401] | 3/3 | 20.298 | 20.298 | 20.250 | 0 |

Each cooperative run preserved 12 updates, had one voluntary interruption and one resumption, and achieved exact agreement with the uninterrupted reference through step 32. Final validation loss 0.2722495496273041, accuracy 88.28125% (128 examples). The restart-zero control repeated 12 completed updates. All comparisons used exclusive one-CPU reservations; slot seconds are logical reservation durations, not measured CPU utilization. The mean cooperative policy evaluation was 19.56 ms (range 14.29–29.34), checkpoint publication 28.41 ms (23.45–36.27), request to accepted checkpoint 2.499 s (2.441–2.545), request to confirmed termination 2.927 s (2.889–2.960), termination to urgent allocation 0.354 s (0.319–0.407), subsequent victim allocation to worker ready 1.205 s (1.197–1.214), checkpoint restoration 3.190 ms (3.150–3.212). Supervisor-restart stress runs had urgent waits 3.268–3.323 s and request-to-termination 2.827–2.897 s with equivalent recovery. No reservation leaks or overcommit in these comparison samples. The nonpreemptive control had shortest makespan, restart-zero shortest urgent wait, and cooperative combined successful urgent deadlines with preservation of training progress. Three deliberately controlled repetitions are insufficient for general performance claims. Preserve the existing real PostgreSQL contention baseline (p95 145.81/142.40 ms at eight pollers) for the next optimization milestone.

### Scheduling contention repeat after dispatch changes

The existing `scripts/benchmark_postgres_scheduler.py --poll-mode until_stalled` workload was repeated with unchanged 36 cases, simulated GPU inventory and test PostgreSQL. Raw results are `artifacts/benchmarks/postgres-contention-dispatch-2026-12-22.json`. It issued 1,067 transactions for 192 admissions (5.56 transactions per admission), filled all feasible slots, and reported zero reservation leaks or overcommit. With eight pollers and ample inventory, FIFO p50/p95/p99 were 84.24/228.51/307.99 ms, and fair-share were 94.66/234.90/288.76 ms. Pool-lock query p95 was 182.71/190.98 ms. The preceding peer-batched run was 1,027 transactions for 192 admissions, FIFO 61.37/152.93/185.18 ms, fair-share 51.62/137.59/155.19 ms. This sample is slower on both policy tails, and does not establish an improvement.

The unchanged benchmark exercises the simulated GPU scheduling path. Durable dispatch is currently enabled for policy-bound local CPU services, so these numbers do not measure its ownership or broker startup overhead. The prior before-and-after peer batching results and test records are preserved. Use a controlled, separately instrumented CPU dispatch workload before drawing performance conclusions about dispatch.

### Local CPU reservation and dispatch ownership contention

`PYTHONDONTWRITEBYTECODE=1 .venv/bin/python scripts/benchmark_cpu_dispatch.py --output artifacts/benchmarks/postgres-cpu-dispatch-2026-12-22.json` uses the dedicated migrated test database and the existing enrolled local Docker CPU pool. The pool has one 1,000-millicore/1-GiB reservation slot. Twelve fresh jobs per mode each receive a burst of eight concurrent `reserve_next` callers in one group. The dispatch mode adds eight concurrent ownership claim calls after admission. No container or training worker is launched. Every reservation is cancelled after measurement and no existing data is cleared. The workload and repetitions were fixed before examining results. Raw samples, host and PostgreSQL versions, job identifiers and timings are preserved in the artifact. The client measures full transaction completion and the pool-lock query includes local database time as well as lock waiting.

| Mode | Admission samples | Admissions | Polls per admission | Scheduling p50/p95/p99 (ms) | Pool-lock query p95 (ms) | Ownership p50/p95/p99 (ms) |
|---|---:|---:|---:|---:|---:|---:|
| Reservation only | 96 | 12 | 8 | 23.10 / 37.75 / 44.19 | 16.74 | — |
| Reservation plus dispatch | 96 | 12 | 8 | 23.70 / 28.95 / 29.85 | 18.24 | 17.42 / 24.50 / 26.54 |

Each ownership burst produced one claim and seven no-claim responses. Both modes had zero active reservations at each sample's end and no overcommit violations. Eight calls per admission are imposed by this burst protocol and are not a measurement of normal service polling. The modes were run sequentially, and twelve repetitions do not establish a policy performance improvement. Ownership timing ends at its PostgreSQL commit and excludes broker launch, acknowledgement and worker startup. Those stages are exercised by process tests, not represented by this microbenchmark. The existing 36-case simulated inventory benchmark remains the comparable cross-policy baseline.

During the final full regression, `scripts/collect_dispatch_process_timings.py` selected 29 epoch-one CPU dispatches that reached a real worker-ready event and whose physical reservations were subsequently released. It measures from the PostgreSQL dispatch-row creation timestamp, within the reservation transaction, to the committed attempt acknowledgement and to the worker-ready event. The acknowledgement timestamp is recorded inside the claim transaction immediately before commit. Dispatch-to-acknowledgement p50/p95/p99 were 0.386/0.395/0.418 s, and dispatch-to-ready p50/p95/p99 were 1.197/1.215/1.246 s. These are observational timings across mixed process tests, including recovery and deliberate checkpoint pauses, with no controlled baseline. They exclude queue waiting before dispatch creation and omit intentional owner-reassignment samples. They do not measure GPU workloads or prove a general performance improvement. Raw rows and selection criteria are in `artifacts/benchmarks/cpu-dispatch-process-observations-2026-12-22.json`.

### Paged candidate selection and equivalent-group delivery (2026-12-22 UTC)

The same 36-case `--poll-mode until_stalled` simulated-inventory PostgreSQL benchmark was rerun without changing its workload dimensions (192 admissions). Raw results are in `artifacts/benchmarks/postgres-contention-bounded-dispatch-2026-12-22.json`. It recorded 1,051 poll transactions, 859 no-admission responses (5.474 transactions/admission), 9,526 candidate rows examined across 1,051 pages, and zero reservation leaks or overcommit violations. The 12-job benchmark cases each used one candidate page; separate 65-job real-PostgreSQL tests crossed the page boundary.

At eight pollers with ample inventory, candidate query latency p50/p95/p99 was 51.32/131.70/152.72 ms for FIFO and 57.06/136.89/152.30 ms for fair share. Client-observed pool-lock query p95 was 100.82/110.25 ms. The immediately prior dispatch-path comparison recorded FIFO 84.24/228.51/307.99 ms and fair share 94.66/234.90/288.76 ms; the earlier peer-batching sample recorded p95 152.93/137.59 ms. Small concurrent samples vary, so these numbers do not establish a general speedup. Candidate scanning now avoids full result-list materialization, but still examines the complete eligible queue and holds the pool lock through each scan. The benchmark's candidate-row/page fields are per-call work, not a row-limit or candidate cap.

The synthetic 4,096-queued-row `EXPLAIN (ANALYZE, BUFFERS)` used the new `ix_supervised_group_job` index-only scan with the primary-key merge join and fetched 64 candidate rows in 0.149 ms (64 heap fetches, 252 shared buffer hits). The rolled-back raw plan is `.local/phase5-bounded-candidate-explain-2026-12-22.txt`; this is a query-plan sample, not the benchmark workload or a forecast of larger-queue latency.

The repeated isolated CPU reservation/dispatch benchmark is `artifacts/benchmarks/postgres-cpu-dispatch-bounded-2026-12-22.json`: 12 admissions per mode, 96 concurrent reservation polls per mode, eight polls/admission by construction and zero leaks/overcommit. Reservation-only scheduling p50/p95/p99 was 23.79/38.46/44.37 ms; reservation plus dispatch was 23.50/29.21/29.68 ms. Ownership claim p50/p95/p99 was 29.90/53.21/63.23 ms over 96 calls, higher than the earlier 17.42/24.50/26.54 ms. This method does not launch workers, so it cannot be compared to worker readiness.

The initial four actual cross-group CPU process observations are preserved in `artifacts/benchmarks/cross-group-dispatch-process-observations-2026-12-22.json`. A subsequent six-sample collection, including those observations, is `artifacts/benchmarks/cross-group-dispatch-process-observations-final-2026-12-22.json`; dispatch-row creation to acknowledgement p50/p95/p99 was 1.071/1.100/1.100 s and to worker-ready 1.909/1.926/1.926 s. The sample includes receiver supervisor startup, uses one local CPU worker, and has no controlled same-group baseline; it is not a GPU or multi-worker result. Ownership-query latency, process delivery latency and the simulated-inventory scheduler benchmark measure different paths and must not be equated.

The remaining bottleneck is full-queue work and pool-row lock duration when later feasible candidates must be discovered, especially with per-candidate quota previews or strict-priority preemption. The 64-row fetch batch bounds ordinary row materialization per query; it does not bound total database work or transaction duration.

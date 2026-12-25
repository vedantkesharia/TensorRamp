# Manual Kaggle LoRA/QLoRA comparison evidence

## Result and scope

The manually executed v4 comparison passed the existing LoRA, QLoRA and cross-method validators. Both method archives contain a completed one-update smoke, an uninterrupted 0→8 control, an interrupted 0→4 run, and a 4→8 resumed run. The same pinned workload, frozen selections, reported runtime and session were used for both methods. This is a one-seed pilot with eight examples per held-out split and one run per method, not statistical evidence or a production benchmark.

The original downloaded files remain unchanged:

| File | Size | SHA-256 |
|---|---:|---|
| `output_qlora/qlora-comparison-result.zip` | 66,475,860 bytes | `47ca6266faf87c9e1283cc43fc876cf24217baf57cfff549148197af818cf0df` |
| `output_qlora/qlora-comparison-kaggle-v4.ipynb` | 64,310 bytes | `5560eff618c477cc22c6f3f1c1d627d17e1123230f8d060745e4b4d00433596d` |

Archive paths, sizes, and hashes were inspected with bounded, non-extracting ZIP reads. The outer archive contains exactly four regular, non-duplicate paths; its CRC, manifest size/hash records, and equality with the separate safe extraction were verified. Each nested method archive contains 12 regular files, with no unsafe paths or symlinks; all member sizes, CRCs and hashes were checked. Each method's four stage bundles and its method report passed the existing validator; the paired validator also checked settings, histories, selections, runtime, hardware and session agreement. No serialized `state.pt` was loaded to establish integrity. Hashes prove consistency with the included manifests, not the identity or trustworthiness of the producer.

### Outer archive inventory

The outer `comparison-manifest.json` is 389 bytes, SHA-256 `ca94703226eef714f516204722f229597cf0306a7b83f75cf9b9b4fcbe40534a`. It binds the other three files:

| Path | Size | SHA-256 |
|---|---:|---|
| `comparison.json` | 11,027 bytes | `a2188554155497c5771d8adca51a73a5f21abd24e749baf8af10074de817e5b1` |
| `lora-comparison.zip` | 33,206,908 bytes | `3ee7a3719164c11e6b12f689ffcd7bced495be9ec729c4d59c4e1e2d202b151f` |
| `qlora-comparison.zip` | 33,257,054 bytes | `bd302b0ecab759beb20a7619953acca8e698a950ec895c254501404856016c05` |

Each method archive has 12 members and 33,205,550 / 33,255,696 uncompressed bytes, respectively. Their internal manifests are 1,304 bytes each and bind the other 11 members.

### LoRA archive members

| Path | Size | SHA-256 |
|---|---:|---|
| `smoke.zip` | 6,636,193 | `aa7b2c7cd8084f97d597ed460c573ea5a501edea3f1380dca9727025cbb0be7b` |
| `uninterrupted.zip` | 13,267,202 | `90e1fc69143c82e7274a23615152e8c013389652df4d25d3f6d0cf0f3da8097f` |
| `interrupted.zip` | 6,637,200 | `92937b5d3eb239f0c97283893fd20a3d3759f24f76c574488688f20fd505b43e` |
| `resumed.zip` | 6,655,234 | `cafa6fe94f7e5a9a92c8c6647a72e72866c7c26c6f6f3dbc48eb09cfdf50f5d6` |
| `smoke.telemetry.json` | 250 | `542c8422382532cc25c2f570559d8667ab084eea9e588c1eb533c01038d6a89f` |
| `uninterrupted.telemetry.json` | 290 | `a5c6756fd1d6c2fd988674bc7d2ca6ac53c5d13ae36d550364a2079047506a84` |
| `interrupted.telemetry.json` | 250 | `44c2a5d90d81509d896cd3050169bf320af0c69c34644d8f40cee906e1ce3182` |
| `resumed.telemetry.json` | 322 | `28ee70916aa638dabd2e1bf246a24b007945e05348fb0b32b7a6aa69486ef96e` |
| `hardware.json` | 809 | `cb22a328722d0ec3e6384e8f60d0e53d773bc5d7b2ec2d2ecc8c1682ab5e8f54` |
| `session.json` | 89 | `341af3a63ed6824e392439c7d54cf263ff906333e5521d4b4ab2faf0a447dcfc` |
| `comparison.json` | 6,407 | `ec57245390960c4165b3772e41e10a572619369c6b35fb368cf5e2f1958a96cd` |
| `comparison-manifest.json` | 1,304 | `723c988462069d27def18419efba2e30923c906d0c12a25ae767600d8728afde` |

### QLoRA archive members

| Path | Size | SHA-256 |
|---|---:|---|
| `smoke.zip` | 6,645,683 | `8b66b2a803895537961e086956c58c06e4ee585bfa7af237fb7f32e541f75f68` |
| `uninterrupted.zip` | 13,284,996 | `1c94d0d5653dc7d5bb1eb9883825cdae6062e8236ab602a1f6545f5a21c1f3fe` |
| `interrupted.zip` | 6,646,688 | `fdcbecfacdfc6e6db4bd23de16f93d226e2518c0ae1f1852c1f2f614cf15fcab` |
| `resumed.zip` | 6,668,599 | `8466e6b354de7ecea146c631d876e932e27a6fe96af70939a5ba691cefbe5956` |
| `smoke.telemetry.json` | 250 | `cf7b1c0c1ac2876e624bc673660b17ca12533093c2238a9b78b093076061d125` |
| `uninterrupted.telemetry.json` | 290 | `d979b509ba256cc84f5b723619ea7c83fd9bcdc7308225c5e8a3dc5c0195b7f9` |
| `interrupted.telemetry.json` | 250 | `530818ad5ea509f7eaa3802919196937797e9a6931d612c6fcc3812e5682369b` |
| `resumed.telemetry.json` | 321 | `fff4f757b200b8014274a5dbe55256b3202ff61a4412ff271e2d7082202d601e` |
| `hardware.json` | 809 | `cb22a328722d0ec3e6384e8f60d0e53d773bc5d7b2ec2d2ecc8c1682ab5e8f54` |
| `session.json` | 89 | `341af3a63ed6824e392439c7d54cf263ff906333e5521d4b4ab2faf0a447dcfc` |
| `comparison.json` | 6,417 | `14069cccce32a4cf22205db2bcd707c707f338de1ffba9eba97d7028cce76653` |
| `comparison-manifest.json` | 1,304 | `b26fbe66880ebff37fef8d05b32a0c811870f354206d92f5cfcf214f54bdc7bb` |

Safe validated working copies remain under the ignored `.local/qlora-v4-evidence-verified-20251225/`; the two original downloads were not rewritten.

## Workload, method and runtime

Both arms used model/tokenizer `Qwen/Qwen2.5-0.5B-Instruct` revision `7ae557604adf67be50417f59c2c2f167def9a775`, dataset `LiquidAI/structured-extraction` revision `8e75ddc465f0785ff1030eb2e0aecfce695e3130`, training seed 42, data-selection seed 23, 32 selected training examples and 8 each for validation, test and unseen evaluation. One run per method; each held-out split was evaluated once per baseline and completed stage. Training settings were matched: eight optimizer updates, interruption at step 4, rank 8/alpha 16/dropout 0.05, q/v projection targets, AdamW at 2e-4, microbatch 1, accumulation 4, sequence context 1024, FP16 compute and gradient checkpointing.

LoRA used the FP16 base. The QLoRA manifest/report records `load_in_4bit=true`, NF4, double quantization, FP16 compute, and bitsandbytes **0.50.0**. Its runtime record and one-update training smoke validate this configuration on the reported session; this is not a guarantee for other Kaggle images or future sessions.

| Runtime item | Recorded value |
|---|---|
| Platform/runtime | Kaggle notebook; Python 3.13.16 |
| Assigned GPUs | Two Tesla T4s; both were allocated, not one |
| Assigned GPU identities | GPU-A (selected); GPU-B (assigned, not selected) |
| Selected and visible GPU | GPU-A; exactly one CUDA-visible device in the training report |
| Reported device memory | 15,360 MiB total and 14,912 MiB free per assigned T4 in the inventory |
| Driver / CUDA / Torch | 580.178.04 / 13.0 / 2.11.0+cu130 |
| Transformers / Datasets / PEFT / Accelerate | 4.51.3 / 3.6.0 / 0.15.2 / 1.6.0 |
| NumPy / Safetensors / JSON Schema / bitsandbytes | 2.2.6 / 0.5.3 / 4.23.0 / 0.50.0 |
| Parameter accounting | 494,573,440 total; 540,672 trainable (0.1093%); 494,032,768 frozen |

The LoRA and QLoRA report records, per-stage histories, manifests, frozen-selection files, hardware inventory and session timestamps agree. The resumed stages report restoration of adapter, optimizer, scheduler, scaler, RNG and sampler state. The resumed history follows the corresponding interrupted step-4 history; no step was recomputed. The reported maximum absolute adapter differences between uninterrupted and resumed endpoints were **0.000614183** (LoRA) and **0.000554072** (QLoRA). Maximum per-step absolute loss differences were **0.000718572** and **0.000266247**. These are nonzero numerical differences, not deterministic equality.

Ephemeral Kaggle GPU UUIDs are pseudonymized as GPU-A/GPU-B in this summary; the preserved raw notebook and archive remain local and ignored.

## Training, evaluation and checkpoint measurements

`Training seconds` and input-token throughput below cover training only. `Stage duration` is the recorded workload duration for that stage, including its evaluations and checkpoint operations, but excluding earlier environment setup, dependency/model/data downloads, and the complete Kaggle session setup. GPU memory is peak allocated / peak reserved by the PyTorch allocator, converted from bytes using 1 GiB = 2^30 bytes; allocated and reserved are separate measures.

| Stage | LoRA updates | LoRA training s / input tokens/s | LoRA stage s | LoRA peak allocated / reserved GiB | QLoRA updates | QLoRA training s / input tokens/s | QLoRA stage s | QLoRA peak allocated / reserved GiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Smoke | 0→1 | 1.450 / 2,209.9 | 4.489 | 2.519 / 4.367 | 0→1 | 1.899 / 1,688.0 | 2.586 | 2.563 / 4.305 |
| Uninterrupted | 0→8 | 7.906 / 3,199.6 | 124.792 | 2.660 / 6.035 | 0→8 | 10.708 / 2,362.5 | 221.044 | 2.706 / 5.973 |
| Interrupted | 0→4 | 4.227 / 3,069.2 | 7.273 | 2.660 / 6.035 | 0→4 | 5.791 / 2,240.5 | 6.479 | 2.706 / 5.973 |
| Resumed | 4→8 | 4.091 / 3,011.5 | 121.552 | 2.583 / 4.400 | 4→8 | 5.529 / 2,228.4 | 220.792 | 2.628 / 4.340 |

Mean generation times below are per example; each split contains eight examples. The total is the sum of those measured generation times across the 24 held-out examples. It excludes model load, setup and other evaluation orchestration. The recorded full-stage duration is the broader measure above.

| Evaluation | LoRA baseline | LoRA uninterrupted | LoRA resumed | QLoRA baseline | QLoRA uninterrupted | QLoRA resumed |
|---|---:|---:|---:|---:|---:|---:|
| Test mean seconds/example | 3.665 | 5.484 | 5.396 | 8.595 | 9.259 | 9.519 |
| Validation mean seconds/example | 4.097 | 4.519 | 4.480 | 7.708 | 8.049 | 8.260 |
| Unseen mean seconds/example | 4.126 | 4.201 | 4.369 | 7.576 | 8.881 | 8.982 |
| Generation total across 24 examples (s) | 95.109 | 113.637 | 113.965 | 191.029 | 209.513 | 214.087 |

Checkpoint save times are reported seconds from stage telemetry; payload size is the sum of the four files in that checkpoint directory, including `state.pt`. The size/hash validators checked these files without deserializing `state.pt`.

| Method / path | Checkpoint saves (step: seconds; payload bytes) | Restore-call seconds |
|---|---|---:|
| LoRA smoke | 1: 0.117454; 6,610,450 | — |
| LoRA uninterrupted | 4: 0.116280; 6,610,898; 8: 0.118004; 6,611,538 | — |
| LoRA interrupted → resumed | 4: 0.118026; 6,610,898; 8: 0.116223; 6,611,602 | 0.419174 |
| QLoRA smoke | 1: 0.155228; 6,614,930 | — |
| QLoRA uninterrupted | 4: 0.134443; 6,615,378; 8: 0.127048; 6,616,018 | — |
| QLoRA interrupted → resumed | 4: 0.144900; 6,615,378; 8: 0.140199; 6,616,146 | 0.471283 |

These are individual observed save and restore calls, not end-to-end recovery latency or a repeated estimate. Four optimizer updates were retained from the interrupted checkpoint and four more completed after restore for each method.

## Evaluation results

Rates are reported directly from the validated comparison report. “Exact” is normalized exact match. Each value is one evaluation over eight examples (field accuracy is computed across fields and need not be an integer multiple of 1/8). The resumed metrics equal the corresponding uninterrupted metrics in the saved summaries.

| Split | Method | Baseline JSON / schema / exact / field | Uninterrupted JSON / schema / exact / field |
|---|---|---|---|
| Test | LoRA | 75% / 50% / 12.5% / 54.17% | 50% / 12.5% / 0% / 26.39% |
| Test | QLoRA | 25% / 12.5% / 0% / 12.50% | 37.5% / 0% / 0% / 29.17% |
| Validation | LoRA | 62.5% / 37.5% / 0% / 49.33% | 50% / 50% / 0% / 34.67% |
| Validation | QLoRA | 25% / 12.5% / 0% / 9.33% | 50% / 25% / 0% / 37.33% |
| Unseen | LoRA | 50% / 50% / 0% / 33.33% | 75% / 50% / 0% / 46.38% |
| Unseen | QLoRA | 37.5% / 0% / 0% / 20.29% | 50% / 0% / 0% / 26.09% |

QLoRA and LoRA baselines are each evaluated using their own base representation (4-bit QLoRA base versus FP16 LoRA base); the baseline is not shared. The small single-seed held-out samples show mixed metrics and do not support statistical significance, a general quality or parity claim, or a recommendation about which method is better.

## Comparable differences and caveats

For the matched uninterrupted controls, percentage difference is `100 × (QLoRA − LoRA) / LoRA`; negative means lower QLoRA value. Raw observations are primary:

| Control measurement | LoRA | QLoRA | QLoRA relative difference |
|---|---:|---:|---:|
| Training wall time | 7.906 s | 10.708 s | +35.4% |
| Input-token throughput | 3,199.6 tokens/s | 2,362.5 tokens/s | −26.2% |
| Full measured stage duration | 124.792 s | 221.044 s | +77.1% |
| Peak allocated memory | 2.660 GiB | 2.706 GiB | +1.7% |
| Peak reserved memory | 6.035 GiB | 5.973 GiB | −1.0% |
| Held-out generation time, 24 examples | 113.637 s | 209.513 s | +84.4% |

The generation-time comparison uses identical examples and the reported per-example generation means, but not setup/model-load time. The stage-duration difference includes training, evaluation and checkpoint activity. The memory percentages compare allocator peaks, not GPU utilization or total physical memory use. These are single-run differences, not stable performance estimates. In this run the measured QLoRA allocated peak was slightly higher, not lower; no memory-saving claim is supported.

## Session, notebook edits and shutdown evidence

The session record gives `2026-12-25T03:00:45Z` as its start and `2026-12-25T05:00:45Z` as its 120-minute deadline. Notebook output records QLoRA completion with 5,809 seconds remaining, LoRA completion with 5,378 seconds remaining, and finalizer output with 5,373 seconds remaining. If the supplied start is accurate, the finalizer ran about 30 minutes 27 seconds after it. This supports that the recorded validation/export ran before the recorded deadline; it does **not** establish actual Kaggle session shutdown, account quota consumption or billed cost.

The executed notebook has seven code cells and no cell output of type `error`. Comparing code-cell sources with the generated v4 notebook finds one manual source edit, Cell 1: the session start, private source mount and run/download gates were filled in. The rest of the generated code was unchanged. Output includes a bitsandbytes warning that inner dimension 16 was not aligned for its fast kernel and it fell back to a slower implementation, plus PyTorch's checkpoint `use_reentrant` warning. Neither warning stopped the recorded stages; their performance impact was not separately measured.

The user ran this experiment manually on Kaggle. TensorRamp did not start a GPU session or upload the evidence. Two T4s were assigned even though only one was exposed to training; this must not be described as a one-GPU allocation. No independent Kaggle account quota or shutdown telemetry is available.

## Registry and MLflow tracking

Migration **0030** adds an additive `experiment_comparison_pairs` record linking the two separately validated method-specific comparison records; existing single-method comparison contracts remain unchanged. The pair was registered transactionally and an exact repeat import returned the same IDs. A rollback-only import attempt restored its pre-import row counts. Pair ID: `9ea5cb0b-4d99-5ed8-97a6-f276f29583a3`; LoRA comparison: `53469fb2-dc0d-5e28-bf59-91dbc439fd3e`; QLoRA comparison: `12c24c3f-c072-56c7-a73d-ab5dcfea1c23`. Each method retains its own job, four result records, 29 artifact-reference rows and manifest; the pair stores the shared report and bundle lineage. No execution attempt, worker, dispatch or resource reservation was created.

The development registry contains 18 results, 122 artifact references, three single-method comparisons and one pair. The earlier Kaggle pilot remains 3 results/18 artifacts; the earlier CUDA comparison remains 4/29. Development and dedicated test PostgreSQL were both at 0030 with no schema drift in the read-only migration check, and both had zero active resource reservations at the audit. The original pilot and CUDA evidence remain separate records.

Exactly eight new pair-specific outbox events were delivered to the existing loopback MLflow server. All eight remote runs were checked through the MLflow API for the pair ID, method, stage and `manual registry` tags, training/memory metrics and artifact-reference parameters; each has a distinct run ID. The three older manual events also remain delivered (11 development outbox events total, all delivered). MLflow received metadata, metrics and references only: artifact bytes were not uploaded or retrieved. The local server was stopped, and port 5105 was verified closed.

## Bounded next milestone: vLLM inference benchmark preparation

First implement a Mac-local benchmark client, measurement schema and fake OpenAI-compatible streaming endpoint; use synthetic request fixtures, no model downloads or vLLM installation. Test token accounting, event ordering, percentile calculations, request failures, concurrency and SLO/goodput aggregation. Keep this independent of scheduler simulation.

Only after separate CUDA/resource approval, use a pinned vLLM build and model revision on a verified single visible NVIDIA device. Match tokenizer, prompt/output-length distributions, sampling settings, request-arrival model and model revision across runs. Predeclare concurrency and offered load; perform and separately report warmup, cache state, cold-load time and measurement windows. Capture monotonic request-start, first non-empty output token, each subsequent token and completion timestamps. Report TTFT, per-request TPOT and inter-token latency, end-to-end latency, request/output-token throughput, errors, and goodput defined as completed requests satisfying predeclared TTFT/latency/quality SLOs divided by offered requests. Cross-check output token counts against the pinned tokenizer or server usage fields. Sample GPU process/device memory and vLLM KV-cache metrics throughout; distinguish them from allocator reserved memory. Preserve raw request/event records and repeat results with variability rather than reporting one favorable run.

Actual CUDA measurements require separately approved hardware, duration and $0-or-explicit budget; no CUDA session or vLLM inference is authorized or verified here. Managed worker execution additionally remains blocked on encrypted remote communication, secure credential delivery, complete job/tenant authorization, verified exclusive NVIDIA device isolation, and independent runtime termination/reclamation. An expired lease or worker report alone cannot release physical GPU capacity.

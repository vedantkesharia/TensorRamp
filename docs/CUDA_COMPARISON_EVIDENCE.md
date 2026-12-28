# Kaggle CUDA comparison evidence

## Validation scope and provenance

This report describes the user's manually executed `cuda_comparison_kaggle_t4x2_approved_45m.ipynb`; no GPU work was started by Copilot. The original five downloads and executed notebook remain untouched in `output_cuda/` and are preserved byte-for-byte in `.local/cuda-comparison-evidence-2026-12-22/downloads/`. The validated, separately unpacked copy is in the ignored `.local/cuda-comparison-evidence-2026-12-22/combined/`.

Preserved original files and SHA-256:

| File | SHA-256 |
|---|---|
| `cuda-comparison-result.zip` | `0e0f7dac59291f91ebfc8a1d102b167086f224a948dbbdf24f8ad399e9202233` |
| `cuda-comparison-smoke.zip` | `8298399c3ca1dc0fd1774d09268c034459e864eeb9438c16111d18e74bd5f96d` |
| `cuda-comparison-uninterrupted.zip` | `24ba76e201bd5ba81149e89db7c93720c6de8b04aa8b5498a99e8bf59bbc739d` |
| `cuda-comparison-interrupted.zip` | `652dc361dfe5804a680ec0a30002263837a4172ace93865096f3190c636e762b` |
| `cuda-comparison-resumed.zip` | `120b91276b8a52a873b857bda58e9151ba1e8db27bbf2cf0de0fb8f87201114e` |
| `cuda-comparison-kaggle-t4x2-approved-45m.ipynb` | `5db93a0892e6b726fc763815b72fd7546d11f34b0a07d535f15f29a4f771a48e` |

The documented `tensorramp_ml.cuda_comparison unpack` and `validate` path accepted the combined archive. Its embedded smoke, uninterrupted, interrupted and resumed stage ZIPs are byte-identical to their separate downloads; independently unpacked stage trees also match. All archive entries, manifests, paths, SHA-256 records, LLM artifact hashes and report metadata validated. Validation read JSON and safetensors adapter files, but did **not** deserialize `state.pt`. The evidence manifest SHA-256 is `97ff0377b335779123ebab397c1a8cca71a70754fc0ff59f09f0a0b2fda679dd`.

The result records Qwen/Qwen2.5-0.5B-Instruct and tokenizer revision `7ae557604adf67be50417f59c2c2f167def9a775`, LiquidAI/structured-extraction revision `8e75ddc465f0785ff1030eb2e0aecfce695e3130`, FP16 LoRA, and matching frozen dataset selection and baseline across all stages. One smoke update passed. The control completed steps 1–8 from step 0. The independent interrupted run completed steps 1–4, saved a step-4 checkpoint, and a distinct runner process restored and completed steps 5–8. The validator confirmed identical manifests, sample IDs, optimizer-step numbers, learning rates, input/supervised-token counts, baseline and checkpoint ancestry. The resumed telemetry attests restoration of adapter, optimizer, scheduler, scaler, RNG and sampler state; this is validated producer evidence, not an independent local deserialization of unsafe optimizer state.

Hardware evidence records two assigned physical Tesla T4 GPUs. PyTorch saw and used exactly one, pseudonymized here as **GPU-A**; the assigned but unselected device is **GPU-B**. The selected T4 reported compute capability 7.5, 15,636,037,632 bytes total VRAM, 14.46 GiB free at preflight, CUDA build 13.0 and driver 580.178.04. No multi-GPU or distributed training occurred. Ephemeral hardware UUIDs are omitted from this public summary; the preserved raw evidence remains local and ignored.

The initial environment snapshot lists pre-overlay versions (for example Transformers 5.20.2 and PEFT 0.21.2). The notebook then installed the approved compatibility overlay, checked that the pre-existing Torch/CUDA build and origin did not change, passed the pinned dependency preflight, and the actual stage runtime fingerprints record Transformers 4.51.3, Datasets 3.6.0, PEFT 0.15.2, Accelerate 1.6.0, Safetensors 0.5.3 and JSONSchema 4.23.0. These are different capture points, not contradictory claims about the training runtime.

## Training correctness and timing

| Metric | Uninterrupted A: 0→8 | Interrupted/resumed B: 0→4→8 |
|---|---:|---:|
| Completed optimizer updates | 8 | 8 |
| Retained before interruption | — | 4 |
| Restored and continued | — | 4 |
| Recomputed optimizer updates | — | 0 reported; the recorded resumed history begins with the four retained updates |
| Input tokens | 25,296 | 25,296 total |
| Supervised tokens | 3,619 | 3,619 total |
| Training-step time (excludes checkpoint save) | 7.3884 s | 7.8818 s combined |
| Input-token throughput | 3,423.75 tokens/s | 3,209.41 tokens/s combined |
| Runner stage durations (includes evaluation; excludes earlier download/model initialization) | 118.354 s | 4.585 s + 113.771 s = 118.357 s |
| Checkpoint-save time | 0.2230 s total | 0.2242 s total |
| Restore call | — | 0.4163 s |

Per-step loss values and absolute differences:

| Step | A loss | B loss | Absolute difference |
|---:|---:|---:|---:|
| 1 | 0.188561286 | 0.188561286 | 0.000000000 |
| 2 | 0.279924866 | 0.279833808 | 0.000091058 |
| 3 | 0.167485089 | 0.167688512 | 0.000203423 |
| 4 | 0.190581523 | 0.190300989 | 0.000280534 |
| 5 | 0.161571541 | 0.161530959 | 0.000040581 |
| 6 | 0.166576433 | 0.166933438 | 0.000357005 |
| 7 | 0.167628586 | 0.167701403 | 0.000072818 |
| 8 | 0.178104592 | 0.178049623 | 0.000054969 |

Mean absolute loss difference is 0.000137549; maximum is 0.000357005. The maximum absolute difference across adapter tensors is 0.000616685. The optimizer-step/sample history is aligned, but GPU numerics are not bitwise identical and no determinism guarantee is made. The measured restore-call latency is **not** end-to-end recovery time: elapsed time between notebook cells, process startup, checkpoint selection, model initialization and any interruption gap were not instrumented. Four updates were preserved and four updates executed after restore; a restart-from-zero counterfactual was not run, so no compute-savings claim is supported.

Checkpoint save telemetry is independent from `training_seconds`, which sums instrumented optimizer-step durations and excludes checkpoint writes. Save time is 3.018% of measured step-training time for A and 2.845% for B; relative to each runner stage's measured wall duration (which includes evaluation), it is 0.188% and 0.189%. These ratios are descriptive of this short pilot, not a production overhead estimate.

| Checkpoint | Payload bytes (adapter + state + adapter config; excludes checkpoint.json) | Full directory bytes |
|---|---:|---:|
| Step 4, shared lineage | 6,609,518 | 6,610,598 |
| Step 8, uninterrupted A | 6,610,158 | 6,611,238 |
| Step 8, resumed B | 6,610,222 | 6,611,302 |

Each comparison path stores two checkpoints, about 13.22 MB of payload in total; B's measured total is 64 bytes larger. This is checkpoint storage, not transfer size or deduplicated storage. No transfer or upload time was measured.

Peak CUDA memory for A and the interrupted stage was 2,855,806,464 bytes allocated and 6,480,199,680 bytes reserved. The resumed stage peaked at 2,773,165,056 bytes allocated and 4,724,883,456 bytes reserved. Against 15,636,037,632 bytes total, reserved-memory headroom was 9,155,837,952 bytes (8.53 GiB) for A/interrupted and 10,911,154,176 bytes (10.16 GiB) for resumed. No GPU utilization or continuous memory trace was collected.

## Evaluation

Each split contains eight held-out examples. Metrics are fractions, not percentages; `exact match` is normalized exact match. The fine-tuned results are the step-8 control and resumed model respectively.

| Split | Model | Valid JSON | Schema compliant | Exact match | Field accuracy |
|---|---|---:|---:|---:|---:|
| test | Frozen baseline | 0.750 | 0.500 | 0.125 | 0.542 |
| test | Control A | 0.500 | 0.125 | 0.000 | 0.236 |
| test | Resumed B | 0.500 | 0.125 | 0.000 | 0.264 |
| unseen | Frozen baseline | 0.500 | 0.500 | 0.000 | 0.333 |
| unseen | Control A | 0.750 | 0.500 | 0.000 | 0.464 |
| unseen | Resumed B | 0.750 | 0.500 | 0.000 | 0.464 |
| validation | Frozen baseline | 0.625 | 0.375 | 0.000 | 0.493 |
| validation | Control A | 0.500 | 0.500 | 0.000 | 0.347 |
| validation | Resumed B | 0.500 | 0.500 | 0.000 | 0.347 |

The step-8 evaluation summaries for A and B match in these rounded metrics; the raw reports retain additional metric precision and example-level outputs. Quality is mixed on this eight-example-per-split pilot. It does not show reliable quality improvement or establish statistical significance.

## Notebook execution observations and limits

The executed notebook retains the user's conditional reuse of `baseline.json` and prints its evaluation summaries. Its first execution failure and full traceback are not preserved; execution-count gaps and overwritten outputs are consistent with reruns but cannot establish their exact count or chronology. Successful A/B outputs are validated against the pinned manifest, runtime fingerprint, evaluation selection and common baseline before training; no baseline file was included in the exported evidence.

The notebook log contains repeated TensorFlow/Abseil `cudart_stub.cc` messages saying that TensorFlow could not find CUDA drivers. They are not PyTorch failures: the same evidence reports `torch.cuda.is_available() == True`, one PyTorch-visible CUDA device, a successful FP16 CUDA smoke operation and completed CUDA training. Transformers also warned that Qwen sliding-window attention was enabled but not implemented for SDPA and that unexpected results may occur. The available evidence does not measure that warning's impact; quality/performance effects cannot be attributed or excluded.

The session metadata records start `2026-12-23T02:24:04Z` and a 45-minute deadline at `03:09:04Z`. The final export cell output reported 1,582 seconds remaining (26m22s; notebook log displays the exact final value); experiment export therefore completed before the recorded deadline. Evidence does not establish when Kaggle actually terminated the session. A T4 x2 allocation reserves two GPUs for its elapsed session duration; the maximum approved allocation was 90 GPU-minutes (1.5 GPU-hours equivalent), but actual Kaggle quota debit and shutdown time are not available here. No cloud billing or paid service was used by Copilot; the authorized additional spending was $0.

This evidence is a manually run, eight-update CUDA correctness/performance pilot—not managed TensorRamp GPU execution, multi-GPU training, distributed execution, production-scale benchmarking, reliable recovery-time measurement, GPU utilization, or a model-quality claim.

**In MLflow since 2026-12-28:** runs, dates and the check of repeated delivery are in `MLFLOW_PROVENANCE.md`.

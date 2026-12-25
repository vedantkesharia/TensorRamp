# Phase 3 Kaggle experiment evidence

The personal Kaggle GPU pilot's versioned artifacts passed safe extraction, SHA-256 validation, manifest validation and checkpoint lineage checks. The combined result archive contains byte-identical copies of the separately downloaded smoke, interrupted and resumed archives. Original downloads remain in output_phase3/ and validated copies in ignored artifacts/phase3-kaggle-verified/. Hashes detect corruption but do not authenticate the producer. No pickle or model weights were loaded in local verification.

The manifest pins Qwen/Qwen2.5-0.5B-Instruct and tokenizer revision 7ae557604adf67be50417f59c2c2f167def9a775; LiquidAI/structured-extraction revision 8e75ddc465f0785ff1030eb2e0aecfce695e3130; 32 train and 8 each validation/test/unseen examples; seed 42; FP16 LoRA rank 8, alpha 16, q/v projections, batch 1, accumulation 4, 8 steps, context 1024. The recorded selection audit covers 6000/500/300 unique train/test/unseen documents with no same-split duplicates and the validated selected IDs are disjoint. The actual dataset was not independently redownloaded or rescanned locally.

Notebook outputs show Python 3.13.16, Torch 2.11.0+cu130, Transformers 4.51.3, Datasets 3.6.0, PEFT 0.15.2, Accelerate 1.6.0, driver 580.178.04, two assigned T4s and one visible GPU. The offline CPU compatibility test passed. FP16 supported; BF16 unsupported. The notebook shows smoke step 1, interrupted step 4, and resumed completed step 8. The interruption cell was rerun after completion and user reports FileExistsError; the saved notebook output confirms existing result/checkpoint and export, but does not retain that error. It does not indicate a second successful training attempt.

Each comparison is 8 examples; accuracy below is micro-averaged expected top-level field accuracy, not field precision, recall or F1. Schema rate and valid JSON rate are separate. These tiny samples are not statistically conclusive.

| Split | Valid JSON base → adapted | Schema base → adapted | Exact base → adapted | Field accuracy base → adapted |
|---|---:|---:|---:|---:|
| Validation | 62.5% → 50% | 37.5% → 50% | 0% → 0% | 49.33% → 34.67% |
| Test | 75% → 50% | 50% → 12.5% | 12.5% → 0% | 54.17% → 26.39% |
| Unseen | 50% → 75% | 50% → 50% | 0% → 0% | 33.33% → 46.38% |

Eight recorded per-update losses: 0.188561, 0.279950, 0.167662, 0.190521, 0.161659, 0.166900, 0.167357, 0.178313. Model parameters total 494,573,440; trainable 540,672 (0.10932%); frozen 494,032,768. Adapter changed and frozen parameter version counters unchanged. This is not independent full frozen-tensor equality. Smoke: 3205 input and 530 supervised tokens in 1.577052 s (2032.27 input tokens/s); 2,705,257,472 B allocated and 4,689,231,872 B reserved. Peak reserved among segments 6,404,702,208 B. Segment measured training seconds 1.577052, 3.088385, 3.888409; final segment duration including evaluation 114.680867 s. Each adapter is 2,175,168 B and training state around 4.43 MB. GPU utilization, individual checkpoint save/restore timings and field precision/recall/F1 are not recorded.

The validator confirms 0→1→4→8 progression, same manifest/baseline/history prefixes and checkpoint manifest hashes, and runtime metadata. The executed restoration code checks adapter tensors, optimizer/scheduler/scaler and RNG on load, with sampler cursor validated. Artifacts and notebook completion support successful code-path execution, but serialized optimizer state was intentionally not loaded locally and no matching uninterrupted GPU run exists. GPU deterministic equivalence and abrupt-crash recovery are not demonstrated. Notebook also emitted an SDPA sliding-window warning; its impact has not been independently assessed.

Imported into development job 44fd0e49-03f6-48c4-ba11-d77315a6f89f: three result records, 18 artifact records. Identical reimport is idempotent; actual-result conflicting ID and corrupted checkpoint copies were rejected. The manually executed job remains queued because there is no authenticated orchestration transition.

Reproduce integrity validation without GPU: .venv/bin/python -m tensorramp_ml.kaggle_pilot validate artifacts/phase3-kaggle-verified. For a fresh output directory use the unpack command documented in KAGGLE_WORKFLOW.md. No new GPU run is authorized.

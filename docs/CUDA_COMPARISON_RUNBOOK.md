# Approved manual Kaggle CUDA comparison

The user approved **one manually executed Kaggle comparison** using a free T4 or T4 x2 accelerator: allow one or two assigned physical NVIDIA T4s, but expose and use **exactly one** GPU in PyTorch; require at least 8 GiB free VRAM on the selected GPU. The pinned Qwen model/tokenizer and dataset revisions remain unchanged. Maximum wall-clock GPU session is 45 minutes and additional spending is $0. Public downloads are limited to those model/data assets and compatible dependencies. Only the source-only ZIP may be in the **private** Kaggle dataset. No AWS, Bedrock, paid GPU, subscription, unrelated data or credentials. The user reports that the previous single-T4 notebook stopped at preflight after Kaggle assigned two T4s; no training was approved by that failed preflight. Because a T4 x2 allocation had started, include its elapsed time as a two-GPU allocation when checking remaining Kaggle quota, and stop any still-running prior session before retrying. The notebook cannot enforce Kaggle account billing or shut down an idle/disconnected session; the user must watch the clock and stop the session manually.

The user subsequently completed the approved run using the replacement notebook. Its combined archive and three separately downloaded stage ZIPs plus smoke ZIP are preserved unchanged and were validated; see [`CUDA_COMPARISON_EVIDENCE.md`](CUDA_COMPARISON_EVIDENCE.md) for all measurements, provenance, notebook observations and limitations. The report does not establish the Kaggle session's actual shutdown time or account quota debit. The instructions below document the approved manual workflow and are retained for audit/reproduction; do not start another GPU session without new approval.

T4 x2 reserves **two assigned physical GPUs for the whole wall-clock session**, even though TensorRamp exposes just one to PyTorch. A 45-minute T4 x2 allocation is 90 GPU-minutes (1.5 GPU-hours) of device allocation-equivalent capacity, not a 45-minute single-GPU allocation. Kaggle's exact quota debit is account/platform-defined; inspect the quota display before starting and after stopping. Do not claim or assume a one-GPU quota debit.

## Files to use

- **Use this exact replacement notebook:** `notebooks/cuda_comparison_kaggle_t4x2_approved_45m.ipynb`, SHA-256 `0e69e341077a311e19c3dd1e50b74484c377003881cd83c44d5fedc12a068e25`.
- **Upload this source ZIP only:** `artifacts/cuda-comparison-source.zip`, SHA-256 `fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998`.
- `notebooks/cuda_comparison_kaggle.ipynb`, `notebooks/cuda_comparison_kaggle_approved.ipynb`, and `notebooks/cuda_comparison_kaggle_approved_45m.ipynb` are earlier generated versions, preserved unchanged. Do **not** use them for the revised T4/T4x2 approval.
- `notebooks/cuda_comparison_colab.ipynb` is not approved for this experiment.
- Keep the original pilot notebook and `artifacts/phase3-kaggle-verified` unchanged.

The ZIP contains 23 reviewed source/config files and a per-file size/SHA-256 manifest; it contains no `.env`, credentials, database dump, model weights, training outputs or original experiment evidence. Integrity hashes detect corruption, not authenticity. Since this revision changes only the notebook generator and notebook (no packaged source file), the existing private Kaggle dataset **can be reused if** its only uploaded file is this same ZIP and the ZIP SHA-256 matches above. The revised notebook's source-input cell also checks the ZIP hash. I cannot inspect the user's Kaggle account/dataset directly, so verify the hash locally or in the optional CPU check before relying on reuse; otherwise upload the same ZIP to a new private dataset. The experiment is fixed to Qwen/Qwen2.5-0.5B-Instruct and tokenizer revision `7ae557604adf67be50417f59c2c2f167def9a775`, LiquidAI/structured-extraction revision `8e75ddc465f0785ff1030eb2e0aecfce695e3130`, and `configs/phase3-qwen-pilot.json`: seed 42, FP16 LoRA rank 8/alpha 16 on q/v, batch 1, accumulation 4, context 1024, eight optimizer steps, dataset sampling seed 23. The manifest freezes the actual selected examples and tokenizer/dataset revisions.

## Kaggle setup, before enabling a GPU

1. Sign in to the **personal Kaggle account**. If the private `tensorramp-cuda-comparison-source` dataset already exists, confirm it contains only `cuda-comparison-source.zip` and reuse it. Otherwise choose **Datasets** → **New Dataset**, upload only `artifacts/cuda-comparison-source.zip`, set visibility to **Private**, verify the file list has exactly that ZIP, then create/save. In either case verify SHA-256 `fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998` (locally before upload, or with the optional CPU cell). Do not upload `.env`, project artifacts, checkpoints or any other file. Record the dataset slug shown by Kaggle.
2. Optional CPU-only compatibility check, if Kaggle offers a CPU notebook without allocating a GPU: choose **Code** → **New Notebook**, use **Add Input** to attach that private source dataset, set **Accelerator: None/CPU**, and turn **Internet on** only for the required PyPI dependency wheels. Run the single cell below. It checks the ZIP hash and manifest, resolves only pinned dependencies into a private writable overlay while refusing CUDA/Torch replacement, and runs the generated tiny CPU LoRA/checkpoint compatibility test with CUDA hidden. It does not download the Qwen model or dataset and does not use a GPU. This separate CPU environment does not establish compatibility of the later GPU image; the approved experiment notebook repeats the relevant dependency/CUDA checks. If Kaggle does not offer a CPU-only session, or this optional check fails, skip it and rely on the GPU notebook preflight. Do not spend money or enable an accelerator for this check.

```python
from pathlib import Path
import hashlib, json, os, subprocess, sys, zipfile

DATASET_ROOT = Path("/kaggle/input/REPLACE_WITH_PRIVATE_DATASET_SLUG")
archive = DATASET_ROOT / "cuda-comparison-source.zip"
expected_sha256 = "fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998"
if hashlib.sha256(archive.read_bytes()).hexdigest() != expected_sha256:
    raise ValueError("Source ZIP hash mismatch")

work = Path("/kaggle/working/tensorramp-cuda-cpu-check")
work.mkdir(exist_ok=False)
source = work / "source"
source.mkdir()
prefix = "tensorramp-phase3-source/"
with zipfile.ZipFile(archive) as bundle:
    manifest = json.loads(bundle.read(prefix + "SOURCE_MANIFEST.json"))
    files = manifest["files"]
    expected_names = {prefix + name for name in files} | {prefix + "SOURCE_MANIFEST.json"}
    if manifest.get("schema_version") != 1 or set(bundle.namelist()) != expected_names:
        raise ValueError("Unexpected source package layout")
    for name, record in files.items():
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Unsafe source path")
        data = bundle.read(prefix + name)
        if record != {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}:
            raise ValueError("Source member hash mismatch")
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

sys.path.insert(0, str(source / "ml"))
from tensorramp_ml.kaggle_pilot import install_overlay
dependencies = work / "deps"
print("Resolved overlay:", install_overlay(dependencies, timeout=900))
env = os.environ.copy()
env["CUDA_VISIBLE_DEVICES"] = ""
env["PYTHONPATH"] = ":".join(map(str, (dependencies, source / "backend", source / "ml")))
subprocess.run(
    [sys.executable, "-c",
     "import sys; from tensorramp_ml.kaggle_compat import check_python, cpu_smoke; "
     "check_python(sys.version_info); cpu_smoke()"],
    env=env, check=True, timeout=900,
)
```

3. Before allocating the GPU, verify both files locally:

   ```sh
   shasum -a 256 artifacts/cuda-comparison-source.zip notebooks/cuda_comparison_kaggle_t4x2_approved_45m.ipynb
   ```

4. In Kaggle choose **Code** → **New Notebook**, then **File** → **Import Notebook/Upload Notebook** and select `cuda_comparison_kaggle_t4x2_approved_45m.ipynb`. If the UI presents the import action elsewhere, use its notebook-import/upload control; do not start from or overwrite the original pilot notebook. Save as a new private notebook. Use **Add Input** → **Datasets** and attach only the verified private source dataset.
5. While the accelerator is still **None/CPU**, inspect the attached input in the right-side Input panel and copy its exact `/kaggle/input/...` directory path. In notebook **cell 3**, replace `DATASET_ROOT = "/kaggle/input/REPLACE_WITH_YOUR_PRIVATE_DATASET_PATH"` with that exact path. It must contain only the source ZIP (or its Kaggle-extracted source-manifest layout). Turn **Internet on** for the approved public model/dataset/dependency downloads. Ensure no other inputs, Kaggle secrets, credentials or account data are attached. Save the notebook.
6. In notebook **Settings/Notebook options → Accelerator**, select the free **GPU T4 x2** option (or a single free T4 if available and desired). T4 x2 allocates two GPUs; it is not one physical GPU merely because the notebook masks one. Check that the account quota display permits the full 45-minute, two-GPU allocation, subtracting any quota used by the prior failed T4 x2 preflight. If Kaggle shows a paid option, paid rental, subscription, a non-T4, or insufficient quota, stop without proceeding.

## Cell-by-cell execution (manual; never use Run All)

The code/markdown cell indices below are the indices in the provided notebook. Run one code cell at a time and inspect the output before proceeding.

1. **Start the 45-minute clock.** When you enable/start the free T4 or T4 x2 accelerator, immediately record the actual UTC time shown/observed (for example with `date -u '+%Y-%m-%dT%H:%M:%SZ'` on your own computer). For T4 x2 note that two GPUs are allocated for all 45 minutes; the allocation-equivalent is 90 GPU-minutes, regardless of PyTorch visibility. Check Kaggle's quota display and do not assume one-GPU quota consumption. Include initialization, downloads, evaluation, exports, manual download and shutdown in the 45-minute wall-clock limit.
2. **Cell 1:** set `SESSION_STARTED_UTC` to that actual timestamp, keep `SESSION_MINUTES = 45` (or reduce it), and run the cell. It initializes a fresh output directory and checks/records the assigned inventory (one or two T4 models, indices, UUIDs, driver and memory), selected GPU UUID, selected free VRAM, Torch/CUDA, precision, disk and package versions. It requires exactly one CUDA-visible GPU in PyTorch and verifies its device name matches the selected UUID; it lists the other assigned T4 UUID as unselected. The standard child-process environment passes only the selected entry as `CUDA_VISIBLE_DEVICES`, so training's `cuda:0` maps to the selected device and the second T4 is not exposed. For T4 x2, expect `assigned_gpu_count: 2`, both entries under `assigned_gpus`, one `cuda_visible_gpu_uuids` entry, and the other UUID under `unselected_assigned_gpu_uuids`. It fails unless assigned count is one or two and every assigned model is T4, visible count is one, selected free VRAM is at least 8 GiB, disk is at least 4 GiB, FP16 is supported and Torch >=2.6. A prior suitable T4 reported 15,360 MiB total, about 14,912 MiB free and 6,404,702,208 bytes peak reserved; do not require 16 GiB usable. If any check fails, stop and shut down the accelerator.
3. **Cell 3:** verify the `DATASET_ROOT` you set in step 5 and run it. The cell validates source allowlist, sizes and hashes and copies the files into a new workspace. Stop on any path, manifest or integrity error.
4. **Cell 5:** run the pinned dependency resolution (Transformers 4.51.3, Datasets 3.6.0, PEFT 0.15.2, Accelerate 1.6.0, Safetensors 0.5.3, jsonschema 4.23.0, and compatible transitives). It uses Kaggle's existing Torch/CUDA, refuses any planned replacement of Torch, CUDA/NVIDIA packages, torchvision, torchaudio or Triton, and installs only necessary wheels into the local overlay. It checks imports, CUDA FP16 operation, CPU checkpoint compatibility and the deadline. No model or dataset weights are downloaded in this cell.
5. **Markdown cell 6:** review the two-device allocation report. Confirm one or two assigned physical T4s (for T4 x2, both UUIDs recorded), exactly one PyTorch-visible selected UUID, the second UUID excluded, >=8 GiB free on the selected T4, disk and compatibility checks, and remaining time. For T4 x2, do not report the allocation as a single-GPU resource or assume a single-GPU quota deduction. Stop if anything is unclear. Cell 21 reserves eight minutes for final export/download/stop.
6. **Code cell 7:** only after successful review, change `RUN_COMPARISON = False` to `RUN_COMPARISON = True` and run the cell. It prepares guarded helper functions but does not yet download the model or dataset.
7. **Cell 9 — setup:** run to download only the pinned public model/tokenizer metadata and dataset revision and freeze the selected data manifest. Inspect the printed selection and revision. If it differs from the approved configuration, stop.
8. **Cell 11 — baseline:** run the unadapted-model evaluation on the fixed held-out selections. It downloads/loads the approved model; no other model is authorized.
9. **Cell 13 — smoke:** run the separate one-step 0→1 smoke and inspect adapter change, frozen-weight check, memory and timing. Continue only if it passes and peak reserved memory is **below 85%** of reported total. Click its `cuda-comparison-smoke.zip` link if time allows; the final combined archive also includes it. If it fails, stop and preserve the smoke evidence.
10. **Cell 15 — Run A:** run the fresh uninterrupted control from step 0 through step 8. This writes to a new `uninterrupted` directory and exports `cuda-comparison-uninterrupted.zip`.
11. **Cell 17 — Run B interruption:** run a separate fresh process from step 0 through step 4, saving the authoritative complete optimizer-boundary checkpoint. This writes to a new `interrupted` directory and exports `cuda-comparison-interrupted.zip`.
12. **Cell 19 — Run B restoration:** this launches a new process and restores Run B's own step-4 checkpoint, then continues from step 4 through step 8 in a separate `resumed` directory. It records validation of adapter, optimizer, scheduler, scaler, RNG and sampler restoration and exports `cuda-comparison-resumed.zip`. This is a controlled interruption at a checkpoint boundary, **not** a process-crash test.
13. **Cell 21 — compare/export:** run only if there is sufficient time for the eight-minute reserve. It verifies matched manifest/baseline/runtime, checkpoint ancestry, optimizer-step and sample history, and output integrity, then creates `cuda-comparison-result.zip`. Click the resulting link and download this combined archive before time expires. It contains the smoke/control/interrupted/resumed stage ZIPs, per-stage telemetry, `hardware.json`, `session.json` and `comparison.json`. Separate stage ZIP links are useful copies but not needed to reconstruct the validated combined evidence.
14. Immediately after download, use Kaggle's **Stop Session/Stop Notebook** control and verify the accelerator is stopped. Do not wait for the cell deadline to terminate an idle notebook: the deadline kills bounded subprocesses but cannot stop Kaggle or govern browser download dialogs. If the run approaches the deadline, stop training early, preserve downloadable evidence, and stop the session. Newly generated notebooks may reuse an existing stage only after validating its complete result, baseline, telemetry and step boundaries; partial or conflicting evidence is rejected, never overwritten or retrained. The executed notebook and original downloads remain untouched.

## What is measured, and what is not

The result reports per-step losses and held-out evaluation; completed optimizer steps and sample history; checkpoint-save durations; checkpoint restoration latency; verified optimizer/scheduler/scaler/RNG/sampler restoration; training-step timing and input-token throughput; per-stage total training/evaluation duration; GPU peak allocated/reserved memory; and adapter-tensor maximum absolute difference between uninterrupted and resumed outputs. It reports observed numeric differences and does **not** presume bitwise GPU determinism.

Checkpoint file sizes are recorded in each checkpoint's `checkpoint.json` artifact manifest. After local unpack/validation, sum the `size` values there to report checkpoint bytes (step 4 for `interrupted`, step 8 for `uninterrupted` and `resumed`; distinguish checkpoint payload bytes from ZIP size). Save latency comes from each stage's telemetry sidecar. A full interruption-to-completion wall-clock recovery interval, including time between Kaggle cells, is **not** instrumented; report the measured restore-call latency and resumed-stage duration separately rather than inventing a recovery-time total. Stage duration starts within the training runner and does not include every notebook setup/model-load delay; use the session start/deadline and Kaggle elapsed time for overall session duration.

The run has only one seed and a tiny pilot selection. It is not a statistical claim or a crash-recovery benchmark. Hashes prove artifact integrity, not a trusted GPU/worker or honest producer. These outputs are not to be imported automatically into the original Kaggle job.

## Validate the downloaded evidence locally

Use the existing project environment and a fresh destination:

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.cuda_comparison unpack /path/to/cuda-comparison-result.zip /path/to/new-comparison-directory
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp_ml.cuda_comparison validate /path/to/new-comparison-directory
```

Keep the original ZIP and all existing Kaggle evidence. The user's completed comparison has been collected, validated and registered as a separate manual experiment; see `CUDA_COMPARISON_EVIDENCE.md` and decision 0024. Do not start another GPU session without new approval. The next local control-plane work may use the validated comparison as evidence, but it does not authorize remote execution, GPU scheduling, AWS, Bedrock or paid resources. Never include credentials, unrelated project data or `.env` in a shared experiment archive.

# Personal Kaggle GPU pilot — manual execution

The user approved the specific pinned Qwen FP16 LoRA pilot on their existing personal free Kaggle GPU entitlement, at most 45 minutes total GPU session time and $0 additional spending. The pilot was subsequently executed and imported; see PHASE_3_KAGGLE_EVIDENCE.md. The instructions below document its preparation and do not authorize a rerun. No Kaggle account access, API credentials, public uploads or remote execution occurred during local preparation.

## 1. Prepare two files before enabling a GPU

The workspace already contains:
- notebooks/phase3_kaggle_pilot.ipynb — interactive notebook.
- artifacts/phase3-kaggle-source.zip — small source-only Dataset upload (21 entries including integrity manifest). To regenerate it from the workspace: `.venv/bin/python scripts/package_kaggle.py`.

The ZIP contains only allowlisted Python modules, the fixed pilot config and file hashes. No .env, databases, checkpoint weights, private handoff, credentials, or unrelated project files.

## 2. Create a private source Dataset

1. Sign into your personal account at https://www.kaggle.com/ in your browser.
2. Go to Datasets, choose New Dataset/Create (the exact label may vary), and upload only phase3-kaggle-source.zip from the TensorRamp artifacts directory. Give it a distinct name such as tensorramp-phase3-source.
3. Set visibility to **Private**. Confirm the Dataset is private before creating it.
4. Kaggle may automatically extract the archive. That is expected. The notebook accepts either an extracted directory containing SOURCE_MANIFEST.json and the source hierarchy or the original ZIP. Do not re-zip the extracted folder or attach unrelated Datasets. If the file tree differs, inspect the actual attached path; the notebook fails closed on ambiguous or altered packages.

## 3. Create a private notebook and configure it

1. Open Kaggle Code/Notebooks and create a new notebook. In the editor choose File → Import Notebook (or Upload Notebook) and select notebooks/phase3_kaggle_pilot.ipynb. Keep the notebook private. Do not publish it.
2. Open the Input pane in the right-hand Settings panel, click Add Input, find your private tensorramp-phase3-source Dataset, and attach it. If the UI uses Add Data, use that equivalent.
3. Expand the attached input and copy its actual directory path. Examples include /kaggle/input/tensorramp-phase3-source and /kaggle/input/datasets/your-account/tensorramp-phase3-source. Do not guess your account or mount path. Paste the exact path into DATASET_ROOT in cell 2.
4. In Session options, enable Internet (needed for official public Hugging Face model and dataset downloads and optional package wheels). If Internet is disabled by account restrictions, resolve it through Kaggle's normal UI or stop. No credentials or alternative tunnels.
5. Check your remaining free GPU quota. Select Accelerator → GPU (T4 or another compatible GPU if offered). Do not start another GPU session. A two-T4 allocation is acceptable, but TensorRamp masks the second device in its child processes. Both cards' VRAM cannot be combined.
6. Record the actual activation time in UTC as soon as you enable/start the GPU. From your Mac terminal use `date -u +%Y-%m-%dT%H:%M:%SZ`, and enter that timestamp in SESSION_STARTED_UTC. The 45-minute wall-clock limit starts at activation, including preflight and setup; this does not claim how Kaggle accounts for a dual-GPU allocation. Start the first cell promptly. Do not reset the timestamp or restart the clock in the same allocation.

Kaggle documents Input, Output, accelerator and Internet settings in [Notebooks documentation](https://www.kaggle.com/docs/notebooks). UI labels can vary. Do not choose Save & Run All, scheduling, or a background version run. These can launch an additional compute session.

## 4. Run only preflight, then review

Run one cell at a time (Shift+Enter). Cell numbers refer to the numbered sections in the notebook.

| Section | What to do |
|---|---|
| 1 — hardware | Set SESSION_STARTED_UTC, run. Reports assigned physical GPU count/models, driver, visible GPU count, selected GPU, free/total VRAM, CUDA, Torch, Python, FP16/BF16, disk, package inventory. |
| 2 — source and Internet | Set DATASET_ROOT, run. Validates source file allowlist and SHA-256 hashes, copies only verified files into /kaggle/working, checks public HF model/dataset metadata and PyPI connectivity. |
| 3 — package compatibility | Run. Resolves pinned packages against the actual existing image; refuses any pip plan that would replace Torch, CUDA packages, torchvision, torchaudio or Triton. Installs only needed resolved wheels in an isolated writable overlay, without changing the existing Kaggle CUDA stack. Checks original PyTorch build/file unchanged, imports actual libraries and runs a tiny FP16 CUDA operation. |

**Stop here until you review the outputs.** The notebook must print PRE-FLIGHT PASSED. It requires one visible CUDA GPU, PyTorch >=2.6, Python 3.10–3.12, native FP16 capability (compute capability >=7), at least 8 GiB free VRAM and 4 GiB free disk, pinned libraries (Transformers 4.51.3, Datasets 3.6.0, PEFT 0.15.2, Accelerate 1.6.0, Safetensors 0.5.3, jsonschema 4.23.0, Pydantic 2), and public connectivity. BF16 support is recorded but FP16 remains the approved configuration. If any check fails, stop the session and share the error/preflight report; do not change models/precision or reinstall PyTorch. Actual Kaggle versions and availability are unknown until this cell runs.

## 5. Run the approved eight-update pilot

Only after preflight passes and you review the report, set RUN_PILOT = True in section 4 and execute it. Then run sections individually:

| Section | Work |
|---|---|
| 5 — prepare | Downloads pinned tokenizer and dataset revision, audits splits and leakage, freezes selected sample IDs and manifest. |
| 6 — baseline | Loads the exact Qwen weights (safetensors, no remote code) and computes all baseline metrics on the 24 frozen held-out examples. |
| 7 — smoke | Runs one optimizer update, validates adapter changes/frozen base and GPU memory, publishes and exports checkpoint. Stop if smoke fails or memory exceeds 85% of the selected GPU. |
| 8 — interrupt/resume | A new process restores the complete step-1 checkpoint and runs through step 4, then exits. |
| 9 — finish | A third process restores full step-4 state, runs four remaining updates, evaluates the same 24 examples, validates and exports the final segment. |
| 10 — combined export | Validates the three-segment chain including parent checkpoint hashes, same manifest/selection, identical baseline and inherited history, step ranges 0→1→4→8, Kaggle CUDA provenance, and one visible GPU. Publishes the combined result ZIP atomically. |

The exact pinned model, tokenizer and dataset revisions, batch/accumulation, rank, LR, seed and other settings are in PHASE_3_PLAN.md and configs/phase3-qwen-pilot.json; no automatic fallback or precision changes. The HF cache, source, checkpoint directories and all output files are written only under /kaggle/working/tensorramp-phase3-kaggle or /kaggle/working. Dependency install and run subprocesses have timeouts based on the shared wall-clock deadline. Training reserves at least three minutes for export and cleanup, individual ZIP export reserves two minutes, combined export reserves one minute for download/stop. On timeout the notebook terminates its own child process group; Kaggle's session itself must be stopped manually. Do not wait with GPU allocated. If a stage fails, preserve the last validated ZIP, stop and do not repeat automatically.

## 6. Download before stopping

The final exact path is:

```text
/kaggle/working/tensorramp-phase3-kaggle-result.zip
```

Click the FileLink displayed in section 10. If the link is unavailable, open the Output panel, refresh /kaggle/working, locate tensorramp-phase3-kaggle-result.zip and choose Download (possibly via the three-dot menu). The three inner segment archives contain their versioned manifests, selected IDs, baseline/final metrics, full training histories, Kaggle runtime and GPU telemetry, safetensors adapter, complete optimizer/RNG/checkpoint state, and integrity hashes.

Each stage also exposes a standalone downloadable archive:
- /kaggle/working/tensorramp-phase3-kaggle-smoke.zip
- /kaggle/working/tensorramp-phase3-kaggle-interrupted.zip
- /kaggle/working/tensorramp-phase3-kaggle-resumed.zip

Download the staged archives promptly if there is any risk of interruption. The final combined ZIP requires all three stages; if final evaluation or export fails, keep the valid partial results but do not label the experiment complete. If combined export alone fails and all three standalone files exist, download them and ask for local chain verification. Avoid Save & Run All because that can repeat training. No public upload or new Dataset of results is needed.

Once files are confirmed on your Mac, press **Stop Session** in the Kaggle top bar or Run menu; check the Active Events/session management window to verify the GPU session stopped. Do not merely close the browser. Stop at the 45-minute deadline even if incomplete. See [Kaggle efficient GPU usage](https://www.kaggle.com/docs/efficient-gpu-usage).

## 7. Import the combined result locally

Manually copy the downloaded tensorramp-phase3-kaggle-result.zip into TensorRamp's ignored artifacts directory. From a Terminal in the TensorRamp workspace, with the dedicated PostgreSQL container healthy:

```sh
.venv/bin/python -m tensorramp_ml.kaggle_pilot unpack artifacts/tensorramp-phase3-kaggle-result.zip artifacts/phase3-kaggle-result
.venv/bin/python -m tensorramp_ml.kaggle_pilot validate artifacts/phase3-kaggle-result
set -a
source .env
set +a
.venv/bin/python scripts/import_kaggle_pilot.py artifacts/phase3-kaggle-result
```

The extractor forbids unexpected/duplicate paths, symlinks, excessive size, missing/corrupted inner artifacts and conflicting or incomplete checkpoint lineage. It stages before publication; it never deserializes model tensors. Unpack requires a fresh destination. Validation checks the approved Qwen config and actual reported Kaggle CUDA identity, not Colab or CPU fixture evidence. The importer registers/reuses a job through the existing FastAPI contract, then imports all three results and artifact descriptors in a single database transaction. Identical retries reuse the result IDs. Keep the unpacked directories at their recorded paths. Metadata and hashes are validated, not independently signed by Kaggle.

Report actual GPU, runtime, metrics, recovered state and import result to the shared handoff only after execution and successful verification. The completed pilot's evidence and limitations are recorded in PHASE_3_KAGGLE_EVIDENCE.md.

## Python 3.13 compatibility update

The first reported Kaggle GPU preflight stopped at Python 3.13.16. The user reported Torch 2.11.0+cu130 and two T4s with 14,912 MiB free each. No model/data download or training occurred. The corrected notebook allows Python 3.13 through its initial version guard only. Its existing pinned Transformers 4.51.3, Datasets 3.6.0, PEFT 0.15.2, Accelerate 1.6.0 and Safetensors 0.5.3 overlay must resolve with binary wheels, protect the installed CUDA stack, pass imports, CPU LoRA training and checkpoint restoration, and pass the real GPU preflight before training is enabled. PyPI publishes a universal Transformers 4.51.3 wheel and an abi3 Linux tokenizers 0.21.1 wheel, but that metadata alone does not establish compatibility with Python 3.13/Torch 2.11. Transformers 5.x and the newer preinstalled PEFT/Datasets/Accelerate stack were not validated with TensorRamp; the overlay intentionally uses the already fixture-tested 4.x API. No claim of Kaggle compatibility is made before actual checks.

Relevant references: https://pypi.org/project/transformers/4.51.3/ ; https://pypi.org/project/tokenizers/0.21.1/ ; https://huggingface.co/docs/transformers/v5.0.0/en/main_classes/model . Transformers v5 uses dtype in model loading, while our tested 4.51 path uses torch_dtype. Further API and runtime differences require explicit tests before switching major versions.

### Replace the prior uploads and run a CPU-only check first

1. Stop the existing Kaggle GPU session in the session manager and verify it stopped. Do not start or repeat GPU training yet.
2. Upload the updated artifacts/phase3-kaggle-source.zip as a new version of your existing private Dataset, or create a new private Dataset and attach only that version. Ensure the attached input contains one source manifest or one source ZIP, not both old and new versions.
3. In a private Kaggle notebook import notebooks/phase3_kaggle_cpu_check.ipynb. Choose Accelerator **None**, enable Internet for package wheels, and attach the updated private Dataset. Set DATASET_ROOT to the actual mounted path, run cells in order. This checks the overlay resolution without replacing Torch/CUDA, then performs a random tiny Qwen CPU LoRA update and checkpoint save/restore. It downloads package wheels only, no pretrained weights or public dataset. Stop the CPU session after recording the complete output and report it.
4. Only after the CPU check succeeds, replace/import notebooks/phase3_kaggle_pilot.ipynb and attach the updated Dataset version. For the separately approved pilot, enable GPU, record the actual start time in UTC, then run sections 1–3 individually. Check exactly one visible GPU, Torch origin and CUDA version unchanged, dependency smoke test passes and all hardware/internet gates pass. Stop and report any errors. Review the report before setting RUN_PILOT = True. Keep the existing 45-minute total limit; do not restart the clock or use Run All.
5. GPU preflight and actual training/resumption remain unverified until executed on Kaggle and the final artifacts are downloaded and imported.

## Completed pilot and future reruns

The user's first Kaggle pilot completed and its validated local evidence is in PHASE_3_KAGGLE_EVIDENCE.md. The updated notebook imports json, validates a complete existing stage before reusing it, verifies any existing per-stage ZIP against a freshly produced ZIP and refuses incomplete/mismatched directories. Existing combined ZIPs are preserved for local validation. This is a local code change, not a newly verified Kaggle execution. Section 1 continues to require the actual GPU start time and enforces the same deadline within subprocesses; the user must stop the session manually. Additional GPU runs require separate approval.

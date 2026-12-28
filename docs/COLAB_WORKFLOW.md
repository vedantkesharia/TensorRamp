# Manual Colab workflow — alternative Phase 3 environment

The currently approved execution platform is personal Kaggle, documented in KAGGLE_WORKFLOW.md. Colab remains an alternative requiring separate approval. The local notebook is prepared and its Python cells were syntax-checked. It has not run in Colab. Obtain specific approval of PHASE_3_PLAN.md before assigning a GPU or downloading public weights/data. Use college account and existing entitlement only.

1. In your Mac terminal at the TensorRamp workspace, run .venv/bin/python scripts/package_colab.py to generate artifacts/phase3-colab-source.zip. The ZIP contains only the reviewed ML Python modules, shared domain contract, and pilot config. It omits .env, .venv, handoff, databases, checkpoints and credentials.
2. After approval, open https://colab.research.google.com/ in your college account. Click File → Upload notebook (or the Upload tab), select notebooks/phase3_colab_pilot.ipynb. Choose Runtime → Change runtime type → GPU, then Save. Do not purchase compute units or subscriptions. If the assigned GPU is unavailable or not suitable, end the session. Availability and usage limits vary. See https://research.google.com/colaboratory/faq.html.
3. Set APPROVED = True only after approval. Run the first cell with Shift+Enter. Inspect GPU, free/total VRAM, driver via nvidia-smi, CUDA build, Torch/Python versions, precision and disk. Share the printed report if any admission condition fails, and disconnect. Run the package setup cell and manually upload only phase3-colab-source.zip when prompted. Pinned libraries are installed within the transient runtime without installing a new Torch build; no Drive mount.
4. Run dataset preparation, then baseline cells in order. Check the printed selection audit and frozen baseline; the manifest is downloaded for local registration. The loader downloads the exact public revisions only with the explicit approval flag. Stop if records or split audit fail. Do not modify the frozen selections or tune on test/unseen.
5. Run one-update smoke cell; inspect parameter, memory and tokens/s measurements. It validates and downloads smoke.zip automatically only after success. Run the interruption step to 4 and download interrupted.zip. Run resumed step to 8, then inspect baseline/final metrics and download resumed.zip. Every training segment is a separate process and restores full local state before continuing. A compatible new runtime may restore from a complete trusted checkpoint after approved upload; use a source snapshot and the exact manifest, verified unpacked checkpoint directory, and run --resume PATH --trust-local-checkpoint. Any extra runtime requires separate approval.
6. Confirm all manual downloads. Click Runtime → Disconnect and delete runtime immediately. If a stage errors or the deadline expires, stop and preserve only fully published checkpoints. The notebook subprocess timeouts are bounded by a shared 45-minute clock; it cannot govern time spent idle between clicks. Do not leave a GPU allocated while waiting or debugging elsewhere.

## Local return and import

Copy the three downloaded ZIP files into TensorRamp's ignored artifacts/ directory manually (avoid unrelated Downloads files). The local safe extractor rejects duplicate paths, traversal, symlinks, oversized entries, unsupported/missing/corrupted evidence before publishing unpacked directories. Commands from project root:

```sh
.venv/bin/python -m tensorramp_ml.llm_transfer unpack artifacts/smoke.zip artifacts/phase3-smoke
.venv/bin/python -m tensorramp_ml.llm_transfer unpack artifacts/interrupted.zip artifacts/phase3-interrupted
.venv/bin/python -m tensorramp_ml.llm_transfer unpack artifacts/resumed.zip artifacts/phase3-resumed
```

Submit artifacts/phase3-resumed/manifest.json to existing POST /jobs (start that API with `TENSORRAMP_TRUSTED_JOB_API=1`) (or use the local FastAPI TestClient with development DB configuration, as in Phase 2), obtain the job ID and import each bundle:

```sh
set -a
source .env
set +a
.venv/bin/python -m tensorramp.import_cli JOB_ID artifacts/phase3-smoke
.venv/bin/python -m tensorramp.import_cli JOB_ID artifacts/phase3-interrupted
.venv/bin/python -m tensorramp.import_cli JOB_ID artifacts/phase3-resumed
```

The importer validates evidence without loading PyTorch tensors and persists metadata transactionally with existing job, result and artifact records. Repeated identical imports are idempotent, conflicting identifiers fail. Keep local artifact paths intact. The job remains queued because no worker lease exists. No internet-accessible control plane, Drive, remote upload, or paid services.

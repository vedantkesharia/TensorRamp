# TensorRamp
Train. Evaluate. Optimize. Deploy.

TensorRamp is an early-stage local control plane for reproducible open-weight model experiments. Phase 1 local database and API verification passed. Phase 2 runs deterministic CPU training with checkpoint recovery. A Phase 3 personal Kaggle GPU LoRA pilot completed at limited scope. Phase 4 demonstrates fenced CPU checkpoint and result publication, natural lease-expiry recovery, and broker restart using macOS workers and an ARM64 Linux container on Docker Desktop. Phase 5 adds transactional exclusive simulated GPU admission and real resource-backed local CPU container execution, confirmed container reclamation, logical tenant quotas, estimated-budget accounting and durable scheduling events, with persistent FIFO/priority/aging/weighted tenant ordering, independent placement policies and opt-in cooperative checkpoint-aware CPU preemption. The seeded placement comparison remains a simulation. Physical GPU scheduling, production isolation, distributed workers, cloud execution and serving remain future work.

## Local setup
Once installed, `sh scripts/tensorramp.sh setup` and `start` run the whole platform; the console then shows what is missing.

Follow [local development](docs/LOCAL_DEVELOPMENT.md) to start the dedicated PostgreSQL 17 Compose service, migrate both databases and run verification. API documentation is available at `/docs`. This API has no login: its job routes answer only if the process has `TENSORRAMP_TRUSTED_JOB_API=1`; for daily use there is the console. Submit a manifest to `POST /jobs` with an optional `Idempotency-Key` header. `GET /jobs/{id}/manifest` exports it. Keep the unauthenticated development server bound to localhost.

AWS and Bedrock are disabled placeholders. No external execution exists. See docs/IMPLEMENTATION_STATUS.md for limitations.

See [Phase 2 experiment evidence](docs/PHASE_2_EXPERIMENT.md), the [Phase 3 Kaggle pilot summary](docs/PHASE_3_KAGGLE_EVIDENCE.md), the [validated LoRA/QLoRA comparison summary](docs/QLORA_COMPARISON_EVIDENCE.md), and the [vLLM base-versus-LoRA serving benchmark](docs/VLLM_KAGGLE_EVIDENCE.md). GPU experiments are manual and require the approvals and resource checks in their runbooks.

## Fresh clone and local verification

Use Python supported by `pyproject.toml`, Docker Desktop/Compose, and the instructions in [local development](docs/LOCAL_DEVELOPMENT.md). That guide creates an ignored project-local `.env` with a random password and the required variables: `TENSORRAMP_POSTGRES_PASSWORD`, `TENSORRAMP_POSTGRES_PORT`, `TENSORRAMP_DATABASE_URL`, and `TENSORRAMP_TEST_DATABASE_URL`. `.env.example` contains placeholders only; replace them locally and never commit `.env`. The ignore rules also exclude local AWS/Kaggle/SSH credential directories and private-key files.

From the project root, after creating `.venv`, installing `.[test]`, and setting up `.env` as documented:

```sh
set -a
source .env
set +a
docker compose -f compose.yaml up -d --wait --wait-timeout 120
.venv/bin/alembic upgrade head
TENSORRAMP_DATABASE_URL="$TENSORRAMP_TEST_DATABASE_URL" .venv/bin/alembic upgrade head
HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 .venv/bin/python -m pytest -q -rs
```

The project is **not fully reproducible from Git alone**: Python packages and the PostgreSQL image are external dependencies, and manual Kaggle experiments require separately obtained model/data assets, platform access, and approval. Curated evidence summaries and limitations in `docs/` are intended for version control; raw benchmark JSON, checkpoints, model weights, executed notebooks, Kaggle ZIPs and downloaded evidence remain local and ignored. The summaries do not replace those raw artifacts.

## Monitoring

A read-only metrics exporter, JSON logs, alert rules and Grafana dashboards are in `backend/tensorramp/exporter.py`, `backend/tensorramp/oplog.py` and `observability/`. They run locally with Docker Compose, on loopback only. Setup, access, results and limits: `docs/OBSERVABILITY.md`.

Remote CPU workers connect over mutual TLS with a second, separate credential and run as their own process: `docs/REMOTE_WORKERS.md`. Tested on one machine; no GPU.

Helm charts for the whole system, with workers that run training as Kubernetes pods: `docs/KUBERNETES_RUNBOOK.md`. Verified on a local CPU cluster only.

## Frontend

A landing page and an operations console: training and inference analytics, login with roles, submitting, cancelling and repeating CPU jobs. Local only. `docs/FRONTEND.md`, `docs/CONSOLE_SECURITY.md`.

## Operation

HTTPS for a private network: `docs/CONSOLE_SECURITY.md`. Backup and restore: `docs/BACKUP_AND_RECOVERY.md`. Linux: `docs/LINUX_INSTALLATION.md`. Internal security review: `docs/SECURITY_REVIEW.md`.

## Pre-push review

This workspace is a Git repository on branch `main` with an `origin` remote. Commits and pushes are made manually. Before pushing, review status and both staged/unstaged diffs; run a redacted secret scan and inspect large-file candidates:

```sh
git status --short --branch
git diff --check
git diff --stat
git diff
git diff --cached --check
git diff --cached
gitleaks dir --redact .
find . -type f -size +10M -not -path './.git/*' -print
```

The reviewed notebook allowlist is `phase3_colab_pilot.ipynb`, `phase3_kaggle_cpu_check.ipynb`, `phase3_kaggle_pilot.ipynb`, `cuda_comparison_kaggle_t4x2_approved_45m.ipynb`, `qlora_comparison_kaggle_v4.ipynb`, `vllm_lora_benchmark_kaggle_v1.ipynb`, and `vllm_lora_benchmark_kaggle_v2.ipynb`. Stage only reviewed source, tests, migrations, configuration templates, setup documentation, and those notebooks; do not stage `.env`, `artifacts/`, `.local/`, `output_*`, or raw experiment results. After reviewing the staged diff and confirming the secret/large-file scans, commit and push manually:

```sh
git add .gitignore .env.example AGENTS.md .github README.md alembic.ini compose.yaml configs docker docs migrations backend ml scripts tests pyproject.toml
git add notebooks/phase3_colab_pilot.ipynb notebooks/phase3_kaggle_cpu_check.ipynb notebooks/phase3_kaggle_pilot.ipynb notebooks/cuda_comparison_kaggle_t4x2_approved_45m.ipynb notebooks/qlora_comparison_kaggle_v4.ipynb notebooks/vllm_lora_benchmark_kaggle_v1.ipynb notebooks/vllm_lora_benchmark_kaggle_v2.ipynb
git status --short
git diff --cached --check
git diff --cached
gitleaks dir --redact .
git commit
git push origin main
```

Run the pre-push large-file check above before committing and investigate anything over 10 MiB. Do not treat `.gitignore` as protection for files already tracked or present in Git history. No full secret scan of the Git history has been recorded; `gitleaks` was not installed at the last audit.

A native CUDA worker for one exclusive NVIDIA GPU is implemented and off by default: `docs/CUDA_WORKER.md`. It has only run against a simulated GPU host.

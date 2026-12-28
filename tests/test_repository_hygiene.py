"""What Git may hold. Reads the index and the ignore rules only; a finding names a file, never a value."""
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IGNORED = """.env .env.production deploy/prod.env frontend/.env.local .aws/credentials kaggle.json my_accessKeys.csv certs/server.pem certs/ca.key
certs/server.crt worker.p12 id_ed25519 invitation invitation/agent.json identity/credential.json scheduler-url tensorramp_monitor-url
grafana-password .kube/config kubeconfig kubeconfig-local.yaml deploy/kubernetes/roles.secret.yaml deploy/kubernetes/values-private.yaml
infra/terraform.tfstate infra/terraform.tfstate.backup infra/.terraform/x infra/prod.tfvars experiment.json deploy/aws/identity.json
.local/aws/experiment.json .venv/bin/python backend/__pycache__/a.pyc .pytest_cache/x htmlcov/index.html .coverage .coverage.host
frontend/node_modules/a/index.js frontend/.next/BUILD_ID frontend/test-results/a/trace.zip frontend/playwright-report/index.html
frontend/blob-report/x frontend/coverage/x frontend/tsconfig.tsbuildinfo screenshots/a.png mlflow.db mlflow.db-wal mlruns/0/meta.yaml
mlartifacts/x backups/a before.dump before.sql.gz before.pgdump prometheus_data/wal/0 grafana_data/grafana.db server.log server.log.1
adapter_model.safetensors state.pt model.gguf data.parquet weights.npz checkpoints/step-000001/checkpoint.json
artifacts/cuda-fixture-check-source-v1.bin artifacts/vllm-lora-adapter-v4-step8.bin tensorramp-cuda-fixture-check-v1-x-complete.zip
output_cuda/a.ipynb output/a.json
cuda_fixture_check_kaggle_v1.ipynb notebooks/executed.ipynb messages.jsonl docs/PROJECT_HANDOFF.md .DS_Store docs/.DS_Store
.claude/settings.local.json secrets.enc platform-development-20261228T000000/manifest.json platform-development-20261228T000000/settings/worker.json
restored/manifest.json restored-secrets/credentials/scheduler tls/chain alerts/state.json https.json worker.json compose.override.yaml
.local/backups/platform-development-x/manifest.json .local/platform/development/tls/ca.key .local/platform/development/alerts/journal.jsonl ca.der"""
WITH_SPACES = ["output cuda/result.zip", "output cuda/cuda-fixture-check-kaggle-v1.ipynb", "output cuda/notes.json", "cuda fixture output/a.json", "vllm output/a.zip", "notebooks/cuda_fixture_check_kaggle_v1 (1).ipynb"]
KEPT = """.env.example README.md AGENTS.md backend/tensorramp/new_module.py migrations/versions/0036_next.py frontend/package-lock.json frontend/.npmrc
docker/cuda-worker/requirements.lock docker/cuda-worker/Dockerfile docker/cuda-worker/downloads.json deploy/aws/mlflow.lock deploy/aws/compose.yaml
deploy/kubernetes/tensorramp/templates/new.yaml deploy/kubernetes/tensorramp/values.yaml configs/cuda-validation-job.json
observability/grafana/dashboards/new.json observability/monitoring_role.sql tests/test_new.py tests/fixtures/new.json
notebooks/cuda_fixture_check_kaggle_v1.ipynb notebooks/vllm_lora_benchmark_kaggle_v2.ipynb scripts/package_cuda_fixture_check.py
docs/decisions/0041-next.md docs/BACKUP_AND_RECOVERY.md docs/SECURITY_REVIEW.md compose.observability.linux.yaml scripts/platform_recovery.py
scripts/restore_example.py backend/tensorramp/alert_receiver.py backend/tensorramp/console_tls.py frontend/server/edge.ts observability/prometheus/rules.yml docs/images/observability/new.png frontend/lib/openapi.json infra/example.tfvars.example"""
SECRETS = {
    "AWS key": rb"(?:AKIA|ASIA)[0-9A-Z]{16}", "private key": rb"PRIVATE KEY-----\s+[A-Za-z0-9+/=\s]{100,}", "GitHub token": rb"gh[pousr]_[A-Za-z0-9]{30,}",
    "Hugging Face token": rb"\bhf_[A-Za-z0-9]{30,}", "API key": rb"\bsk-[A-Za-z0-9_-]{24,}", "Google key": rb"AIza[0-9A-Za-z_-]{35}",
    "Slack token": rb"xox[abprs]-[A-Za-z0-9-]{10,}", "Kaggle key": rb"\"key\"\s*:\s*\"[0-9a-f]{32}\"",
    "random database password": rb"postgresql[a-z+]*://\w+:[0-9a-f]{32,}@", "AWS account": rb"arn:aws:[a-z0-9-]+:[a-z0-9-]*:\d{12}:"}


def git(*arguments, text=None):
    return subprocess.run(["git", *arguments], cwd=ROOT, input=text, capture_output=True, text=True, timeout=60)


pytestmark = pytest.mark.skipif(git("rev-parse", "--is-inside-work-tree").returncode != 0, reason="not a Git checkout")


def ignored(paths):
    return set(git("check-ignore", "--no-index", "--stdin", text="\n".join(paths)).stdout.splitlines())


def eligible():
    """Everything the next `git add .` could commit, together with what is tracked already."""
    return [ROOT / name for name in git("ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout.split("\0") if name and (ROOT / name).is_file()]


def test_private_and_generated_files_are_ignored():
    paths = IGNORED.split() + WITH_SPACES
    assert len(paths) > 75 and sorted(set(paths) - ignored(paths)) == []


def test_source_files_are_not_ignored():
    paths = KEPT.split()
    assert len(paths) > 25 and ignored(paths) == set()


def test_no_tracked_file_matches_an_ignore_rule():
    """A rule does not protect a file that is tracked already."""
    assert git("ls-files", "--cached", "--ignored", "--exclude-standard").stdout.split() == []


def test_eligible_files_hold_no_credentials_and_are_small():
    found = [f"{path.relative_to(ROOT)}: {kind}" for path in eligible() for kind, rule in SECRETS.items() if re.search(rule, path.read_bytes())]
    assert found == []
    assert [str(path.relative_to(ROOT)) for path in eligible() if path.stat().st_size > 1024**2] == []


def test_eligible_notebooks_were_never_run():
    books = [path for path in eligible() if path.suffix == ".ipynb"]
    assert len(books) >= 8
    for path in books:
        cells = json.loads(path.read_text())["cells"]
        assert all(not cell.get("outputs") and cell.get("execution_count") is None for cell in cells), path.name


def test_public_documents_name_no_private_place():
    private = re.compile(r"/Users/|/private/var/|Documents/Folder|\b\d{12}\b(?=.{0,20}account)|@gmail\.com")
    assert [path.name for path in eligible() if path.suffix == ".md" and private.search(path.read_text())] == []


def test_the_synthetic_mlflow_run_is_named_only_where_it_is_explained():
    """Run 1 of the development MLflow is a test fixture. No summary, catalogue or benchmark may count it."""
    holders = {path.relative_to(ROOT).as_posix() for path in eligible() if path != Path(__file__).resolve() and re.search(rb"1bc0fae4|f8e067d0", path.read_bytes())}
    assert holders == {"docs/MLFLOW_PROVENANCE.md"}

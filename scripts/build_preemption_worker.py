"""Derive a source-only CPU image from the approved immutable local parent."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

PARENT = "sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b"
ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"tensorramp-cpu-worker:[a-z0-9][a-z0-9_.-]{0,80}", args.tag):
        raise ValueError("Invalid project-local image tag")
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise ValueError("Unset Docker endpoint overrides before a local build")
    endpoint = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                              capture_output=True, text=True, check=True).stdout.strip()
    if not endpoint.startswith("unix:///"):
        raise ValueError("CPU worker build requires a local Unix Docker socket")
    parent = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", PARENT],
                            capture_output=True, text=True, check=True)
    if parent.stdout.strip() != PARENT:
        raise RuntimeError("Approved parent image unavailable")
    check = subprocess.run(["docker", "image", "inspect", args.tag], capture_output=True, text=True)
    if check.returncode == 0 or "No such image" not in check.stderr:
        raise ValueError("Refusing existing or unverified tag")
    with tempfile.TemporaryDirectory(prefix="preemption-worker-", dir=ROOT / ".local") as directory:
        context = Path(directory)
        shutil.copyfile(ROOT / "ml/tensorramp_ml/local_worker.py", context / "local_worker.py")
        (context / "Dockerfile").write_text(f'FROM {PARENT}\nCOPY local_worker.py /opt/tensorramp/ml/tensorramp_ml/local_worker.py\nLABEL org.tensorramp.preemption="checkpoint-boundary-v1"\n')
        subprocess.run(["docker", "build", "--platform", "linux/arm64", "--pull=false", "--network=none", "--tag", args.tag, str(context)],
                       check=True, env={**os.environ, "DOCKER_BUILDKIT": "0"})


if __name__ == "__main__":
    main()

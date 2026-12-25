"""Build a local CPU worker from an explicit source allowlist after download approval."""
import argparse
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    "backend/tensorramp/__init__.py",
    "backend/tensorramp/domain.py", "backend/tensorramp/resource_contracts.py",
    "ml/tensorramp_ml/__init__.py",
    "ml/tensorramp_ml/artifacts.py",
    "ml/tensorramp_ml/checkpoint.py",
    "ml/tensorramp_ml/local_worker.py",
    "ml/tensorramp_ml/spec.py",
    "ml/tensorramp_ml/training.py",
    "docker/cpu-worker/Dockerfile",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="New tensorramp-cpu-worker:<tag> image tag")
    args = parser.parse_args()
    if not re.fullmatch(r"tensorramp-cpu-worker:[a-z0-9][a-z0-9_.-]{0,80}", args.tag):
        raise ValueError("Invalid TensorRamp worker image tag")
    check = subprocess.run(["docker", "image", "inspect", args.tag], capture_output=True, text=True)
    if check.returncode == 0:
        raise ValueError("Refusing to overwrite an existing image tag")
    if "No such image" not in check.stderr:
        raise RuntimeError("Cannot verify Docker image tag availability")
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cpu-worker-build-", dir=local) as directory:
        context = Path(directory)
        for name in SOURCES:
            target = context / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        env = dict(os.environ, DOCKER_BUILDKIT="0")
        subprocess.run(["docker", "build", "--platform", "linux/arm64", "--pull=false",
                        "--tag", args.tag, "--file", str(context / "docker/cpu-worker/Dockerfile"),
                        str(context)], check=True, env=env)


if __name__ == "__main__":
    main()

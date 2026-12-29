"""Build a hash-locked LLM fixture worker from the existing local CPU image."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PARENT = "sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6"
LOCK = ROOT / "docker/llm-cpu-worker/requirements.lock"
WHEELHOUSE = ROOT / ".local/llm-cpu-wheelhouse"
SOURCES = (
    "backend/tensorramp/domain.py",
    "backend/tensorramp/resource_contracts.py",
    "backend/tensorramp/managed_workloads.py",
    "ml/tensorramp_ml/__init__.py",
    "ml/tensorramp_ml/artifacts.py",
    "ml/tensorramp_ml/checkpoint.py",
    "ml/tensorramp_ml/compare.py",
    "ml/tensorramp_ml/local_worker.py",
    "ml/tensorramp_ml/managed_llm_worker.py",
    "ml/tensorramp_ml/spec.py",
    "ml/tensorramp_ml/training.py",
    "ml/tensorramp_ml/llm_artifacts.py",
    "ml/tensorramp_ml/llm_checkpoint.py",
    "ml/tensorramp_ml/llm_contract.py",
    "ml/tensorramp_ml/llm_data.py",
    "ml/tensorramp_ml/llm_dependencies.py",
    "ml/tensorramp_ml/llm_eval.py",
    "ml/tensorramp_ml/llm_fixture.py",
    "ml/tensorramp_ml/llm_runner.py",
    "ml/tensorramp_ml/llm_runtime.py",
    "ml/tensorramp_ml/llm_spec.py",
    "ml/tensorramp_ml/llm_training.py",
)
REQUIREMENT = re.compile(
    r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9.+_-]+) --hash=sha256:([a-f0-9]{64})$"
)


def _lock_entries():
    from packaging.utils import canonicalize_name  # here, because other builders import this file without having the package
    entries = {}
    for line in LOCK.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        match = REQUIREMENT.fullmatch(line)
        if match is None:
            raise ValueError("Malformed LLM worker dependency lock")
        name, version, digest = match.groups()
        key = canonicalize_name(name)
        if key in entries:
            raise ValueError("Duplicate LLM worker dependency lock entry")
        entries[key] = (version, digest)
    if not entries:
        raise ValueError("LLM worker dependency lock is empty")
    return entries


def _verify_wheelhouse():
    from packaging.utils import canonicalize_name, parse_wheel_filename
    if WHEELHOUSE.is_symlink() or not WHEELHOUSE.is_dir():
        raise ValueError("Local LLM wheelhouse is unavailable")
    entries = _lock_entries()
    files = list(WHEELHOUSE.iterdir())
    if any(path.is_symlink() or not path.is_file() or path.suffix != ".whl" for path in files):
        raise ValueError("LLM wheelhouse must contain only wheel files")
    if len(files) != len(entries):
        raise ValueError("LLM wheelhouse does not match the locked package count")
    found = set()
    for path in files:
        name, version, _, tags = parse_wheel_filename(path.name)
        key = canonicalize_name(name)
        if key not in entries or key in found or str(version) != entries[key][0]:
            raise ValueError("Unexpected or duplicate LLM wheel")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != entries[key][1]:
            raise ValueError("LLM wheel hash does not match the lock")
        if not any(
            tag.platform == "any" and tag.abi == "none"
            or "aarch64" in tag.platform and "manylinux" in tag.platform
            for tag in tags
        ):
            raise ValueError("LLM wheel is not a Linux/ARM64 or universal wheel")
        found.add(key)
    if found != set(entries):
        raise ValueError("LLM wheelhouse is missing locked packages")
    return sum(path.stat().st_size for path in files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="New project-local worker image tag")
    args = parser.parse_args()
    if not re.fullmatch(r"tensorramp-cpu-worker:[a-z0-9][a-z0-9_.-]{0,80}", args.tag):
        raise ValueError("Invalid project-local image tag")
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise ValueError("Unset Docker endpoint overrides before a local build")
    endpoint = subprocess.run(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if not endpoint.startswith("unix:///"):
        raise ValueError("LLM worker build requires a local Unix Docker socket")
    parent = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", PARENT],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if parent != PARENT:
        raise RuntimeError("Approved local preemption worker image is unavailable")
    existing = subprocess.run(["docker", "image", "inspect", args.tag], capture_output=True, text=True)
    if existing.returncode == 0 or "No such image" not in existing.stderr:
        raise ValueError("Refusing existing or unverified image tag")
    wheel_bytes = _verify_wheelhouse()
    with tempfile.TemporaryDirectory(prefix="llm-cpu-worker-", dir=ROOT / ".local") as directory:
        context = Path(directory)
        shutil.copyfile(ROOT / "docker/llm-cpu-worker/Dockerfile", context / "Dockerfile")
        shutil.copyfile(LOCK, context / "requirements.lock")
        shutil.copytree(WHEELHOUSE, context / "wheelhouse")
        for source in SOURCES:
            target = context / "source" / source
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source, target)
        subprocess.run(
            ["docker", "build", "--platform", "linux/arm64", "--pull=false", "--network=none",
             "--tag", args.tag, "--file", str(context / "Dockerfile"), str(context)],
            check=True, env={**os.environ, "DOCKER_BUILDKIT": "0"},
        )
    image = subprocess.run(
        ["docker", "image", "inspect", args.tag],
        capture_output=True, text=True, check=True,
    )
    print(f"wheelhouse_bytes={wheel_bytes}")
    print(image.stdout)


if __name__ == "__main__":
    main()

"""Manual Kaggle pilot packaging, chain verification and environment checks.

No Kaggle API, account access, training or downloads take place at import.
"""
import importlib.metadata
import json
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from .llm_dependencies import runtime_pins

STAGES = ("smoke", "interrupted", "resumed")
SEGMENTS = ((0, 1), (1, 4), (4, 8))
RESULT_FILENAME = "tensorramp-phase3-kaggle-result.zip"


def validate_chain(root, stages=STAGES, segments=SEGMENTS, *, require_kaggle=True):
    from .llm_artifacts import validate_llm_bundle, validate_checkpoint
    from .llm_spec import LLMConfig, QWEN, QWEN_REVISION
    from .spec import digest
    if len(stages) != len(segments) or len(set(stages)) != len(stages):
        raise ValueError("Invalid pilot segment layout")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected unpacked pilot directory")
    manifest = previous = None
    ids = set()
    results = []
    for name, (start, end) in zip(stages, segments):
        directory = root/name
        candidate, result = validate_llm_bundle(directory)
        if (result.starting_step, result.final_step) != (start, end):
            raise ValueError("Unexpected segment step range")
        if result.experiment_id in ids:
            raise ValueError("Duplicate segment experiment identifier")
        ids.add(result.experiment_id)
        if manifest is None:
            manifest = candidate
            if start != 0:
                raise ValueError("Pilot must begin at step zero")
            if require_kaggle and (
                manifest.model_reference != QWEN or manifest.model_revision != QWEN_REVISION
                or manifest.training_method != "lora" or manifest.seed != 42
                or manifest.training_config != LLMConfig().model_dump()
                or manifest.checkpoint_config != {"every_steps": 4}
            ):
                raise ValueError("Result does not match approved Kaggle pilot")
        elif candidate != manifest or result.hardware != previous.hardware or result.baseline != previous.baseline:
            raise ValueError("Pilot segment provenance differs")
        if require_kaggle and (
            result.hardware.get("execution_environment") != "kaggle"
            or result.hardware.get("device") != "cuda"
            or result.hardware.get("visible_gpu_count") != 1
        ):
            raise ValueError("Expected single visible Kaggle CUDA GPU evidence")
        if previous is not None:
            parent = validate_checkpoint(root/stages[len(results)-1]/"checkpoints"/f"step-{start:06d}",
                                         manifest, previous.hardware)
            if result.parent_checkpoint_sha256 != digest(parent.model_dump(mode="json")):
                raise ValueError("Pilot checkpoint ancestry mismatch")
            if result.history[:start] != previous.history:
                raise ValueError("Resumed history differs from previous segment")
        if result.status != ("completed" if name == stages[-1] else "interrupted"):
            raise ValueError("Unexpected pilot segment status")
        previous = result
        results.append(result)
    return manifest, results


def export_pilot(root, output):
    return _export_chain(root, output, STAGES, SEGMENTS, require_kaggle=True)


def _export_chain(root, output, stages, segments, *, require_kaggle):
    from .llm_artifacts import MAX_BUNDLE
    from .llm_transfer import export_bundle
    validate_chain(root, stages, segments, require_kaggle=require_kaggle)
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pilot-", dir=output.parent) as tmp:
        staging = Path(tmp)
        for stage in stages:
            export_bundle(root/stage, staging/f"{stage}.zip")
        combined = staging/RESULT_FILENAME
        with zipfile.ZipFile(combined, "x", compression=zipfile.ZIP_STORED) as archive:
            for stage in stages:
                archive.write(staging/f"{stage}.zip", f"{stage}.zip")
        if combined.stat().st_size > MAX_BUNDLE:
            raise ValueError("Combined pilot archive exceeds size limit")
        combined.rename(output)


def unpack_pilot(archive_path, output):
    return _unpack_chain(archive_path, output, STAGES, SEGMENTS, require_kaggle=True)


def _unpack_chain(archive_path, output, stages, segments, *, require_kaggle):
    from .llm_artifacts import MAX_BUNDLE
    from .llm_transfer import import_archive
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pilot-", dir=output.parent) as tmp:
        staging = Path(tmp)
        unpacked = staging/"unpacked"
        unpacked.mkdir()
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            expected = {f"{stage}.zip" for stage in stages}
            if len(entries) != len(expected) or {e.filename for e in entries} != expected:
                raise ValueError("Unexpected pilot archive paths")
            if sum(e.file_size for e in entries) > MAX_BUNDLE:
                raise ValueError("Pilot archive exceeds size limit")
            for entry in entries:
                if entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16) or not 0 < entry.file_size <= MAX_BUNDLE:
                    raise ValueError("Unsafe pilot archive entry")
                path = staging/entry.filename
                with archive.open(entry) as source, path.open("xb") as target:
                    left = entry.file_size
                    while chunk := source.read(min(1024**2, left+1)):
                        left -= len(chunk)
                        if left < 0:
                            raise ValueError("Pilot archive expanded beyond declared size")
                        target.write(chunk)
                    if left:
                        raise ValueError("Incomplete pilot archive")
                import_archive(path, unpacked/path.stem)
        validate_chain(unpacked, stages, segments, require_kaggle=require_kaggle)
        unpacked.rename(output)


def public_connectivity():
    """Read bounded, public metadata only, never model or dataset contents."""
    urls = (
        "https://huggingface.co/api/models/Qwen/Qwen2.5-0.5B-Instruct",
        "https://huggingface.co/api/datasets/LiquidAI/structured-extraction",
        "https://pypi.org/pypi/transformers/4.51.3/json",
    )
    reports = []
    for url in urls:
        with urllib.request.urlopen(url, timeout=15) as response:
            if response.status != 200:
                raise RuntimeError("Required public service is unreachable")
            reports.append({"service": url.split("/")[2], "status": response.status})
    return reports


def protected_package(name):
    normalized = re.sub(r"[-_.]+", "-", name).lower()
    return normalized in {"torch", "pytorch", "torchvision", "torchaudio", "triton", "pytorch-triton"} or normalized.startswith(("nvidia-", "cuda-", "torch-"))


def dependency_plan(report):
    """Return exact wheel requirements only if no CUDA-stack changes are planned."""
    requirements = []
    for item in report["install"]:
        metadata = item["metadata"]
        name, version = metadata["name"], metadata["version"]
        if protected_package(name):
            raise RuntimeError(f"Installer would change protected CUDA package: {name}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not re.fullmatch(r"[A-Za-z0-9_.+!-]+", version):
            raise ValueError("Unexpected dependency metadata")
        requirements.append(f"{name}=={version}")
    return requirements


def install_overlay(target, timeout):
    """Resolve against installed Kaggle packages, install only planned wheels into target."""
    if target.exists():
        raise FileExistsError(target)
    if timeout <= 0:
        raise TimeoutError("Dependency setup deadline reached")
    stop = time.monotonic()+timeout
    target.parent.mkdir(parents=True, exist_ok=True)
    roots = [f"{name}=={version}" for name, version in runtime_pins().items()] + ["pydantic>=2,<3"]
    with tempfile.TemporaryDirectory(prefix=".deps-", dir=target.parent) as tmp:
        report = Path(tmp)/"plan.json"
        constraint = Path(tmp)/"torch.txt"
        constraint.write_text("torch==="+importlib.metadata.version("torch")+"\n")
        base = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
        def run(args):
            remaining = stop-time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Dependency setup deadline reached")
            subprocess.run(args, check=True, timeout=remaining)
        run(base+["install", "--dry-run", "--report", str(report), "--only-binary=:all:",
                  "--no-cache-dir", "--index-url", "https://pypi.org/simple", "-c", str(constraint)]+roots)
        requirements = dependency_plan(json.loads(report.read_text()))
        if requirements:
            run(base+["install", "--no-deps", "--only-binary=:all:", "--no-cache-dir",
                      "--index-url", "https://pypi.org/simple", "--target", str(target)]+requirements)
        else:
            target.mkdir()
    return requirements


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["export", "unpack", "validate"])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if args.command == "validate":
        _, results = validate_chain(args.source)
        print("Validated Kaggle pilot:", [str(result.experiment_id) for result in results])
    elif args.output is None:
        parser.error("Output path required")
    else:
        (export_pilot if args.command == "export" else unpack_pilot)(args.source, args.output)

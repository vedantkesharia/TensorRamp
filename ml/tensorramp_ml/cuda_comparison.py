"""Validate a matched uninterrupted versus resumed LoRA comparison."""
import argparse
import hashlib
import json
import math
import os
import shutil
import stat
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from .llm_artifacts import MAX_BUNDLE, validate_checkpoint, validate_llm_bundle
from .llm_spec import LLMConfig, QWEN, QWEN_REVISION
from .spec import digest
from .llm_transfer import export_bundle, import_archive

STAGES = ("smoke", "uninterrupted", "interrupted", "resumed")


def _validate_hardware_session(root, runtime, *, max_session_minutes=45):
    if type(max_session_minutes) is not int or not 1 <= max_session_minutes <= 120:
        raise ValueError("Invalid approved session limit")
    hardware_path = root / "hardware.json"
    session_path = root / "session.json"
    for path in (hardware_path, session_path):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            raise ValueError("Missing or invalid hardware/session evidence")
    hardware = json.loads(hardware_path.read_bytes())
    session = json.loads(session_path.read_bytes())
    assigned = hardware.get("assigned_gpus")
    count = hardware.get("assigned_gpu_count")
    if (type(count) is not int or count not in (1, 2) or not isinstance(assigned, list)
            or len(assigned) != count or any(not isinstance(item, dict) for item in assigned)):
        raise ValueError("Invalid assigned GPU inventory")
    uuids = [item.get("uuid") for item in assigned]
    models = [item.get("name") for item in assigned]
    selected = hardware.get("selected_gpu_uuid")
    unselected = [item for item in uuids if item != selected]
    if (len(set(uuids)) != count or any(not isinstance(item, str) or not item.startswith("GPU-") for item in uuids)
            or any(name != "Tesla T4" for name in models) or selected not in uuids
            or hardware.get("assigned_gpu_models") != models
            or hardware.get("selected_gpu") != "Tesla T4"
            or hardware.get("visible_gpu_count") != 1
            or hardware.get("cuda_visible_gpu_uuids") != [selected]
            or hardware.get("unselected_assigned_gpu_uuids") != unselected
            or type(hardware.get("free_GiB")) not in (int, float) or hardware["free_GiB"] < 8):
        raise ValueError("GPU inventory or single-device selection does not match approval")
    if (runtime.get("device") != "cuda" or runtime.get("execution_environment") != "kaggle"
            or runtime.get("visible_gpu_count") != 1 or runtime.get("assigned_gpu_count") != count
            or runtime.get("assigned_gpu_models") != models or runtime.get("assigned_gpu_uuids") != uuids
            or runtime.get("selected_gpu_uuid") != selected or runtime.get("gpu") != "Tesla T4"
            or hardware.get("torch") != runtime.get("torch")
            or hardware.get("CUDA_build") != runtime.get("cuda")
            or hardware.get("driver") != runtime.get("driver")):
        raise ValueError("Runtime does not match authenticated hardware report")
    if (not isinstance(session, dict) or type(session.get("started_utc")) is not str
            or type(session.get("deadline_utc")) is not str):
        raise ValueError("Invalid session deadline evidence")
    try:
        started = datetime.fromisoformat(session["started_utc"].replace("Z", "+00:00"))
        deadline = datetime.fromisoformat(session["deadline_utc"].replace("Z", "+00:00"))
        duration = (deadline - started).total_seconds()
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Invalid session deadline evidence") from error
    if (started.tzinfo is None or deadline.tzinfo is None or
            not 0 < duration <= max_session_minutes * 60):
        raise ValueError(f"Session exceeds the approved {max_session_minutes}-minute limit")


def validate_comparison(root, *, final_step=8, split_step=4, require_cuda=True, max_session_minutes=45):
    results = {}
    manifest = None
    for name in STAGES:
        candidate, result = validate_llm_bundle(root / name)
        if manifest is None:
            manifest = candidate
        elif candidate != manifest or result.hardware != results["smoke"].hardware or result.baseline != results["smoke"].baseline:
            raise ValueError("Comparison provenance mismatch")
        results[name] = result
    expected = {"smoke": (0, 1, "interrupted"),
                "uninterrupted": (0, final_step, "completed"),
                "interrupted": (0, split_step, "interrupted"),
                "resumed": (split_step, final_step, "completed")}
    for name, result in results.items():
        if (result.starting_step, result.final_step, result.status) != expected[name]:
            raise ValueError("Unexpected comparison segment")
    if require_cuda and (manifest.model_reference != QWEN or manifest.model_revision != QWEN_REVISION
            or manifest.training_method != "lora" or manifest.seed != 42
            or manifest.training_config != LLMConfig().model_dump()
            or manifest.checkpoint_config != {"every_steps": 4}
            or results["smoke"].hardware.get("device") != "cuda"
            or results["smoke"].hardware.get("visible_gpu_count") != 1):
        raise ValueError("Comparison does not match the pinned CUDA pilot")
    if require_cuda:
        _validate_hardware_session(root, results["smoke"].hardware, max_session_minutes=max_session_minutes)
    partial, resumed, full = results["interrupted"], results["resumed"], results["uninterrupted"]
    parent = validate_checkpoint(root / "interrupted" / "checkpoints" / f"step-{split_step:06d}",
                                 manifest, partial.hardware)
    if resumed.parent_checkpoint_sha256 != digest(parent.model_dump(mode="json")):
        raise ValueError("Resumed checkpoint lineage mismatch")
    if resumed.history[:split_step] != partial.history:
        raise ValueError("Resumed training history differs from checkpoint")
    for a, b in zip(full.history, resumed.history):
        if any(a[key] != b[key] for key in ("step", "ids", "lr", "input_tokens", "supervised_tokens")):
            raise ValueError("Training sample or optimizer-step mismatch")
    from safetensors.torch import load_file
    import torch
    full_adapter = load_file(str(root / "uninterrupted" / "checkpoints" /
                                 f"step-{final_step:06d}" / "adapter_model.safetensors"))
    resumed_adapter = load_file(str(root / "resumed" / "checkpoints" /
                                    f"step-{final_step:06d}" / "adapter_model.safetensors"))
    if full_adapter.keys() != resumed_adapter.keys():
        raise ValueError("Adapter tensor names differ")
    max_difference = 0.0
    for key, tensor in full_adapter.items():
        other = resumed_adapter[key]
        if tensor.shape != other.shape or not torch.isfinite(tensor).all() or not torch.isfinite(other).all():
            raise ValueError("Invalid or incompatible adapter tensors")
        max_difference = max(max_difference, (tensor.float() - other.float()).abs().max().item())
    if not math.isfinite(max_difference):
        raise ValueError("Nonfinite adapter difference")
    differences = [abs(a["loss"] - b["loss"]) for a, b in zip(full.history, resumed.history)]
    if not all(math.isfinite(value) for value in differences):
        raise ValueError("Nonfinite loss difference")
    return {"manifest_sha256": digest(manifest.model_dump(mode="json")),
            "model_revision": manifest.model_revision,
            "dataset_revision": manifest.training_config["dataset_revision"],
            "tokenizer_revision": manifest.training_config["tokenizer_revision"],
            "steps": final_step, "interruption_step": split_step,
            "loss_absolute_differences": differences, "adapter_max_absolute_difference": max_difference,
            "uninterrupted_evaluation": {k: v["summary"] for k, v in full.evaluation.items()},
            "resumed_evaluation": {k: v["summary"] for k, v in resumed.evaluation.items()},
            "baseline_evaluation": {k: v["summary"] for k, v in full.baseline.items()},
            "memory": {name: result.memory for name, result in results.items()},
            "performance": {name: result.performance for name, result in results.items()},
            "durations_seconds": {name: result.duration_seconds for name, result in results.items()}}


def validate_telemetry(root):
    telemetry = {}
    for name in STAGES:
        path = root / f"{name}.telemetry.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            raise ValueError("Missing or invalid timing evidence")
        value = json.loads(path.read_bytes())
        _, result = validate_llm_bundle(root / name)
        if (set(value) != {"experiment_id", "manifest_sha256", "restore_seconds", "restore_verified", "checkpoint_seconds"}
                or value["experiment_id"] != str(result.experiment_id)
                or value["manifest_sha256"] != result.manifest_sha256
                or not isinstance(value["checkpoint_seconds"], list)
                or not all(isinstance(item, dict) for item in value["checkpoint_seconds"])
                or [item.get("step") for item in value["checkpoint_seconds"]] != result.checkpoints):
            raise ValueError("Timing evidence does not match result")
        for item in value["checkpoint_seconds"]:
            if (set(item) != {"step", "seconds"} or type(item["seconds"]) not in (int, float)
                    or not math.isfinite(item["seconds"]) or item["seconds"] < 0):
                raise ValueError("Invalid checkpoint timing")
        if name == "resumed":
            seconds = value["restore_seconds"]
            if (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0
                    or value["restore_verified"] != ["adapter", "optimizer", "scheduler", "scaler", "rng", "sampler"]):
                raise ValueError("Missing restore verification")
        elif value["restore_seconds"] is not None or value["restore_verified"] != []:
            raise ValueError("Unexpected restore evidence")
        telemetry[name] = value
    return telemetry


def _file_record(path):
    digest_value = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BUNDLE:
                raise ValueError("Comparison file too large")
            digest_value.update(chunk)
    if not size:
        raise ValueError("Empty comparison file")
    return {"size": size, "sha256": digest_value.hexdigest()}


def export_comparison(root, output, *, final_step=8, split_step=4, require_cuda=True, max_session_minutes=45):
    report = validate_comparison(root, final_step=final_step, split_step=split_step,
                                 require_cuda=require_cuda, max_session_minutes=max_session_minutes)
    report["timings"] = validate_telemetry(root)
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".comparison-", dir=output.parent) as tmp:
        staging = Path(tmp)
        for name in STAGES:
            export_bundle(root / name, staging / f"{name}.zip")
            shutil.copyfile(root / f"{name}.telemetry.json", staging / f"{name}.telemetry.json")
        for name in ("hardware.json", "session.json"):
            source = root / name
            if source.is_symlink() or not source.is_file() or source.stat().st_size > 65536:
                raise ValueError("Missing or invalid session evidence")
            json.loads(source.read_bytes())
            shutil.copyfile(source, staging / name)
        (staging / "comparison.json").write_text(json.dumps(report, sort_keys=True, allow_nan=False))
        names = [f"{name}.zip" for name in STAGES] + [f"{name}.telemetry.json" for name in STAGES]
        names += ["hardware.json", "session.json", "comparison.json"]
        records = {name: _file_record(staging / name) for name in names}
        if sum(item["size"] for item in records.values()) > MAX_BUNDLE:
            raise ValueError("Comparison exceeds size limit")
        archive = staging / "comparison.zip"
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_STORED) as target:
            for name in names:
                target.write(staging / name, name)
            target.writestr("comparison-manifest.json", json.dumps({"schema_version": 1, "files": records}, sort_keys=True))
        os.link(archive, output)


def import_comparison(archive_path, output, *, final_step=8, split_step=4, require_cuda=True, max_session_minutes=45):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    names = {f"{name}.zip" for name in STAGES} | {f"{name}.telemetry.json" for name in STAGES}
    names |= {"hardware.json", "session.json", "comparison.json", "comparison-manifest.json"}
    with tempfile.TemporaryDirectory(prefix=".comparison-import-", dir=output.parent) as tmp:
        staging = Path(tmp)
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            if (len(entries) != len(names) or {e.filename for e in entries} != names
                    or sum(e.file_size for e in entries) > MAX_BUNDLE + 65536):
                raise ValueError("Unexpected comparison archive")
            for entry in entries:
                if (entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16)
                        or not 0 < entry.file_size <= MAX_BUNDLE
                        or (not entry.filename.endswith(".zip") and entry.file_size > 65536)):
                    raise ValueError("Unsafe comparison archive entry")
                with archive.open(entry) as source, (staging / entry.filename).open("xb") as target:
                    remaining = entry.file_size
                    while chunk := source.read(min(1024 * 1024, remaining + 1)):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ValueError("Archive expanded beyond declared size")
                        target.write(chunk)
                    if remaining:
                        raise ValueError("Incomplete comparison archive")
        manifest = json.loads((staging / "comparison-manifest.json").read_bytes())
        if (manifest.get("schema_version") != 1 or set(manifest.get("files", {})) != names - {"comparison-manifest.json"}
                or any(_file_record(staging / name) != record for name, record in manifest["files"].items())):
            raise ValueError("Comparison archive integrity mismatch")
        for name in STAGES:
            import_archive(staging / f"{name}.zip", staging / name)
        report = validate_comparison(staging, final_step=final_step, split_step=split_step,
                                     require_cuda=require_cuda, max_session_minutes=max_session_minutes)
        report["timings"] = validate_telemetry(staging)
        if json.loads((staging / "comparison.json").read_bytes()) != report:
            raise ValueError("Comparison report mismatch")
        (staging / "unpacked").mkdir()
        destination = staging / "unpacked"
        for name in STAGES:
            (staging / name).rename(destination / name)
        for name in names - {f"{stage}.zip" for stage in STAGES}:
            (staging / name).rename(destination / name)
        destination.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["validate", "export", "unpack"])
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--max-session-minutes", type=int, default=45, choices=range(1, 121))
    args = parser.parse_args()
    if args.command == "validate":
        print(json.dumps(validate_comparison(args.root, max_session_minutes=args.max_session_minutes), indent=2, sort_keys=True))
    elif args.output is None:
        parser.error("Output path required")
    else:
        (export_comparison if args.command == "export" else import_comparison)(
            args.root, args.output, max_session_minutes=args.max_session_minutes)


if __name__ == "__main__":
    main()

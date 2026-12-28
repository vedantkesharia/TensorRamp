"""Offline check of the evidence written by cuda_fixture_check on Kaggle. Needs no GPU and no network.

    python -m tensorramp_ml.cuda_fixture_evidence EVIDENCE.zip [--package artifacts/cuda-fixture-check-source-v1.bin] [--output REPORT.json]

It recomputes what it can from the recorded files and never opens a pickled state file: those are only compared by hash with what the
notebook read from them. There is no tolerance anywhere. Verdicts:

    passed             every check holds, and the resumed run ended with exactly the adapter of the uninterrupted run
    passed_not_exact   every check holds, but two identical uninterrupted runs already differ on this GPU, so exact equality after a
                       resume cannot be decided; the differences are reported
    failed             anything else, including incomplete evidence
"""
import argparse
import hashlib
import json
import math
import re
import sys
import tempfile
import zipfile
from pathlib import Path

from tensorramp.domain import Manifest

from .cuda_fixture_check import JOB, KILL_AT, LOCK, STAGES, VERSION, files_of, sha256
from .inference_archive import safe_extract
from .llm_contract import validate_checkpoint, validate_llm_bundle
from .spec import digest

PACKAGE = Path("artifacts/cuda-fixture-check-source-v1.bin")
MAX_FILES, MAX_BYTES = 600, 64 * 1024**2
ADAPTER = "adapter_model.safetensors"
FP16_LIMIT = 65504.0
SILENCE_LIMIT = 5.0  # the agent gives up on a worker that is silent for longer: max(5 s, 4 heartbeats)
SCOPE = ("Workload on real CUDA hardware, run by hand on Kaggle. Not evidence for scheduling, container isolation, recovery by a remote "
         "worker or giving a GPU back.")


def tensors(path):
    from safetensors.numpy import load
    return load(path.read_bytes())


def difference(first, second):
    """Largest absolute difference of two adapters; None if they do not have the same tensors."""
    import numpy
    if first.keys() != second.keys() or any(first[name].shape != second[name].shape for name in first):
        return None
    return max(float(numpy.abs(first[name].astype("float64") - second[name].astype("float64")).max()) for name in first)


def same(first, second):
    return first.keys() == second.keys() and all(first[n].dtype == second[n].dtype and first[n].tobytes() == second[n].tobytes() for n in first)


def locked(text):
    canonical = lambda name: re.sub(r"[-_.]+", "-", name).lower()
    return {canonical(name): version for name, version in re.findall(r"^([A-Za-z0-9_.-]+)==([^\s\\;]+)", text, re.M)}


def runtime_fits(row, torch):
    return (row["torch"].split("+")[0] == torch and row["cuda"] == "12.8" and row["python"].startswith("3.12.")
            and (row["os"], row["machine"]) == ("Linux", "x86_64"))


def package_records(package):
    with zipfile.ZipFile(package) as source:
        records = json.loads(source.read("SOURCE_MANIFEST.json"))["files"]
        if any(hashlib.sha256(source.read(name)).hexdigest() != value for name, value in records.items()):
            raise ValueError("The source package does not match its own manifest")
        return records, json.loads(source.read(JOB)), source.read(LOCK).decode()


def examine(root, package):
    """(checks, measurements) of an unpacked archive. Raises when files are missing or malformed."""
    checks, measured = {}, {}
    listing = json.loads((root / "EVIDENCE_MANIFEST.json").read_text())
    checks["files_unchanged"] = {name: value for name, value in files_of(root).items() if name != "EVIDENCE_MANIFEST.json"} == listing["files"]
    checks["all_stages_complete"] = listing["version"] == VERSION and listing["stages_complete"] == list(STAGES)
    if not checks["all_stages_complete"]:
        measured["stages_complete"] = listing["stages_complete"]
        measured["errors"] = [json.loads(path.read_text())["error"] for path in sorted(root.glob("stages/*/stage.json"))
                              if json.loads(path.read_text())["error"]]
        return checks, measured
    stage = lambda name: root / "stages" / name
    read = lambda name, file: json.loads((stage(name) / file).read_text())
    records = {name: read(name, "stage.json") for name in STAGES}
    checks["stage_files_unchanged"] = all(
        records[name]["status"] == "complete" and records[name]["files"] == {k: v for k, v in files_of(stage(name)).items() if k != "stage.json"}
        for name in STAGES)
    session, (source, job, lock) = json.loads((root / "session.json").read_text()), package_records(package)
    checks["reviewed_source_package"] = (session["source_package_sha256"] == sha256(package)
                                         and json.loads((root / "SOURCE_MANIFEST.json").read_text())["files"] == source)
    manifest = Manifest.model_validate(job)
    config = manifest.training_config
    steps, reserved = config["steps"], manifest.resources.min_vram_bytes

    # Hardware and software
    device, packages, seen = read("device", "device.json"), read("install", "packages.json"), read("observe", "observation.json")
    bundles = {name: validate_llm_bundle(stage(name) / "llm-output") for name in ("reference", "repeat", "resumed")}
    hardware = [result.hardware for _, result in bundles.values()]
    uuid = device["selected"]["uuid"]
    checks["one_tesla_t4"] = all(
        row["gpu"] == "Tesla T4" and row["visible_gpu_count"] == 1 and row["selected_gpu_uuid"] == uuid and row["assigned_gpu_uuids"] == [uuid]
        and row["capability"] == [7, 5] and row["execution_environment"] == "kaggle" for row in hardware) and uuid in {
            row["uuid"] for row in device["assigned"] if row["name"] == "Tesla T4"}
    want = locked(lock)
    installed = {re.sub(r"[-_.]+", "-", name).lower(): value for name, value in packages["packages"].items()}
    checks["packages_of_the_worker_image"] = bool(want) and {n: v for n, v in installed.items() if n not in ("pip",)} == want
    checks["runtime_of_the_worker_image"] = all(runtime_fits(row, want.get("torch")) for row in hardware) and all(
            seen["environment"][key] == hardware[0][key] for key in seen["environment"])
    checks["intended_job"] = all(value == manifest for value, _ in bundles.values())

    # The interrupted run has no result, so its checkpoints are checked one by one
    base = lambda name: stage(name) / "llm-output/checkpoints"
    numbers = lambda name: sorted(int(path.name[5:]) for path in base(name).iterdir())
    metadata = [validate_checkpoint(base("interrupted") / f"step-{n:06d}", manifest, hardware[0]) for n in numbers("interrupted")]
    runs = {name: read(name, "run.json") for name in ("reference", "repeat", "interrupted", "resumed")}
    log = {name: [json.loads(line) for line in (stage(name) / "messages.jsonl").read_text().splitlines()] for name in runs}
    announced = {name: [m["step"] for m in log[name] if m["type"] == "checkpoint"] for name in runs}
    complete, first_half, second_half = list(range(1, steps + 1)), list(range(1, KILL_AT + 1)), list(range(KILL_AT + 1, steps + 1))
    checks["checkpoints_created"] = all(numbers(name) == announced[name] == complete == bundles[name][1].checkpoints for name in ("reference", "repeat"))
    checks["finished_normally"] = all(runs[n]["exit_code"] == 0 and runs[n]["completed"] and log[n][-1] == {"at": log[n][-1]["at"], "type": "completed", "step": steps}
                                      for n in ("reference", "repeat", "resumed"))
    killed = runs["interrupted"]
    checks["killed_after_a_checkpoint"] = (killed["exit_code"] == -9 and not killed["completed"] and killed["killed_after_checkpoint"] == KILL_AT
                                           and numbers("interrupted") == announced["interrupted"] == first_half
                                           and not (stage("interrupted") / "llm-output/result.json").exists())
    resumed, reference, repeat = (bundles[name][1] for name in ("resumed", "reference", "repeat"))
    checks["continued_from_that_checkpoint"] = (
        resumed.starting_step == KILL_AT and resumed.parent_checkpoint_sha256 == digest(metadata[-1].model_dump(mode="json"))
        and numbers("resumed") == announced["resumed"] == second_half == resumed.checkpoints and runs["resumed"]["request"]["resume"] is True
        and [m["step"] for m in log["resumed"] if m["type"] == "started"] == [KILL_AT])

    # FP16 numbers
    rows = seen["steps"]
    results = (reference, repeat, resumed)
    checks["finite_loss"] = (all(result.status == "completed" and len(result.history) == steps for result in results)
                             and all(math.isfinite(row["loss"]) and row["loss"] > 0 for result in results for row in result.history)
                             and [row["step"] for row in rows] == complete)
    checks["finite_gradients"] = all(row["finite_gradients"] == row["gradients"] > 0 and row["fp16_nonfinite"] == 0 and row["fp16_gradient_tensors"] > 0
                                     and 0 < row["gradient_norm"] < math.inf and 0 < row["fp16_largest"] <= FP16_LIMIT for row in rows)
    saved, final = seen["saved_states"], {"reference": steps, "repeat": steps, "interrupted": KILL_AT, "resumed": steps}
    checks["saved_states_belong_to_the_checkpoints"] = saved.keys() == final.keys() and all(
        saved[name]["file_sha256"] == sha256(base(name) / f"step-{step:06d}/state.pt") and saved[name]["step"] == step for name, step in final.items())
    # The scaler counts updates without an overflow. A skipped update would lower the scale and restart the count.
    checks["no_overflow"] = all(saved[n]["scaler"]["_growth_tracker"] == s and saved[n]["scaler"]["scale"] == 65536.0 for n, s in final.items()) \
        and all(row["scale"] == 65536.0 for row in rows)
    checks["optimizer_updates"] = all(saved[n]["optimizer_steps"] and set(saved[n]["optimizer_steps"]) == {s} and saved[n]["moments_finite"]
                                      for n, s in final.items())
    checks["computed_in_fp16"] = seen["frozen_dtypes"] == ["torch.float16"] and config["precision"] == "fp16"

    # Weights, read again from the adapter files
    load = lambda name, step: tensors(base(name) / f"step-{step:06d}" / ADAPTER)
    adapters = {name: {step: load(name, step) for step in numbers(name)} for name in runs}
    import numpy
    checks["adapter_changed_at_every_step"] = all(
        not same(values[a], values[b]) for values in adapters.values() for a, b in zip(sorted(values), sorted(values)[1:])) and all(
            numpy.isfinite(value).all() for values in adapters.values() for one in values.values() for value in one.values()) and all(
                numpy.any(value) for name, value in adapters["reference"][steps].items() if "lora_B" in name) and all(
                    row["changed_adapter_tensors"] > 0 for row in rows)
    checks["frozen_weights_unchanged"] = (bool(seen["frozen_before"]) and seen["frozen_before"] == seen["frozen_after"]
                                          and all(result.parameters["frozen_versions_unchanged"] is True for result in results))

    # Memory
    peaks = [result.memory["peak_reserved_bytes"] for result in results]
    checks["fits_the_reservation"] = max(peaks) <= reserved and all(run["peak_device_bytes"] is None or run["peak_device_bytes"] <= reserved for run in runs.values())

    # Uninterrupted against resumed
    plan = lambda result: [[row[key] for key in ("step", "ids", "lr", "input_tokens", "supervised_tokens")] for row in result.history]
    checks["same_data_order_and_schedule"] = plan(reference) == plan(repeat) == plan(resumed)
    losses = lambda result: [row["loss"] for row in result.history]
    furthest = lambda a, b: max(abs(x - y) for x, y in zip(losses(a), losses(b)))
    final_adapter = lambda name: adapters[name][steps]
    exact = {"repeat": same(final_adapter("reference"), final_adapter("repeat")) and losses(reference) == losses(repeat),
             "resumed": same(final_adapter("reference"), final_adapter("resumed")) and losses(reference) == losses(resumed)
             and saved["reference"]["cuda_rng_sha256"] == saved["resumed"]["cuda_rng_sha256"]}
    if exact["repeat"]:  # the GPU repeats itself exactly, so a resumed run has no excuse
        checks["resumed_equals_uninterrupted"] = exact["resumed"]
    trained = [row for row in reference.history]
    measured.update(
        gpu=hardware[0]["gpu"], gpus_assigned=len(device["assigned"]), driver=hardware[0]["driver"], torch=hardware[0]["torch"], python=hardware[0]["python"],
        kaggle_python=device["kaggle_python"], install_seconds=round(packages["install_seconds"], 1),
        losses=[round(value, 6) for value in losses(reference)], evaluated_splits=sorted(reference.evaluation),
        fp16_largest_gradient=max(row["fp16_largest"] for row in rows), fp16_headroom=round(FP16_LIMIT / max(row["fp16_largest"] for row in rows), 2),
        peak_allocated_bytes=max(result.memory["peak_allocated_bytes"] for result in results), peak_reserved_bytes=max(peaks),
        peak_device_bytes=max((run["peak_device_bytes"] or 0 for run in runs.values())) or None, reserved_for_the_job_bytes=reserved,
        training_seconds={name: round(result.performance["training_seconds"], 4) for name, result in zip(("reference", "repeat", "resumed"), results)},
        input_tokens_per_second={name: round(result.performance["input_tokens_per_second"], 1) for name, result in zip(("reference", "repeat", "resumed"), results)},
        first_step_seconds=round(trained[0]["seconds"], 4), median_later_step_seconds=round(sorted(row["seconds"] for row in trained[1:])[(steps - 1) // 2], 4),
        process_seconds={name: round(run["seconds"], 1) for name, run in runs.items()},
        restore_seconds=round(next(m["restore_seconds"] for m in log["resumed"] if m["type"] == "started"), 4),
        exactly_equal_to_uninterrupted=exact,
        largest_loss_difference={"repeat": furthest(reference, repeat), "resumed": furthest(reference, resumed)},
        largest_adapter_difference={name: difference(final_adapter("reference"), final_adapter(name)) for name in ("repeat", "resumed")},
        # Not part of the verdict: hints for the managed session
        agent_understands_this_nvidia_smi=device["agent_parser"]["understood"], largest_silence_seconds=round(max(run["largest_silence_seconds"] for run in runs.values()), 2),
        agent_would_wait_long_enough=max(run["largest_silence_seconds"] for run in runs.values()) < SILENCE_LIMIT)
    return checks, measured


def validate(archive, package=PACKAGE):
    archive, package = Path(archive), Path(package)
    checks, measured, error = {}, {}, None
    with tempfile.TemporaryDirectory(prefix="tensorramp-evidence-") as folder:
        try:
            root = Path(folder) / "evidence"
            safe_extract(archive, root, max_files=MAX_FILES, max_bytes=MAX_BYTES)
            checks, measured = examine(root, package)
        except Exception as problem:  # malformed evidence is failed evidence
            error = f"{type(problem).__name__}: {str(problem).replace(folder, '')[:300]}"
    failed = sorted(name for name, good in checks.items() if good is not True)
    good = bool(checks) and not failed and error is None
    verdict = "failed" if not good else "passed" if measured["exactly_equal_to_uninterrupted"]["repeat"] else "passed_not_exact"
    return {"verdict": verdict, "failed": failed, "error": error, "checks": checks, "measured": measured, "scope": SCOPE,
            "evidence_class": "manual_kaggle_gpu", "archive": archive.name, "archive_sha256": sha256(archive)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--package", type=Path, default=PACKAGE)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    report = validate(options.archive, options.package)
    text = json.dumps(report, indent=2, sort_keys=True)
    if options.output:
        with options.output.open("x") as target:
            target.write(text + "\n")
    print(text)
    return 0 if report["verdict"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())

"""Pinned identity, evidence checks and the versioned result archive of the manual vLLM experiment.

Validation needs neither a GPU nor model weights. It proves internal consistency, not who produced the evidence.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
from typing import Dict, List, Literal, Optional
import zipfile

from pydantic import Field

from . import inference_matrix as matrix
from .artifacts import SHA, Contract
from .inference_analysis import CLIENT_CORES, analyse, cell_metrics, rows
from .inference_spec import ADAPTER_FILES, Provenance, Report, validate_report
from .llm_spec import QWEN, QWEN_REVISION

NAME = "tensorramp-vllm-benchmark"      # followed by the experiment version
VLLM = "0.23.0"
SYSTEM_VERSIONS = {"torch": "2.11.0", "torchvision": "0.26.0", "torchaudio": "2.11.0", "triton": "3.6.0"}
CUDA = "13.0"
GPU = "Tesla T4"
ADAPTER_SHA256 = {"adapter_config.json": "5476f771f2b1f78ebbc9dcf2a8233703225a72889b77cec252893baa6958f895",
                  "adapter_model.safetensors": "02befcabd1466512e15f3f9a17e62c6d3b36bb62edde59984646dc50dae49528"}
WEIGHTS_SHA256 = "fdf756fa7fcbe7404d5c60e26bff1a0c8b8aa1f72ced49e7dd0210fe288fb7fe"
# Git blob identities published for the pinned model revision; the weights use the SHA-256 above.
MODEL_BLOBS = {"config.json": "0dbb161213629a23f0fc00ef286e6b1e366d180f",
               "generation_config.json": "dfc11073787daf1b0f9c0f1499487ab5f4c93738",
               "merges.txt": "20024bfe7c83998e9aeaf98a0cd6a2ce6306c2f0",
               "tokenizer.json": "443909a61d429dff23010e5bddd28ff530edda00",
               "tokenizer_config.json": "07bfe0640cb5a0037f9322287fbfc682806cf672",
               "vocab.json": "4783fe10ac3adce15ac8f358ef5462739852c569"}
CELLS = tuple(f"cell-{index:02d}" for index in range(2 * len(matrix.CONCURRENCY) * matrix.REPEATS))
BASE_ONLY = tuple(f"base-only-c{concurrency}" for concurrency in matrix.CONCURRENCY)
STAGES = ("inputs", "hardware", "install", "runtime", "model", "overhead", "serve-lora", "adapter-check", "pilot",
          "pilot-adapter", "freeze", *CELLS, "stop-lora", "serve-base", *BASE_ONLY, "stop-base")
V1_STAGES = tuple(name for name in STAGES if name != "pilot-adapter")
MAX_FILES, MAX_BYTES = 400, 512 * 1024 * 1024
TOP_LEVEL = ("session.json", "SOURCE_MANIFEST.json", "stages", "attempts", "servers")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def find_package(input_root, name, expected_sha256):
    """Find one uploaded package by file name and hash anywhere below the read-only input mount."""
    found, seen = [], 0
    for folder, folders, files in os.walk(input_root):
        folders.sort()
        seen += 1
        if seen > 2000:
            raise ValueError("Too many input folders; attach only this experiment's private Dataset")
        if name in files:
            found.append(Path(folder) / name)
    if not found:
        raise FileNotFoundError(f"{name} is not attached below {input_root}. Upload the .bin file itself: Kaggle unpacks .zip files")
    good = [path for path in found if not path.is_symlink() and path.stat().st_size <= 64 * 1024 * 1024
            and hashlib.sha256(path.read_bytes()).hexdigest() == expected_sha256]
    if not good:
        raise ValueError(f"{name} does not have the reviewed SHA-256; attach the current package version")
    return good[0]


def safe_extract(archive, destination, *, max_files, max_bytes):
    """Unpack a ZIP of regular files into a new folder; empty files are fine, links and unsafe paths are not."""
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if (len(entries) > max_files or sum(entry.file_size for entry in entries) > max_bytes
                or len({entry.filename for entry in entries}) != len(entries)):
            raise ValueError("Archive has too many, too large or duplicate entries")
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if (entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16) or path.is_absolute() or ".." in path.parts
                    or "\\" in entry.filename or str(path) != entry.filename):
                raise ValueError("Archive contains an unsafe path")
        destination.mkdir(parents=True)
        try:
            for entry in entries:
                target = destination / entry.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as incoming, target.open("xb") as outgoing:
                    data = incoming.read(entry.file_size + 1)       # reading to the end also checks the CRC
                    if len(data) != entry.file_size:
                        raise ValueError("Archive entry size mismatch")
                    outgoing.write(data)
        except BaseException:
            shutil.rmtree(destination)
            raise


def verify_source(root):
    """Check an unpacked source package against its manifest; the package's own hash was checked before unpacking."""
    records = json.loads((root / "SOURCE_MANIFEST.json").read_bytes())["files"]
    found = {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in root.rglob("*") if path.is_file() and path != root / "SOURCE_MANIFEST.json"}
    if found != records:
        raise ValueError("Unpacked source does not match its manifest")


def parse_inventory(text):
    """Every assigned GPU from nvidia-smi CSV; anything but one or two distinct Tesla T4s is refused."""
    gpus = []
    for line in text.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 6 or not all(parts[i].isdigit() for i in (0, 3, 4)):
            raise ValueError("Unreadable GPU inventory")
        gpus.append({"index": int(parts[0]), "uuid": parts[1], "name": parts[2], "total_mib": int(parts[3]),
                     "free_mib": int(parts[4]), "driver": parts[5]})
    if (len(gpus) not in (1, 2) or any(gpu["name"] != GPU for gpu in gpus)
            or len({gpu["uuid"] for gpu in gpus}) != len(gpus) or len({gpu["index"] for gpu in gpus}) != len(gpus)):
        raise ValueError(f"Expected one or two distinct {GPU} devices, found: {[gpu['name'] for gpu in gpus]}")
    return gpus


def select_gpu(gpus):
    """The first GPU that is at least 90% free: vLLM is told to take 80% of the device."""
    for gpu in sorted(gpus, key=lambda gpu: gpu["index"]):
        if gpu["free_mib"] >= .9 * gpu["total_mib"]:
            return gpu
    raise ValueError("No assigned T4 is free enough; another process is using the GPU")


def runtime_problems(probe, gpu):
    """Why the installed environment must not be used. `gpu` is None for the CPU-only setup check."""
    versions = probe["versions"]
    wrong = [f"{name}_{versions.get(name)}" for name, expected in SYSTEM_VERSIONS.items()
             if (versions.get(name) or "").split("+")[0] != expected]
    checks = {
        f"vllm_{versions.get('vllm')}": versions.get("vllm") != VLLM,
        f"python_{probe['python']}": not probe["python"].startswith("3.13."),
        "torch_not_the_preinstalled_build": probe["torch_inside_environment"] is not False,
        "unsatisfied_requirements": bool(probe["requirement_problems"]),
    }
    if gpu is not None:
        found = probe.get("gpu") or {}
        checks.update({
            f"torch_cuda_{probe['torch_cuda']}": probe["torch_cuda"] != CUDA,
            "visible_gpu_count": found.get("count") != 1,
            "visible_gpu_identity": found.get("uuid") != gpu["uuid"] or found.get("name") != GPU,
            "compute_capability": found.get("capability") != [7, 5],
            "fp16_kernel": found.get("fp16_kernel") is not True,
            "vllm_device": found.get("vllm_device") != GPU,
        })
    return wrong + [name for name, bad in checks.items() if bad]


def model_problems(files):
    expected = {**{name: {"git_blob_sha1": value} for name, value in MODEL_BLOBS.items()},
                "model.safetensors": {"sha256": WEIGHTS_SHA256}}
    return sorted(name for name in {*expected, *files} if files.get(name) != expected.get(name))


def make_provenance(session, hardware, probe, arguments):
    lora = "--enable-lora" in arguments
    return Provenance(
        attestation="self_reported", vllm_version=probe["versions"]["vllm"], torch_version=probe["versions"]["torch"],
        cuda_version=probe["torch_cuda"], driver_version=hardware["selected"]["driver"],
        server_python_version=probe["python"], server_arguments=arguments, base_model=QWEN,
        base_model_revision=QWEN_REVISION, adapter_name=matrix.ADAPTER_NAME if lora else None,
        adapter_sha256=ADAPTER_SHA256 if lora else None, assigned_gpu_uuids=[gpu["uuid"] for gpu in hardware["assigned"]],
        selected_gpu_uuid=hardware["selected"]["uuid"], session_started_utc=session["started_utc"])


class Session(Contract):
    schema_version: Literal["1"]
    mode: Literal["cpu", "gpu"]
    started_utc: str
    session_minutes: int = Field(ge=30, le=240)
    version: Literal["v1", "v2"] = "v1"     # absent from sessions recorded before v2
    source_package_sha256: str = Field(pattern=SHA)
    adapter_package_sha256: str = Field(pattern=SHA)


class StageRecord(Contract):
    name: Literal[STAGES]
    status: Literal["running", "failed", "complete"]
    started_utc: str
    ended_utc: Optional[str] = None
    seconds: Optional[float] = None
    error: Optional[str] = None
    # Problems make a finished stage unusable for its purpose; warnings only need to be reported.
    problems: List[str] = []
    warnings: List[str] = []
    server_id: Optional[str] = None
    files: Dict[str, str] = {}


def stage_files(root):
    return {str(path.relative_to(root)): sha256(path) for path in sorted(root.rglob("*"))
            if path.is_file() and path != root / "stage.json"}


def load_stage(work, name):
    """The verified record of a finished stage, or None if it is absent or unfinished. Changed files are an error."""
    root = work / "stages" / name
    if not (root / "stage.json").is_file():
        return None
    record = StageRecord.model_validate_json((root / "stage.json").read_bytes())
    if record.status != "complete":
        return None
    if record.name != name or record.files != stage_files(root):
        raise ValueError(f"Files of completed stage {name} changed")
    return record


def _json(path):
    return json.loads(path.read_bytes())


def evaluate(work):
    """Recheck all evidence below `work` and derive status, problems and analysis from it."""
    missing, problems, warnings, records, reports = [], [], [], {}, {}
    session = Session.model_validate_json((work / "session.json").read_bytes())
    stages = V1_STAGES if session.version == "v1" else STAGES
    for name in stages:
        try:
            records[name] = load_stage(work, name)
        except (ValueError, KeyError, TypeError, OSError):
            records[name] = None
            problems.append(f"{name}:invalid")
        if records[name] is None:
            missing.append(name)
        else:
            problems += [f"{name}:{problem}" for problem in records[name].problems]
            warnings += [f"{name}:{warning}" for warning in records[name].warnings]

    folder = work / "stages"
    plan = None

    def usable(*names):
        return all(records[name] is not None for name in names)

    def check(name, function):
        if records[name] is not None:
            try:
                return function()
            except (ValueError, KeyError, TypeError, IndexError, OSError, AttributeError):
                problems.append(f"{name}:invalid")
        return None

    def require(condition):
        if not condition:
            raise ValueError("Evidence is inconsistent")

    def inputs():
        value = _json(folder / "inputs/adapter.json")
        require(value["files"] == ADAPTER_SHA256 and value["package_sha256"] == session.adapter_package_sha256)

    def hardware():
        value = _json(folder / "hardware/hardware.json")
        gpus = parse_inventory((folder / "hardware/nvidia-smi.csv").read_text())
        require(session.mode == "gpu" and value["assigned"] == gpus and value["selected"] == select_gpu(gpus))

    def provenance(server):
        arguments = _json(folder / f"serve-{server}/startup.json")["arguments"]
        path = None if server == "base" else arguments[arguments.index("--lora-modules") + 1].split("=", 1)[1]
        require(arguments == matrix.server_arguments(path, port=int(arguments[arguments.index("--port") + 1])))
        return make_provenance(session.model_dump(), _json(folder / "hardware/hardware.json"),
                               _json(folder / "runtime/probe.json"), arguments)

    def report(name, server, workload, file="report.json"):
        value = validate_report((folder / name / file).read_bytes())
        lengths = _json(folder / "model/model.json")["prompt_tokens"]
        require(value.evidence_class == "manual_gpu" and value.workload == workload
                and value.provenance == provenance(server)
                and records[name].server_id == records[f"serve-{server}"].server_id
                and set(matrix.cell_problems(value)) == set(records[name].problems)
                and all(record.prompt_tokens in (None, lengths[int(record.prompt_id[4:])]) for record in value.requests))
        reports[name] = value

    def adapter_check():
        value = _json(folder / "adapter-check/check.json")
        found = [Report.model_validate(item) for item in value["reports"]]
        for item in value["reports"]:
            validate_report(json.dumps(item))
        require(all(item.evidence_class == "manual_gpu" and item.provenance == provenance("lora") for item in found)
                and matrix.compare_outputs(*found) == value["result"] and value["result"]["adapter_applied"] is True
                and records["adapter-check"].server_id == records["serve-lora"].server_id)

    def freeze():
        value = matrix.load_plan((folder / "freeze/plan.json").read_bytes())
        require(value.pilot_report_sha256 == sha256(folder / "pilot/report.json")
                and value.pilot_evidence_class == "manual_gpu"
                and value == matrix.freeze_plan((folder / "pilot/report.json").read_bytes(), version=session.version).model_copy(
                    update={"frozen_utc": value.frozen_utc}))
        if session.version != "v1":
            require(not matrix.slow_cells(matrix.cell_seconds(reports["pilot"], reports["pilot-adapter"]), session.version))
        return value

    check("inputs", inputs)
    check("hardware", hardware)
    if usable("hardware"):
        check("runtime", lambda: require(not runtime_problems(
            _json(folder / "runtime/probe.json"), _json(folder / "hardware/hardware.json")["selected"])))
    check("model", lambda: require(not model_problems(_json(folder / "model/model.json")["files"])))
    for server in ("lora", "base"):
        check(f"serve-{server}", lambda: provenance(server))
    check("adapter-check", adapter_check)
    check("pilot", lambda: report("pilot", "lora", matrix.pilot_workload()))
    if "pilot-adapter" in stages:
        check("pilot-adapter", lambda: report("pilot-adapter", "lora", matrix.adapter_pilot_workload()))
    if usable("pilot"):
        plan = check("freeze", freeze)
    elif usable("freeze"):
        problems.append("freeze:invalid")
    for index, name in enumerate(CELLS):
        if records[name] is None:
            continue
        if plan is None or datetime.fromisoformat(records[name].started_utc) < datetime.fromisoformat(plan.frozen_utc):
            problems.append(f"{name}:not_after_frozen_plan")
            continue
        check(name, lambda: report(name, "lora", matrix.planned_workload(plan, index)))
    for name, concurrency in zip(BASE_ONLY, matrix.CONCURRENCY):
        if plan is not None:
            check(name, lambda: report(name, "base", matrix.cell_workload("base", concurrency, 1, plan.slo,
                                                                         version=session.version)))
        elif usable(name):
            problems.append(f"{name}:not_after_frozen_plan")

    startups, telemetry = {}, {}
    for server in ("lora", "base"):
        record, empty = records[f"serve-{server}"], ([], 0)
        telemetry[server] = [], []
        if record is not None:
            startups[server] = _json(folder / f"serve-{server}/startup.json")
            root, found = work / "servers" / record.server_id, []
            for file in ("gpu.jsonl", "metrics.jsonl"):
                try:
                    samples, errors = rows((root / file).read_text()) if (root / file).is_file() else empty
                except (ValueError, KeyError, TypeError):
                    samples, errors = empty
                    problems.append(f"serve-{server}:unreadable_{file}")
                if errors:
                    warnings.append(f"serve-{server}:{errors}_failed_samples_in_{file}")
                found.append(samples)
            telemetry[server] = found
    # A cell with failures is kept as evidence and counted in its level; an invalid one is not analysed at all.
    matrix_cells = [(plan.cells[index].target, cell_metrics(reports[name], *telemetry["lora"]))
                    for index, name in enumerate(CELLS) if name in reports]
    base_cells = [cell_metrics(reports[name], *telemetry["base"]) for name in BASE_ONLY if name in reports]
    warnings += [f"{name}:client_cpu_above_{CLIENT_CORES}_cores" for name, value in reports.items()
                 if value.client_cpu.mean_cores > CLIENT_CORES]
    problems = sorted(set(problems))
    return {"status": "complete" if not missing and not problems else "partial",
            "matrix_complete": all(name in reports and not records[name].problems for name in CELLS),
            "missing_stages": missing, "problems": problems, "warnings": warnings,
            "stage_seconds": {name: record.seconds for name, record in records.items() if record is not None},
            "analysis": analyse(matrix_cells, matrix.REPEATS, startups, base_cells) if matrix_cells else None}


class ArchiveFile(Contract):
    sha256: str = Field(pattern=SHA)
    size: int = Field(ge=0)


class ArchiveManifest(Contract):
    schema_version: Literal["1"]
    kind: Literal[f"{NAME}-v1", f"{NAME}-v2"]
    evidence_class: Literal["manual_gpu"]
    execution: Literal["manual Kaggle notebook; self-reported; not a TensorRamp-managed run"]
    created_utc: str
    status: Literal["complete", "partial"]
    files: Dict[str, ArchiveFile]


def export_archive(work, output_folder):
    """Write one new archive, complete or partial, and validate it before giving it its final name."""
    evaluation = evaluate(work)
    kind = f"{NAME}-{Session.model_validate_json((work / 'session.json').read_bytes()).version}"
    now = datetime.now(timezone.utc)
    paths = [path for name in TOP_LEVEL for path in ([work / name] if (work / name).is_file() else sorted((work / name).rglob("*")))
             if path.is_file()]
    if any(path.is_symlink() for path in paths):
        raise ValueError("Evidence contains a link")
    content = json.dumps(evaluation, sort_keys=True, allow_nan=False).encode()
    files = {str(path.relative_to(work)): {"sha256": sha256(path), "size": path.stat().st_size} for path in paths}
    files["evaluation.json"] = {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
    manifest = ArchiveManifest(schema_version="1", kind=kind, evidence_class="manual_gpu",
                               execution="manual Kaggle notebook; self-reported; not a TensorRamp-managed run",
                               created_utc=now.isoformat(), status=evaluation["status"], files=files)
    final = Path(output_folder) / f"{kind}-{now:%Y%m%dT%H%M%SZ}-{evaluation['status']}.zip"
    with tempfile.TemporaryDirectory(dir=output_folder, prefix=".export-") as folder:
        temporary = Path(folder) / "archive"
        with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED) as target:
            for path in paths:
                target.write(path, str(path.relative_to(work)))
            target.writestr("evaluation.json", content)
            target.writestr("archive-manifest.json", manifest.model_dump_json())
        validate_archive(temporary)
        os.link(temporary, final)
    return final, evaluation


def validate_archive(path):
    """Check every size and hash, then recompute the evaluation from raw evidence and require the same result."""
    with tempfile.TemporaryDirectory(prefix="vllm-evidence-") as folder:
        root = Path(folder) / "content"
        safe_extract(path, root, max_files=MAX_FILES, max_bytes=MAX_BYTES)
        manifest = ArchiveManifest.model_validate_json((root / "archive-manifest.json").read_bytes())
        found = {str(item.relative_to(root)): {"sha256": sha256(item), "size": item.stat().st_size}
                 for item in root.rglob("*") if item.is_file() and item.name != "archive-manifest.json"}
        if found != {name: item.model_dump() for name, item in manifest.files.items()}:
            raise ValueError("Archive files do not match the manifest")
        if any(name.split("/")[0] not in (*TOP_LEVEL, "evaluation.json") for name in found):
            raise ValueError("Archive contains unexpected files")
        if manifest.kind != f"{NAME}-{Session.model_validate_json((root / 'session.json').read_bytes()).version}":
            raise ValueError("Archive and session name different experiment versions")
        evaluation = json.loads(json.dumps(evaluate(root)))
        if evaluation != _json(root / "evaluation.json") or evaluation["status"] != manifest.status:
            raise ValueError("Recorded evaluation does not match the raw evidence")
        return manifest, evaluation


def main():
    parser = argparse.ArgumentParser(description="Validate a downloaded result archive offline.")
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    manifest, evaluation = validate_archive(args.archive)
    print(json.dumps({"archive_sha256": sha256(args.archive), "evidence_class": manifest.evidence_class,
                      **{key: value for key, value in evaluation.items() if key != "analysis"},
                      "targets": (evaluation["analysis"] or {}).get("targets"),
                      "adapter_relative_to_base": (evaluation["analysis"] or {}).get("adapter_relative_to_base")}, indent=1))


if __name__ == "__main__":
    main()

"""Transactional import for manually executed CUDA comparison evidence."""
import hashlib
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path
from pathlib import PurePosixPath
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tensorramp.domain import Manifest
from tensorramp_ml.llm_runtime import QLORA_BACKEND_VERSION, QLORA_CONFIG
from tensorramp_ml.llm_spec import DATASET, QWEN, QWEN_REVISION
from tensorramp_ml.cuda_comparison import (
    STAGES,
    import_comparison as unpack_comparison,
    validate_comparison,
    validate_telemetry,
    _validate_hardware_session,
)
from tensorramp_ml.llm_artifacts import MAX_BUNDLE, validate_llm_bundle
from tensorramp_ml.spec import digest

from .models import (
    Artifact,
    ExperimentComparison,
    ExperimentComparisonPair,
    ExperimentResult,
    ExperimentSpecification,
    Job,
)
from .result_import import import_result


def _read_json(root, name):
    path = root / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError(f"Missing or invalid {name}")
    return json.loads(path.read_bytes())


def _tree_records(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Comparison directory must be a regular directory")
    records = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlinks are not allowed in comparison evidence")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("Unexpected comparison filesystem object")
        relative = path.relative_to(root).as_posix()
        hasher = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_BUNDLE:
                    raise ValueError("Comparison file exceeds size limit")
                hasher.update(chunk)
        records[relative] = (size, hasher.hexdigest())
    return records


def _file_sha256(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Comparison archive must be a regular file")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BUNDLE:
        raise ValueError("Comparison archive exceeds size limit")
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def _validate_archive_matches_directory(
        root, archive, final_step, split_step, *, require_cuda=True,
        max_session_minutes=45):
    root = root.resolve()
    with tempfile.TemporaryDirectory(prefix=".comparison-registry-", dir=root.parent) as temp:
        unpacked = Path(temp) / "unpacked"
        unpack_comparison(
            archive, unpacked, final_step=final_step, split_step=split_step,
            require_cuda=require_cuda, max_session_minutes=max_session_minutes,
        )
        if _tree_records(root) != _tree_records(unpacked):
            raise ValueError("Comparison archive does not match validated directory")


def _create_or_get_job(session, manifest, stage_results):
    data = manifest.model_dump(mode="json")
    request_hash = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    identity_hash = digest({
        "schema_version": 1,
        "manifest_sha256": digest(data),
        "stage_results": stage_results,
    })
    idempotency_key = f"manual-cuda-comparison-v1:{identity_hash}"
    job_id = session.scalar(
        insert(Job)
        .values(
            id=str(uuid4()),
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            state="queued",
            specification=data,
            managed_result_required=False,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(Job.id)
    )
    if job_id is not None:
        session.add(ExperimentSpecification(id=str(uuid4()), job_id=job_id, manifest=data))
        session.flush()
    else:
        job = session.scalar(
            select(Job).where(Job.idempotency_key == idempotency_key).with_for_update()
        )
        if job is None:
            raise RuntimeError("Comparison job idempotency conflict could not be resolved")
        if (job.request_hash != request_hash or job.specification != data
                or job.state != "queued" or job.lease_token != 0
                or job.managed_result_required):
            raise ValueError("Existing comparison job conflicts with manual evidence")
        job_id = job.id
        specification = session.scalar(
            select(ExperimentSpecification).where(ExperimentSpecification.job_id == job_id)
        )
        if specification is None or specification.manifest != data:
            raise ValueError("Existing comparison job manifest is inconsistent")
    return job_id, identity_hash


def _import_results(session, job_id, root):
    result_ids = {}
    for stage in STAGES:
        directory = root / stage
        _, result = validate_llm_bundle(directory)
        result_id = import_result(session, job_id, directory, defer_tracking=True)
        if result_id != str(result.experiment_id):
            raise ValueError("Imported stage result identity mismatch")
        result_ids[stage] = result_id
        for item in result.artifacts:
            artifact_id = str(uuid5(result.experiment_id, item.path))
            artifact = session.get(Artifact, artifact_id)
            expected_uri = (directory.resolve() / item.path).as_uri()
            if (artifact is None or artifact.job_id != job_id
                    or artifact.uri != expected_uri or artifact.sha256 != item.sha256):
                raise ValueError("Stage artifact registry entry is missing or inconsistent")
    return result_ids


def import_cuda_comparison(
        session: Session, root: Path, archive: Path, *, require_cuda=True,
        max_session_minutes=45, defer_tracking=False):
    """Validate and atomically register one manual comparison and its four stage results.

    The caller owns the transaction. No worker, attempt or execution lease is created.
    """
    root, archive = Path(root), Path(archive)
    if type(max_session_minutes) is not int or not 1 <= max_session_minutes <= 120:
        raise ValueError("Invalid approved session limit")
    persisted_report = _read_json(root, "comparison.json")
    final_step = persisted_report.get("steps")
    split_step = persisted_report.get("interruption_step")
    if (type(final_step) is not int or type(split_step) is not int
            or final_step < 2 or not 1 <= split_step < final_step):
        raise ValueError("Comparison report has invalid step boundaries")
    report = validate_comparison(
        root, final_step=final_step, split_step=split_step,
        require_cuda=require_cuda, max_session_minutes=max_session_minutes,
    )
    report["timings"] = validate_telemetry(root)
    if persisted_report != report:
        raise ValueError("Persisted comparison report does not match validated evidence")
    manifest, _ = validate_llm_bundle(root / "uninterrupted")
    _, smoke_result = validate_llm_bundle(root / "smoke")
    if manifest.training_method == "qlora":
        if require_cuda:
            raise ValueError("QLoRA registry validation requires its explicit method contract")
        for stage in STAGES:
            _, stage_result = validate_llm_bundle(root / stage)
            if stage_result.hardware.get("bitsandbytes") != QLORA_BACKEND_VERSION:
                raise ValueError("QLoRA stage runtime does not match the pinned backend")
        _validate_hardware_session(
            root, validate_llm_bundle(root / "smoke")[1].hardware,
            max_session_minutes=max_session_minutes,
        )
    elif manifest.training_method != "lora":
        raise ValueError("Unsupported comparison adaptation method")
    bundle_sha256 = _file_sha256(archive)
    _validate_archive_matches_directory(
        root, archive, final_step, split_step,
        require_cuda=require_cuda, max_session_minutes=max_session_minutes,
    )
    if _file_sha256(archive) != bundle_sha256:
        raise ValueError("Comparison archive changed during validation")
    hardware = _read_json(root, "hardware.json")
    session_metadata = _read_json(root, "session.json")
    runtime = smoke_result.hardware
    platform = runtime.get("execution_environment")
    if not isinstance(platform, str) or not platform:
        raise ValueError("Comparison runtime is missing its execution environment")
    comparison_metadata = {
        "schema_version": 1,
        "execution_mode": "manual",
        "platform": platform,
        "manifest_sha256": report["manifest_sha256"],
        "report": report,
        "hardware": hardware,
        "runtime": runtime,
        "session": session_metadata,
    }
    report_sha256 = digest(comparison_metadata)

    stage_results = {}
    for stage in STAGES:
        _, result = validate_llm_bundle(root / stage)
        stage_results[stage] = str(result.experiment_id)
    job_id, identity_hash = _create_or_get_job(session, manifest, stage_results)
    result_ids = _import_results(session, job_id, root)
    comparison_id = str(uuid5(NAMESPACE_URL, f"tensorramp-cuda-comparison:{identity_hash}"))
    bundle_uri = archive.resolve().as_uri()
    payload = {
        "id": comparison_id,
        "job_id": job_id,
        "smoke_result_id": result_ids["smoke"],
        "control_result_id": result_ids["uninterrupted"],
        "interrupted_result_id": result_ids["interrupted"],
        "resumed_result_id": result_ids["resumed"],
        "report_sha256": report_sha256,
        "bundle_sha256": bundle_sha256,
        "bundle_uri": bundle_uri,
        "comparison_metadata": comparison_metadata,
    }
    created = session.scalar(
        insert(ExperimentComparison)
        .values(**payload)
        .on_conflict_do_nothing(index_elements=["job_id"])
        .returning(ExperimentComparison.id)
    )
    existing = session.get(ExperimentComparison, created or comparison_id)
    if existing is None or any(getattr(existing, key) != value for key, value in payload.items()):
        raise ValueError("Conflicting comparison registry identity or metadata")

    bundle_artifact_id = str(uuid5(uuid5(NAMESPACE_URL, comparison_id), "comparison-bundle.zip"))
    artifact = session.get(Artifact, bundle_artifact_id)
    if artifact is None:
        session.add(Artifact(
            id=bundle_artifact_id,
            job_id=job_id,
            uri=bundle_uri,
            sha256=bundle_sha256,
        ))
    elif (artifact.job_id != job_id or artifact.uri != bundle_uri
            or artifact.sha256 != bundle_sha256):
        raise ValueError("Conflicting comparison bundle artifact")
    session.flush()
    if not defer_tracking:
        from .tracking import enqueue_result
        for result_id in result_ids.values():
            result = session.get(ExperimentResult, result_id)
            enqueue_result(
                session,
                job_id=job_id,
                result_id=result_id,
                result_kind="manual",
                result_metadata=result.result_metadata,
                created_at=result.created_at,
            )
    return {"job_id": job_id, "comparison_id": comparison_id, "stage_result_ids": result_ids}


def _validate_outer_archive(root, archive):
    root, archive = Path(root), Path(archive)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Paired comparison evidence must be a regular directory")
    expected_names = {
        "comparison.json",
        "lora-comparison.zip",
        "qlora-comparison.zip",
        "comparison-manifest.json",
    }
    manifest = _read_json(root, "comparison-manifest.json")
    if (manifest.get("schema_version") != 1
            or set(manifest.get("files", {})) != expected_names - {"comparison-manifest.json"}):
        raise ValueError("Invalid paired comparison archive manifest")
    if archive.is_symlink() or not archive.is_file():
        raise ValueError("Paired comparison archive must be a regular file")
    archive_size = archive.stat().st_size
    if not 0 < archive_size <= 256 * 1024**2:
        raise ValueError("Paired comparison archive exceeds size limit")
    expected_records = manifest["files"]
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if (len(entries) != len(expected_names)
                or {item.filename for item in entries} != expected_names
                or len({item.filename for item in entries}) != len(entries)
                or sum(item.file_size for item in entries) > 256 * 1024**2):
            raise ValueError("Unexpected paired comparison archive")
        if source.testzip() is not None:
            raise ValueError("Paired comparison archive failed CRC validation")
        for item in entries:
            path = PurePosixPath(item.filename)
            if (path.is_absolute() or ".." in path.parts or "\\" in item.filename
                    or item.is_dir() or stat.S_ISLNK(item.external_attr >> 16)
                    or item.flag_bits & 1 or not 0 < item.file_size <= MAX_BUNDLE
                    or (not item.filename.endswith(".zip") and item.file_size > 65536)):
                raise ValueError("Unsafe paired comparison archive member")
            if item.filename == "comparison-manifest.json":
                manifest_path = root / item.filename
                if (manifest_path.is_symlink() or not manifest_path.is_file()
                        or source.read(item) != manifest_path.read_bytes()):
                    raise ValueError("Paired comparison manifest differs from archive")
                continue
            record = expected_records[item.filename]
            if (not isinstance(record, dict) or set(record) != {"size", "sha256"}
                    or type(record["size"]) is not int
                    or record["size"] != item.file_size
                    or not isinstance(record["sha256"], str)
                    or len(record["sha256"]) != 64):
                raise ValueError("Invalid paired comparison archive record")
            file_path = root / item.filename
            if (file_path.is_symlink() or not file_path.is_file()
                    or _file_sha256(file_path) != record["sha256"]
                    or file_path.stat().st_size != record["size"]):
                raise ValueError("Paired comparison file does not match its manifest")
            digest_value = hashlib.sha256()
            size = 0
            with source.open(item) as stream:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > record["size"]:
                        raise ValueError("Paired comparison member exceeded its manifest")
                    digest_value.update(chunk)
            if size != record["size"] or digest_value.hexdigest() != record["sha256"]:
                raise ValueError("Paired comparison archive integrity mismatch")
    return _file_sha256(archive)


def _validate_comparison_pair(root, *, max_session_minutes):
    root = Path(root)
    outer = _read_json(root, "comparison.json")
    expected_keys = {
        "schema_version", "execution_mode", "model", "model_revision", "dataset",
        "dataset_revision", "seed", "steps", "interruption_step", "qlora_backend",
        "quantization", "lora", "qlora", "limitations",
    }
    if (set(outer) != expected_keys or outer.get("schema_version") != 1
            or outer.get("execution_mode") != "manual Kaggle; not managed remote execution"
            or outer.get("model") != QWEN or outer.get("model_revision") != QWEN_REVISION
            or outer.get("dataset") != DATASET
            or outer.get("qlora_backend") != QLORA_BACKEND_VERSION
            or outer.get("quantization") != {
                "load_in_4bit": True,
                "type": QLORA_CONFIG["bnb_4bit_quant_type"],
                "double_quant": QLORA_CONFIG["bnb_4bit_use_double_quant"],
                "compute": "fp16",
            }
            or not isinstance(outer.get("limitations"), list)
            or any(not isinstance(item, str) for item in outer["limitations"])):
        raise ValueError("Paired comparison report does not match the approved QLoRA contract")
    results = {}
    manifests = {}
    selections = {}
    for method in ("lora", "qlora"):
        method_root = root / f"{method}-validated"
        method_report = _read_json(method_root, "comparison.json")
        if outer[method] != {key: value for key, value in method_report.items() if key != "timings"}:
            raise ValueError("Paired comparison report differs from its method evidence")
        report = validate_comparison(
            method_root,
            final_step=outer["steps"],
            split_step=outer["interruption_step"],
            require_cuda=method == "lora",
            max_session_minutes=max_session_minutes,
        )
        report["timings"] = validate_telemetry(method_root)
        if method_report != report:
            raise ValueError("Method comparison report failed validation")
        manifest, smoke = validate_llm_bundle(method_root / "smoke")
        if manifest.training_method != method:
            raise ValueError("Method result has an inconsistent adaptation method")
        _validate_hardware_session(
            method_root, smoke.hardware,
            max_session_minutes=max_session_minutes,
        )
        if method == "qlora":
            for stage in STAGES:
                _, result = validate_llm_bundle(method_root / stage)
                if result.hardware.get("bitsandbytes") != QLORA_BACKEND_VERSION:
                    raise ValueError("QLoRA stage does not record the pinned bitsandbytes version")
        results[method] = report
        manifests[method] = manifest
        selections[method] = {}
        for stage in STAGES:
            stage_manifest, stage_result = validate_llm_bundle(method_root / stage)
            if stage_manifest != manifest:
                raise ValueError("Method stage manifest mismatch")
            selections[method][stage] = (method_root / stage / "selection.json").read_bytes()
            if stage_result.hardware != smoke.hardware:
                raise ValueError("Method stage runtime differs from its smoke")
    lora_manifest = manifests["lora"].model_dump(mode="json")
    qlora_manifest = manifests["qlora"].model_dump(mode="json")
    lora_manifest.pop("training_method")
    qlora_manifest.pop("training_method")
    if lora_manifest != qlora_manifest:
        raise ValueError("LoRA and QLoRA model, data or training settings are not matched")
    if (outer["dataset_revision"] != lora_manifest["training_config"]["dataset_revision"]
            or outer["seed"] != manifests["lora"].seed
            or outer["steps"] != lora_manifest["training_config"]["steps"]
            or outer["steps"] != 8 or outer["interruption_step"] != 4):
        raise ValueError("Paired comparison settings differ from the approved workload")
    all_selections = [
        selections[method][stage]
        for method in ("lora", "qlora") for stage in STAGES
    ]
    if len(set(all_selections)) != 1:
        raise ValueError("Paired comparison stages do not use the same frozen selection")
    lora_root, qlora_root = root / "lora-validated", root / "qlora-validated"
    if (_read_json(lora_root, "hardware.json") != _read_json(qlora_root, "hardware.json")
            or _read_json(lora_root, "session.json") != _read_json(qlora_root, "session.json")):
        raise ValueError("Paired comparison hardware or session records differ")
    lora_smoke = validate_llm_bundle(lora_root / "smoke")[1]
    qlora_smoke = validate_llm_bundle(qlora_root / "smoke")[1]
    runtime_keys = (
        "assigned_gpu_count", "assigned_gpu_uuids", "assigned_gpu_models",
        "selected_gpu_uuid", "gpu", "torch", "cuda", "driver", "libraries",
        "bitsandbytes", "device", "device_assignment", "selected_device_index",
        "visible_gpu_count", "execution_environment",
    )
    if any(lora_smoke.hardware.get(key) != qlora_smoke.hardware.get(key)
           for key in runtime_keys):
        raise ValueError("Paired comparison methods do not share the same GPU runtime")
    for stage in STAGES:
        lora_result = validate_llm_bundle(lora_root / stage)[1]
        qlora_result = validate_llm_bundle(qlora_root / stage)[1]
        for left, right in zip(lora_result.history, qlora_result.history):
            if any(left[key] != right[key] for key in (
                    "step", "ids", "lr", "input_tokens", "supervised_tokens")):
                raise ValueError("Paired comparison training examples or schedule differ")
    return outer


def import_cuda_comparison_pair(
        session: Session, root: Path, archive: Path, *, max_session_minutes=45):
    """Atomically register both methods and their shared manual-comparison identity."""
    root, archive = Path(root), Path(archive)
    if type(max_session_minutes) is not int or not 1 <= max_session_minutes <= 120:
        raise ValueError("Invalid approved session limit")
    bundle_sha256 = _validate_outer_archive(root, archive)
    outer = _read_json(root, "comparison.json")
    final_step, split_step = outer.get("steps"), outer.get("interruption_step")
    if (type(final_step) is not int or type(split_step) is not int
            or final_step != 8 or split_step != 4):
        raise ValueError("Paired comparison has invalid stage boundaries")
    for method in ("lora", "qlora"):
        method_archive = root / f"{method}-comparison.zip"
        method_root = root / f"{method}-validated"
        if not method_root.exists():
            unpack_comparison(
                method_archive, method_root, final_step=final_step,
                split_step=split_step, require_cuda=method == "lora",
                max_session_minutes=max_session_minutes,
            )
        else:
            _validate_archive_matches_directory(
                method_root, method_archive, final_step, split_step,
                require_cuda=method == "lora",
                max_session_minutes=max_session_minutes,
            )
    _validate_comparison_pair(root, max_session_minutes=max_session_minutes)
    imports = {}
    for method in ("lora", "qlora"):
        method_archive = root / f"{method}-comparison.zip"
        method_root = root / f"{method}-validated"
        imports[method] = import_cuda_comparison(
            session, method_root, method_archive,
            require_cuda=method == "lora",
            max_session_minutes=max_session_minutes,
            defer_tracking=True,
        )
    pair_metadata = {
        "schema_version": 1,
        "execution_mode": "manual Kaggle; not managed remote execution",
        "report": outer,
        "hardware": _read_json(root / "lora-validated", "hardware.json"),
        "session": _read_json(root / "lora-validated", "session.json"),
        "methods": imports,
    }
    report_sha256 = digest(pair_metadata)
    lora_id, qlora_id = imports["lora"]["comparison_id"], imports["qlora"]["comparison_id"]
    pair_id = str(uuid5(
        NAMESPACE_URL,
        f"tensorramp-cuda-comparison-pair-v1:{lora_id}:{qlora_id}",
    ))
    payload = {
        "id": pair_id,
        "lora_comparison_id": lora_id,
        "qlora_comparison_id": qlora_id,
        "report_sha256": report_sha256,
        "bundle_sha256": bundle_sha256,
        "bundle_uri": archive.resolve().as_uri(),
        "comparison_metadata": pair_metadata,
    }
    created = session.scalar(
        insert(ExperimentComparisonPair)
        .values(**payload)
        .on_conflict_do_nothing(index_elements=["lora_comparison_id"])
        .returning(ExperimentComparisonPair.id)
    )
    pair = session.scalar(
        select(ExperimentComparisonPair)
        .where(ExperimentComparisonPair.lora_comparison_id == lora_id)
        .with_for_update()
    )
    if pair is None or any(getattr(pair, key) != value for key, value in payload.items()):
        raise ValueError("Conflicting paired comparison registry identity or metadata")
    if created is not None and pair.id != created:
        raise ValueError("Paired comparison identity mismatch")
    session.flush()
    from .tracking import enqueue_result
    for method in ("lora", "qlora"):
        job_id = imports[method]["job_id"]
        for stage in STAGES:
            result_id = imports[method]["stage_result_ids"][stage]
            result = session.get(ExperimentResult, result_id)
            enqueue_result(
                session,
                job_id=job_id,
                result_id=result_id,
                result_kind="manual",
                result_metadata=result.result_metadata,
                created_at=result.created_at,
            )
    if _file_sha256(archive) != bundle_sha256:
        raise ValueError("Paired comparison archive changed during registration")
    return {"pair_id": pair_id, **imports}

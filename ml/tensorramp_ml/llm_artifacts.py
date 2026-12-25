"""Version-two LLM artifact validation, with no Torch imports."""
import hashlib
import re
from pathlib import Path
from typing import Dict, List, Literal, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from tensorramp.domain import Manifest
from .spec import digest
from .llm_spec import validate_llm_manifest
from .llm_eval import aggregate

SHA = r"^[0-9a-f]{64}$"
MAX_FILE = 256 * 1024**2
MAX_BUNDLE = 1024**3
FILES = {"adapter_model.safetensors", "adapter_config.json", "state.pt"}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class LLMArtifact(Contract):
    path: str
    sha256: str = Field(pattern=SHA)
    size: int = Field(gt=0, le=MAX_FILE)


class LLMCheckpoint(Contract):
    schema_version: Literal["2"]
    step: int = Field(gt=0)
    manifest_sha256: str = Field(pattern=SHA)
    selection_sha256: str = Field(pattern=SHA)
    runtime: Dict
    artifacts: List[LLMArtifact]


class EvaluationExample(Contract):
    id: str = Field(min_length=1)
    prediction: str
    valid_json: bool
    schema_compliant: bool
    exact_match: bool
    expected_fields: int = Field(ge=0)
    missing_fields: int = Field(ge=0)
    incorrect_fields: int = Field(ge=0)
    extra_fields: int = Field(ge=0)
    input_tokens: int = Field(gt=0)
    output_tokens: int = Field(ge=0)
    generation_seconds: float = Field(ge=0)


class TrainMetric(Contract):
    step: int = Field(gt=0)
    loss: float = Field(ge=0)
    lr: float = Field(gt=0)
    ids: List[str]
    input_tokens: int = Field(gt=0)
    supervised_tokens: int = Field(gt=0)
    seconds: float = Field(ge=0)


class LLMResult(Contract):
    schema_version: Literal["2"]
    experiment_id: UUID
    manifest_revision: Literal["1"]
    manifest_sha256: str = Field(pattern=SHA)
    status: Literal["completed", "interrupted"]
    hardware: Dict
    starting_step: int = Field(ge=0)
    final_step: int = Field(gt=0)
    history: List[Dict]
    baseline: Dict
    evaluation: Optional[Dict]
    parameters: Dict
    memory: Dict
    performance: Dict
    duration_seconds: float = Field(ge=0)
    checkpoints: List[int]
    parent_checkpoint_sha256: Optional[str] = Field(default=None, pattern=SHA)
    artifacts: List[LLMArtifact]


def safe_path(root: Path, relative: str):
    permitted_root = {"manifest.json", "selection.json", "result.json", "checkpoint.json"} | FILES
    if relative not in permitted_root and not re.fullmatch(
        r"checkpoints/step-[0-9]{6}/(?:checkpoint\.json|state\.pt|adapter_model\.safetensors|adapter_config\.json)", relative
    ):
        raise ValueError("Unsafe LLM artifact path")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Unpacked regular directory required")
    path = root
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError("Symlink artifact forbidden")
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_FILE:
        raise ValueError("Missing or invalid LLM artifact")
    return path


def read_json_bytes(root, relative):
    path = safe_path(root, relative)
    if path.stat().st_size > 16 * 1024**2:
        raise ValueError("Oversized JSON metadata")
    return path.read_bytes()


def record(root, relative):
    path = safe_path(root, relative)
    sha = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            size += len(chunk)
            if size > MAX_FILE:
                raise ValueError("Oversized artifact")
            sha.update(chunk)
    return LLMArtifact(path=relative, size=size, sha256=sha.hexdigest())


def verify_records(root, records, expected):
    paths = [a.path for a in records]
    if len(paths) != len(set(paths)) or set(paths) != expected or sum(a.size for a in records) > MAX_BUNDLE:
        raise ValueError("Missing, duplicate or oversized artifacts")
    for item in records:
        if record(root, item.path) != item:
            raise ValueError("LLM artifact integrity mismatch")


def validate_checkpoint(root, manifest, runtime=None):
    metadata = LLMCheckpoint.model_validate_json(read_json_bytes(root, "checkpoint.json"))
    config, _ = validate_llm_manifest(manifest)
    if metadata.step > config.steps or metadata.manifest_sha256 != digest(manifest.model_dump(mode="json")) or metadata.selection_sha256 != manifest.dataset_fingerprint:
        raise ValueError("Incompatible LLM checkpoint")
    if runtime is not None and metadata.runtime != runtime:
        raise ValueError("Incompatible checkpoint runtime")
    verify_records(root, metadata.artifacts, FILES)
    if set(p.name for p in root.iterdir()) != FILES | {"checkpoint.json"}:
        raise ValueError("Unexpected checkpoint files")
    return metadata


def validate_evaluation(evaluation, selection, config=None):
    if set(evaluation) != {"validation", "test", "unseen"}:
        raise ValueError("Missing evaluation splits")
    for split, value in evaluation.items():
        if set(value) != {"summary", "examples"}:
            raise ValueError("Invalid evaluation evidence")
        examples = value["examples"]
        for example in examples:
            item = EvaluationExample.model_validate(example)
            if item.missing_fields + item.incorrect_fields > item.expected_fields:
                raise ValueError("Impossible field counts")
            if (item.schema_compliant or item.exact_match) and not item.valid_json:
                raise ValueError("Inconsistent JSON metric")
            if item.exact_match and (item.missing_fields or item.incorrect_fields or item.extra_fields):
                raise ValueError("Inconsistent exact match")
            if config and (item.output_tokens > config.max_new_tokens or item.input_tokens + config.max_new_tokens > config.max_sequence_length):
                raise ValueError("Evaluation token budget exceeded")
        if [r["id"] for r in examples] != selection["ids"][split]:
            raise ValueError("Evaluation sample mismatch")
        if aggregate(examples) != value["summary"]:
            raise ValueError("Evaluation aggregation mismatch")


def validate_llm_bundle(root):
    from .llm_data import strict_json
    manifest = Manifest.model_validate_json(read_json_bytes(root, "manifest.json"))
    config, _ = validate_llm_manifest(manifest)
    result = LLMResult.model_validate_json(read_json_bytes(root, "result.json"))
    selection = strict_json(read_json_bytes(root, "selection.json").decode())
    if digest(selection) != manifest.dataset_fingerprint or result.manifest_sha256 != digest(manifest.model_dump(mode="json")):
        raise ValueError("LLM result manifest or selection mismatch")
    ids = selection["ids"]
    expected_counts = {"train": config.train_examples, "validation": config.validation_examples,
                       "test": config.test_examples, "unseen": config.unseen_examples}
    if set(ids) != set(expected_counts) or any(len(ids[k]) != n for k, n in expected_counts.items()):
        raise ValueError("Selection counts mismatch")
    all_ids = [i for part in ids.values() for i in part]
    if len(set(all_ids)) != len(all_ids):
        raise ValueError("Selection overlap")
    if not 0 <= result.starting_step < result.final_step <= config.steps or (result.starting_step > 0) != (result.parent_checkpoint_sha256 is not None):
        raise ValueError("Invalid result progression")
    for row in result.history:
        TrainMetric.model_validate(row)
    if len(result.history) != result.final_step or any(
        row["step"] != index or len(row["ids"]) != config.batch_size*config.accumulation
        or not set(row["ids"]) <= set(ids["train"]) or not 0 < row["supervised_tokens"] <= row["input_tokens"]
        or row["loss"] < 0 or row["lr"] <= 0 or row["seconds"] < 0
        for index, row in enumerate(result.history, 1)
    ):
        raise ValueError("Invalid training history")
    current_history = result.history[result.starting_step:]
    elapsed = sum(item["seconds"] for item in current_history)
    expected_performance = {"training_seconds": elapsed,
                            "input_tokens": sum(item["input_tokens"] for item in current_history),
                            "supervised_tokens": sum(item["supervised_tokens"] for item in current_history)}
    expected_performance["input_tokens_per_second"] = expected_performance["input_tokens"]/elapsed if elapsed else None
    if result.performance != expected_performance:
        raise ValueError("Inconsistent training telemetry")
    validate_evaluation(result.baseline, selection, config)
    if result.status == "completed":
        if result.final_step != config.steps or result.evaluation is None:
            raise ValueError("Incomplete LLM result")
        validate_evaluation(result.evaluation, selection, config)
    elif result.final_step >= config.steps or result.evaluation is not None:
        raise ValueError("Invalid interrupted result")
    params = result.parameters
    if any(type(params[k]) is not int or params[k] <= 0 for k in ("total", "trainable", "frozen")) or params["total"] != params["trainable"] + params["frozen"] or params["trainable_percent"] != 100*params["trainable"]/params["total"]:
        raise ValueError("Invalid parameter accounting")
    if result.hardware.get("device") != config.device:
        raise ValueError("Device evidence mismatch")
    if config.device == "cuda":
        memory = result.memory
        if any(type(memory.get(k)) is not int or memory[k] <= 0 for k in ("total_bytes","free_before_training_bytes","peak_allocated_bytes","peak_reserved_bytes")) or not memory["peak_allocated_bytes"] <= memory["peak_reserved_bytes"] <= memory["total_bytes"] or memory["free_before_training_bytes"] > memory["total_bytes"]:
            raise ValueError("Invalid GPU memory evidence")
    elif result.memory:
        raise ValueError("CPU fixture cannot report GPU memory")
    if params["adapter_changed"] is not True or params["frozen_versions_unchanged"] is not True:
        raise ValueError("Adapter or frozen parameter verification failed")
    if result.checkpoints != sorted(set(result.checkpoints)) or not result.checkpoints or result.checkpoints[-1] != result.final_step or any(s <= result.starting_step for s in result.checkpoints):
        raise ValueError("Invalid checkpoint references")
    expected = {"manifest.json", "selection.json"}
    for step in result.checkpoints:
        prefix = f"checkpoints/step-{step:06d}"
        expected.update(f"{prefix}/{name}" for name in FILES | {"checkpoint.json"})
    verify_records(root, result.artifacts, expected)
    for step in result.checkpoints:
        meta = validate_checkpoint(root / "checkpoints" / f"step-{step:06d}", manifest, result.hardware)
        if meta.step != step:
            raise ValueError("Checkpoint step mismatch")
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlinks forbidden")
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
        elif not path.is_dir():
            raise ValueError("Unexpected artifact type")
    if actual != expected | {"result.json"}:
        raise ValueError("Unexpected result files")
    # Enforce finite JSON throughout nested evidence before persistence.
    digest(result.model_dump(mode="json"))
    return manifest, result

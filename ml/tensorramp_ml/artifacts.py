"""Validate result metadata and hashes without importing or deserializing PyTorch."""
import hashlib
import os
import re
from pathlib import Path
from typing import Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from tensorramp.domain import Manifest
from .spec import canonical_json, digest, validate_manifest

MAX_FILE_BYTES = 32 * 1024 * 1024
SHA = r"^[0-9a-f]{64}$"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class CheckpointMetadata(Contract):
    schema_version: Literal["1"]
    step: int = Field(ge=0)
    manifest_sha256: str = Field(pattern=SHA)
    environment: Dict
    state_sha256: str = Field(pattern=SHA)


class ArtifactRecord(Contract):
    path: str
    sha256: str = Field(pattern=SHA)
    size: int = Field(ge=1, le=MAX_FILE_BYTES)


class CheckpointReference(Contract):
    step: int = Field(ge=1)
    seconds: float = Field(ge=0)


class StepMetric(Contract):
    step: int = Field(ge=1)
    loss: float = Field(ge=0)
    lr: float = Field(gt=0)
    epoch: int = Field(ge=0)
    indices: List[int]


class ValidationMetrics(Contract):
    loss: float = Field(ge=0)
    accuracy: float = Field(ge=0, le=1)
    examples: int = Field(gt=0)


class ResultBundle(Contract):
    schema_version: Literal["1"]
    experiment_id: UUID
    manifest_revision: Literal["1"]
    manifest_sha256: str = Field(pattern=SHA)
    status: Literal["completed", "interrupted", "failed"]
    hardware: Dict
    starting_step: int = Field(ge=0)
    final_step: int = Field(ge=0)
    history: List[StepMetric]
    validation: Optional[ValidationMetrics] = None
    checkpoints: List[CheckpointReference]
    artifacts: List[ArtifactRecord]
    duration_seconds: float = Field(ge=0)
    restore_seconds: float = Field(ge=0)
    parent_checkpoint_sha256: Optional[str] = Field(default=None, pattern=SHA)
    failure: Optional[str] = None


def file_bytes(root: Path, relative: str):
    # Only fixed manifest names and checkpoint paths are accepted. A bundle is
    # an unpacked directory; archives (including archive traversal) are rejected.
    if relative not in {"manifest.json", "result.json", "checkpoint.json", "state.pt"} and not re.fullmatch(
        r"checkpoints/step-[0-9]{6}/(?:checkpoint\.json|state\.pt)", relative
    ):
        raise ValueError("Unsafe or unsupported artifact path")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected a regular bundle directory")
    path = root
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError("Artifact symlinks are forbidden")
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_FILE_BYTES:
        raise ValueError(f"Missing or invalid artifact: {relative}")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Artifact exceeds size limit")
    return data


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    data = canonical_json(value)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def checkpoint_name(step):
    return f"step-{step:06d}"


def verify_checkpoint(root, manifest, environment=None):
    metadata = CheckpointMetadata.model_validate_json(file_bytes(root, "checkpoint.json"))
    payload = file_bytes(root, "state.pt")
    if sha256(payload) != metadata.state_sha256:
        raise ValueError("Checkpoint integrity mismatch")
    if metadata.manifest_sha256 != digest(manifest.model_dump(mode="json")):
        raise ValueError("Checkpoint experiment mismatch")
    if environment is not None and metadata.environment != environment:
        raise ValueError("Checkpoint runtime compatibility mismatch")
    if metadata.step > validate_manifest(manifest)[0].steps:
        raise ValueError("Checkpoint step outside experiment")
    return metadata, payload


def validate_bundle(root: Path):
    result = ResultBundle.model_validate_json(file_bytes(root, "result.json"))
    manifest = Manifest.model_validate_json(file_bytes(root, "manifest.json"))
    config, _ = validate_manifest(manifest)
    if result.manifest_sha256 != digest(manifest.model_dump(mode="json")):
        raise ValueError("Bundle manifest mismatch")
    if not result.starting_step <= result.final_step <= config.steps:
        raise ValueError("Invalid result step range")
    if len(result.history) != result.final_step or any(
        metric.step != index or len(metric.indices) != config.batch_size
        or len(set(metric.indices)) != config.batch_size
        or any(i < 0 or i >= config.train_size for i in metric.indices)
        for index, metric in enumerate(result.history, 1)
    ):
        raise ValueError("Invalid training history")
    if (result.starting_step > 0) != (result.parent_checkpoint_sha256 is not None):
        raise ValueError("Missing or unexpected parent checkpoint")
    if result.status == "completed" and (result.final_step != config.steps or result.validation is None):
        raise ValueError("Incomplete completed result")
    if result.status == "interrupted" and result.final_step >= config.steps:
        raise ValueError("Invalid interrupted result")
    if (result.status == "failed") != bool(result.failure):
        raise ValueError("Invalid failure metadata")
    if result.validation is not None and result.validation.examples != config.validation_size:
        raise ValueError("Invalid validation size")
    steps = [reference.step for reference in result.checkpoints]
    if steps != sorted(set(steps)) or any(not result.starting_step < s <= result.final_step for s in steps):
        raise ValueError("Conflicting or invalid checkpoint references")
    if result.status != "failed" and (not steps or steps[-1] != result.final_step):
        raise ValueError("Missing final checkpoint")
    expected = {"manifest.json"}
    for step in steps:
        prefix = f"checkpoints/{checkpoint_name(step)}"
        expected.update({f"{prefix}/checkpoint.json", f"{prefix}/state.pt"})
    paths = [record.path for record in result.artifacts]
    if len(paths) != len(set(paths)) or set(paths) != expected:
        raise ValueError("Conflicting or missing artifact identifiers")
    for record in result.artifacts:
        data = file_bytes(root, record.path)
        if len(data) != record.size or sha256(data) != record.sha256:
            raise ValueError("Artifact integrity mismatch")
    for step in steps:
        metadata, _ = verify_checkpoint(root / "checkpoints" / checkpoint_name(step), manifest, result.hardware)
        if metadata.step != step:
            raise ValueError("Checkpoint reference step mismatch")
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Artifact symlinks are forbidden")
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
        elif not path.is_dir():
            raise ValueError("Unsupported artifact file type")
    if actual != expected | {"result.json"}:
        raise ValueError("Unexpected or missing artifact files")
    return manifest, result


def records_for(root, paths):
    records = []
    for relative in sorted(paths):
        data = file_bytes(root, relative)
        records.append(ArtifactRecord(path=relative, sha256=sha256(data), size=len(data)))
    return records

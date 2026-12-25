"""Version-one synthetic CPU workload, layered on the control-plane manifest."""
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from tensorramp.domain import Manifest

MODEL = "tensorramp/synthetic-mlp"
DATASET = "tensorramp/generated-nonlinear-v1"
REVISION = "1"


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


class TrainingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    architecture: Literal["mlp"] = "mlp"
    features: Literal[4] = 4
    hidden_size: int = Field(default=24, ge=4, le=128)
    dropout: float = Field(default=0.15, ge=0, lt=1)
    dataset_seed: int = Field(default=23, ge=0, le=2**32 - 1)
    train_size: int = Field(default=256, ge=16, le=4096)
    validation_size: int = Field(default=128, ge=16, le=4096)
    batch_size: int = Field(default=32, ge=1, le=256)
    steps: int = Field(default=120, ge=1, le=2000)
    optimizer: Literal["adam"] = "adam"
    learning_rate: float = Field(default=0.02, gt=0, le=1)
    scheduler: Literal["step_lr"] = "step_lr"
    scheduler_steps: int = Field(default=40, ge=1)
    scheduler_gamma: float = Field(default=0.7, gt=0, le=1)
    device: Literal["cpu"] = "cpu"

    @model_validator(mode="after")
    def validate_batch(self):
        if self.train_size % self.batch_size:
            raise ValueError("train_size must be divisible by batch_size")
        return self


class CheckpointConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    every_steps: int = Field(default=40, ge=1)


def validate_manifest(manifest: Manifest):
    if (manifest.model_reference, manifest.model_revision, manifest.dataset_reference,
            manifest.training_method) != (MODEL, REVISION, DATASET, "full"):
        raise ValueError("Unsupported synthetic CPU workload")
    if manifest.seed > 2**32 - 1:
        raise ValueError("Seed exceeds supported range")
    if len(manifest.dataset_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in manifest.dataset_fingerprint):
        raise ValueError("Expected SHA-256 dataset fingerprint")
    if manifest.required_capabilities != ["cpu"] or manifest.expected_artifacts != ["checkpoint", "result"]:
        raise ValueError("Unsupported capabilities or artifact contract")
    if manifest.environment != {"device": "cpu", "deterministic": True, "threads": 1}:
        raise ValueError("Unsupported execution environment")
    return TrainingConfig.model_validate(manifest.training_config), CheckpointConfig.model_validate(manifest.checkpoint_config)

"""Pinned contracts for the structured-extraction pilot, independent of Torch."""
from typing import List, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from tensorramp.domain import Manifest
from .spec import CheckpointConfig

QWEN = "Qwen/Qwen2.5-0.5B-Instruct"
QWEN_REVISION = "7ae557604adf67be50417f59c2c2f167def9a775"
SMOL = "HuggingFaceTB/SmolLM2-360M-Instruct"
SMOL_REVISION = "a10cc1512eabd3dde888204e902eca88bddb4951"
DATASET = "LiquidAI/structured-extraction"
DATASET_REVISION = "8e75ddc465f0785ff1030eb2e0aecfce695e3130"
FIXTURE = "tensorramp/random-qwen-fixture"
REVISION_PATTERN = r"^[0-9a-f]{40}$"
PROMPT_VERSION = "extraction-v1"


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    tokenizer_revision: str = Field(default=QWEN_REVISION, pattern=REVISION_PATTERN)
    dataset_revision: str = Field(default=DATASET_REVISION, pattern=REVISION_PATTERN)
    prompt_version: Literal["extraction-v1"] = PROMPT_VERSION
    device: Literal["cuda", "cpu"] = "cuda"
    precision: Literal["fp16", "bf16", "fp32"] = "fp16"
    rank: int = Field(default=8, ge=1, le=64)
    alpha: int = Field(default=16, ge=1, le=128)
    dropout: float = Field(default=0.05, ge=0, lt=1)
    target_modules: List[Literal["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]] = Field(default_factory=lambda: ["q_proj", "v_proj"])
    learning_rate: float = Field(default=0.0002, gt=0, le=0.01)
    optimizer: Literal["adamw"] = "adamw"
    weight_decay: float = Field(default=0.0, ge=0, le=0.1)
    batch_size: int = Field(default=1, ge=1, le=4)
    accumulation: int = Field(default=4, ge=1, le=16)
    steps: int = Field(default=8, ge=1, le=100)
    max_sequence_length: int = Field(default=1024, ge=32, le=2048)
    max_new_tokens: int = Field(default=256, ge=1, le=512)
    train_examples: int = Field(default=32, ge=1, le=256)
    validation_examples: int = Field(default=8, ge=1, le=64)
    test_examples: int = Field(default=8, ge=1, le=64)
    unseen_examples: int = Field(default=8, ge=1, le=64)
    sampling_seed: int = Field(default=23, ge=0, le=2**32-1)
    gradient_checkpointing: bool = True
    max_runtime_seconds: int = Field(default=1800, ge=1, le=3600)

    @model_validator(mode="after")
    def validate_settings(self):
        if not self.target_modules or len(set(self.target_modules)) != len(self.target_modules):
            raise ValueError("LoRA target modules must be nonempty and unique")
        if self.device == "cpu" and self.precision != "fp32":
            raise ValueError("CPU fixtures require FP32")
        if self.device == "cuda" and self.precision == "fp32":
            raise ValueError("Pilot CUDA execution requires explicit supported mixed precision")
        if self.max_new_tokens >= self.max_sequence_length:
            raise ValueError("Generation budget must fit the context window")
        return self


def validate_llm_manifest(manifest: Manifest):
    config = LLMConfig.model_validate(manifest.training_config)
    checkpoint = CheckpointConfig.model_validate(manifest.checkpoint_config)
    revisions = {QWEN: QWEN_REVISION, SMOL: SMOL_REVISION, FIXTURE: "0" * 40}
    if manifest.model_reference not in revisions or manifest.model_revision != revisions[manifest.model_reference]:
        raise ValueError("Unsupported model or unpinned revision")
    if config.tokenizer_revision != manifest.model_revision:
        raise ValueError("Tokenizer revision must match the pinned model revision")
    fixture = manifest.model_reference == FIXTURE
    if fixture:
        if manifest.dataset_reference != "tensorramp/fixture-extraction" or config.dataset_revision != "0" * 40 or config.device != "cpu":
            raise ValueError("Invalid offline fixture specification")
    elif manifest.dataset_reference != DATASET or config.dataset_revision != DATASET_REVISION or config.device != "cuda":
        raise ValueError("Public model execution requires pinned dataset and CUDA")
    if manifest.training_method not in ("lora", "qlora") or (manifest.training_method == "qlora" and fixture):
        raise ValueError("Unsupported adaptation method")
    if manifest.seed > 2**32-1 or len(manifest.dataset_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in manifest.dataset_fingerprint):
        raise ValueError("Invalid seed or dataset fingerprint")
    if manifest.required_capabilities != [config.device] or manifest.expected_artifacts != ["adapter", "checkpoint", "result"]:
        raise ValueError("Invalid execution or artifact contract")
    if manifest.environment != {"device": config.device, "precision": config.precision}:
        raise ValueError("Environment mismatch")
    return config, checkpoint


def make_llm_manifest(config, fingerprint, *, model=QWEN, method="lora", seed=42, every_steps=4):
    fixture = model == FIXTURE
    manifest = Manifest(
        model_reference=model, model_revision=config.tokenizer_revision,
        dataset_reference="tensorramp/fixture-extraction" if fixture else DATASET,
        dataset_fingerprint=fingerprint, training_method=method, seed=seed,
        training_config=config.model_dump(), checkpoint_config={"every_steps": every_steps},
        required_capabilities=[config.device], expected_artifacts=["adapter", "checkpoint", "result"],
        environment={"device": config.device, "precision": config.precision},
    )
    validate_llm_manifest(manifest)
    return manifest

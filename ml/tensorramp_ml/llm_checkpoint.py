"""Atomic adapter plus complete optimizer-boundary state checkpoints."""
import hashlib
import io
import os
import shutil
import tempfile
from pathlib import Path

import torch
from safetensors.torch import load
from .artifacts import write_json
from .llm_artifacts import FILES, LLMCheckpoint, record, safe_path
from .llm_contract import validate_checkpoint
from .spec import digest


def save(trainer, parent, runtime):
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / f"step-{trainer.step:06d}"
    if target.exists():
        raise FileExistsError(target)
    staging = Path(tempfile.mkdtemp(prefix=".checkpoint-", dir=parent))
    try:
        trainer.model.save_pretrained(staging, safe_serialization=True, save_embedding_layers=False)
        # PEFT adds a generic model card; it is not part of the resume contract.
        card = staging / "README.md"
        if card.exists():
            card.unlink()
        with (staging / "state.pt").open("xb") as stream:
            torch.save(trainer.state_dict(), stream)
            stream.flush()
            os.fsync(stream.fileno())
        for name in FILES - {"state.pt"}:
            with (staging / name).open("rb") as stream:
                os.fsync(stream.fileno())
        meta = LLMCheckpoint(schema_version="2", step=trainer.step,
                             manifest_sha256=digest(trainer.manifest.model_dump(mode="json")),
                             selection_sha256=trainer.manifest.dataset_fingerprint, runtime=runtime,
                             artifacts=[record(staging, name) for name in sorted(FILES)])
        write_json(staging/"checkpoint.json", meta.model_dump(mode="json"))
        validate_checkpoint(staging, trainer.manifest, runtime)
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target


def restore(trainer, path, runtime, *, trusted=False):
    if trusted is not True:
        raise ValueError("Explicit trusted checkpoint required")
    meta = validate_checkpoint(path, trainer.manifest, runtime)
    by_name = {r.path: r for r in meta.artifacts}
    def verified_bytes(name):
        data = safe_path(path, name).read_bytes()
        if len(data) != by_name[name].size or hashlib.sha256(data).hexdigest() != by_name[name].sha256:
            raise ValueError("Checkpoint changed during restore")
        return data
    adapter = load(verified_bytes("adapter_model.safetensors"))
    state = torch.load(io.BytesIO(verified_bytes("state.pt")), map_location="cpu", weights_only=True)
    if state["step"] != meta.step:
        raise ValueError("Checkpoint step mismatch")
    trainer.restore(state, adapter)
    return meta

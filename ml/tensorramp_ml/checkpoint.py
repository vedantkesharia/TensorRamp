"""Immutable local checkpoint publication and trusted-only restoration."""
import io
import os
import shutil
import tempfile
from pathlib import Path
from time import perf_counter

import torch

from .artifacts import CheckpointMetadata, checkpoint_name, sha256, write_json, verify_checkpoint
from .spec import digest
from .training import hardware_fingerprint


def save_checkpoint(trainer, parent: Path, *, host_processor=None):
    start = perf_counter()
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / checkpoint_name(trainer.step)
    if target.exists():
        raise FileExistsError(target)
    staging = Path(tempfile.mkdtemp(prefix=".checkpoint-", dir=parent))
    try:
        with (staging / "state.pt").open("xb") as stream:
            torch.save(trainer.state_dict(), stream)
            stream.flush()
            os.fsync(stream.fileno())
        metadata = CheckpointMetadata(
            schema_version="1", step=trainer.step, manifest_sha256=digest(trainer.manifest.model_dump(mode="json")),
            environment=hardware_fingerprint(host_processor=host_processor), state_sha256=sha256((staging / "state.pt").read_bytes()),
        )
        write_json(staging / "checkpoint.json", metadata.model_dump(mode="json"))
        # Same-filesystem directory rename publishes both files together.
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target, perf_counter() - start


def restore_checkpoint(trainer, path: Path, *, trusted: bool = False, host_processor=None):
    if not trusted:
        raise ValueError("Checkpoint loading requires an explicitly trusted local artifact")
    start = perf_counter()
    metadata, payload = verify_checkpoint(path, trainer.manifest, hardware_fingerprint(host_processor=host_processor))
    # Hash and load the same bytes; never enable unrestricted pickle loading.
    state = torch.load(io.BytesIO(payload), map_location="cpu", weights_only=True)
    if state["step"] != metadata.step:
        raise ValueError("Checkpoint metadata step mismatch")
    trainer.restore(state)
    return metadata, perf_counter() - start

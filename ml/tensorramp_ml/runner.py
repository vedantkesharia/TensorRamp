"""Portable CPU experiment entry points, including independent process resumption."""
import argparse
import uuid
from pathlib import Path
from time import perf_counter

from tensorramp.domain import Manifest
from .artifacts import ResultBundle, CheckpointReference, records_for, write_json, validate_bundle
from .checkpoint import save_checkpoint, restore_checkpoint
from .spec import digest
from .training import Trainer, hardware_fingerprint, make_manifest


def run(manifest, output: Path, stop_at=None, resume=None, trusted=False):
    start = perf_counter()
    trainer = Trainer(manifest)
    restore_seconds = 0.0
    parent_hash = None
    if resume is not None:
        metadata, restore_seconds = restore_checkpoint(trainer, resume, trusted=trusted)
        parent_hash = metadata.state_sha256
    starting_step = trainer.step
    end = trainer.config.steps if stop_at is None else stop_at
    if not starting_step < end <= trainer.config.steps:
        raise ValueError("Requested stop step must be after the starting step and within the experiment")
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "manifest.json", manifest.model_dump(mode="json"))
    paths = ["manifest.json"]
    checkpoints = []
    validation = None
    failure = None
    status = "interrupted" if end < trainer.config.steps else "completed"
    try:
        while trainer.step < end:
            trainer.train_step()
            if trainer.step % trainer.checkpoint_config.every_steps == 0 or trainer.step == end:
                path, elapsed = save_checkpoint(trainer, output / "checkpoints")
                checkpoints.append(CheckpointReference(step=trainer.step, seconds=elapsed))
                paths.extend(str((path / name).relative_to(output)) for name in ("state.pt", "checkpoint.json"))
        validation = trainer.evaluate()
    except Exception as error:
        status = "failed"
        failure = type(error).__name__
    result = ResultBundle(
        schema_version="1", manifest_revision="1", experiment_id=uuid.uuid4(), manifest_sha256=digest(manifest.model_dump(mode="json")),
        status=status, hardware=hardware_fingerprint(), starting_step=starting_step,
        final_step=trainer.step, history=trainer.history, validation=validation,
        checkpoints=checkpoints, artifacts=records_for(output, paths),
        duration_seconds=perf_counter() - start, restore_seconds=restore_seconds,
        parent_checkpoint_sha256=parent_hash, failure=failure,
    )
    write_json(output / "result.json", result.model_dump(mode="json"))
    validate_bundle(output)
    if failure:
        raise RuntimeError(f"Training failed: {failure}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("manifest")
    prepare.add_argument("path", type=Path)
    execute = commands.add_parser("run")
    execute.add_argument("manifest", type=Path)
    execute.add_argument("output", type=Path)
    execute.add_argument("--stop-at", type=int)
    execute.add_argument("--resume", type=Path)
    execute.add_argument("--trust-local-checkpoint", action="store_true")
    verify = commands.add_parser("validate")
    verify.add_argument("bundle", type=Path)
    args = parser.parse_args()
    if args.command == "manifest":
        write_json(args.path, make_manifest().model_dump(mode="json"))
    elif args.command == "run":
        manifest = Manifest.model_validate_json(args.manifest.read_bytes())
        result = run(manifest, args.output, args.stop_at, args.resume, args.trust_local_checkpoint)
        print(f"{result.status}: step {result.final_step}, validation {result.validation}")
    else:
        _, result = validate_bundle(args.bundle)
        print(f"Verified experiment {result.experiment_id}: {result.status}")


if __name__ == "__main__":
    main()

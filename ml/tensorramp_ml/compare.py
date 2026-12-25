"""Compare trusted CPU experiment checkpoints and metric histories exactly."""
import argparse
from pathlib import Path

import torch

from .artifacts import checkpoint_name, validate_bundle
from .checkpoint import restore_checkpoint
from .training import Trainer


def require(condition, message):
    if not condition:
        raise ValueError(message)


def assert_equal(left, right):
    if isinstance(left, torch.Tensor):
        require(isinstance(right, torch.Tensor) and torch.equal(left, right), "Tensor state differs")
    elif isinstance(left, dict):
        require(isinstance(right, dict) and left.keys() == right.keys(), "State dictionary keys differ")
        for key in left:
            assert_equal(left[key], right[key])
    elif isinstance(left, (list, tuple)):
        require(type(left) == type(right) and len(left) == len(right), "State sequence differs")
        for a, b in zip(left, right):
            assert_equal(a, b)
    else:
        require(left == right, "State value differs")


def compare(uninterrupted: Path, interrupted: Path, resumed: Path):
    manifest_a, a = validate_bundle(uninterrupted)
    manifest_b, b = validate_bundle(interrupted)
    manifest_c, c = validate_bundle(resumed)
    require(manifest_a == manifest_b == manifest_c, "Experiment manifests differ")
    require(a.hardware == b.hardware == c.hardware, "Execution environments differ")
    require(a.status == c.status == "completed" and b.status == "interrupted", "Unexpected result statuses")
    require(a.starting_step == b.starting_step == 0 and c.starting_step == b.final_step, "Incorrect resume point")
    require(a.final_step == c.final_step, "Final steps differ")
    require(a.history == c.history and b.history == c.history[:b.final_step], "Training histories differ")
    require(a.validation == c.validation, "Validation metrics differ")
    first = Trainer(manifest_a)
    second = Trainer(manifest_c)
    def path(root, result):
        return root / "checkpoints" / checkpoint_name(result.final_step)
    parent, _ = restore_checkpoint(first, path(interrupted, b), trusted=True)
    require(parent.state_sha256 == c.parent_checkpoint_sha256, "Parent checkpoint mismatch")
    restore_checkpoint(first, path(uninterrupted, a), trusted=True)
    # Snapshot RNG before restoring the other trainer, which shares process RNG.
    first_state = first.state_dict()
    restore_checkpoint(second, path(resumed, c), trusted=True)
    assert_equal(first_state, second.state_dict())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uninterrupted", type=Path)
    parser.add_argument("interrupted", type=Path)
    parser.add_argument("resumed", type=Path)
    args = parser.parse_args()
    compare(args.uninterrupted, args.interrupted, args.resumed)
    print("Exact equality verified for histories, batches, validation, model, optimizer, scheduler and RNG state.")

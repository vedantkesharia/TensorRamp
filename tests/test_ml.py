import copy
import json
import shutil

import pytest
torch = pytest.importorskip("torch")
from pydantic import ValidationError
from tensorramp_ml.artifacts import validate_bundle
from tensorramp_ml.checkpoint import save_checkpoint, restore_checkpoint
from tensorramp_ml.compare import compare
from tensorramp_ml.runner import run
from tensorramp_ml.spec import TrainingConfig, validate_manifest
from tensorramp_ml.training import Trainer, generate_dataset, make_manifest


def test_reproducible_data_and_validation():
    config = TrainingConfig()
    first = generate_dataset(config)
    second = generate_dataset(config)
    assert first[2] == second[2]
    for split_a, split_b in zip(first[:2], second[:2]):
        assert all(torch.equal(a, b) for a, b in zip(split_a, split_b))
    assert generate_dataset(TrainingConfig(dataset_seed=24))[2] != first[2]
    with pytest.raises(ValidationError):
        TrainingConfig(batch_size=31)
    with pytest.raises(ValidationError):
        TrainingConfig(device="cuda")
    manifest = make_manifest(config)
    with pytest.raises(ValueError, match="fingerprint"):
        Trainer(manifest.model_copy(update={"dataset_fingerprint": "0" * 64}))
    with pytest.raises(ValueError):
        validate_manifest(manifest.model_copy(update={"required_capabilities": ["gpu"]}))


def test_actual_gradients_and_progress():
    trainer = Trainer(make_manifest())
    initial = trainer.evaluate()
    before = [p.detach().clone() for p in trainer.model.parameters()]
    trainer.train_step()
    assert any(p.grad is not None and torch.count_nonzero(p.grad) for p in trainer.model.parameters())
    assert any(not torch.equal(a, b) for a, b in zip(before, trainer.model.parameters()))
    for _ in range(119):
        trainer.train_step()
    assert trainer.step == 120
    assert trainer.evaluate()["loss"] < initial["loss"]
    assert trainer.evaluate()["accuracy"] > 0.8


def test_restore_and_reject_bad_checkpoint(tmp_path):
    manifest = make_manifest()
    trainer = Trainer(manifest)
    for _ in range(9):
        trainer.train_step()
    checkpoint, elapsed = save_checkpoint(trainer, tmp_path)
    assert elapsed >= 0
    restored = Trainer(manifest)
    with pytest.raises(ValueError, match="trusted"):
        restore_checkpoint(restored, checkpoint)
    with pytest.raises(ValueError, match="processor|runtime"):
        restore_checkpoint(restored, checkpoint, trusted=True, host_processor="not-the-local-processor")
    restore_checkpoint(restored, checkpoint, trusted=True)
    assert restored.step == 9 and restored.epoch == 1 and restored.cursor == 32
    assert restored.history == trainer.history
    assert restored.optimizer.state_dict()["state"]
    for p, q in zip(trainer.model.parameters(), restored.model.parameters()):
        assert torch.equal(p, q)
    with pytest.raises(ValueError, match="experiment mismatch"):
        restore_checkpoint(Trainer(make_manifest(seed=43)), checkpoint, trusted=True)
    broken = tmp_path / "broken"
    shutil.copytree(checkpoint, broken)
    (broken / "state.pt").write_bytes(b"corruption")
    with pytest.raises(ValueError, match="integrity"):
        restore_checkpoint(Trainer(manifest), broken, trusted=True)
    (broken / "checkpoint.json").unlink()
    with pytest.raises(ValueError, match="Missing"):
        restore_checkpoint(Trainer(manifest), broken, trusted=True)


@pytest.fixture
def bundles(tmp_path):
    manifest = make_manifest(TrainingConfig(steps=18))
    a, b, c = [tmp_path / name for name in ("a", "b", "c")]
    run(manifest, a)
    run(manifest, b, stop_at=9)
    run(manifest, c, resume=b / "checkpoints/step-000009", trusted=True)
    return a, b, c


def test_exact_recovery_and_result_serialization(bundles):
    compare(*bundles)
    manifest, result = validate_bundle(bundles[2])
    assert result.final_step == 18 and result.starting_step == 9
    assert result.model_validate_json(result.model_dump_json()) == result
    assert manifest.training_config["steps"] == 18


@pytest.mark.parametrize("error", ["path", "duplicate", "version", "missing_version", "corrupt", "missing", "symlink", "archive"])
def test_result_validation_rejects_unsafe_bundles(bundles, error, tmp_path):
    root = bundles[2]
    if error == "archive":
        archive = tmp_path / "bundle.zip"
        archive.write_bytes(b"../unsafe")
        with pytest.raises(ValueError):
            validate_bundle(archive)
        return
    metadata = root / "result.json"
    data = json.loads(metadata.read_text())
    if error == "path":
        data["artifacts"][0]["path"] = "../outside"
    elif error == "duplicate":
        data["artifacts"].append(copy.deepcopy(data["artifacts"][0]))
    elif error == "version":
        data["schema_version"] = "99"
    elif error == "missing_version":
        del data["schema_version"]
    elif error == "corrupt":
        (root / "manifest.json").write_bytes(b"{}")
    elif error == "missing":
        (root / "checkpoints/step-000018/state.pt").unlink()
    elif error == "symlink":
        path = root / "checkpoints/step-000018/state.pt"
        path.rename(tmp_path / "external.pt")
        path.symlink_to(tmp_path / "external.pt")
    metadata.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        validate_bundle(root)

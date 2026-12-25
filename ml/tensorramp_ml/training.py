"""Explicit deterministic CPU training loop and complete training state."""
import hashlib
import platform
import random
import sys

import torch
from torch import nn

from tensorramp.domain import Manifest
from .spec import MODEL, DATASET, REVISION, TrainingConfig, CheckpointConfig, validate_manifest


def hardware_fingerprint(*, host_processor=None):
    processor = platform.processor()
    if host_processor is not None:
        if not isinstance(host_processor, str) or not host_processor or (processor and processor != host_processor):
            raise ValueError("Host processor does not match the execution runtime")
        processor = host_processor
    return {
        "python": platform.python_version(), "torch": str(torch.__version__),
        "os": platform.system(), "os_release": platform.release(),
        "architecture": platform.machine(), "processor": processor,
        "device": "cpu", "threads": torch.get_num_threads(),
        "deterministic": torch.are_deterministic_algorithms_enabled(),
        "byteorder": sys.byteorder,
    }


def generate_dataset(config: TrainingConfig):
    generator = torch.Generator(device="cpu").manual_seed(config.dataset_seed)
    features = torch.randn(config.train_size + config.validation_size, 4, generator=generator, device="cpu", dtype=torch.float32)
    labels = (features[:, 0] * features[:, 1] + 0.5 * features[:, 2] - 0.25 * features[:, 3] > 0).long()
    order = torch.randperm(len(features), generator=generator, device="cpu")
    features, labels = features[order], labels[order]
    train = (features[:config.train_size], labels[:config.train_size])
    validation = (features[config.train_size:], labels[config.train_size:])
    fingerprint = hashlib.sha256()
    for tensor in (*train, *validation):
        fingerprint.update(str((tuple(tensor.shape), tensor.dtype)).encode())
        fingerprint.update(bytes(tensor.contiguous().view(torch.uint8).flatten().tolist()))
    return train, validation, fingerprint.hexdigest()


def make_manifest(config=None, seed=42, checkpoint=None):
    config = config or TrainingConfig()
    checkpoint = checkpoint or CheckpointConfig()
    _, _, fingerprint = generate_dataset(config)
    return Manifest(
        model_reference=MODEL, model_revision=REVISION, dataset_reference=DATASET,
        dataset_fingerprint=fingerprint, training_method="full", seed=seed,
        training_config=config.model_dump(), checkpoint_config=checkpoint.model_dump(),
        required_capabilities=["cpu"], expected_artifacts=["checkpoint", "result"],
        environment={"device": "cpu", "deterministic": True, "threads": 1},
    )


class Trainer:
    def __init__(self, manifest: Manifest):
        self.manifest = manifest
        self.config, self.checkpoint_config = validate_manifest(manifest)
        torch.set_num_threads(1)
        torch.use_deterministic_algorithms(True)
        random.seed(manifest.seed)
        torch.manual_seed(manifest.seed)
        self.train_data, self.validation_data, fingerprint = generate_dataset(self.config)
        if fingerprint != manifest.dataset_fingerprint:
            raise ValueError("Dataset fingerprint mismatch")
        self.model = nn.Sequential(
            nn.Linear(4, self.config.hidden_size, device="cpu", dtype=torch.float32), nn.ReLU(),
            nn.Dropout(self.config.dropout), nn.Linear(self.config.hidden_size, 2, device="cpu", dtype=torch.float32),
        )
        self.optimizer = torch.optim.Adam(self.model.parameters(), lr=self.config.learning_rate)
        self.scheduler = torch.optim.lr_scheduler.StepLR(
            self.optimizer, step_size=self.config.scheduler_steps, gamma=self.config.scheduler_gamma
        )
        self.loss_fn = nn.CrossEntropyLoss()
        self.sampler = torch.Generator(device="cpu").manual_seed(manifest.seed + 1)
        self.permutation = torch.randperm(self.config.train_size, generator=self.sampler, device="cpu")
        self.cursor = 0
        self.epoch = 0
        self.step = 0
        self.history = []

    def train_step(self):
        if self.step >= self.config.steps:
            raise ValueError("Training already complete")
        if self.cursor == self.config.train_size:
            self.permutation = torch.randperm(self.config.train_size, generator=self.sampler, device="cpu")
            self.cursor = 0
            self.epoch += 1
        indices = self.permutation[self.cursor:self.cursor + self.config.batch_size]
        x, y = self.train_data
        self.model.train()
        self.optimizer.zero_grad(set_to_none=True)
        logits = self.model(x[indices])
        loss = self.loss_fn(logits, y[indices])
        loss.backward()
        lr = self.optimizer.param_groups[0]["lr"]
        self.optimizer.step()
        self.scheduler.step()
        self.cursor += len(indices)
        self.step += 1
        self.history.append({"step": self.step, "loss": loss.item(), "lr": lr,
                             "epoch": self.epoch, "indices": indices.tolist()})
        return self.history[-1]

    @torch.no_grad()
    def evaluate(self):
        self.model.eval()
        x, y = self.validation_data
        logits = self.model(x)
        return {"loss": self.loss_fn(logits, y).item(),
                "accuracy": (logits.argmax(dim=1) == y).float().mean().item(),
                "examples": len(y)}

    def state_dict(self):
        return {
            "model": self.model.state_dict(), "optimizer": self.optimizer.state_dict(),
            "scheduler": self.scheduler.state_dict(), "step": self.step,
            "python_rng": random.getstate(), "torch_rng": torch.get_rng_state(),
            "sampler_rng": self.sampler.get_state(), "permutation": self.permutation,
            "cursor": self.cursor, "epoch": self.epoch, "history": self.history,
        }

    def restore(self, state):
        step = state["step"]
        if type(step) is not int or not 0 <= step <= self.config.steps:
            raise ValueError("Invalid checkpoint step")
        batches = self.config.train_size // self.config.batch_size
        expected_epoch = (step - 1) // batches if step else 0
        expected_cursor = ((step - 1) % batches + 1) * self.config.batch_size if step else 0
        if (state["epoch"], state["cursor"]) != (expected_epoch, expected_cursor):
            raise ValueError("Invalid checkpoint sampler progression")
        if len(state["history"]) != step:
            raise ValueError("Invalid checkpoint metric history")
        permutation = state["permutation"]
        if not torch.equal(permutation.sort().values, torch.arange(self.config.train_size, device="cpu")):
            raise ValueError("Invalid checkpoint permutation")
        self.model.load_state_dict(state["model"], strict=True)
        self.optimizer.load_state_dict(state["optimizer"])
        self.scheduler.load_state_dict(state["scheduler"])
        self.step, self.epoch, self.cursor = step, expected_epoch, expected_cursor
        self.permutation, self.history = permutation, state["history"]
        self.sampler.set_state(state["sampler_rng"])
        random.setstate(state["python_rng"])
        torch.set_rng_state(state["torch_rng"])

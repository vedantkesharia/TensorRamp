"""Explicit completion-only LoRA optimization with recoverable update boundaries."""
import random
import time

import numpy as np
import torch
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training, get_peft_model_state_dict, set_peft_model_state_dict
from torch.optim import AdamW
from .llm_data import collate
from .llm_contract import validate_llm_manifest


def seed_all(seed, device):
    random.seed(seed)
    np.random.seed(seed)
    torch.random.default_generator.manual_seed(seed)
    if device == "cuda":
        torch.cuda.manual_seed_all(seed)


def rng_state(device):
    name, keys, pos, has_gauss, cached = np.random.get_state()
    return {"python": random.getstate(), "numpy": (name, keys.tolist(), pos, has_gauss, cached),
            "torch": torch.get_rng_state(), "cuda": torch.cuda.get_rng_state_all() if device == "cuda" else []}


def restore_rng(state, device):
    random.setstate(state["python"])
    name, keys, pos, has_gauss, cached = state["numpy"]
    np.random.set_state((name, np.asarray(keys, dtype=np.uint32), pos, has_gauss, cached))
    torch.set_rng_state(state["torch"])
    if device == "cuda":
        torch.cuda.set_rng_state_all(state["cuda"])


class LLMTrainer:
    def __init__(self, model, tokenizer, prepared, manifest):
        self.config, self.checkpoint_config = validate_llm_manifest(manifest)
        self.manifest, self.tokenizer, self.prepared = manifest, tokenizer, prepared
        if prepared.fingerprint != manifest.dataset_fingerprint:
            raise ValueError("Prepared dataset fingerprint mismatch")
        if manifest.training_method == "qlora":
            model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=self.config.gradient_checkpointing)
        seed_all(manifest.seed, self.config.device)
        self.model = get_peft_model(model, LoraConfig(
            r=self.config.rank, lora_alpha=self.config.alpha, lora_dropout=self.config.dropout,
            target_modules=self.config.target_modules, task_type="CAUSAL_LM", bias="none",
            revision=manifest.model_revision,
        ))
        self.model.config.use_cache = False
        if self.config.gradient_checkpointing and manifest.training_method != "qlora":
            self.model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        self.trainable = [p for p in self.model.parameters() if p.requires_grad]
        self.frozen = [p for p in self.model.parameters() if not p.requires_grad]
        if not self.trainable or not self.frozen or any("lora_" not in name for name, p in self.model.named_parameters() if p.requires_grad):
            raise ValueError("Expected only LoRA parameters to be trainable")
        self.frozen_versions = [p._version for p in self.frozen]
        self.initial_adapters = {k: v.detach().cpu().clone() for k, v in self.adapter_state().items()}
        self.optimizer = AdamW(self.trainable, lr=self.config.learning_rate, weight_decay=self.config.weight_decay)
        self.scheduler = torch.optim.lr_scheduler.LambdaLR(self.optimizer, lambda step: max(0.1, 1-step/self.config.steps))
        self.scaler = torch.amp.GradScaler("cuda", enabled=self.config.precision == "fp16")
        self.step = 0
        self.cursor = 0
        self.history = []
        self.baseline = None

    def adapter_state(self):
        return get_peft_model_state_dict(self.model)

    def counts(self):
        trainable, total = self.model.get_nb_trainable_parameters()
        return {"total": total, "trainable": trainable, "frozen": total-trainable,
                "trainable_percent": 100*trainable/total}

    def next_rows(self, cursor, count):
        data = self.prepared.train
        rows = []
        while len(rows) < count:
            epoch, position = divmod(cursor, len(data))
            order = list(range(len(data)))
            random.Random(self.manifest.seed+epoch).shuffle(order)
            take = min(count-len(rows), len(data)-position)
            rows.extend(data[i] for i in order[position:position+take])
            cursor += take
        return rows

    def train_step(self, check_deadline=lambda: None):
        check_deadline()
        if self.step >= self.config.steps:
            raise ValueError("Training already complete")
        self.model.train()
        self.optimizer.zero_grad(set_to_none=True)
        count = self.config.batch_size*self.config.accumulation
        rows = self.next_rows(self.cursor, count)
        targets = sum(sum(v != -100 for v in row["labels"][1:]) for row in rows)
        if not targets:
            raise ValueError("No supervised tokens")
        loss_sum = 0.0
        lr = self.optimizer.param_groups[0]["lr"]
        start = time.perf_counter()
        for offset in range(0, count, self.config.batch_size):
            check_deadline()
            batch = collate(rows[offset:offset+self.config.batch_size], self.tokenizer.pad_token_id, self.config.device)
            supervised = int((batch["labels"][:, 1:] != -100).sum().item())
            dtype = torch.float16 if self.config.precision == "fp16" else torch.bfloat16
            with torch.autocast(device_type=self.config.device, dtype=dtype, enabled=self.config.device == "cuda"):
                loss = self.model(**batch).loss
            if not torch.isfinite(loss):
                raise RuntimeError("Nonfinite training loss")
            self.scaler.scale(loss * (supervised/targets)).backward()
            loss_sum += loss.detach().item()*supervised
        if any(p.grad is not None for p in self.frozen):
            raise RuntimeError("Frozen base parameter received a gradient")
        previous_scale = self.scaler.get_scale()
        self.scaler.step(self.optimizer)
        self.scaler.update()
        if self.scaler.get_scale() < previous_scale:
            raise RuntimeError("FP16 gradient overflow: no successful update")
        self.scheduler.step()
        if self.config.device == "cuda":
            torch.cuda.synchronize()
        self.step += 1
        self.cursor += count
        self.history.append({"step": self.step, "loss": loss_sum/targets, "lr": lr,
                             "input_tokens": sum(len(r["input_ids"]) for r in rows), "supervised_tokens": targets,
                             "ids": [r["id"] for r in rows], "seconds": time.perf_counter()-start})
        return self.history[-1]

    def evidence(self):
        changed = any(not torch.equal(value.detach().cpu(), self.initial_adapters[key]) for key, value in self.adapter_state().items())
        frozen = self.frozen_versions == [p._version for p in self.frozen] and all(p.grad is None for p in self.frozen)
        return {"adapter_changed": changed, "frozen_versions_unchanged": frozen, **self.counts()}

    def state_dict(self):
        return {"step": self.step, "cursor": self.cursor, "optimizer": self.optimizer.state_dict(),
                "scheduler": self.scheduler.state_dict(), "scaler": self.scaler.state_dict(),
                "rng": rng_state(self.config.device), "history": self.history, "baseline": self.baseline}

    def restore(self, state, adapter):
        step = state["step"]
        if type(step) is not int or not 0 < step <= self.config.steps or state["cursor"] != step*self.config.batch_size*self.config.accumulation or len(state["history"]) != step:
            raise ValueError("Invalid optimizer boundary or sampler progress")
        expected = self.adapter_state()
        if adapter.keys() != expected.keys() or any(adapter[k].shape != v.shape for k, v in expected.items()):
            raise ValueError("Incompatible adapter tensors")
        set_peft_model_state_dict(self.model, adapter)
        self.optimizer.load_state_dict(state["optimizer"])
        self.scheduler.load_state_dict(state["scheduler"])
        self.scaler.load_state_dict(state["scaler"])
        self.step, self.cursor, self.history, self.baseline = step, state["cursor"], state["history"], state["baseline"]
        restore_rng(state["rng"], self.config.device)
        # Compare loaded adapter tensors and full optimizer state on CPU so
        # device mapping does not mask a failed restore.
        from .compare import assert_equal
        def cpu(value):
            if isinstance(value, torch.Tensor):
                return value.detach().cpu()
            if isinstance(value, dict):
                return {key: cpu(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return type(value)(cpu(item) for item in value)
            return value
        assert_equal(cpu(self.adapter_state()), adapter)
        assert_equal(cpu(self.optimizer.state_dict()), state["optimizer"])
        assert_equal(self.scheduler.state_dict(), state["scheduler"])
        assert_equal(self.scaler.state_dict(), state["scaler"])
        assert_equal(rng_state(self.config.device), state["rng"])

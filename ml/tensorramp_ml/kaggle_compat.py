"""Offline CPU API smoke test for the pinned Kaggle overlay."""
import tempfile
from pathlib import Path

def check_python(version):
    if tuple(version[:2]) not in ((3, 10), (3, 11), (3, 12), (3, 13)):
        raise RuntimeError("Unsupported Kaggle Python version")

def cpu_smoke():
    import json
    import torch
    from datasets import Dataset
    from tokenizers import Tokenizer, models, pre_tokenizers
    from transformers import PreTrainedTokenizerFast, Qwen2Config, Qwen2ForCausalLM
    from .llm_spec import LLMConfig, FIXTURE, make_llm_manifest
    from .llm_data import prepare_dataset
    from .llm_training import LLMTrainer
    from .llm_checkpoint import save, restore
    from .llm_runtime import runtime_fingerprint
    from .compare import assert_equal

    torch.set_num_threads(1)
    vocab = {v:i for i,v in enumerate(["[PAD]","[UNK]","[EOS]","[SYSTEM]","[USER]","[ASSISTANT]","{","}",'"',":","value","alpha","document"])}
    core = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    core.pre_tokenizer = pre_tokenizers.Whitespace()
    tok = PreTrainedTokenizerFast(tokenizer_object=core, pad_token="[PAD]", unk_token="[UNK]", eos_token="[EOS]", additional_special_tokens=["[SYSTEM]","[USER]","[ASSISTANT]"])
    tok.chat_template = "{% for message in messages %}{{ '[' + message['role'].upper() + '] ' + message['content'] + ' [EOS] ' }}{% endfor %}{% if add_generation_prompt %}[ASSISTANT] {% endif %}"
    cfg = LLMConfig(tokenizer_revision="0"*40, dataset_revision="0"*40, device="cpu", precision="fp32", rank=2, alpha=4, steps=3, accumulation=2, max_sequence_length=128, max_new_tokens=4, train_examples=4, validation_examples=2, test_examples=2, unseen_examples=2, gradient_checkpointing=False)
    schema = json.dumps({"type":"object","properties":{"value":{"type":"string"}},"required":["value"]})
    splits = {}
    for split, count, kind in (("train",8,"email"),("test",3,"email"),("test_unseen",3,"receipt")):
        splits[split] = Dataset.from_list([{"id":f"{split}-{i}","document":f"document {split} {i} alpha","schema":schema,"extraction":'{"value":"alpha"}',"language":"en","doc_type":kind} for i in range(count)])
    data=prepare_dataset(splits,tok,cfg)
    manifest=make_llm_manifest(cfg,data.fingerprint,model=FIXTURE,every_steps=2)
    def model():
        torch.manual_seed(19)
        return Qwen2ForCausalLM(Qwen2Config(vocab_size=len(tok),hidden_size=16,intermediate_size=32,num_hidden_layers=1,num_attention_heads=2,num_key_value_heads=1,max_position_embeddings=128,pad_token_id=tok.pad_token_id,eos_token_id=tok.eos_token_id))
    trainer=LLMTrainer(model(),tok,data,manifest)
    trainer.train_step()
    if not all(trainer.evidence()[k] for k in ("adapter_changed","frozen_versions_unchanged")):
        raise RuntimeError("Adapter update or frozen-base check failed")
    with tempfile.TemporaryDirectory() as directory:
        runtime=runtime_fingerprint("cpu")
        path=save(trainer,Path(directory),runtime)
        restored=LLMTrainer(model(),tok,data,manifest)
        restore(restored,path,runtime,trusted=True)
        assert_equal(trainer.adapter_state(),restored.adapter_state())
        assert_equal(trainer.optimizer.state_dict(),restored.optimizer.state_dict())
        assert_equal(trainer.scheduler.state_dict(),restored.scheduler.state_dict())
        if restored.step != 1 or restored.cursor != 2:
            raise RuntimeError("Checkpoint progression mismatch")
    print("Offline CPU LoRA update and complete checkpoint restore passed")

if __name__ == "__main__":
    import sys
    check_python(sys.version_info)
    cpu_smoke()

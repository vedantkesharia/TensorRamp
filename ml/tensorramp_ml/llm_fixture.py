"""Generated offline Qwen fixtures for tests and bounded local execution."""
import json


def create_fixture(config=None):
    """Return a tiny random Qwen model and deterministic extraction data."""
    import torch
    from datasets import Dataset
    from tokenizers import Tokenizer, models, pre_tokenizers
    from transformers import PreTrainedTokenizerFast, Qwen2Config, Qwen2ForCausalLM

    from .llm_data import prepare_dataset
    from .llm_spec import LLMConfig

    if config is None:
        config = LLMConfig(
            tokenizer_revision="0" * 40, dataset_revision="0" * 40,
            device="cpu", precision="fp32", rank=2, alpha=4, dropout=0.1,
            steps=3, accumulation=2, max_sequence_length=128, max_new_tokens=4,
            train_examples=4, validation_examples=2, test_examples=2,
            unseen_examples=2, gradient_checkpointing=False,
        )
    if (config.device, config.precision) not in (("cpu", "fp32"), ("cuda", "fp16")):
        raise ValueError("Generated Qwen fixture requires CPU FP32 or CUDA FP16")

    torch.set_num_threads(1)
    vocab = {word: index for index, word in enumerate((
        "[PAD]", "[UNK]", "[EOS]", "[SYSTEM]", "[USER]", "[ASSISTANT]",
        "{", "}", '"', ":", "value", "alpha", "beta", "document",
    ))}
    core = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    core.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=core, pad_token="[PAD]", unk_token="[UNK]",
        eos_token="[EOS]",
        additional_special_tokens=["[SYSTEM]", "[USER]", "[ASSISTANT]"],
    )
    tokenizer.chat_template = (
        "{% for message in messages %}{{ '[' + message['role'].upper() + '] ' "
        "+ message['content'] + ' [EOS] ' }}{% endfor %}"
        "{% if add_generation_prompt %}[ASSISTANT] {% endif %}"
    )
    schema = json.dumps({
        "type": "object", "properties": {"value": {"type": "string"}},
        "required": ["value"], "additionalProperties": False,
    })
    raw = {}
    for split, count, doc_type in (
        ("train", 8, "email"), ("test", 3, "email"),
        ("test_unseen", 3, "receipt"),
    ):
        raw[split] = [{
            "id": f"{split}-{index}",
            "document": f"document {split} {index} alpha",
            "schema": schema, "extraction": '{"value":"alpha"}',
            "language": "en", "doc_type": doc_type,
        } for index in range(count)]
    prepared = prepare_dataset(
        {name: Dataset.from_list(rows) for name, rows in raw.items()},
        tokenizer, config,
    )

    def model_factory():
        torch.manual_seed(19)
        model = Qwen2ForCausalLM(Qwen2Config(
            vocab_size=len(tokenizer), hidden_size=16, intermediate_size=32,
            num_hidden_layers=1, num_attention_heads=2, num_key_value_heads=1,
            max_position_embeddings=128, pad_token_id=tokenizer.pad_token_id,
            eos_token_id=tokenizer.eos_token_id,
        ))
        # Created on the CPU in both cases, so the initial weights are the same before conversion.
        return model.to(device="cuda", dtype=torch.float16) if config.device == "cuda" else model

    return tokenizer, raw, prepared, model_factory

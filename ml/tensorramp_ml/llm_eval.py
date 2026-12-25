"""Strict JSON extraction metrics and fixed greedy generation."""
import time
from jsonschema import Draft202012Validator
from .llm_data import strict_json
from .spec import canonical_json


def score_prediction(text, expected, schema):
    try:
        prediction = strict_json(text)
        valid = True
    except (ValueError, TypeError):
        prediction = None
        valid = False
    obj = isinstance(prediction, dict)
    actual = prediction if obj else {}
    exact = obj and canonical_json(actual) == canonical_json(expected)
    missing = sum(key not in actual for key in expected)
    incorrect = sum(key in actual and canonical_json(actual[key]) != canonical_json(value) for key, value in expected.items())
    return {"valid_json": valid, "schema_compliant": obj and Draft202012Validator(schema).is_valid(actual),
            "exact_match": exact, "expected_fields": len(expected), "missing_fields": missing,
            "incorrect_fields": incorrect, "extra_fields": len(actual.keys()-expected.keys())}


def aggregate(rows):
    if not rows:
        raise ValueError("Empty evaluation")
    count = len(rows)
    fields = sum(r["expected_fields"] for r in rows)
    missing = sum(r["missing_fields"] for r in rows)
    incorrect = sum(r["incorrect_fields"] for r in rows)
    return {"examples": count, "valid_json_rate": sum(r["valid_json"] for r in rows)/count,
            "schema_compliance_rate": sum(r["schema_compliant"] for r in rows)/count,
            "normalized_exact_match": sum(r["exact_match"] for r in rows)/count,
            "field_accuracy": (fields-missing-incorrect)/fields if fields else None,
            "missing_field_rate": missing/fields if fields else None,
            "incorrect_field_rate": incorrect/fields if fields else None,
            "extra_fields": sum(r["extra_fields"] for r in rows),
            "input_tokens": sum(r["input_tokens"] for r in rows),
            "output_tokens": sum(r["output_tokens"] for r in rows),
            "mean_generation_seconds": sum(r["generation_seconds"] for r in rows)/count}


def evaluate(model, tokenizer, rows, config, check_deadline=lambda: None):
    import torch
    from transformers import GenerationConfig
    model.eval()
    evidence = []
    for row in rows:
        check_deadline()
        ids = torch.tensor([row["prompt_ids"]], dtype=torch.long, device=config.device)
        generation = GenerationConfig(do_sample=False, max_new_tokens=config.max_new_tokens,
                                      pad_token_id=tokenizer.pad_token_id, eos_token_id=tokenizer.eos_token_id,
                                      use_cache=True)
        if config.device == "cuda":
            torch.cuda.synchronize()
        started = time.perf_counter()
        with torch.inference_mode():
            output = model.generate(input_ids=ids, attention_mask=torch.ones_like(ids), generation_config=generation)
        if config.device == "cuda":
            torch.cuda.synchronize()
        seconds = time.perf_counter()-started
        generated = output[0, ids.shape[1]:].tolist()
        text = tokenizer.decode(generated, skip_special_tokens=True)
        evidence.append({"id": row["id"], "prediction": text, **score_prediction(text, row["expected"], row["schema"]),
                         "input_tokens": ids.shape[1], "output_tokens": len(generated), "generation_seconds": seconds})
    return {"summary": aggregate(evidence), "examples": evidence}

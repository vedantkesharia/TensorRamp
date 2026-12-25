"""Deterministic split audit, chat formatting and completion-only SFT data."""
import json
import math
import random
import unicodedata
from dataclasses import dataclass

from jsonschema import Draft202012Validator
from .spec import digest

SPLITS = ("train", "test", "test_unseen")
SYSTEM = "Extract only information supported by the document. Return exactly one JSON object conforming to the supplied JSON Schema; no markdown or commentary."


def strict_json(text):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Nonfinite JSON number")
        return number

    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid_constant, parse_float=finite_float)


def document_hash(document):
    return digest(" ".join(unicodedata.normalize("NFKC", document).casefold().split()))


def parse_row(row):
    if not all(isinstance(row.get(key), str) and row[key].strip() for key in ("id", "document", "schema", "extraction", "language", "doc_type")):
        raise ValueError("Invalid extraction row")
    schema, expected = strict_json(row["schema"]), strict_json(row["extraction"])
    if not isinstance(schema, dict) or not isinstance(expected, dict):
        raise ValueError("Expected object schema and extraction")
    Draft202012Validator.check_schema(schema)
    # Reject external or local references: no schema resolution can initiate I/O.
    def check_refs(value):
        if isinstance(value, dict):
            for key, nested in value.items():
                if key in ("$ref", "$dynamicRef", "$recursiveRef"):
                    raise ValueError("Schema references are unsupported")
                check_refs(nested)
        elif isinstance(value, list):
            for element in value:
                check_refs(element)
    check_refs(schema)
    Draft202012Validator(schema).validate(expected)
    return {**{key: row[key] for key in ("id", "document", "language", "doc_type")}, "schema": schema, "expected": expected}


def messages(row):
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": "JSON Schema:\n" + json.dumps(row["schema"], sort_keys=True, ensure_ascii=False) + "\nDocument:\n" + row["document"]}]


def tokenize_row(tokenizer, row, config):
    prompt = tokenizer.apply_chat_template(messages(row), tokenize=True, add_generation_prompt=True)
    target = json.dumps(row["expected"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    complete = tokenizer.apply_chat_template(messages(row) + [{"role": "assistant", "content": target}], tokenize=True, add_generation_prompt=False)
    if not isinstance(prompt, list) or not isinstance(complete, list) or complete[:len(prompt)] != prompt or len(complete) <= len(prompt):
        raise ValueError("Chat template does not preserve exact prompt prefix")
    if len(complete) > config.max_sequence_length or len(prompt) + config.max_new_tokens > config.max_sequence_length:
        return None  # no silent truncation of target or input
    return {"id": row["id"], "input_ids": complete, "attention_mask": [1]*len(complete),
            "labels": [-100]*len(prompt) + complete[len(prompt):], "prompt_ids": prompt,
            "expected": row["expected"], "schema": row["schema"]}


@dataclass
class Prepared:
    train: list
    validation: list
    test: list
    unseen: list
    selection: dict
    fingerprint: str


def prepare_dataset(splits, tokenizer, config):
    if not all(split in splits for split in SPLITS):
        raise ValueError("Missing official split")
    seen_ids, seen_docs, seen_types = set(), {}, {}
    rows = {}
    audit = {}
    for split in SPLITS:
        rows[split] = []
        duplicates = []
        for raw in splits[split]:
            row = parse_row(raw)
            if row["id"] in seen_ids:
                raise ValueError("Duplicate dataset identifier")
            seen_ids.add(row["id"])
            key = document_hash(row["document"])
            previous = seen_docs.get(key)
            if previous is not None and previous != split:
                raise ValueError("Duplicate document across official splits")
            if previous == split:
                duplicates.append(row["id"])
                continue
            seen_docs[key] = split
            seen_types.setdefault(split, set()).add(row["doc_type"])
            rows[split].append(row)
        audit[split] = {"unique_documents": len(rows[split]), "within_split_duplicates": sorted(duplicates),
                        "content_sha256": digest(sorted(rows[split], key=lambda row: row["id"]))}
    if seen_types["train"] & seen_types["test_unseen"]:
        raise ValueError("Unseen split overlaps training document types")
    selected = {}
    exclusions = {}
    for split in SPLITS:
        candidates = sorted((r for r in rows[split] if r["language"] == "en"), key=lambda r: r["id"])
        random.Random(config.sampling_seed).shuffle(candidates)
        limit = (config.train_examples + config.validation_examples if split == "train"
                 else config.test_examples if split == "test" else config.unseen_examples)
        accepted, too_long = [], []
        for row in candidates:
            tokenized = tokenize_row(tokenizer, row, config)
            if tokenized is None:
                too_long.append(row["id"])
                continue
            accepted.append(tokenized)
            if len(accepted) == limit:
                break
        if len(accepted) != limit:
            raise ValueError(f"Insufficient eligible examples in {split}")
        selected[split] = accepted
        exclusions[split] = too_long
    partitions = {"train": selected["train"][:config.train_examples],
                  "validation": selected["train"][config.train_examples:],
                  "test": selected["test"], "unseen": selected["test_unseen"]}
    selection = {"audit": audit, "excluded_length": exclusions,
                 "ids": {name: [r["id"] for r in part] for name, part in partitions.items()},
                 "tokenized_sha256": {name: digest(part) for name, part in partitions.items()}}
    return Prepared(**partitions, selection=selection, fingerprint=digest(selection))


def collate(rows, pad_id, device):
    import torch
    width = max(len(row["input_ids"]) for row in rows)
    return {key: torch.tensor([row[key] + [padding]*(width-len(row[key])) for row in rows], dtype=torch.long, device=device)
            for key, padding in (("input_ids", pad_id), ("attention_mask", 0), ("labels", -100))}

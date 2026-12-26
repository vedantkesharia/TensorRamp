"""Export a verified LoRA checkpoint's two serving files. Never deserializes state.pt."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
from typing import Dict, Literal

from pydantic import Field

from .artifacts import SHA, Contract, write_json
from .inference_spec import ADAPTER_FILES
from .llm_artifacts import safe_path, validate_checkpoint, validate_llm_bundle
from .llm_spec import QWEN, QWEN_REVISION

MANIFEST = "adapter-manifest.json"
STEP, RANK, ALPHA, LAYERS = 8, 8, 16, 24
SHAPES = {"q_proj.lora_A": [RANK, 896], "q_proj.lora_B": [896, RANK],
          "v_proj.lora_A": [RANK, 896], "v_proj.lora_B": [128, RANK]}


class ExportedFile(Contract):
    sha256: str = Field(pattern=SHA)
    size: int = Field(gt=0)


class AdapterManifest(Contract):
    schema_version: Literal["1"]
    base_model: Literal[QWEN]
    base_model_revision: Literal[QWEN_REVISION]
    source_step: Literal[STEP]
    source_manifest_sha256: str = Field(pattern=SHA)
    source_checkpoint_sha256: str = Field(pattern=SHA)
    files: Dict[str, ExportedFile]


def check_config(data):
    config = json.loads(data)
    expected = {"peft_type": "LORA", "task_type": "CAUSAL_LM", "base_model_name_or_path": QWEN,
                "revision": QWEN_REVISION, "r": RANK, "lora_alpha": ALPHA, "bias": "none", "lora_bias": False,
                "use_dora": False, "use_rslora": False, "fan_in_fan_out": False, "modules_to_save": None}
    wrong = sorted(key for key, value in expected.items() if key not in config or config[key] != value)
    if sorted(config.get("target_modules") or []) != ["q_proj", "v_proj"]:
        wrong.append("target_modules")
    wrong += [key for key in ("rank_pattern", "alpha_pattern", "layers_to_transform", "layer_replication",
                              "exclude_modules", "trainable_token_indices") if config.get(key)]
    if wrong:
        raise ValueError(f"Unsupported adapter configuration: {', '.join(wrong)}")


def check_tensors(data):
    """Read only the safetensors header and raw bytes; no Torch and no pickle."""
    length = struct.unpack("<Q", data[:8])[0] if len(data) > 8 else 0
    if not 0 < length <= min(len(data) - 8, 1024 * 1024):
        raise ValueError("Invalid safetensors header")
    header, body = json.loads(data[8:8 + length]), data[8 + length:]
    header.pop("__metadata__", None)
    expected = {f"base_model.model.model.layers.{layer}.self_attn.{name}.weight": shape
                for layer in range(LAYERS) for name, shape in SHAPES.items()}
    if set(header) != set(expected):
        raise ValueError("Unexpected adapter tensor names")
    end = 0
    for name, item in sorted(header.items(), key=lambda pair: pair[1]["data_offsets"]):
        start, stop = item["data_offsets"]
        rows, columns = expected[name]
        if (item["dtype"], item["shape"]) != ("F32", expected[name]) or start != end or stop - start != 4 * rows * columns:
            raise ValueError("Unexpected adapter tensor type, shape or offset")
        if not any(body[start:stop]):
            raise ValueError("Adapter contains an all-zero tensor and may have no effect")
        end = stop
    if end != len(body):
        raise ValueError("Unexpected bytes after adapter tensors")


def export_adapter(bundle, output):
    """Copy the two serving files from a completed, fully validated LoRA result bundle."""
    if output.exists():
        raise FileExistsError(output)
    manifest, result = validate_llm_bundle(bundle)
    if (manifest.training_method != "lora" or manifest.model_reference != QWEN
            or (result.status, result.starting_step, result.final_step) != ("completed", 0, STEP)):
        raise ValueError("Expected the completed uninterrupted LoRA run")
    source = bundle / "checkpoints" / f"step-{STEP:06d}"
    metadata = validate_checkpoint(source, manifest, result.hardware)
    recorded = {item.path: item for item in metadata.artifacts}
    data = {name: safe_path(source, name).read_bytes() for name in ADAPTER_FILES}
    for name, content in data.items():
        if hashlib.sha256(content).hexdigest() != recorded[name].sha256:
            raise ValueError("Adapter changed during export")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".adapter-", dir=output.parent))
    try:
        for name, content in data.items():
            (staging / name).write_bytes(content)
        write_json(staging / MANIFEST, AdapterManifest(
            schema_version="1", base_model=QWEN, base_model_revision=QWEN_REVISION, source_step=STEP,
            source_manifest_sha256=metadata.manifest_sha256,
            source_checkpoint_sha256=hashlib.sha256((source / "checkpoint.json").read_bytes()).hexdigest(),
            files={name: ExportedFile(sha256=recorded[name].sha256, size=recorded[name].size)
                   for name in ADAPTER_FILES}).model_dump(mode="json"))
        verify_adapter(staging)
        staging.rename(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return verify_adapter(output)


def verify_adapter(root):
    """Check an exported folder; returns the file hashes used in provenance."""
    if root.is_symlink() or not root.is_dir() or any(path.is_symlink() or not path.is_file() for path in root.iterdir()):
        raise ValueError("Expected a folder of regular files")
    if {path.name for path in root.iterdir()} != {*ADAPTER_FILES, MANIFEST}:
        raise ValueError("Unexpected or missing adapter files")
    manifest = AdapterManifest.model_validate_json((root / MANIFEST).read_bytes())
    if set(manifest.files) != set(ADAPTER_FILES):
        raise ValueError("Adapter manifest does not list exactly the serving files")
    data = {name: (root / name).read_bytes() for name in ADAPTER_FILES}
    for name, content in data.items():
        if (len(content), hashlib.sha256(content).hexdigest()) != (manifest.files[name].size, manifest.files[name].sha256):
            raise ValueError("Adapter integrity mismatch")
    check_config(data["adapter_config.json"])
    check_tensors(data["adapter_model.safetensors"])
    return {name: manifest.files[name].sha256 for name in ADAPTER_FILES}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["export", "verify"])
    parser.add_argument("path", type=Path, help="result bundle to export, or exported folder to verify")
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.command == "export") != (args.output is not None):
        parser.error("export needs an output folder; verify does not take one")
    print(json.dumps(export_adapter(args.path, args.output) if args.command == "export" else verify_adapter(args.path)))

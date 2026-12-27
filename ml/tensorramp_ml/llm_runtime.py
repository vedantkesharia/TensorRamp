"""Explicit CUDA admission and pinned public asset loading."""
import importlib.metadata
import os
import platform
import shutil
import subprocess

from .llm_spec import DATASET, DATASET_REVISION, QWEN, QWEN_REVISION, SMOL, SMOL_REVISION

from .llm_dependencies import runtime_pins

QLORA_BACKEND_VERSION = "0.50.0"
QLORA_CONFIG = {
    "load_in_4bit": True,
    "bnb_4bit_quant_type": "nf4",
    "bnb_4bit_use_double_quant": True,
}


def runtime_fingerprint(device):
    import torch
    result = {"python": platform.python_version(), "os": platform.system(),
              "machine": platform.machine(), "torch": str(torch.__version__),
              "cuda": torch.version.cuda, "device": device,
              "libraries": {name: importlib.metadata.version(name) for name in runtime_pins()}}
    if device == "cuda":
        execution_environment = os.environ.get("TENSORRAMP_EXECUTION_ENVIRONMENT", "unspecified")
        if execution_environment not in ("kaggle", "colab", "managed-container", "unspecified"):
            raise ValueError("Unsupported execution environment")
        result["execution_environment"] = execution_environment
        result["visible_gpu_count"] = torch.cuda.device_count()
        props = torch.cuda.get_device_properties(0)
        assigned = subprocess.run(["nvidia-smi", "--query-gpu=name,uuid", "--format=csv,noheader"],
                                  check=True, capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        assigned_rows = [line.split(",", 1) for line in assigned]
        assigned_uuids = [parts[1].strip() for parts in assigned_rows if len(parts) == 2]
        selected_uuid = getattr(props, "uuid", None)
        if selected_uuid is not None:
            selected_uuid = str(selected_uuid)
        if selected_uuid not in assigned_uuids:
            visible = os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",")
            visible = visible[0].strip() if len(visible) == 1 else ""
            if visible in assigned_uuids:
                selected_uuid = visible
            elif visible.isdigit() and int(visible) < len(assigned_uuids):
                selected_uuid = assigned_uuids[int(visible)]
            elif len(assigned_uuids) == 1:
                selected_uuid = assigned_uuids[0]
            else:
                raise RuntimeError("Cannot verify the selected GPU UUID against assigned devices")
        result.update(assigned_gpu_count=len(assigned_rows),
                      assigned_gpu_models=[parts[0].strip() for parts in assigned_rows if len(parts) == 2],
                      assigned_gpu_uuids=assigned_uuids, selected_gpu_uuid=selected_uuid,
                      selected_device_index=0, device_assignment={"device": "cuda:0", "device_map": {"": 0}},
                      cuda_available=True, gpu=props.name, capability=list(torch.cuda.get_device_capability(0)),
                      vram_bytes=props.total_memory, cudnn=torch.backends.cudnn.version(),
                      driver=subprocess.run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                                            check=True, capture_output=True, text=True, timeout=10).stdout.strip())
        try:
            result["bitsandbytes"] = importlib.metadata.version("bitsandbytes")
        except importlib.metadata.PackageNotFoundError:
            result["bitsandbytes"] = None
    return result


def validate_cuda_admission(manifest, report, *, estimated_memory_bytes, smoke_test,
                            checkpoint_schema_version="2"):
    """Validate measured CUDA capability evidence before a managed LLM launch."""
    from packaging.version import Version
    from .llm_spec import validate_llm_manifest

    config, _ = validate_llm_manifest(manifest)
    if config.device != "cuda" or manifest.training_method not in ("lora", "qlora"):
        raise ValueError("Managed CUDA admission requires a pinned CUDA LoRA manifest")
    if not isinstance(report, dict) or report.get("cuda_available") is not True:
        raise RuntimeError("CUDA availability was not verified")
    if type(report.get("visible_gpu_count")) is not int or report["visible_gpu_count"] != 1:
        raise RuntimeError("Managed LLM execution requires exactly one visible CUDA device")
    assigned_uuids = report.get("assigned_gpu_uuids")
    selected_uuid = report.get("selected_gpu_uuid")
    if (not isinstance(assigned_uuids, list) or not assigned_uuids
            or len(assigned_uuids) != len(set(assigned_uuids))
            or type(report.get("assigned_gpu_count")) is not int
            or report["assigned_gpu_count"] != len(assigned_uuids)
            or not isinstance(selected_uuid, str) or selected_uuid not in assigned_uuids):
        raise RuntimeError("Selected GPU identity is not bound to assigned hardware")
    if type(report.get("selected_device_index")) is not int or report["selected_device_index"] != 0:
        raise RuntimeError("Managed LLM workload must be assigned only to CUDA device zero")
    if report.get("device_assignment") != {
            "device": "cuda:0", "device_map": {"": 0}}:
        raise RuntimeError("Managed LLM workload must be assigned only to CUDA device zero")
    if any(not isinstance(report.get(key), str) or not report[key] for key in ("torch", "cuda", "driver")):
        raise RuntimeError("CUDA runtime and driver compatibility are unverified")
    if Version(report["torch"].split("+")[0]) < Version("2.6"):
        raise RuntimeError("PyTorch >=2.6 is required for restricted checkpoint loading")
    libraries = report.get("libraries")
    if not isinstance(libraries, dict) or any(
            libraries.get(name) != version for name, version in runtime_pins().items()):
        raise RuntimeError("Pinned LLM runtime dependencies do not match")
    if manifest.training_method == "qlora" and report.get("bitsandbytes") != QLORA_BACKEND_VERSION:
        raise RuntimeError("QLoRA requires the pinned bitsandbytes backend")
    if not report.get(config.precision + "_supported", False):
        raise RuntimeError("Requested precision is unsupported by the selected GPU")
    free = report.get("free_vram_bytes")
    if type(free) is not int or free < 8 * 1024**3:
        raise RuntimeError("Managed CUDA admission requires at least 8 GiB free VRAM")
    if type(estimated_memory_bytes) is not int or not 0 < estimated_memory_bytes <= free:
        raise RuntimeError("Estimated workload memory exceeds verified free VRAM")
    if checkpoint_schema_version != "2":
        raise RuntimeError("Managed CUDA checkpoint format is unsupported")
    if not isinstance(smoke_test, dict) or smoke_test.get("status") != "passed":
        raise RuntimeError("A successful measured CUDA smoke test is required")
    if (smoke_test.get("gpu_uuid") != selected_uuid
            or smoke_test.get("model_revision") != manifest.model_revision
            or smoke_test.get("used_device_indices") != [0]
            or smoke_test.get("checkpoint_schema_version") != checkpoint_schema_version):
        raise RuntimeError("CUDA smoke-test evidence does not match the admitted workload")
    smoke_runtime = smoke_test.get("runtime")
    runtime_keys = ("torch", "cuda", "driver", "libraries", "bitsandbytes")
    if (not isinstance(smoke_runtime, dict)
            or any(smoke_runtime.get(key) != report.get(key) for key in runtime_keys)):
        raise RuntimeError("CUDA smoke-test runtime differs from the admitted runtime")
    peak = smoke_test.get("peak_allocated_bytes")
    if type(peak) is not int or not 0 < peak <= free:
        raise RuntimeError("CUDA smoke-test memory evidence is invalid")
    if manifest.training_method == "qlora":
        expected_config = {**QLORA_CONFIG, "bnb_4bit_compute_dtype": config.precision}
        if smoke_test.get("quantization_config") != expected_config:
            raise RuntimeError("Measured smoke test did not use the requested 4-bit NF4 configuration")
    elif smoke_test.get("quantization_config") is not None:
        raise RuntimeError("LoRA smoke test unexpectedly used a quantization backend")
    return {
        "device": "cuda:0",
        "gpu_uuid": selected_uuid,
        "visible_gpu_count": 1,
        "estimated_memory_bytes": estimated_memory_bytes,
        "smoke_peak_allocated_bytes": peak,
        "checkpoint_schema_version": checkpoint_schema_version,
    }


def preflight(config=None, method="lora"):
    import torch
    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise RuntimeError("Pilot requires exactly one assigned CUDA GPU")
    from packaging.version import Version
    if Version(torch.__version__.split("+")[0]) < Version("2.6"):
        raise RuntimeError("PyTorch >=2.6 required for restricted checkpoint loading")
    fingerprint = runtime_fingerprint("cuda")
    free, total = torch.cuda.mem_get_info(0)
    major, minor = torch.cuda.get_device_capability(0)
    report = {**fingerprint, "free_vram_bytes": free, "total_vram_bytes": total,
              "bf16_supported": torch.cuda.is_bf16_supported(including_emulation=False),
              "fp16_supported": major >= 7, "disk_free_bytes": shutil.disk_usage(".").free}
    command = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.free",
                              "--format=csv,noheader"], check=True, capture_output=True, text=True, timeout=10)
    report["nvidia_smi"] = command.stdout.strip()
    if any(fingerprint["libraries"][name] != version for name, version in runtime_pins().items()):
        raise RuntimeError("Pinned library versions mismatch")
    if config is not None:
        if config.device != "cuda" or free < 8 * 1024**3 or report["disk_free_bytes"] < 4 * 1024**3:
            raise RuntimeError("Pilot admission requires CUDA, 8 GiB free VRAM and 4 GiB free disk")
        if not report[config.precision + "_supported"]:
            raise RuntimeError("Requested precision is unsupported")
        if method == "qlora":
            if major < 7 or fingerprint["bitsandbytes"] != QLORA_BACKEND_VERSION:
                raise RuntimeError(f"QLoRA requires a compatible GPU and separately approved bitsandbytes {QLORA_BACKEND_VERSION}")
            import bitsandbytes  # verify actual import after hardware admission
    return report


def check_public_access(approved):
    if approved is not True:
        raise PermissionError("Explicit pilot approval is required before public assets can be downloaded")
    # The approved notebook is interactive and uses only public repositories.
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def download_data(config, model, *, approved=False):
    check_public_access(approved)
    preflight(config)
    from datasets import load_dataset
    from transformers import AutoTokenizer
    revisions = {QWEN: QWEN_REVISION, SMOL: SMOL_REVISION}
    if revisions.get(model) != config.tokenizer_revision or config.dataset_revision != DATASET_REVISION:
        raise ValueError("Unapproved public revision")
    tokenizer = AutoTokenizer.from_pretrained(model, revision=config.tokenizer_revision, trust_remote_code=False, token=False)
    if tokenizer.pad_token_id is None or tokenizer.eos_token_id is None:
        raise ValueError("Pinned tokenizer must provide pad and EOS IDs")
    files = {split: f"hf://datasets/{DATASET}@{DATASET_REVISION}/{split}.parquet" for split in ("train", "test", "test_unseen")}
    splits = load_dataset("parquet", data_files=files, token=False)
    return tokenizer, splits


def load_base(manifest, config, *, approved=False):
    check_public_access(approved)
    preflight(config, manifest.training_method)
    import torch
    from transformers import AutoModelForCausalLM, BitsAndBytesConfig
    dtype = torch.float16 if config.precision == "fp16" else torch.bfloat16
    kwargs = dict(revision=manifest.model_revision, trust_remote_code=False,
                  token=False, use_safetensors=True, torch_dtype=dtype, device_map={"": 0})
    if manifest.training_method == "qlora":
        kwargs["quantization_config"] = BitsAndBytesConfig(**QLORA_CONFIG, bnb_4bit_compute_dtype=dtype)
    return AutoModelForCausalLM.from_pretrained(manifest.model_reference, **kwargs)

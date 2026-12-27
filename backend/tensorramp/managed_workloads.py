"""Fail-closed workload admission for the existing local worker path."""
from tensorramp.domain import Manifest
from tensorramp_ml.llm_contract import is_generated_cuda, validate_llm_manifest
from tensorramp_ml.llm_spec import FIXTURE, QWEN, SMOL
from tensorramp_ml.spec import validate_manifest

CPU_RUNTIME, GPU_RUNTIME = "resource-cpu", "nvidia-container"
# Every runtime name a job or group can ask for. Any other name is unsupported and refused, never replaced.
RUNTIME_CLASSES = {
    "macos-sandbox": "native CPU",
    "linux-container": "isolated CPU container",
    CPU_RUNTIME: "isolated CPU container",
    "simulated-gpu": "simulated GPU",
    GPU_RUNTIME: "physical NVIDIA CUDA device",
}


def reserved_runtime(manifest: Manifest):
    """The only runtime that may execute a manifest with its own resource request."""
    return GPU_RUNTIME if manifest.resources is not None and manifest.resources.gpu_count else CPU_RUNTIME


def is_llm_manifest(manifest: Manifest):
    """Recognize versioned LLM contracts without reclassifying legacy generic jobs."""
    config = manifest.training_config
    return (
        manifest.model_reference in (FIXTURE, QWEN, SMOL)
        or {"tokenizer_revision", "dataset_revision", "prompt_version"}.issubset(config)
    )


def classify(manifest: Manifest, runtime_name=None):
    """Return a workload kind only when an existing local runtime can execute it."""
    if manifest.training_method == "full":
        validate_manifest(manifest)
        return "cpu"

    if not is_llm_manifest(manifest):
        return "legacy"

    config, _ = validate_llm_manifest(manifest)
    if manifest.training_method == "qlora":
        if config.device != "cuda":
            raise ValueError("QLoRA requires CUDA; ordinary LoRA substitution is forbidden")
        raise RuntimeError("No verified managed CUDA/QLoRA runtime is enabled")
    if is_generated_cuda(manifest):
        request = manifest.resources
        if runtime_name != GPU_RUNTIME:
            raise RuntimeError("Managed CUDA execution is disabled")
        if (request is None or request.gpu_count != 1 or request.precisions != [config.precision]
                or request.gpu_vendor != "nvidia" or request.ram_bytes <= 0 or request.workload_type != "training"):
            raise ValueError("The generated CUDA workload requires one exclusive NVIDIA GPU")
        return "llm-fixture"
    if manifest.model_reference == FIXTURE:
        if config.device != "cpu" or config.precision != "fp32":
            raise ValueError("Generated Qwen fixture requires CPU FP32")
        if manifest.resources is not None:
            request = manifest.resources
            if runtime_name != "resource-cpu":
                raise RuntimeError("Resource-backed LLM fixtures require the trusted local CPU runtime")
            if (request.gpu_count or request.min_vram_bytes or request.precisions
                    or request.gpu_vendor or request.gpu_model or request.ram_bytes <= 0
                    or request.workload_type != "training"):
                raise ValueError("Generated Qwen fixture requires a positive-memory CPU training request")
            return "llm-fixture"
        if runtime_name not in (None, "macos-sandbox"):
            raise RuntimeError("Generated Qwen fixture requires the isolated macOS CPU runtime")
        return "llm-fixture"
    if manifest.resources is not None:
        raise RuntimeError("Resource-backed pretrained LLM execution is disabled")
    if config.device == "cuda":
        raise RuntimeError("Managed CUDA execution is disabled")
    raise ValueError("Unsupported managed LLM workload")

"""The LLM contract for managed runs: everything in llm_spec, plus the generated model on CUDA with FP16 LoRA.

llm_spec.py and llm_artifacts.py are part of recorded experiment packages, so their bytes must not change. This module
therefore checks the extra case itself and hands the rest to them. Use it instead of them wherever a run is managed.
"""
from types import FunctionType

from tensorramp.domain import Manifest
from . import llm_artifacts, llm_spec
from .llm_spec import FIXTURE, LLMConfig


def _on_cpu(manifest):
    """The same generated workload as the CPU contract describes it. Only device and precision differ."""
    value = manifest.model_dump(mode="json")
    value["training_config"].update(device="cpu", precision="fp32")
    value["environment"] = {"device": "cpu", "precision": "fp32"}
    value["required_capabilities"] = ["cpu"]
    return Manifest.model_validate(value)


def is_generated_cuda(manifest):
    return manifest.model_reference == FIXTURE and manifest.training_config.get("device") == "cuda"


def validate_llm_manifest(manifest):
    if not is_generated_cuda(manifest):
        return llm_spec.validate_llm_manifest(manifest)
    config = LLMConfig.model_validate(manifest.training_config)
    if (config.precision != "fp16" or manifest.training_method != "lora" or manifest.required_capabilities != ["cuda"]
            or manifest.environment != {"device": "cuda", "precision": "fp16"}):
        raise ValueError("The generated CUDA workload is FP16 LoRA only")
    _, checkpoint = llm_spec.validate_llm_manifest(_on_cpu(manifest))
    return config, checkpoint


def make_generated_cuda_manifest(cpu_manifest, *, cpu_millicores, ram_bytes, vram_bytes):
    """The generated CPU workload with the same data, seed and settings, for one exclusive NVIDIA GPU."""
    value = cpu_manifest.model_dump(mode="json")
    value["training_config"].update(device="cuda", precision="fp16")
    value["environment"] = {"device": "cuda", "precision": "fp16"}
    value["required_capabilities"] = ["cuda"]
    value["resources"] = {"cpu_millicores": cpu_millicores, "ram_bytes": ram_bytes, "gpu_count": 1,
                          "min_vram_bytes": vram_bytes, "precisions": ["fp16"], "gpu_vendor": "nvidia"}
    manifest = Manifest.model_validate(value)
    validate_llm_manifest(manifest)
    return manifest


# The unchanged validators, looking up the manifest check here. Nothing in llm_artifacts itself is replaced.
_names = {**vars(llm_artifacts), "validate_llm_manifest": validate_llm_manifest}


def _bound(function):
    return FunctionType(function.__code__, _names, function.__name__, function.__defaults__, function.__closure__)


validate_checkpoint = _names["validate_checkpoint"] = _bound(llm_artifacts.validate_checkpoint)
validate_llm_bundle = _bound(llm_artifacts.validate_llm_bundle)

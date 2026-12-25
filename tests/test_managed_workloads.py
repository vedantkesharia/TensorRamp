import pytest

from tensorramp.domain import Manifest
from tensorramp.managed_workloads import classify, is_llm_manifest
from tensorramp_ml.llm_runtime import QLORA_CONFIG, QLORA_BACKEND_VERSION, validate_cuda_admission
from tensorramp_ml.llm_spec import LLMConfig, QWEN, QWEN_REVISION, make_llm_manifest
from tensorramp_ml.llm_dependencies import PINS


def _request(method="qlora"):
    config = LLMConfig()
    return make_llm_manifest(config, "a" * 64, model=QWEN, method=method)


def _capabilities(method="qlora"):
    gpu_uuid = "GPU-12345678"
    report = {
        "cuda_available": True,
        "visible_gpu_count": 1,
        "assigned_gpu_count": 2,
        "assigned_gpu_uuids": [gpu_uuid, "GPU-87654321"],
        "selected_gpu_uuid": gpu_uuid,
        "selected_device_index": 0,
        "device_assignment": {"device": "cuda:0", "device_map": {"": 0}},
        "torch": "2.6.0",
        "cuda": "12.4",
        "driver": "550.54",
        "libraries": dict(PINS),
        "bitsandbytes": QLORA_BACKEND_VERSION,
        "fp16_supported": True,
        "bf16_supported": True,
        "free_vram_bytes": 10 * 1024**3,
    }
    quantization = {**QLORA_CONFIG, "bnb_4bit_compute_dtype": "fp16"} if method == "qlora" else None
    smoke = {
        "status": "passed",
        "gpu_uuid": gpu_uuid,
        "model_revision": QWEN_REVISION,
        "used_device_indices": [0],
        "peak_allocated_bytes": 6 * 1024**3,
        "checkpoint_schema_version": "2",
        "quantization_config": quantization,
        "runtime": {
            "torch": report["torch"],
            "cuda": report["cuda"],
            "driver": report["driver"],
            "libraries": dict(report["libraries"]),
            "bitsandbytes": report["bitsandbytes"],
        },
    }
    return report, smoke


def test_managed_cuda_admission_requires_single_assigned_device_and_matching_qlora_smoke():
    manifest = _request()
    report, smoke = _capabilities()
    result = validate_cuda_admission(
        manifest, report, estimated_memory_bytes=7 * 1024**3, smoke_test=smoke,
    )
    assert result == {
        "device": "cuda:0",
        "gpu_uuid": "GPU-12345678",
        "visible_gpu_count": 1,
        "estimated_memory_bytes": 7 * 1024**3,
        "smoke_peak_allocated_bytes": 6 * 1024**3,
        "checkpoint_schema_version": "2",
    }


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda report, smoke: report.update(visible_gpu_count=2), "exactly one"),
        (lambda report, smoke: report.update(selected_gpu_uuid="GPU-not-assigned"), "Selected GPU identity"),
        (lambda report, smoke: report.update(assigned_gpu_count=1), "Selected GPU identity"),
        (lambda report, smoke: report.update(free_vram_bytes=7 * 1024**3), "8 GiB"),
        (lambda report, smoke: report.update(bitsandbytes="0.45.4"), "pinned bitsandbytes"),
        (lambda report, smoke: report.update(fp16_supported=False), "precision is unsupported"),
        (lambda report, smoke: smoke.update(used_device_indices=[0, 1]), "smoke-test evidence"),
        (lambda report, smoke: smoke["runtime"].update(driver="different"), "smoke-test runtime differs"),
        (lambda report, smoke: smoke.update(quantization_config=None), "4-bit NF4"),
        (lambda report, smoke: smoke.update(checkpoint_schema_version="1"), "smoke-test evidence"),
    ],
)
def test_managed_cuda_qlora_rejects_incompatible_capability_evidence(change, message):
    report, smoke = _capabilities()
    change(report, smoke)
    with pytest.raises(RuntimeError, match=message):
        validate_cuda_admission(
            _request(), report, estimated_memory_bytes=7 * 1024**3, smoke_test=smoke,
        )


def test_managed_cuda_admission_rejects_estimates_above_free_memory():
    with pytest.raises(RuntimeError, match="Estimated workload memory"):
        validate_cuda_admission(
            _request(), _capabilities()[0], estimated_memory_bytes=11 * 1024**3,
            smoke_test=_capabilities()[1],
        )


def test_managed_worker_does_not_silently_substitute_qlora():
    with pytest.raises(RuntimeError, match="No verified managed CUDA/QLoRA runtime"):
        classify(_request(), runtime_name="macos-sandbox")


def test_managed_worker_rejects_non_isolated_fixture_runtime():
    manifest = make_llm_manifest(
        LLMConfig(tokenizer_revision="0" * 40, dataset_revision="0" * 40,
                  device="cpu", precision="fp32"),
        "b" * 64,
        model="tensorramp/random-qwen-fixture",
    )
    with pytest.raises(RuntimeError, match="isolated macOS CPU runtime"):
        classify(manifest, runtime_name="resource-cpu")


def test_resource_backed_fixture_requires_physical_cpu_and_positive_ram():
    from tensorramp.resource_contracts import ResourceRequirements

    manifest = make_llm_manifest(
        LLMConfig(tokenizer_revision="0" * 40, dataset_revision="0" * 40,
                  device="cpu", precision="fp32"),
        "b" * 64,
        model="tensorramp/random-qwen-fixture",
    )
    payload = manifest.model_dump(mode="json")
    payload["resources"] = ResourceRequirements(
        cpu_millicores=1000, ram_bytes=1024**3, gpu_count=0, workload_type="training",
    ).model_dump(mode="json")
    resource_manifest = Manifest.model_validate(payload)
    assert classify(resource_manifest, runtime_name="resource-cpu") == "llm-fixture"
    with pytest.raises(RuntimeError, match="trusted local CPU runtime"):
        classify(resource_manifest, runtime_name="macos-sandbox")

    payload["resources"]["gpu_count"] = 1
    payload["resources"]["min_vram_bytes"] = 1024**3
    payload["resources"]["precisions"] = ["fp16"]
    gpu_manifest = Manifest.model_validate(payload)
    with pytest.raises(ValueError, match="positive-memory CPU training request"):
        classify(gpu_manifest, runtime_name="resource-cpu")


def test_resource_cpu_scheduling_uses_llm_manifest_requirements():
    from types import SimpleNamespace
    from tensorramp.resource_contracts import ResourceRequirements
    from tensorramp.scheduling import _request

    requirements = ResourceRequirements(cpu_millicores=750, ram_bytes=2 * 1024**3)
    job = SimpleNamespace(specification={"resources": requirements.model_dump(mode="json")})
    item = SimpleNamespace(cpu_request=None)
    group = SimpleNamespace(runtime="resource-cpu")
    assert _request(job, item, group) == requirements


def test_legacy_generic_lora_manifests_remain_outside_the_llm_contract():
    manifest = Manifest(
        model_reference="test/model", model_revision="revision",
        dataset_reference="test/data", dataset_fingerprint="fingerprint",
        training_method="lora", seed=42,
    )
    assert not is_llm_manifest(manifest)
    assert classify(manifest) == "legacy"

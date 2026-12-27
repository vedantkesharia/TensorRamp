"""Host observation, container arguments and workload contract for GPUs. SIMULATED: no GPU or driver is involved."""
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from gpu_support import GIB, IMAGE, OTHER, T4, SimulatedHost, cuda_manifest, device
from tensorramp import nvidia
from tensorramp.managed_workloads import RUNTIME_CLASSES, classify
from tensorramp.nvidia import GpuProblem
from tensorramp.worker_runtime import CudaContainerImage, reserved_container_arguments, verify_gpu_isolation, worker_runtime
from tensorramp_ml import cuda_worker, llm_artifacts, llm_contract, llm_spec
from tensorramp_ml.llm_spec import FIXTURE, LLMConfig, QWEN, make_llm_manifest

CONTAINER, FOREIGN = "a" * 64, "b" * 64


@pytest.fixture
def host(tmp_path):
    return SimulatedHost.create(tmp_path, device(), device(OTHER))


def generated():
    config = LLMConfig(tokenizer_revision="0" * 40, dataset_revision="0" * 40, device="cpu", precision="fp32")
    return cuda_manifest(make_llm_manifest(config, "b" * 64, model=FIXTURE))


def assess(host, uuid=T4, cuda="12.8", own=()):
    return host.assess(host.snapshot(), uuid, cuda_version=cuda, own=own)


def reason(function, *arguments):
    with pytest.raises(GpuProblem) as caught:
        function(*arguments)
    return caught.value.reason


def test_two_healthy_devices_are_observed_separately(host):
    snapshot = host.snapshot()
    assert set(snapshot["devices"]) == {T4, OTHER}
    assert snapshot["devices"][T4]["total_bytes"] == 15360 * 1024**2 and snapshot["cuda_version"] == "12.8"
    assert assess(host) == assess(host, OTHER) == ("ready", None)
    host.change(OTHER, mig="Enabled")
    assert (assess(host), assess(host, OTHER)) == (("ready", None), ("blocked", "mig_enabled"))


@pytest.mark.parametrize("changes, expected", [
    ({"mig": "Enabled"}, "mig_enabled"), ({"mig": "Surprise"}, "mig_enabled"), ({"mode": "Prohibited"}, "compute_mode"),
    ({"ecc": 1}, "unhealthy"), ({"ecc": "garbled"}, "unhealthy"), ({"cap": "5.2"}, "capability"), ({"listing": "N/A"}, "processes_unknown"),
    ({"listing": "<process_info><pid>N/A</pid></process_info>"}, "processes_unknown"), ({"pids": [77]}, "processes_unknown"),
    ({"used": 5000}, "memory")])
def test_every_doubt_blocks_the_device(host, changes, expected):
    host.change(**changes)
    assert assess(host) == ("blocked", expected)
    assert reason(host.check_launch, T4, GIB, "12.8") == expected


def test_driver_must_support_the_cuda_version_of_the_image(host):
    host.set(cuda="12.4")
    assert assess(host) == ("blocked", "driver_incompatible")
    assert assess(host, cuda="12.4") == ("ready", None)
    assert assess(host, cuda="11.8") == ("ready", None)


@pytest.mark.parametrize("change", [
    lambda h: h.set(gpus=[device(), device()]), lambda h: h.set(gpus=[device("GPU-12345678")]), lambda h: h.set(gpus=[device("0")]),
    lambda h: h.set(broken=True), lambda h: h.change(total="many"), lambda h: h.change(cap="unknown"), lambda h: h.set(cuda="N/A"),
    lambda h: Path(h.smi).unlink()])
def test_unusable_or_contradictory_output_fails_as_a_whole(host, change):
    change(host)
    assert reason(host.snapshot) == "observation_failed"


def test_missing_device_and_insufficient_memory(host):
    host.change(used=500, total=2000)
    assert reason(host.check_launch, T4, 4 * GIB, "12.8") == "memory"
    host.set(gpus=[device(OTHER)])
    assert assess(host) == ("missing", "missing")
    assert reason(host.check_launch, T4, GIB, "12.8") == reason(host.check_cleared, T4, CONTAINER) == "missing"


def test_running_check_binds_the_container_to_its_device_only(host):
    host.process(10, f"0::/system.slice/docker-{CONTAINER}.scope")
    host.process(11, f"0::/system.slice/docker-{FOREIGN}.scope")
    host.process(12, "0::/user.slice/session-1.scope")
    assert reason(host.check_running, T4, CONTAINER) == "no_process"
    host.change(pids=[10])
    host.check_running(T4, CONTAINER)
    assert assess(host, own=[CONTAINER]) == ("in_use", None) and assess(host) == ("blocked", "foreign_process")
    for other in (11, 12):
        host.change(pids=[10, other])
        assert reason(host.check_running, T4, CONTAINER) == "foreign_process"
    host.change(pids=[10])
    host.change(OTHER, pids=[10])
    assert reason(host.check_running, T4, CONTAINER) == "wrong_device"


def test_low_memory_alone_never_proves_that_a_workload_ended(host):
    host.process(10, f"0::/system.slice/docker-{CONTAINER}.scope")
    assert host.snapshot()["devices"][T4]["used_bytes"] < 10 * 1024**2 and not host.snapshot()["devices"][T4]["processes"]
    assert reason(host.check_cleared, T4, CONTAINER) == "container_present"  # alive, but not on the GPU at this moment
    host.end(10)
    host.check_cleared(T4, CONTAINER)
    host.process(12, "0::/user.slice/session-1.scope")
    host.change(pids=[12])
    assert reason(host.check_cleared, T4, CONTAINER) == "foreign_process"
    host.change(pids=[], used=5000)
    assert reason(host.check_cleared, T4, CONTAINER) == "memory"


def test_restricted_process_table_is_not_taken_for_an_empty_one(host):
    host.end(1)
    assert reason(host.check_cleared, T4, CONTAINER) == "processes_unknown"


def test_generation_changes_with_boot_runtime_and_driver(host):
    first = host.generation("daemon", "570")
    assert first == host.generation("daemon", "570")
    assert len({first, host.generation("other", "570"), host.generation("daemon", "580")}) == 3
    host.reboot("second")
    assert host.generation("daemon", "570") != first


@pytest.mark.skipif(sys.platform == "linux", reason="checks the refusal on other systems")
def test_physical_gpus_are_refused_on_this_machine():
    with pytest.raises(RuntimeError, match="Linux worker host"):
        nvidia.NvidiaHost()


def created(tmp_path, uuid=T4):
    """What Docker records for our arguments, following its documented HostConfig fields."""
    args = reserved_container_arguments("launch", tmp_path, IMAGE, 1500, GIB, gpu_uuid=uuid)
    assert args[args.index("--gpus") + 1] == f'device={uuid},"capabilities=compute,utility"'
    assert "--privileged" not in args and not any("docker.sock" in a or "VISIBLE_DEVICES" in a for a in args)
    return {"HostConfig": {"DeviceRequests": [{"Driver": "", "Count": 0, "DeviceIDs": [uuid], "Capabilities": [["compute", "utility", "gpu"]]}],
                           "Devices": [], "Privileged": False, "NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                           "CapAdd": None, "SecurityOpt": ["no-new-privileges"], "PidMode": "", "IpcMode": "private",
                           "Memory": GIB, "NanoCpus": 1500000000, "PidsLimit": 512},
            "Config": {"User": "501:20", "Env": ["HOME=/work", "PATH=/usr/bin"]},
            "Mounts": [{"Type": "bind", "Source": str(tmp_path), "Destination": "/work"}]}


def test_container_gets_one_device_and_nothing_else(tmp_path):
    verify_gpu_isolation(created(tmp_path), T4, tmp_path)
    with pytest.raises(ValueError):
        reserved_container_arguments("launch", tmp_path, IMAGE, 1000, GIB, gpu_uuid="all")
    assert "--gpus" not in reserved_container_arguments("launch", tmp_path, IMAGE, 1000, GIB)


@pytest.mark.parametrize("section, change", [
    ("HostConfig", {"DeviceRequests": []}), ("HostConfig", {"DeviceRequests": [{"DeviceIDs": [OTHER]}]}),
    ("HostConfig", {"DeviceRequests": [{"DeviceIDs": [T4, OTHER]}]}), ("HostConfig", {"DeviceRequests": [{"DeviceIDs": [T4], "Count": -1}]}),
    ("HostConfig", {"Devices": [{"PathOnHost": "/dev/nvidia1"}]}), ("HostConfig", {"Privileged": True}),
    ("HostConfig", {"NetworkMode": "bridge"}), ("HostConfig", {"CapDrop": None}), ("HostConfig", {"CapAdd": ["SYS_ADMIN"]}),
    ("HostConfig", {"SecurityOpt": None}), ("HostConfig", {"PidMode": "host"}), ("HostConfig", {"IpcMode": "host"}),
    ("HostConfig", {"Memory": 0}), ("HostConfig", {"ReadonlyRootfs": False}), ("Config", {"User": ""}), ("Config", {"User": "0:0"}),
    ("Config", {"Env": ["NVIDIA_VISIBLE_DEVICES=all"]}),
    (None, {"Mounts": [{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}]})])
def test_any_weaker_container_is_refused_before_it_starts(tmp_path, section, change):
    container = created(tmp_path)
    (container[section] if section else container).update(change)
    with pytest.raises(RuntimeError, match="isolation"):
        verify_gpu_isolation(container, T4, tmp_path)


def test_cuda_image_must_be_the_expected_kind():
    def runtime(**config):
        image = [{"Id": IMAGE, "Os": "linux", "Architecture": "amd64", "Config": {
            "Labels": {"org.tensorramp.runtime": "cuda-worker-v1", "org.tensorramp.cuda": "12.8"}, "User": "65532:65532",
            "Cmd": ["python", "-m", "tensorramp_ml.cuda_worker"], "Env": ["PATH=/usr/bin"], **config}}]
        return CudaContainerImage(IMAGE, docker=lambda *_: SimpleNamespace(returncode=0, stdout=json.dumps(image)))
    good = runtime()
    good.validate()
    assert good.cuda_version == "12.8"
    for change in ({"Env": ["NVIDIA_VISIBLE_DEVICES=all"]}, {"User": "root"}, {"Labels": {"org.tensorramp.runtime": "cpu-worker-v1"}},
                   {"Labels": {"org.tensorramp.runtime": "cuda-worker-v1"}}, {"Cmd": ["bash"]}):
        with pytest.raises(ValueError):
            runtime(**change).validate()
    with pytest.raises(RuntimeError):
        good.launch()


def test_no_runtime_name_is_replaced_by_another():
    from tensorramp.domain import Manifest
    manifest = Manifest.model_validate(generated())
    assert classify(manifest, runtime_name="nvidia-container") == "llm-fixture"
    for name in (*RUNTIME_CLASSES, None, "unknown"):
        if name != "nvidia-container":
            with pytest.raises(RuntimeError, match="CUDA execution is disabled"):
                classify(manifest, runtime_name=name)
    with pytest.raises(RuntimeError, match="not configured or verified"):
        worker_runtime("nvidia-container", IMAGE)
    for method, message in (("lora", "disabled"), ("qlora", "No verified managed CUDA/QLoRA runtime")):
        with pytest.raises(RuntimeError, match=message):
            classify(make_llm_manifest(LLMConfig(), "a" * 64, model=QWEN, method=method), runtime_name="nvidia-container")


@pytest.mark.parametrize("change", [
    {"gpu_count": 0, "min_vram_bytes": 0, "precisions": [], "gpu_vendor": None}, {"precisions": ["bf16"]},
    {"precisions": ["fp16", "fp32"]}, {"gpu_vendor": None}, {"gpu_vendor": "amd"}, {"ram_bytes": 0}])
def test_generated_cuda_job_needs_exactly_one_nvidia_gpu(change):
    from tensorramp.domain import Manifest
    value = generated()
    value["resources"].update(change)
    with pytest.raises(ValueError, match="one exclusive NVIDIA GPU"):
        classify(Manifest.model_validate(value), runtime_name="nvidia-container")


def test_contract_extension_leaves_the_recorded_contract_alone():
    from tensorramp.domain import Manifest
    manifest = Manifest.model_validate(generated())
    assert llm_contract.validate_llm_manifest(manifest)[0].precision == "fp16"
    with pytest.raises(ValueError):
        llm_spec.validate_llm_manifest(manifest)
    assert llm_artifacts.validate_checkpoint.__globals__["validate_llm_manifest"] is llm_spec.validate_llm_manifest
    for key, bad in (("training_method", "qlora"), ("environment", {"device": "cpu", "precision": "fp32"}), ("required_capabilities", ["cpu"])):
        with pytest.raises(ValueError):
            llm_contract.validate_llm_manifest(Manifest.model_validate({**manifest.model_dump(mode="json"), key: bad}))
    for key, bad in (("precision", "bf16"), ("steps", 1000), ("tokenizer_revision", "1" * 40)):
        value = generated()
        value["training_config"][key] = bad
        with pytest.raises(ValueError):
            llm_contract.validate_llm_manifest(Manifest.model_validate(value))


@pytest.mark.parametrize("change, message", [
    ({}, None), ({"assigned_gpu_uuids": [T4, OTHER]}, "exactly the assigned"), ({"assigned_gpu_uuids": [OTHER]}, "exactly the assigned"),
    ({"selected_gpu_uuid": OTHER}, "exactly the assigned"), ({"fp16_supported": False}, "precision"), ({"free_vram_bytes": GIB}, "memory")])
def test_workload_refuses_the_wrong_device(monkeypatch, change, message):
    from tensorramp.domain import Manifest
    report = {"assigned_gpu_uuids": [T4], "selected_gpu_uuid": T4, "fp16_supported": True, "free_vram_bytes": 8 * GIB, "bitsandbytes": None}
    monkeypatch.setattr("tensorramp_ml.llm_runtime.preflight", lambda: {**report, **change})
    run = lambda: cuda_worker.check_device(Manifest.model_validate(generated()), {"uuid": T4, "vram_bytes": 4 * GIB})
    if message is None:
        run()
    else:
        with pytest.raises(RuntimeError, match=message):
            run()


def test_workload_without_cuda_fails_instead_of_using_the_cpu():
    import torch
    from tensorramp.domain import Manifest
    if torch.cuda.is_available():
        pytest.skip("this machine has CUDA")
    with pytest.raises(RuntimeError, match="exactly one assigned CUDA GPU"):
        cuda_worker.check_device(Manifest.model_validate(generated()), {"uuid": T4, "vram_bytes": GIB})


def test_reasons_are_short_fixed_names():
    assert all(re.fullmatch(r"[a-z_]{3,32}", name) for name in nvidia.REASONS)

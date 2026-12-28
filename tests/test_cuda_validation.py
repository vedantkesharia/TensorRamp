"""The validation package for a future GPU host. SIMULATED: shows its logic and its refusals, not that any GPU works."""
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_cuda_worker  # noqa: E402
import cuda_validation  # noqa: E402
from gpu_support import IMAGE, OTHER, T4, SimulatedHost, device  # noqa: E402

SEEN = {"uuids": [T4], "device_count": 1, "device_count_when_asking_for_all": "1", "nodes": ["/dev/nvidia0"], "cuda": "12.8",
        "fp16_sum": 2.0 * 1024 * 1024, "uid": os.getuid(), "effective_capabilities": 0, "no_new_privileges": True,
        "root_read_only": True, "docker_socket": False, "network_refused": True, "secret_names": []}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    from tensorramp.worker_agent import DockerRuntime
    host = SimulatedHost.create(tmp_path / "host", device(), device(OTHER))
    monkeypatch.setenv("PATH", f"{host.root}/bin:{os.environ['PATH']}")
    (tmp_path / "identity").mkdir(mode=0o700)
    return host, DockerRuntime(tmp_path / "identity")


def test_disabled_without_explicit_approval(tmp_path, capsys):
    for command in (["host", "--output", str(tmp_path)], ["isolation", "--output", str(tmp_path), "--image-id", IMAGE, "--gpu", T4],
                    ["submit", "--group-id", "x"], ["evidence", "--output", str(tmp_path), "--job-id", "x"]):
        with pytest.raises(SystemExit):
            cuda_validation.main(command)
        assert "disabled" in capsys.readouterr().err
    if sys.platform != "linux":
        with pytest.raises(RuntimeError, match="Linux"):
            cuda_validation.main(["--physical-gpu-approved", "host", "--output", str(tmp_path)])


def test_host_report_and_isolation_sequence(machine, tmp_path):
    host, docker = machine
    report = cuda_validation.host_report(host, docker)
    assert report["passed"] and report["source"] == "simulated" and len(report["devices"]) == 2
    (host.root / "probe.json").write_text(json.dumps(SEEN))
    result = cuda_validation.isolation(host, docker, IMAGE, T4)
    assert result["passed"], result
    assert result["host_checks"]["clear_while_it_runs"] == "container_present" and result["after_removal"] is None
    assert not list((host.root / "containers").glob("*.json"))
    (host.root / "probe.json").write_text(json.dumps({**SEEN, "device_count_when_asking_for_all": "2"}))
    result = cuda_validation.isolation(host, docker, IMAGE, T4)
    assert not result["passed"] and result["failed"] == ["device_count_when_asking_for_all"]
    assert cuda_validation.save(tmp_path / "out", "isolation", result) == 1


@pytest.mark.parametrize("name, value", [
    ("uuids", [OTHER]), ("device_count", 2), ("nodes", ["/dev/nvidia0", "/dev/nvidia1"]), ("nodes", []), ("uid", 0), ("effective_capabilities", 1),
    ("no_new_privileges", False), ("root_read_only", False), ("docker_socket", True), ("network_refused", False),
    ("secret_names", ["AWS_SECRET_ACCESS_KEY"]), ("cuda", None), ("fp16_sum", 0.0)])
def test_every_isolation_property_counts(name, value):
    assert cuda_validation.judge(SEEN, T4, os.getuid()) == []
    assert cuda_validation.judge({**SEEN, name: value}, T4, os.getuid()) == [name]
    assert name in cuda_validation.judge({}, T4, os.getuid())


def test_generated_job_is_accepted_by_the_gpu_runtime_only():
    pytest.importorskip("torch")
    assert cuda_validation.generated_job(12).model_dump(mode="json") == json.loads(cuda_validation.JOB.read_text())
    from tensorramp.managed_workloads import classify
    manifest = cuda_validation.generated_job(4)
    assert classify(manifest, runtime_name="nvidia-container") == "llm-fixture"
    with pytest.raises(RuntimeError):
        classify(manifest, runtime_name="linux-container")


def test_image_package_is_pinned_and_downloads_nothing_by_itself(capsys, monkeypatch):
    monkeypatch.setattr(build_cuda_worker.subprocess, "run", lambda *_, **__: pytest.fail("nothing may be started"))
    build_cuda_worker.main([])
    plan = json.loads(capsys.readouterr().out)
    lines = [l for l in (build_cuda_worker.PACKAGE / "requirements.lock").read_text().splitlines() if not l.startswith("#")]
    assert len(lines) == plan["python_packages"] and all(re.fullmatch(r"[a-z0-9.-]+==\S+ --hash=sha256:[0-9a-f]{64}", l) for l in lines)
    assert re.fullmatch(r"python:3\.12-slim-bookworm@sha256:[0-9a-f]{64}", plan["base_image"])
    assert any(l.startswith("torch==2.8.0 ") for l in lines) and any(l.startswith("nvidia-cublas-cu12==12.8") for l in lines)
    host = (build_cuda_worker.PACKAGE / "host-requirements.lock").read_text().splitlines()[1:]
    assert all(re.fullmatch(r"[a-z0-9.-]+==\S+ --hash=sha256:[0-9a-f]{64}", l) for l in host) and not any("torch" in l for l in host)
    text = (build_cuda_worker.PACKAGE / "Dockerfile").read_text()
    assert "ENV NVIDIA_VISIBLE_DEVICES" not in text and "USER 65532:65532" in text and "--require-hashes" in text
    assert all((ROOT / name).is_file() for name in build_cuda_worker.SOURCES)
    if sys.platform != "linux":
        with pytest.raises(SystemExit, match="only on the x86_64 Linux"):
            build_cuda_worker.main(["--approve-download"])


def test_another_user_can_read_the_image_sources(tmp_path):
    """worker.sh runs with umask 077; the training user is not the one who builds."""
    before = os.umask(0o077)
    try:
        build_cuda_worker.fill(tmp_path)
        assert os.umask(0o077) == 0o077
    finally:
        os.umask(before)
    assert all(path.stat().st_mode & 0o004 and (path.is_file() or path.stat().st_mode & 0o001) for path in tmp_path.rglob("*"))
    text = (tmp_path / "Dockerfile").read_text()
    assert text.index("USER 65532:65532") < text.index("import tensorramp_ml.cuda_worker")


def test_image_sources_are_complete(tmp_path):
    """The entry point imports from the copied files alone."""
    import shutil
    import subprocess
    pytest.importorskip("torch")
    for name in build_cuda_worker.SOURCES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    done = subprocess.run([sys.executable, "-c", "import tensorramp_ml.cuda_worker, tensorramp_ml.managed_llm_worker, tensorramp_ml.llm_runtime,"
                           "tensorramp_ml.llm_fixture, tensorramp_ml.llm_training, tensorramp;print(tensorramp.__file__)"],
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": f"{tmp_path}/backend:{tmp_path}/ml"},
                          capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert str(tmp_path) in done.stdout or "None" in done.stdout

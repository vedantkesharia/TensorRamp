"""Installation on Linux, as far as it can be checked without a Linux machine: locks, pinned downloads, and the shell script itself."""
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_cpu_lora_worker as builder  # noqa: E402

LOCK = (builder.PACKAGE / "requirements.lock").read_text()


def versions(text):
    return {name.lower().replace("_", "-"): version for name, version in re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)", text, re.M)}


def test_the_portable_image_has_the_libraries_of_the_reviewed_lock():
    cuda, cpu = versions((ROOT / "docker/cuda-worker/requirements.lock").read_text()), versions(LOCK)
    assert cpu == {name: version for name, version in cuda.items() if name not in ("torch", "triton") and not name.startswith("nvidia-")}
    older = versions((ROOT / "docker/llm-cpu-worker/requirements.lock").read_text())
    assert {name: cpu[name] for name in older} == older, "the same libraries as in the image that all local runs used"
    torch = re.findall(r"^torch @ (\S+) ; platform_machine == \"(\w+)\" --hash=sha256:[0-9a-f]{64}$", LOCK, re.M)
    assert {machine for _, machine in torch} == {"x86_64", "aarch64"} and all(url.startswith("https://download.pytorch.org/whl/cpu/torch-2.8.0%2Bcpu-cp312-") and machine in url for url, machine in torch)
    for line in LOCK.splitlines():
        assert line.startswith("#") or "--hash=sha256:" in line


def test_the_image_can_run_what_the_agent_accepts(tmp_path, monkeypatch):
    """The agent refuses an image with another user, command, label or environment, or for another processor."""
    from tensorramp import worker_runtime
    text = (builder.PACKAGE / "Dockerfile").read_text()
    labels = dict(re.findall(r'(org\.tensorramp[\w.-]+)="([^"]+)"', text))
    variables = [name + "=x" for name in re.findall(r'(\w+)="', re.search(r"^ENV (.+)$", text, re.M).group(1))]
    command = json.loads(re.search(r"^CMD (.+)$", text, re.M).group(1))
    image = {"Id": "sha256:" + "c" * 64, "Os": "linux", "Architecture": "amd64", "Config": {"Labels": labels, "User": re.findall(r"^USER (\S+)$", text, re.M)[-1], "Cmd": command, "Env": ["PATH=x", *variables]}}
    monkeypatch.setattr(worker_runtime.LinuxContainerRuntime, "architecture", "amd64")
    runtime = worker_runtime.LinuxContainerRuntime(image["Id"], docker=lambda *_: subprocess.CompletedProcess(_, 0, json.dumps([image]), ""))
    runtime.validate()
    assert runtime.preemption_capable
    image["Architecture"] = "arm64"
    with pytest.raises(ValueError, match="Invalid"):
        runtime.validate()


def test_an_image_is_accepted_only_for_this_very_processor():
    from tensorramp.worker_runtime import ARCHITECTURES, LinuxContainerRuntime
    assert LinuxContainerRuntime.architecture == ARCHITECTURES[platform.machine()]


def test_nothing_is_downloaded_without_approval(monkeypatch, capsys):
    monkeypatch.setattr(builder.subprocess, "run", lambda *a, **k: pytest.fail("started something"))
    builder.main([])
    assert json.loads(capsys.readouterr().out)["package_bytes"] > 2e8


def test_downloads_are_pinned():
    script = (ROOT / "scripts/linux_install.sh").read_text()
    assert len(re.findall(r"NODE_SHA=[0-9a-f]{64}\b", script)) == 2 and "sha256sum -c" in script
    for line in script.splitlines():
        if "docker pull" in line:
            assert "@sha256" in line or '"$postgres"' in line or "xargs" in line, line
        if "pip install" in line and "--require-hashes" not in line:
            assert "unlocked" in line or "mlflow==2.22.5" in line, line
    assert "sudo" not in script and "apt" not in script and "curl | " not in script
    overlay = yaml.compose((ROOT / "compose.observability.linux.yaml").read_text())
    assert "python:3.11.18-slim-trixie@sha256:" in yaml.serialize(overlay)
    for name in ("cpu-lora-worker", "frontend"):
        assert all("@sha256:" in line for line in (ROOT / f"docker/{name}/Dockerfile").read_text().splitlines() if line.startswith("FROM "))


def test_the_script_refuses_before_it_changes_anything(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/linux_install.sh").write_text((ROOT / "scripts/linux_install.sh").read_text())
    (tmp_path / "bin").mkdir()
    for step, words in (("packages", "Python 3.12 is missing"), ("images", "Run packages first"), ("nonsense", "check")):
        done = subprocess.run(["sh", "scripts/linux_install.sh", step], cwd=tmp_path, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        assert done.returncode and words in done.stdout + done.stderr, step
    assert sorted(path.name for path in tmp_path.iterdir()) == ["bin", "scripts"]


def test_the_service_file_holds_no_secret_and_stops_in_order():
    text = (ROOT / "deploy/linux/tensorramp.service").read_text()
    assert "User=USER" in text and "ExecStop=" in text and "Environment" not in text and "RemainAfterExit=yes" in text


def test_the_scripts_need_only_the_locked_packages():
    """Found on the first real Linux machine: a builder needed a package that only the development environment had."""
    code = """
import importlib.metadata as metadata, re, sys
sys.path[:0] = ["scripts", "backend", "ml", "deploy/aws"]
name = lambda text: re.sub(r"[-_.]+", "-", text).lower()
locked = {name(line.split("==")[0]) for line in open("docker/cuda-worker/host-requirements.lock") if "==" in line and line[0].isalpha()}
older_python = {"exceptiongroup", "tomli", "async-timeout", "eval-type-backport"}
import control, probe, cuda_validation, monitoring_role, restart_drill, deployment_acceptance, recovery_drill, build_cpu_lora_worker, build_cuda_worker, local_platform, platform_recovery
import tensorramp.console_api, tensorramp.console_admin, tensorramp.remote_server, tensorramp.remote_admin, tensorramp.worker_agent, tensorramp.alert_receiver, tensorramp.exporter, tensorramp.tracking_cli
owners = metadata.packages_distributions() if hasattr(metadata, "packages_distributions") else {}
if not owners:
    for item in metadata.distributions():
        for path in item.files or ():
            owners.setdefault(path.parts[0].split(".")[0], set()).add(item.metadata["Name"])
used = {name(owner) for module in {m.split(".")[0] for m, v in list(sys.modules.items()) if "site-packages" in (getattr(v, "__file__", None) or "")} for owner in owners.get(module, ())}
print(*sorted(used - locked - older_python - {"tensorramp", "setuptools"}))
"""
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout.strip() == "", done.stdout + done.stderr[-800:]

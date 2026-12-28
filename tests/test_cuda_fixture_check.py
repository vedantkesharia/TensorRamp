"""The Kaggle check of the CUDA worker's job. SIMULATED: the real worker and trainer run on the CPU, so nothing here shows that a GPU works."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import package_cuda_fixture_check as package  # noqa: E402
from gpu_support import OTHER, T4, SimulatedHost, device  # noqa: E402
from tensorramp_ml import cuda_fixture_check as check, cuda_fixture_evidence as evidence  # noqa: E402

SIMULATED = str(ROOT / "tests/simulated_cuda_workload.py")
RUNTIME = "runtime_of_the_worker_image"


def rewrite(archive, target, change):
    """A copy whose files were changed and whose own hashes were made to fit again, as a careful forger would."""
    folder = target.parent / (target.stem + "-files")
    with zipfile.ZipFile(archive) as source:
        source.extractall(folder)
    change(folder)
    for path in folder.glob("stages/*/stage.json"):
        value = json.loads(path.read_text())
        value["files"] = {k: v for k, v in check.files_of(path.parent).items() if k != "stage.json"}
        check.write_json(path, value)
    listing = json.loads((folder / "EVIDENCE_MANIFEST.json").read_text())
    listing["files"] = {k: v for k, v in check.files_of(folder).items() if k != "EVIDENCE_MANIFEST.json"}
    check.write_json(folder / "EVIDENCE_MANIFEST.json", listing)
    with zipfile.ZipFile(target, "w") as output:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                output.write(path, path.relative_to(folder).as_posix())
    return target


def end_on_macos(process, real=check.end):
    """macOS refuses a signal to a process that is dead but not collected yet; Linux, where the check runs, accepts it.

    Handled here because the source of the check is the one behind the recorded evidence and must keep its hash.
    """
    try:
        real(process)
    except PermissionError:
        process.wait(timeout=5)  # still an error if the process lives


@pytest.fixture(scope="module")
def session(tmp_path_factory):
    """All stages but the installation, with the unpacked package, on a machine with two simulated T4s."""
    root = tmp_path_factory.mktemp("fixture-check")
    source_bin = root / "source.bin"
    source_bin.write_bytes(package.source_package())
    with zipfile.ZipFile(source_bin) as source:
        source.extractall(root / "source")
    work, runtime = root / "work", root / "runtime"
    work.mkdir(), runtime.mkdir()
    shutil.copyfile(root / "source/SOURCE_MANIFEST.json", work / "SOURCE_MANIFEST.json")
    check.write_json(work / "session.json", {"version": "v1", "started_utc": datetime.now(timezone.utc).isoformat(), "session_minutes": 30,
                                             "source_package_sha256": hashlib.sha256(source_bin.read_bytes()).hexdigest()})
    context = check.Context(work, runtime, root / "source", worker=(SIMULATED,), probe=(SIMULATED, "probe"))
    context.python = sys.executable
    host = SimulatedHost.create(root / "host", device(), device(OTHER))

    def pretend(context, stage):
        check.write_json(stage / "packages.json", {"packages": {**evidence.locked((ROOT / check.LOCK).read_text()), "pip": "1"}, "install_seconds": 1.0})
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PATH", f"{host.root}/bin:{os.environ['PATH']}")
        patch.setitem(check.ACTIONS, "install", pretend)
        patch.setattr(check, "end", end_on_macos)
        for name in check.STAGES:
            check.run_stage(context, name)
        partial = shutil.copytree(work, root / "partial")
        shutil.rmtree(partial / "stages/observe")
        archives = check.export(context, root), check.export(check.Context(partial, runtime, root / "source"), root)
    return root, source_bin, *archives, context


def test_the_whole_check_on_the_cpu_is_refused_as_hardware_evidence_for_that_reason_only(session):
    _, source_bin, archive, _, _ = session
    report = evidence.validate(archive, source_bin)
    assert report["error"] is None and report["failed"] == [RUNTIME] and report["verdict"] == "failed"
    assert report["measured"]["exactly_equal_to_uninterrupted"] == {"repeat": True, "resumed": True}
    assert report["measured"]["agent_understands_this_nvidia_smi"] and report["measured"]["gpus_assigned"] == 2


def test_everything_else_leads_to_a_pass(session, monkeypatch):
    monkeypatch.setattr(evidence, "runtime_fits", lambda *_: True)
    report = evidence.validate(session[2], session[1])
    assert report["verdict"] == "passed" and set(report["checks"].values()) == {True} and len(report["checks"]) == 23
    assert "Not evidence for scheduling" in report["scope"] and report["evidence_class"] == "manual_kaggle_gpu"


def test_the_worker_sees_one_gpu_and_no_credentials(session, monkeypatch):
    context = session[4]
    monkeypatch.setenv("KAGGLE_USER_SECRETS_TOKEN", "x")
    env = context.environment(context.runtime)
    assert env["CUDA_VISIBLE_DEVICES"] == T4 and not any("KAGGLE" in name for name in env)
    listed = subprocess.run(["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader"], env=env, capture_output=True, text=True, check=True)
    assert listed.stdout.split() == [T4]


def test_a_second_signal_to_a_dead_worker_is_harmless():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    end_on_macos(process)
    os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT) if hasattr(os, "waitid") else time.sleep(0.5)  # dead, not collected
    end_on_macos(process)
    assert process.wait(timeout=5) == -9


def edit(name, file, change):
    def apply(folder):
        path = folder / "stages" / name / file
        value = json.loads(path.read_text())
        change(value)
        path.write_text(json.dumps(value))
    return apply


def copy_checkpoint(folder):
    base = folder / "stages/reference/llm-output/checkpoints"
    shutil.copyfile(base / "step-000005/adapter_model.safetensors", base / "step-000006/adapter_model.safetensors")


def late_kill(folder):
    source = folder / "stages/reference/llm-output/checkpoints/step-000007"
    shutil.copytree(source, folder / "stages/interrupted/llm-output/checkpoints/step-000007")


@pytest.mark.parametrize("change, wrong", [
    (edit("observe", "observation.json", lambda v: v["frozen_after"].update({next(iter(v["frozen_after"])): "0" * 64})), "frozen_weights_unchanged"),
    (edit("observe", "observation.json", lambda v: v["steps"][3].update(finite_gradients=0)), "finite_gradients"),
    (edit("observe", "observation.json", lambda v: v["steps"][3].update(fp16_nonfinite=1)), "finite_gradients"),
    (edit("observe", "observation.json", lambda v: v["saved_states"]["resumed"]["scaler"].update(scale=32768.0)), "no_overflow"),
    (edit("observe", "observation.json", lambda v: v["saved_states"]["reference"].update(optimizer_steps=[11])), "optimizer_updates"),
    (edit("observe", "observation.json", lambda v: v["saved_states"]["resumed"].update(cuda_rng_sha256=["0"])), "resumed_equals_uninterrupted"),
    (edit("device", "device.json", lambda v: v["selected"].update(uuid=OTHER)), "one_tesla_t4"),
    (edit("install", "packages.json", lambda v: v["packages"].update(torch="2.11.0")), "packages_of_the_worker_image"),
    (edit("interrupted", "run.json", lambda v: v.update(exit_code=0)), "killed_after_a_checkpoint"),
    (edit("resumed", "run.json", lambda v: v.update(peak_device_bytes=5 * 1024**3)), "fits_the_reservation"),
    (late_kill, "killed_after_a_checkpoint"),
    (copy_checkpoint, None),  # its hash no longer fits the result: refused before any check
])
def test_changed_evidence_fails(session, tmp_path, monkeypatch, change, wrong):
    monkeypatch.setattr(evidence, "runtime_fits", lambda *_: True)
    report = evidence.validate(rewrite(session[2], tmp_path / "changed.zip", change), session[1])
    assert report["verdict"] == "failed"
    assert report["error"] if wrong is None else wrong in report["failed"]


def test_a_gpu_that_does_not_repeat_itself_gives_no_exact_verdict(session, monkeypatch):
    """No tolerance is applied. The report says that equality could not be decided."""
    monkeypatch.setattr(evidence, "runtime_fits", lambda *_: True)
    real = evidence.same
    monkeypatch.setattr(evidence, "same", lambda a, b: False if a.keys() == b.keys() and all((a[n] == b[n]).all() for n in a) else real(a, b))
    report = evidence.validate(session[2], session[1])
    assert report["verdict"] == "passed_not_exact" and "resumed_equals_uninterrupted" not in report["checks"]


def test_partial_other_and_damaged_archives_fail(session, tmp_path):
    _, source_bin, archive, partial, _ = session
    report = evidence.validate(partial, source_bin)
    assert "partial" in partial.name and report["failed"] == ["all_stages_complete"] and len(report["measured"]["stages_complete"]) == 6
    other = tmp_path / "other.bin"
    other.write_bytes(package.pack({**{n: (ROOT / n).read_bytes() for n in package.SOURCES}, "SOURCE_MANIFEST.json": json.dumps({"files": {}}).encode()}))
    assert "reviewed_source_package" in evidence.validate(archive, other)["failed"]
    (tmp_path / "cut.zip").write_bytes(archive.read_bytes()[:-400])
    assert evidence.validate(tmp_path / "cut.zip", source_bin)["error"]
    with zipfile.ZipFile(tmp_path / "escape.zip", "w") as target:
        target.writestr("../escape", "x")
    assert "unsafe path" in evidence.validate(tmp_path / "escape.zip", source_bin)["error"]


def test_a_failed_stage_is_kept_and_order_and_time_are_enforced(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir(), (tmp_path / "runtime").mkdir()
    start = lambda minutes: check.write_json(tmp_path / "work/session.json", {
        "started_utc": (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(), "session_minutes": 30})
    context = check.Context(tmp_path / "work", tmp_path / "runtime", ROOT)
    start(0)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="Run device first"):
        check.run_stage(context, "install")
    for _ in range(3):
        with pytest.raises(RuntimeError, match="No NVIDIA GPU"):
            check.run_stage(context, "device")
    assert len(list((tmp_path / "work/stages").iterdir())) == 3
    with pytest.raises(RuntimeError, match="failed 3 times"):
        check.run_stage(context, "device")
    start(28)  # the last three minutes belong to the export
    with pytest.raises(RuntimeError, match="time of this session is over"):
        check.run_stage(context, "device")


def test_package_and_notebook(monkeypatch):
    files = package.build()
    assert files == package.build()
    source = next(data for path, data in files.items() if path.suffix == ".bin")
    book = json.loads(next(data for path, data in files.items() if path.suffix == ".ipynb"))
    cells = ["".join(cell["source"]) for cell in book["cells"] if cell["cell_type"] == "code"]
    assert "RUN_CHECK = False" in cells[0] and "APPROVE_DOWNLOADS = False" in cells[0] and hashlib.sha256(source).hexdigest() in cells[0]
    assert all(cell.get("outputs", []) == [] and cell.get("execution_count") is None for cell in book["cells"])
    for text in cells:
        compile(text, "cell", "exec")
    with pytest.raises(PermissionError, match="disabled"):
        exec(cells[0], {})
    text = "".join("".join(cell["source"]) for cell in book["cells"])
    assert "Not a TensorRamp-managed run" in text and "**nothing** about GPU scheduling, container isolation" in text
    assert set(package.IMAGE_SOURCES) < set(package.SOURCES)  # the workload is the image's own, not a copy


def test_the_installation_uses_the_lock_and_command_of_the_image():
    dockerfile = (ROOT / "docker/cuda-worker/Dockerfile").read_text()
    body = (ROOT / "ml/tensorramp_ml/cuda_fixture_check.py").read_text()
    for option in ("--only-binary=:all:", "--no-deps", "--require-hashes", "--index-url=https://pypi.org/simple"):
        assert option in dockerfile and option in body
    assert len(evidence.locked((ROOT / check.LOCK).read_text())) == 69 and check.PYTHON_URL.startswith("https://github.com/astral-sh/")
    assert len(check.PYTHON_SHA256) == 64

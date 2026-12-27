"""The manual vLLM experiment rehearsed with a scripted stand-in: no GPU, vLLM, model, Kaggle or network is used."""
import ast
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import zipfile

import pytest

import test_inference_gpu_evidence as shared
from fixtures.fake_vllm import prompt_tokens
from tensorramp_ml import inference_analysis as analysis
from tensorramp_ml import inference_archive as archive
from tensorramp_ml import inference_kaggle as kaggle
from tensorramp_ml import inference_matrix as matrix
from tensorramp_ml.inference_gpu_sampler import parse_metrics
from tensorramp_ml.inference_spec import Provenance, summarize, validate_report
from tensorramp_ml.llm_spec import QWEN

ROOT = Path(__file__).parents[1]
GPUS, ENV, REAL_ADAPTER = shared.GPUS, shared.ENV, archive.ADAPTER_SHA256
spec = importlib.util.spec_from_file_location("package_vllm_benchmark", ROOT / "scripts/package_vllm_benchmark.py")
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)

INVENTORY = "".join(f"{i}, {uuid}, Tesla T4, 15360, 14912, 580.178.04\n" for i, uuid in enumerate(GPUS))
PROBE = {"python": "3.13.16", "torch_cuda": "13.0", "torch_file": "/usr/local/x", "torch_inside_environment": False,
         "vllm_file": "/kaggle/tmp/x", "requirement_problems": [],
         "versions": {"vllm": "0.23.0", "torch": "2.11.0+cu130", "torchvision": "0.26.0+cu130", "torchaudio": "2.11.0+cu130",
                      "triton": "3.6.0", "transformers": "5.5.3"},
         "gpu": {"count": 1, "name": "Tesla T4", "uuid": GPUS[0], "capability": [7, 5], "fp16_kernel": True,
                 "vllm_device": "Tesla T4"}}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def fake_child(context, name, output, log, *, timeout, **env):
    log.write_text("WARNING {not json\n")
    if name == "probe":
        return output.write_text(json.dumps(PROBE))
    workload = matrix.make_workload("lengths", QWEN, concurrency=1, measured=200, warmup=matrix.WARMUP)
    files = {**{key: {"git_blob_sha1": value} for key, value in archive.MODEL_BLOBS.items()},
             "model.safetensors": {"sha256": archive.WEIGHTS_SHA256}}
    output.write_text(json.dumps({"files": files, "prompt_tokens": [
        prompt_tokens("".join(message["content"] for message in workload.messages(prompt))) for prompt in workload.prompts]}))


@pytest.fixture(scope="module")
def patched(tmp_path_factory):
    """Replace only what needs Kaggle: the installer, the two in-environment commands and the real adapter's identity."""
    folder = shared.exported(tmp_path_factory.mktemp("adapter") / "adapter")
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in shared.adapter.ADAPTER_FILES}
    with pytest.MonkeyPatch.context() as patch:
        for name, value in ENV.items():
            patch.setenv(name, value)
        patch.setattr(archive, "ADAPTER_SHA256", hashes)
        patch.setattr(kaggle, "ADAPTER_SHA256", hashes)
        patch.setattr(kaggle, "child_main", fake_child)
        patch.setattr(kaggle, "OVERHEAD_REQUESTS", 8)
        patch.setattr(kaggle, "install", lambda context, root, record: None)
        yield package.adapter_package(folder)


OPENED = []


@pytest.fixture(autouse=True)
def no_leftover_servers():
    """A test that fails before its own cleanup must not leave stand-in servers and samplers running."""
    yield
    for context in OPENED:
        for path in (context.work / "servers").glob("*/state.json"):
            state = json.loads(path.read_bytes())
            if any(kaggle.process_start(item["pid"]) == item["start"] for item in (state, *state["samplers"]) if item["pid"]):
                kaggle.stop_server(context, state["server_id"])


def new_context(tmp_path, packaged, mode="gpu", minutes=150):
    smi = tmp_path / "nvidia-smi"
    smi.write_text(f'#!/bin/sh\ncase "$*" in *driver_version*) printf "%s" "{INVENTORY}";; '
                   f'*{GPUS[0]}*) echo "{GPUS[0]}, 12800, 15360, 97";; esac\n')
    smi.chmod(0o755)
    mount = tmp_path / "input/some/nested-mount"
    mount.mkdir(parents=True)
    (mount / kaggle.ADAPTER_PACKAGE).write_bytes(packaged)
    context = kaggle.Context(tmp_path / "work", tmp_path / "runtime", ROOT, tmp_path / "input", str(smi),
                             (sys.executable, str(ROOT / "tests/fixtures/fake_vllm.py")), free_port())
    context.work.mkdir()
    (context.work / "session.json").write_text(json.dumps({
        "schema_version": "1", "version": matrix.VERSION, "mode": mode, "started_utc": datetime.now(timezone.utc).isoformat(), "session_minutes": minutes,
        "source_package_sha256": "1" * 64, "adapter_package_sha256": hashlib.sha256(packaged).hexdigest()}))
    OPENED.append(context)
    return context


def through(context, last):
    for name in archive.STAGES[:archive.STAGES.index(last) + 1]:
        kaggle.run_stage(context, name)


@pytest.fixture(scope="module")
def finished(patched, tmp_path_factory):
    folder = tmp_path_factory.mktemp("run")
    context = new_context(folder, patched)
    try:
        through(context, archive.STAGES[-1])
        path, evaluation = kaggle.finish(context, folder)
    finally:
        for state in kaggle.running_servers(context):
            kaggle.stop_server(context, state["server_id"])
    return context, path, evaluation


# Complete run

def test_complete_run_exports_a_validated_archive(finished):
    context, path, evaluation = finished
    assert (evaluation["status"], evaluation["missing_stages"], evaluation["problems"]) == ("complete", [], [])
    assert evaluation["matrix_complete"] and path.name.endswith("-complete.zip")
    manifest, again = archive.validate_archive(path)
    assert manifest.evidence_class == "manual_gpu" and "not a TensorRamp-managed run" in manifest.execution
    assert again == json.loads(json.dumps(evaluation)) and set(evaluation["stage_seconds"]) == set(archive.STAGES)
    result = evaluation["analysis"]
    assert len(result["cells"]) == 18 and len(result["base_only_cells"]) == 3
    assert {(level["target"], level["concurrency"], level["repeats"]) for level in result["levels"]} == {
        (target, concurrency, 3) for target in ("base", "adapter") for concurrency in (1, 4, 16)}
    assert result["lora_server_minus_base_only_server"]["kv_cache_tokens"] == -10_000
    assert result["lora_server_minus_base_only_server"]["model_loading_gib"] == pytest.approx(.05)
    assert result["startups"]["lora"]["adapter_logged"] and not result["startups"]["base"]["adapter_logged"]
    assert result["startups"]["lora"]["attention_backend"] == "TRITON_ATTN"
    with zipfile.ZipFile(path) as content:
        names = content.namelist()
    assert not [name for name in names if name.endswith((".safetensors", ".bin", ".pt"))]
    assert {"session.json", "stages/overhead/overhead.json", "servers/lora-1/gpu.jsonl", "servers/lora-1/shutdown.json"} <= set(names)


def test_server_was_started_as_reviewed_and_fully_stopped(finished):
    context, _, _ = finished
    startup = context.evidence("serve-lora", "startup.json")
    assert startup["environment"]["CUDA_VISIBLE_DEVICES"] == "0" and startup["environment"]["VLLM_NO_USAGE_STATS"] == "1"
    assert startup["environment"]["VLLM_CACHE_ROOT"] != context.evidence("serve-base", "startup.json")["environment"]["VLLM_CACHE_ROOT"]
    assert context.evidence("serve-base", "provenance.json")["adapter_name"] is None
    shutdown = context.evidence("stop-lora", "shutdown.json")
    assert shutdown["was_running"] and shutdown["port_closed"] and not kaggle.running_servers(context)
    for server_id in ("lora-1", "base-1"):
        for sampler in kaggle.server_state(context, server_id)["samplers"]:
            assert kaggle.process_start(sampler["pid"]) != sampler["start"]


def test_repeating_finished_stages_verifies_and_skips(finished, tmp_path, monkeypatch):
    context, _, _ = finished
    monkeypatch.setattr(kaggle, "action", lambda *_: pytest.fail("a finished stage ran again"))
    before = archive.stage_files(context.work)
    for name in archive.STAGES:
        kaggle.run_stage(context, name, retry=True)
    assert archive.stage_files(context.work) == before
    copy = kaggle.Context(shutil.copytree(context.work, tmp_path / "work"), context.runtime, ROOT)
    (copy.work / "stages/pilot/report.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="pilot changed"):
        kaggle.run_stage(copy, "pilot")


def rebuilt(finished, tmp_path, change):
    """Change unpacked evidence, then make every hash and the evaluation consistent again."""
    context, _, _ = finished
    work = shutil.copytree(context.work, tmp_path / "work")
    change(work)
    for record in work.glob("stages/*/stage.json"):
        value = json.loads(record.read_bytes())
        value["files"] = archive.stage_files(record.parent)
        record.write_text(json.dumps(value))
    return archive.evaluate(work)


def edit(path, change):
    value = json.loads(path.read_bytes())
    change(value)
    path.write_text(json.dumps(value))


def other_revision(work):
    edit(work / "stages/cell-03/report.json", lambda value: value["provenance"].update(base_model_revision="0" * 40))


@pytest.mark.parametrize("change, problem", [
    (lambda work: edit(work / "stages/inputs/adapter.json", lambda v: v["files"].update({"adapter_config.json": "0" * 64})),
     "inputs:invalid"),
    (lambda work: edit(work / "stages/model/model.json", lambda v: v["files"].update({"model.safetensors": {"sha256": "0" * 64}})),
     "model:invalid"),
    (other_revision, "cell-03:invalid"),
    (lambda work: edit(work / "stages/cell-03/report.json", lambda v: v.update(evidence_class="synthetic")), "cell-03:invalid"),
    (lambda work: edit(work / "stages/cell-03/report.json", lambda v: v["summary"].update(slo_met={"value": 1})), "cell-03:invalid"),
    (lambda work: edit(work / "stages/cell-03/stage.json", lambda v: v.update(server_id="lora-2")), "cell-03:invalid"),
    (lambda work: edit(work / "stages/cell-03/stage.json", lambda v: v.update(started_utc="2026-01-01T00:00:00+00:00")),
     "cell-03:not_after_frozen_plan"),
    (lambda work: shutil.copyfile(work / "stages/cell-04/report.json", work / "stages/cell-03/report.json"), "cell-03:invalid"),
    (lambda work: edit(work / "stages/freeze/plan.json", lambda v: v["slo"].update(ttft_ms=9999)), "freeze:invalid"),
    (lambda work: edit(work / "stages/adapter-check/check.json", lambda v: v["result"].update(adapter_changed=1)),
     "adapter-check:invalid"),
    (lambda work: edit(work / "stages/runtime/probe.json", lambda v: v["versions"].update(vllm="0.24.0")), "runtime:invalid"),
    (lambda work: (work / "stages/hardware/nvidia-smi.csv").write_text(INVENTORY.replace("Tesla T4", "Tesla P100")), "hardware:invalid"),
])
def test_inconsistent_evidence_is_never_complete(finished, tmp_path, change, problem):
    evaluation = rebuilt(finished, tmp_path, change)
    assert evaluation["status"] == "partial" and problem in evaluation["problems"]


def test_changed_archives_are_rejected(finished, tmp_path):
    _, path, _ = finished
    with zipfile.ZipFile(path) as source:
        content = {name: source.read(name) for name in source.namelist()}

    def repacked(name, changes, manifest=False):
        files = {**content, **changes}
        if manifest:
            value = json.loads(files["archive-manifest.json"])
            for key, data in changes.items():
                value["files"][key] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
            files["archive-manifest.json"] = json.dumps(value).encode()
        with zipfile.ZipFile(tmp_path / name, "w") as target:
            for key, data in files.items():
                target.writestr(key, data)
        return tmp_path / name
    archive.validate_archive(repacked("same", {}))
    report = {"stages/cell-00/report.json": content["stages/cell-00/report.json"][:-1] + b" }"}
    with pytest.raises(ValueError, match="do not match the manifest"):
        archive.validate_archive(repacked("changed", report))
    with pytest.raises(ValueError, match="does not match the raw evidence"):
        archive.validate_archive(repacked("rehashed", report, manifest=True))
    better = json.loads(content["evaluation.json"])
    better["analysis"]["targets"]["adapter"]["maximum_tested_sustained_concurrency"] = 64
    with pytest.raises(ValueError, match="does not match the raw evidence"):
        archive.validate_archive(repacked("claim", {"evaluation.json": json.dumps(better).encode()}, manifest=True))
    damaged = bytearray(path.read_bytes())
    damaged[len(damaged) // 2] ^= 255
    (tmp_path / "damaged").write_bytes(damaged)
    with pytest.raises((ValueError, zipfile.BadZipFile, OSError, zipfile.zlib.error)):
        archive.validate_archive(tmp_path / "damaged")


# Failures and partial evidence

def test_failed_server_start_is_kept_retried_and_exported(patched, tmp_path, monkeypatch):
    context = new_context(tmp_path, patched)
    through(context, "overhead")
    monkeypatch.setenv("FAKE_VLLM_MODE", "crash")
    with pytest.raises(RuntimeError, match="CUDA error while loading"):
        kaggle.run_stage(context, "serve-lora")
    assert not kaggle.port_open(context.port) and not kaggle.running_servers(context)
    record = json.loads((context.work / "stages/serve-lora/stage.json").read_bytes())
    assert record["status"] == "failed" and "exited with code 1" in record["error"]
    with pytest.raises(FileExistsError, match="did not finish earlier"):
        kaggle.run_stage(context, "serve-lora")
    path, evaluation = kaggle.finish(context, tmp_path)
    assert evaluation["status"] == "partial" and evaluation["analysis"] is None and path.name.endswith("-partial.zip")
    assert "serve-lora" in evaluation["missing_stages"] and "overhead" not in evaluation["missing_stages"]
    archive.validate_archive(path)
    monkeypatch.delenv("FAKE_VLLM_MODE")
    try:
        assert kaggle.run_stage(context, "serve-lora", retry=True).server_id == "lora-2"
        assert (context.work / "attempts/serve-lora-1/stage.json").is_file()
        with pytest.raises(RuntimeError, match="already running"):
            kaggle.serve(context, tmp_path, archive.StageRecord(name="serve-base", status="running", started_utc=""), "base")
        os.killpg(kaggle.server_state(context, "lora-2")["pid"], signal.SIGKILL)
        shared.wait_for(lambda: not kaggle.running_servers(context))
        with pytest.raises(RuntimeError, match="no longer running"):
            kaggle.run_stage(context, "adapter-check")
    finally:
        kaggle.stop_server(context, "lora-2")
    path, evaluation = kaggle.finish(context, tmp_path)
    assert evaluation["status"] == "partial"
    archive.validate_archive(path)


def test_missing_token_usage_stops_before_slos_and_export_stops_the_server(patched, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_VLLM_MODE", "no-usage")
    context = new_context(tmp_path, patched)
    through(context, "pilot-adapter")
    assert set(kaggle.load_stage(context.work, "pilot").problems) == {
        "output_length_not_fixed", "prompt_tokens_missing_or_out_of_range"}
    with pytest.raises(ValueError, match="Pilot cannot set SLOs"):
        kaggle.run_stage(context, "freeze")
    with pytest.raises(RuntimeError, match="needs these completed stages first: freeze"):
        kaggle.run_stage(context, "cell-00")
    path, evaluation = kaggle.finish(context, tmp_path)
    assert not kaggle.running_servers(context) and "stop-lora" not in evaluation["missing_stages"]
    assert evaluation["status"] == "partial" and "pilot:output_length_not_fixed" in evaluation["problems"]
    archive.validate_archive(path)


def test_adapter_too_slow_for_the_cell_limit_stops_before_the_matrix(patched, tmp_path, monkeypatch):
    """The first Kaggle run started 18 cells although the six slower adapter cells could not finish in time."""
    monkeypatch.setenv("FAKE_VLLM_MODE", "slow-adapter")
    monkeypatch.setitem(matrix.RUN_SECONDS, matrix.VERSION, 6)
    context = new_context(tmp_path, patched)
    try:
        through(context, "pilot-adapter")
        assert not kaggle.load_stage(context.work, "pilot-adapter").problems
        with pytest.raises(TimeoutError, match="adapter-c1 .*adapter-c4"):
            kaggle.run_stage(context, "freeze")
        assert not (context.work / "stages/freeze/plan.json").exists()
        estimate = context.evidence("freeze", "estimate.json")["cell_seconds"]
        assert estimate["base-c1"] < estimate["adapter-c1"]
    finally:
        path, evaluation = kaggle.finish(context, tmp_path)
    assert evaluation["status"] == "partial" and "freeze" in evaluation["missing_stages"]
    archive.validate_archive(path)


def test_cell_cut_off_by_its_own_time_limit_is_not_a_server_failure(patched, tmp_path, monkeypatch):
    """Reproduces the observed records: a full warmup, then successes, then one cancelled request per connection."""
    monkeypatch.setenv("FAKE_VLLM_MODE", "slow-adapter")
    context = new_context(tmp_path, patched)
    try:
        through(context, "freeze")
        monkeypatch.setitem(matrix.RUN_SECONDS, matrix.VERSION, 2)
        plan = matrix.load_plan(matrix.freeze_plan((context.work / "stages/pilot/report.json").read_bytes()).model_dump_json())
        report = kaggle.benchmark(context, archive.StageRecord(name="cell-00", status="running", started_utc=""), "lora",
                                  matrix.planned_workload(plan, 0))
    finally:
        kaggle.finish(context, tmp_path)
    assert (plan.cells[0].target, plan.cells[0].concurrency) == ("adapter", 4)
    assert matrix.cell_problems(report) == ["status_run_deadline", "failed_requests"]
    assert report.warmup.succeeded == 16 and 0 < report.summary.succeeded < 200
    assert set(report.summary.failures) == {"cancelled"} and report.summary.failures["cancelled"] <= 4
    assert analysis.cell_metrics(report)["metrics"]["timeout_rate"] == 0


def test_v1_sessions_are_validated_but_never_run(patched, tmp_path):
    context = new_context(tmp_path, patched)
    edit(context.work / "session.json", lambda value: value.pop("version"))
    with pytest.raises(ValueError, match="v1 evidence can only be validated"):
        kaggle.run_stage(context, "inputs")
    assert "pilot-adapter" not in archive.evaluate(context.work)["missing_stages"]


def test_archive_and_session_must_name_the_same_version(finished, tmp_path):
    _, path, _ = finished
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(tmp_path / "x", "w") as target:
        for name in source.namelist():
            data = source.read(name)
            target.writestr(name, data.replace(b"benchmark-v2", b"benchmark-v1") if name == "archive-manifest.json" else data)
    with pytest.raises(ValueError, match="different experiment versions"):
        archive.validate_archive(tmp_path / "x")


def test_returned_kaggle_archive_still_validates(monkeypatch):
    """The private v1 evidence, where it is present: its recorded evaluation must be reproduced exactly."""
    path = ROOT / "vllm output/tensorramp-vllm-benchmark-v1-20261226T062238Z-partial.zip"
    if not path.is_file():
        pytest.skip("private Kaggle evidence is not present")
    monkeypatch.setattr(archive, "ADAPTER_SHA256", REAL_ADAPTER)
    assert archive.sha256(path) == "c03cb65e3fa83dcf8ce59fad52a156894c1d430388d3088c8620091ed679b25b"
    manifest, evaluation = archive.validate_archive(path)
    assert manifest.status == "partial" and evaluation["missing_stages"] == [] and not evaluation["matrix_complete"]
    assert {problem.split(":")[0] for problem in evaluation["problems"]} == {f"cell-{i:02d}" for i in (0, 1, 2, 6, 11, 17)}
    cut = [cell for cell in evaluation["analysis"]["cells"] if cell["failures"]]
    assert {(cell["target"], cell["concurrency"]) for cell in cut} == {("adapter", 1), ("adapter", 4)} and len(cut) == 6
    assert all(set(cell["failures"]) == {"cancelled"} for cell in cut)


def test_time_and_mode_limits(patched, tmp_path):
    context = new_context(tmp_path, patched, minutes=30)
    kaggle.run_stage(context, "inputs")
    kaggle.run_stage(context, "hardware")
    with pytest.raises(TimeoutError, match="Not enough session time left for install"):
        kaggle.run_stage(context, "install")
    assert not (context.work / "stages/install").exists()
    (tmp_path / "cpu").mkdir()
    cpu = new_context(tmp_path / "cpu", patched, mode="cpu")
    with pytest.raises(PermissionError, match="CPU-only"):
        kaggle.run_stage(cpu, "hardware")


def test_partial_matrix_keeps_only_finished_cells(finished, tmp_path):
    evaluation = rebuilt(finished, tmp_path, lambda work: shutil.rmtree(work / "stages/cell-07"))
    assert evaluation["missing_stages"] == ["cell-07"] and not evaluation["matrix_complete"]
    result = evaluation["analysis"]
    short, = [level for level in result["levels"] if level["repeats"] == 2]
    assert short["metrics"] is None and len(result["cells"]) == 17
    assert short["concurrency"] not in result["targets"][short["target"]]["sustained"]


# Packages

def test_packages_are_found_anywhere_and_verified(tmp_path):
    data = package.pack({"a/empty.py": b"", "b.txt": b"text"})
    digest = hashlib.sha256(data).hexdigest()
    with pytest.raises(FileNotFoundError, match="Kaggle unpacks .zip"):
        archive.find_package(tmp_path, "x.bin", digest)
    (tmp_path / "datasets/owner/name").mkdir(parents=True)
    target = tmp_path / "datasets/owner/name/x.bin"
    target.write_bytes(data[:-1] + b"?")
    with pytest.raises(ValueError, match="reviewed SHA-256"):
        archive.find_package(tmp_path, "x.bin", digest)
    target.write_bytes(data)
    assert archive.find_package(tmp_path, "x.bin", digest) == target
    archive.safe_extract(target, tmp_path / "out", max_files=2, max_bytes=100)
    assert (tmp_path / "out/a/empty.py").read_bytes() == b""
    with pytest.raises(FileExistsError):
        archive.safe_extract(target, tmp_path / "out", max_files=2, max_bytes=100)


@pytest.mark.parametrize("name, mode, limits", [
    ("../x", 0o100644, {}), ("/x", 0o100644, {}), ("a\\x", 0o100644, {}), ("a//x", 0o100644, {}), ("x", 0o120777, {}),
    ("x", 0o100644, {"max_files": 0}), ("x", 0o100644, {"max_bytes": 3})])
def test_unsafe_archives_leave_nothing_behind(tmp_path, name, mode, limits):
    entry = zipfile.ZipInfo(name)
    entry.external_attr = mode << 16
    with zipfile.ZipFile(tmp_path / "x.bin", "w") as target:
        target.writestr(entry, b"text")
    with pytest.raises(ValueError):
        archive.safe_extract(tmp_path / "x.bin", tmp_path / "out", **{"max_files": 5, "max_bytes": 100, **limits})
    assert not (tmp_path / "out").exists() and not (tmp_path.parent / "x").exists()


def test_corrupted_content_is_removed(tmp_path):
    data = bytearray(package.pack({"a.txt": b"A" * 50}))
    data[data.index(b"A" * 50)] = ord("B")
    (tmp_path / "x.bin").write_bytes(data)
    with pytest.raises(zipfile.BadZipFile, match="CRC"):
        archive.safe_extract(tmp_path / "x.bin", tmp_path / "out", max_files=5, max_bytes=100)
    assert not (tmp_path / "out").exists()


def test_wrong_adapter_is_refused(patched, tmp_path, monkeypatch):
    context = new_context(tmp_path, patched)
    monkeypatch.setattr(kaggle, "ADAPTER_SHA256", {name: "0" * 64 for name in shared.adapter.ADAPTER_FILES})
    with pytest.raises(ValueError, match="not the validated v4"):
        kaggle.run_stage(context, "inputs")


# Compatibility checks

@pytest.mark.parametrize("text", [
    "", "garbage", INVENTORY * 2, INVENTORY.replace("Tesla T4", "Tesla P100"), INVENTORY.replace(GPUS[1], GPUS[0]),
    INVENTORY + INVENTORY.splitlines()[0].replace("0, ", "2, ", 1), INVENTORY.replace("15360", "[N/A]")])
def test_unsupported_gpus_are_refused(text):
    with pytest.raises(ValueError):
        archive.parse_inventory(text)


def test_the_first_free_t4_is_selected():
    gpus = archive.parse_inventory(INVENTORY.replace("14912", "2000", 1))
    assert archive.select_gpu(gpus)["index"] == 1 and len(gpus) == 2
    with pytest.raises(ValueError, match="free enough"):
        archive.select_gpu(archive.parse_inventory(INVENTORY.replace("14912", "2000")))


GOOD_HOST = ((3, 13, 16), ("glibc", "2.35"), {**archive.SYSTEM_VERSIONS, "torch": "2.11.0+cu130"}, 50 * 1024**3)


@pytest.mark.parametrize("position, value, expected", [
    (0, (3, 12, 11), "python_3.12.11"), (1, ("glibc", "2.31"), "glibc"), (1, ("", ""), "glibc"),
    (2, {**archive.SYSTEM_VERSIONS, "torch": "2.12.0+cu130"}, "torch_2.12.0"), (2, {}, "torch_None"), (3, 1024, "disk")])
def test_unsupported_images_stop_before_downloading(position, value, expected):
    assert kaggle.host_problems(*GOOD_HOST) == []
    host = list(GOOD_HOST)
    host[position] = value
    assert any(expected in problem for problem in kaggle.host_problems(*host))


@pytest.mark.parametrize("change", [
    {"python": "3.12.1"}, {"torch_cuda": "12.6"}, {"torch_inside_environment": True}, {"requirement_problems": ["x is missing"]},
    {"versions": {**PROBE["versions"], "vllm": "0.24.0"}}, {"versions": {**PROBE["versions"], "torch": "2.10.0"}}, {"gpu": None},
    *({"gpu": {**PROBE["gpu"], **change}} for change in (
        {"count": 2}, {"uuid": GPUS[1]}, {"capability": [6, 0]}, {"fp16_kernel": False}, {"vllm_device": "Tesla P100"}))])
def test_runtime_differences_are_refused(change):
    gpu = archive.select_gpu(archive.parse_inventory(INVENTORY))
    assert archive.runtime_problems(PROBE, gpu) == []
    assert archive.runtime_problems({**PROBE, **change}, gpu)


def test_requirement_check_follows_extras_and_stops_at_torch():
    needs = {"vllm": ["torch==2.11.0", "web[fast]>=2", 'tool; python_version < "3"', "gone"], "web": ['speed<1; extra == "fast"', "base"],
             "torch": ["not-inspected"], "speed": None, "base": None}
    found = {"torch": "2.11.0+cu130", "web": "2.1", "speed": "1.5", "base": "1"}

    def version(name):
        if name not in found:
            raise importlib.metadata.PackageNotFoundError(name)
        return found[name]
    assert kaggle.requirement_problems("vllm", version, needs.get) == [
        "gone is missing (needed by vllm)", "speed 1.5 does not satisfy <1 (needed by web)"]


def test_child_output_never_mixes_with_results(tmp_path):
    script = "import sys; print('WARNING {'); print('noise', file=sys.stderr); open(sys.argv[1], 'w').write('{\"ok\": 1}')"
    kaggle.child([sys.executable, "-c", script, tmp_path / "out.json"], tmp_path / "log", timeout=20, env=ENV)
    assert json.loads((tmp_path / "out.json").read_text()) == {"ok": 1}
    assert "WARNING {" in (tmp_path / "log").read_text() and "noise" in (tmp_path / "log").read_text()
    with pytest.raises(RuntimeError, match="(?s)exit code 3.*reason"):
        kaggle.child([sys.executable, "-c", "print('reason'); raise SystemExit(3)"], tmp_path / "log2", timeout=20, env=ENV)
    with pytest.raises(subprocess.TimeoutExpired):
        kaggle.child(["sleep", "20"], tmp_path / "log3", timeout=.2, env=ENV)


STUBS = {
    "torch/__init__.py": """
class Tensor:
    dtype = "half"
    def __matmul__(self, other): return self
    def all(self): return True
class version: cuda = "13.0"
class Properties: name, uuid = "Tesla T4", "%s"
class cuda:
    get_device_properties = staticmethod(lambda i: Properties)
    device_count = staticmethod(lambda: 1)
    get_device_capability = staticmethod(lambda i: (7, 5))
float16 = "half"
randn = lambda *a, **k: Tensor()
isfinite = lambda value: value
""",
    "vllm/__init__.py": "",
    "vllm/platforms.py": "class current_platform: get_device_name = staticmethod(lambda i: 'Tesla T4')",
    "vllm-0.23.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: vllm\nVersion: 0.23.0\nRequires-Dist: absent-package\n",
    "huggingface_hub.py": """
import os, pathlib
def snapshot_download(name, revision, allow_patterns, token):
    root = pathlib.Path(os.environ["HF_HOME"]); root.mkdir()
    for item in allow_patterns: (root / item).write_bytes(b"x")
    return str(root)
""",
    "transformers.py": """
class AutoTokenizer:
    from_pretrained = classmethod(lambda cls, folder: cls())
    def apply_chat_template(self, messages, tokenize, add_generation_prompt): return " ".join(m["content"] for m in messages)
    def __call__(self, text, add_special_tokens): return {"input_ids": text.split()}
"""}


@pytest.mark.parametrize("prefix", ["", "GPU-"])
def test_commands_inside_the_new_environment(tmp_path, prefix):
    """The probe and model commands as real processes, against stand-ins for Torch, vLLM and the Hugging Face libraries."""
    for name, text in STUBS.items():
        path = tmp_path / "site" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace("%s", prefix + GPUS[0][4:]))

    def run(command, output):
        subprocess.run([sys.executable, "-m", "tensorramp_ml.inference_kaggle", command, "--output", str(tmp_path / output)], check=True,
                       env={**ENV, "PYTHONPATH": f"{tmp_path / 'site'}:{ENV['PYTHONPATH']}", "TENSORRAMP_PROBE_GPU": "1",
                            "HF_HOME": str(tmp_path / "hf")}, timeout=60)
        return json.loads((tmp_path / output).read_text())
    probe = run("probe", "probe.json")
    assert probe["gpu"] == PROBE["gpu"] and probe["versions"]["vllm"] == "0.23.0"
    assert probe["requirement_problems"] == ["absent-package is missing (needed by vllm)"]
    assert set(probe) == set(PROBE)
    model = run("fetch-model", "model.json")
    assert len(model["prompt_tokens"]) == 216 and min(model["prompt_tokens"]) > 100
    # Hashes are computed the way Git and Hugging Face publish them, so stand-in files are all recognized as wrong.
    assert model["files"]["config.json"] == {"git_blob_sha1": hashlib.sha1(b"blob 1\0x").hexdigest()}
    assert archive.model_problems(model["files"]) == sorted([*archive.MODEL_BLOBS, "model.safetensors"])


def test_credentials_do_not_reach_child_processes(tmp_path, monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "KAGGLE_USER_SECRETS_TOKEN", "HF_TOKEN", "MY_API_KEY"):
        monkeypatch.setenv(name, "x")
    assert not {"AWS_ACCESS_KEY_ID", "KAGGLE_USER_SECRETS_TOKEN", "HF_TOKEN", "MY_API_KEY"} & set(
        kaggle.Context(tmp_path, tmp_path, ROOT).environment())


# Provenance without an adapter

def test_base_only_provenance():
    arguments = matrix.server_arguments(None)
    value = shared.declared(server_arguments=arguments, adapter_name=None, adapter_sha256=None)
    assert Provenance.model_validate(value).adapter_name is None
    for change in ({"adapter_name": "x"}, {"adapter_sha256": shared.declared()["adapter_sha256"]},
                   {"server_arguments": matrix.server_arguments("/a")}):
        with pytest.raises(ValueError):
            Provenance.model_validate({**value, **change})


# Analysis

def report_with(finished, latencies_ms, failures=0, slo=None):
    """A validated report whose raw records were given exact timings, for hand-checked arithmetic."""
    context, _, _ = finished
    report = validate_report((context.work / "stages/pilot/report.json").read_bytes())
    warmup = [record for record in report.requests if record.phase == "warmup"]
    template = [record for record in report.requests if record.phase == "measured"][0]
    records, origin = [], max(record.end_ns for record in warmup)
    for index, latency in enumerate(latencies_ms):
        start, end = origin + index * 1000, origin + index * 1000 + int(latency * 1e6)
        failed = index < failures
        records.append(template.model_copy(update=dict(
            index=index, prompt_id=report.workload.prompt_for("measured", index).id, start_ns=start, connected_ns=start, end_ns=end,
            content_arrivals_ns=[start + (end - start) // 2, end], content_events=2, prompt_tokens=500, completion_tokens=128,
            outcome="timeout" if failed else "success")))
    workload = report.workload.model_copy(update={"slo": slo})
    return report.model_copy(update={"workload": workload, "requests": warmup + records, "summary": summarize(workload, warmup + records)})


def test_cell_metrics_by_hand(finished):
    report = report_with(finished, range(1, 41), failures=4, slo=matrix.SLO(latency_ms=22))
    cell = analysis.cell_metrics(report)
    metrics = cell["metrics"]
    # 36 successes with latencies 5..40 ms; nearest rank p90 is the 33rd value; p95 needs 40 samples.
    assert metrics["latency_ms_p90"] == 37 and metrics["latency_ms_p95"] is None
    assert cell["unavailable"]["latency_ms_p95"] == "insufficient_samples:36<40"
    assert metrics["slo_attainment"] == 18 / 40 and metrics["failure_rate"] == metrics["timeout_rate"] == .1
    window = report.summary.window_seconds.value
    assert metrics["input_tokens_per_second"] == 36 * 500 / window
    assert metrics["total_tokens_per_second"] == pytest.approx(36 * 628 / window)
    assert metrics["gpu_memory_peak_mib"] is None and cell["unavailable"]["gpu_memory_peak_mib"] == "not_sampled"
    assert {name for name, value in metrics.items() if value is None} == set(cell["unavailable"])


def test_telemetry_uses_only_the_measured_window(finished):
    report = report_with(finished, [1000] * 40)
    origin = datetime.fromisoformat(report.started_utc).timestamp()
    first = min(record.start_ns for record in report.requests if record.phase == "measured") / 1e9

    def sample(offset, **values):
        return json.dumps({"utc": datetime.fromtimestamp(origin + first + offset, timezone.utc).isoformat(), "monotonic_ns": 0, **values})
    gpu, errors = analysis.rows("\n".join([
        sample(-1, used_mib=9999, utilization_percent=1), sample(.2, used_mib=100, utilization_percent=50),
        sample(.5, error="timeout"), sample(.8, used_mib=120, utilization_percent=None), sample(5, used_mib=9999, utilization_percent=1)]))
    metrics = analysis.cell_metrics(report, gpu)["metrics"]
    assert errors == 1 and metrics["gpu_samples"] == 2
    assert (metrics["gpu_memory_peak_mib"], metrics["gpu_memory_median_mib"], metrics["gpu_utilization_mean_percent"]) == (120, 110, 50)


def test_saturation_and_overlap_rules():
    base = {name: 1.0 for name in ("ttft_ms_p50", "ttft_ms_p95", "tpot_ms_p50", "tpot_ms_p95", "latency_ms_p50", "latency_ms_p95",
                                   "requests_per_second", "output_tokens_per_second", "goodput_requests_per_second")}

    def cell(concurrency, attainment=1.0, failure=0, factor=1.0):
        return {"concurrency": concurrency, "metrics": {**{key: value * factor for key, value in base.items()},
                                                        "slo_attainment": attainment, "failure_rate": failure}}
    cells = [("base", cell(1, factor=f)) for f in (1, 1.1, 1.2)] + [("adapter", cell(1, factor=f)) for f in (1.15, 1.2, 1.3)]
    cells += [("base", cell(4, factor=2)) for _ in range(3)] + [("adapter", cell(4, a, factor=3)) for a in (1, .96, .94)]
    cells += [("base", cell(16, failure=f)) for f in (0, 0, .01)] + [("adapter", cell(16))]
    result = analysis.analyse(cells, 3)
    assert result["targets"]["base"] == {
        "sustained": [1, 4], "maximum_tested_sustained_concurrency": 4, "first_level_missing_slo": 16, "highest_tested_concurrency": 16,
        "relative_to_concurrency_1": result["targets"]["base"]["relative_to_concurrency_1"]}
    assert result["targets"]["base"]["relative_to_concurrency_1"]["4"]["ttft_ms_p95"] == pytest.approx(2 / 1.1)
    assert result["targets"]["adapter"]["sustained"] == [1] and result["targets"]["adapter"]["first_level_missing_slo"] == 4
    compared = result["adapter_relative_to_base"]
    assert set(compared) == {"1", "4"}              # one adapter repeat at 16 is not a finished level
    assert compared["1"]["ttft_ms_p50"]["ranges_overlap"] and not compared["4"]["ttft_ms_p50"]["ranges_overlap"]
    assert compared["4"]["ttft_ms_p50"]["ratio"] == 1.5


def test_server_metrics_are_read_or_null():
    text = 'vllm:num_requests_running{engine="0",model_name="a b"} 4.0\nvllm:num_requests_waiting_by_reason{reason="x"} 9\n' \
           'vllm:prompt_tokens_total{engine="0"} 1.5e+03\n'
    assert parse_metrics(text) == {"running": 4, "waiting": None, "kv_cache_usage": None, "preemptions": None,
                                   "prompt_tokens": 1500, "generation_tokens": None, "prefix_cache_hits": None}
    with pytest.raises(ValueError, match="no_known_metrics"):
        parse_metrics("python_info 1\n")
    assert set(analysis.log_facts("nothing").values()) == {None, False}


# Notebook

def notebook_cells():
    value = json.loads((ROOT / "notebooks" / package.NOTEBOOK).read_text())
    return value, ["".join(cell["source"]) for cell in value["cells"] if cell["cell_type"] == "code"]


def test_notebook_is_disabled_clean_and_covers_every_stage():
    value, cells = notebook_cells()
    assert all(cell["outputs"] == [] and cell["execution_count"] is None for cell in value["cells"] if cell["cell_type"] == "code")
    names = []
    for source in cells:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "run":
                names += [name for item in node.args if isinstance(item, ast.Constant) for name in kaggle.GROUPS.get(item.value, (item.value,))]
    assert names == [name for name in ("inputs", "hardware", "install", "runtime", "overhead", "model", *archive.STAGES[6:])]
    assert 'MODE = "off"' in cells[0] and "APPROVE_DOWNLOADS = False" in cells[0]
    with pytest.raises(PermissionError, match="disabled"):
        exec(compile(cells[0], "cell", "exec"), {})


def test_packages_and_notebook_are_current_and_pinned(monkeypatch):
    monkeypatch.setattr(archive, "ADAPTER_SHA256", REAL_ADAPTER)
    source = package.source_package()
    value, cells = notebook_cells()
    assert source == package.source_package() and hashlib.sha256(source).hexdigest() in cells[0]
    adapter = ROOT / "artifacts" / kaggle.ADAPTER_PACKAGE
    if package.ADAPTER.is_dir() and adapter.is_file():
        assert package.adapter_package() == adapter.read_bytes()
        assert hashlib.sha256(adapter.read_bytes()).hexdigest() in cells[0]


def test_setup_cell_runs_the_packaged_source_on_its_own(tmp_path):
    """The first cells in CPU mode, with Kaggle's folders moved to a temporary one and only the package importable."""
    if not (ROOT / "artifacts" / kaggle.ADAPTER_PACKAGE).is_file():
        pytest.skip("private adapter package is not present")
    _, cells = notebook_cells()
    mount = tmp_path / "kaggle/input/anything"
    mount.mkdir(parents=True)
    (mount / package.SOURCE_PACKAGE).write_bytes(package.source_package())
    shutil.copyfile(ROOT / "artifacts" / kaggle.ADAPTER_PACKAGE, mount / kaggle.ADAPTER_PACKAGE)
    script = cells[0].replace('MODE = "off"', 'MODE = "cpu"').replace("APPROVE_DOWNLOADS = False", "APPROVE_DOWNLOADS = True").replace(
        'STARTED_UTC = ""', f'STARTED_UTC = "{datetime.now(timezone.utc).isoformat()}"').replace('"/kaggle/', f'"{tmp_path}/kaggle/')
    # The stage command has no option for the input folder, so point the packaged default at the temporary one.
    script += f'''
code = "import sys, pathlib, tensorramp_ml.inference_kaggle as k; k.OVERHEAD_REQUESTS = 8; k.Context.input_root = pathlib.Path(sys.argv.pop(1)); k.Context.__init__.__defaults__ = (k.Context.input_root, *k.Context.__init__.__defaults__[1:]); k.main()"
run("hardware")
subprocess.run([sys.executable, "-c", code, str(INPUT), "run", "inputs", "overhead", "--work", str(WORK), "--runtime", str(RUNTIME), "--source", str(SOURCE)], env=ENV, check=True)
run("install", gpu=False)
'''
    (tmp_path / "cell.py").write_text(script)

    def execute():
        return subprocess.run([sys.executable, str(tmp_path / "cell.py")], cwd=tmp_path, capture_output=True, text=True, timeout=100,
                              env={"PATH": os.environ["PATH"]})
    first = execute()
    assert "Skipped: this stage needs the GPU session" in first.stdout, first.stderr
    assert "inputs: complete" in first.stdout and "overhead: complete" in first.stdout, first.stderr
    # This Mac is not a supported image, so the installer must stop before it downloads anything.
    assert first.returncode == 1 and "Unsupported Kaggle image" in first.stderr and "Stopped." in first.stderr
    work = tmp_path / "kaggle/working/tensorramp-vllm-v2-cpu-check"
    assert json.loads((work / "session.json").read_text())["mode"] == "cpu" and not (work / "stages/install/install.log").exists()
    second = execute()
    assert "inputs: already complete, files verified" in second.stdout, second.stderr


def test_lock_is_complete_hashed_and_leaves_torch_alone():
    lines = [line for line in (ROOT / kaggle.LOCK).read_text().splitlines() if not line.startswith("#")]
    names = [line.split("==")[0] for line in lines]
    assert all(re.fullmatch(r"[a-z0-9-]+==[0-9][^ ]* --hash=sha256:[0-9a-f]{64}", line) for line in lines)
    assert len(set(names)) == len(names) == 170 and "vllm==0.23.0" in " ".join(lines)
    assert not {*archive.SYSTEM_VERSIONS, "cuda-toolkit", "nvidia-cublas", "nvidia-cudnn-cu13"} & set(names)

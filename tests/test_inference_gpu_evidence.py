"""Manual GPU evidence class, matrix, adapter export and sampler. Fixtures only: no GPU, vLLM or model runs here."""
import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from tensorramp_ml import inference_adapter as adapter
from tensorramp_ml import inference_fake_server as fake
from tensorramp_ml import inference_matrix as matrix
from tensorramp_ml.inference_benchmark import request_body, run_benchmark
from tensorramp_ml.inference_gpu_sampler import GpuSampler
from tensorramp_ml.inference_spec import (GPU_NOTICE, NOTICE, Provenance, Report, Workload, argument, validate_report)
from tensorramp_ml.llm_data import SYSTEM, messages
from tensorramp_ml.llm_spec import QWEN, QWEN_REVISION

ROOT = Path(__file__).parents[1]
OLD_REPORT = ROOT / "tests/fixtures/inference-report-synthetic-3a7f03c.json"
EVIDENCE = ROOT / ".local/qlora-v4-evidence-verified-20251225/lora-validated/uninterrupted"
GPUS = [f"GPU-{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}" for digit in "ab"]
ENV = {"PYTHONPATH": f"{ROOT / 'backend'}:{ROOT / 'ml'}", "PATH": os.environ.get("PATH", "")}


def declared(**changes):
    return {**dict(
        attestation="self_reported", vllm_version="0.23.0", torch_version="2.11.0+cu130", cuda_version="13.0",
        driver_version="580.178.04", server_python_version="3.13.16",
        server_arguments=matrix.server_arguments("/work/adapter"), base_model=QWEN, base_model_revision=QWEN_REVISION,
        adapter_name=matrix.ADAPTER_NAME, adapter_sha256={name: "0" * 64 for name in adapter.ADAPTER_FILES},
        assigned_gpu_uuids=GPUS, selected_gpu_uuid=GPUS[0], session_started_utc="2026-12-26T10:00:00+00:00"), **changes}


PROVENANCE = Provenance.model_validate(declared())


@pytest.fixture
def unmarked(monkeypatch):
    """Make the fake server look like a real one: no marker, and vLLM's /version route."""
    start, get, version = fake._Handler._start, fake._Handler.do_GET, ["0.23.0"]

    def do_get(self):
        if self.path != "/version":
            return get(self)
        body = json.dumps({"version": version[0]}).encode()
        self._start(200, {"Content-Type": "application/json", "Content-Length": str(len(body))})
        self.wfile.write(body)
    monkeypatch.setattr(fake._Handler, "_start", lambda self, status, headers, marked=True: start(
        self, status, headers, marked=False))
    monkeypatch.setattr(fake._Handler, "do_GET", do_get)
    return version


def small(model=QWEN, **changes):
    value = matrix.make_workload("small", model, concurrency=2, measured=3, warmup=1).model_dump()
    return Workload.model_validate({**value, **changes})


def reply(index, body, *, prompt_tokens=512):
    """A fixed-length answer whose text depends on the target."""
    count = body["max_tokens"]
    steps = [fake.chunk("", role="assistant")] + [fake.chunk(f"{body['model']}{i} ") for i in range(4)]
    return fake.FakeResponse(steps + [fake.chunk("", finish_reason="length"), fake.usage(prompt_tokens, count), fake.DONE])


def both(responder=reply):
    return fake.serve((QWEN, matrix.ADAPTER_NAME), responder)


# Evidence classes

def test_reports_written_before_this_change_still_validate_unchanged():
    data = OLD_REPORT.read_bytes()
    report = validate_report(data)
    assert report.evidence_class == "synthetic" and report.client_cpu is None
    assert report.model_dump(mode="json") == json.loads(data)
    shipped = Workload.model_validate_json((ROOT / "configs/inference-synthetic-v1.json").read_bytes())
    assert shipped.sha256() == "add06e1e5274be9a1fd6cf12708b597daa076bed67d2940f016dd54095615190"
    assert not {"system", "distinct_prompts"} & set(shipped.model_dump())


def test_manual_gpu_report_is_labeled_self_reported(unmarked):
    with both() as server:
        report = run_benchmark(small(), server.url, provenance=PROVENANCE)
    assert validate_report(report.model_dump_json()) == report
    assert (report.evidence_class, report.evidence_notice) == ("manual_gpu", GPU_NOTICE)
    assert "not proof of hardware identity" in GPU_NOTICE and "synthetic_marker" not in report.endpoint
    assert "no GPU is involved" not in json.dumps(report.unavailable)
    assert {"provenance", "fixed_output", "targets"} <= set(report.methodology)
    assert report.summary.succeeded == 3 and report.client_cpu.scope == "client_process"


def test_neither_class_accepts_the_other_kind_of_server(unmarked, monkeypatch):
    with both() as server:
        with pytest.raises(ValueError, match="needs manual GPU mode"):
            run_benchmark(small(), server.url)
    monkeypatch.undo()
    with both() as server:
        with pytest.raises(ValueError, match="refusing to record it as GPU evidence"):
            run_benchmark(small(), server.url, provenance=PROVENANCE)
        assert server.bodies == []


def test_marker_appearing_mid_run_fails_the_request(unmarked, monkeypatch):
    unmarked_start = fake._Handler._start
    marked_start = lambda self, status, headers, marked=True: (  # noqa: E731
        headers.update({"X-TensorRamp-Synthetic": "other"}) if self.command == "POST" else None,
        unmarked_start(self, status, headers))
    monkeypatch.setattr(fake._Handler, "_start", marked_start)
    with both() as server:
        report = run_benchmark(small(), server.url, provenance=PROVENANCE)
    assert report.summary.failures == {"unapproved_endpoint": 3}
    assert {record.detail for record in report.requests} == {"synthetic_marker_present"}


def test_real_mode_checks_version_models_and_loopback(unmarked):
    with both() as server:
        with pytest.raises(ValueError, match="declared base model or adapter"):
            run_benchmark(small("another-model"), server.url, provenance=PROVENANCE)
        unmarked[0] = "0.22.0"
        with pytest.raises(ValueError, match="version differs"):
            run_benchmark(small(), server.url, provenance=PROVENANCE)
        assert server.bodies == []
    with fake.serve(QWEN) as server:
        with pytest.raises(ValueError, match="both the base model and the adapter"):
            run_benchmark(small(), server.url, provenance=PROVENANCE)
    with pytest.raises(ValueError, match="loopback"):
        run_benchmark(small(), "http://192.0.2.1:8000", provenance=PROVENANCE)


def test_classes_cannot_be_relabeled(unmarked):
    with both() as server:
        gpu = run_benchmark(small(), server.url, provenance=PROVENANCE).model_dump(mode="json")
    synthetic = json.loads(OLD_REPORT.read_bytes())
    for value in (
            {**synthetic, "evidence_class": "manual_gpu"}, {**synthetic, "evidence_notice": GPU_NOTICE},
            {**synthetic, "provenance": declared()},
            {**synthetic, "evidence_class": "manual_gpu", "evidence_notice": GPU_NOTICE, "provenance": declared()},
            {**gpu, "evidence_class": "synthetic"}, {**gpu, "evidence_notice": NOTICE},
            {**gpu, "unavailable": synthetic["unavailable"]}, {**gpu, "client_cpu": None},
            {key: item for key, item in gpu.items() if key != "provenance"}):
        with pytest.raises(ValidationError):
            Report.model_validate(value)
    with pytest.raises(ValueError, match="methodology"):
        validate_report(json.dumps({**gpu, "methodology": synthetic["methodology"]}))


@pytest.mark.parametrize("field", sorted(declared()))
def test_every_provenance_field_is_required(field):
    value = declared()
    del value[field]
    with pytest.raises(ValidationError, match=field):
        Provenance.model_validate(value)


def without(*items):
    return [item for item in matrix.server_arguments("/work/adapter") if item not in items]


@pytest.mark.parametrize("change", [
    {"vllm_version": ""}, {"driver_version": "unknown"}, {"attestation": "verified"},
    {"base_model_revision": "main"}, {"base_model_revision": "0" * 40},
    {"adapter_sha256": {"adapter_config.json": "0" * 64}}, {"adapter_name": "other"},
    {"assigned_gpu_uuids": []}, {"assigned_gpu_uuids": GPUS[:1] * 2}, {"selected_gpu_uuid": "GPU-A"},
    {"assigned_gpu_uuids": GPUS[1:]}, {"session_started_utc": "2026-12-26T10:00:00"},
    {"server_arguments": without("--no-enable-prefix-caching")}, {"server_arguments": without("--enable-lora")},
    {"server_arguments": ["0.0.0.0" if item == "127.0.0.1" else item for item in without()]},
    {"server_arguments": without() + ["--host", "0.0.0.0"]}, {"server_arguments": without() + ["--api-key=x"]},
])
def test_inconsistent_provenance_is_rejected(change):
    with pytest.raises(ValidationError):
        Provenance.model_validate(declared(**change))


def test_argument_reads_both_flag_forms():
    assert argument(["--host", "a"], "--host") == argument(["--host=a"], "--host") == "a"
    assert argument(["--host", "a", "--host=b"], "--host") is None and argument([], "--host") is None


# Prompt format and matrix

def test_benchmark_messages_match_the_training_layout():
    workload = matrix.pilot_workload()
    generated = matrix.rows(56)
    for prompt, row in zip(workload.prompts, generated):
        assert request_body(workload, prompt)["messages"] == messages(row)
    # Pinned literally too, so a change to the training layout is noticed here.
    row = {"schema": {"type": "object", "a": "\u00e9"}, "document": "Text"}
    assert messages(row) == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": 'JSON Schema:\n{"a": "\u00e9", "type": "object"}\nDocument:\nText'}]


def test_cells_are_complete_shuffled_reproducible_and_paired():
    slo = {"ttft_ms": 100, "latency_ms": 1000, "tpot_ms": 10}
    slo = matrix.SLO.model_validate(slo)
    found = matrix.cells(slo)
    keys = [(cell.target, cell.concurrency, cell.repeat) for cell in found]
    assert len(set(keys)) == 18 and [cell.index for cell in found] == list(range(18))
    assert found == matrix.cells(slo) and keys != sorted(keys)
    assert keys != [(c.target, c.concurrency, c.repeat) for c in matrix.cells(slo, seed=24)]
    assert keys[:3] == [('adapter', 4, 2), ('adapter', 4, 3), ('adapter', 1, 3)]
    for concurrency, measured in ((1, 40), (4, 200), (16, 200)):
        base, tuned = (matrix.cell_workload(target, concurrency, 1, slo) for target in ("base", "adapter"))
        assert (base.measured_requests, base.warmup_requests, base.max_run_seconds) == (measured, 16, 300)
        assert base.prompts_sha256() == tuned.prompts_sha256() and base.model != tuned.model
        assert base.ignore_eos and base.temperature == 0 and {p.max_tokens for p in base.prompts} == {128}
        used = [base.prompt_for("measured", i).content for i in range(measured)]
        used += [base.prompt_for("warmup", i).content for i in range(16)]
        assert len(set(used)) == measured + 16


def test_v1_definitions_are_kept_and_v2_changes_only_the_time_limit():
    # SLOs and workload hashes from the plan frozen in the first Kaggle run.
    slo = matrix.SLO(ttft_ms=320, latency_ms=1930, tpot_ms=14)
    old, new = matrix.cells(slo, version="v1"), matrix.cells(slo)
    assert old[0].workload_sha256 == "f45d4c9e3e4468d3eb6241e6a3f1d8fcacd5dd6062228723bfe0b7b093c420fe"
    assert old[17].workload_sha256 == "2b8e47b036ccdce2f451e025835045c45cb33750db64f6de9ed32ff4c2d3f986"
    assert [(c.target, c.concurrency, c.repeat) for c in old] == [(c.target, c.concurrency, c.repeat) for c in new]
    for concurrency in matrix.CONCURRENCY:
        a, b = (matrix.cell_workload("adapter", concurrency, 1, slo, version=version) for version in ("v1", "v2"))
        assert a.prompt_set_sha256() == b.prompt_set_sha256()
        assert b.model_dump() == {**a.model_dump(), "workload_id": b.workload_id, "max_run_seconds": 300}


def test_cell_times_seen_on_kaggle_fit_v2_but_not_v1():
    """First Kaggle run: mean latency at concurrency 4 was 0.95 s for the base pilot and 3.14 s for the adapter cells."""
    def pilot(latency):
        return SimpleNamespace(summary=SimpleNamespace(latency_ms=SimpleNamespace(mean=SimpleNamespace(value=latency))))
    seconds = matrix.cell_seconds(pilot(954), pilot(3140))
    assert seconds["adapter-c1"] == pytest.approx(56 * 3.14) and seconds["adapter-c4"] == pytest.approx(54 * 3.14)
    assert matrix.slow_cells(seconds, "v1") == ["adapter-c1", "adapter-c16", "adapter-c4"]
    assert matrix.slow_cells(seconds) == []
    # v1 looked at the base model only, which is why it started cells that could not finish.
    assert not [name for name in matrix.slow_cells(seconds, "v1") if name.startswith("base")]


def test_distinct_prompts_must_cover_every_request():
    value = small().model_dump()
    for change in ({"measured_requests": 4}, {"prompts": [dict(p, content="same") for p in value["prompts"]]}):
        with pytest.raises(ValidationError, match="one different prompt per request"):
            Workload.model_validate({**value, **change})


def test_pilot_freezes_slos_and_the_plan_detects_changes():
    with both() as server:
        report = run_benchmark(matrix.pilot_workload(), server.url)
    data = report.model_dump_json().encode()
    plan = matrix.freeze_plan(data)
    assert plan.pilot_report_sha256 == hashlib.sha256(data).hexdigest() and plan.pilot_evidence_class == "synthetic"
    p95 = report.summary.latency_ms.p95.value
    assert 2 * p95 <= plan.slo.latency_ms < 2 * p95 + 10
    saved = plan.model_dump(mode="json")
    loaded = matrix.load_plan(json.dumps(saved))
    assert matrix.planned_workload(loaded, 5).sha256() == plan.cells[5].workload_sha256
    assert matrix.planned_workload(loaded, 5).slo == plan.slo
    changed = copy.deepcopy(saved)
    changed["slo"]["latency_ms"] += 10
    reordered = {**saved, "cells": saved["cells"][::-1]}
    for value in (changed, reordered, {**saved, "order_seed": 1}):
        with pytest.raises(ValueError, match="do not match"):
            matrix.load_plan(json.dumps(value))


def test_unusable_pilot_cannot_set_slos():
    def short(index, body):
        return reply(index, {**body, "max_tokens": 100}, prompt_tokens=100)
    with both(short) as server:
        report = run_benchmark(matrix.pilot_workload(), server.url)
    assert matrix.cell_problems(report) == ["output_length_not_fixed", "prompt_tokens_missing_or_out_of_range"]
    with pytest.raises(ValueError, match="output_length_not_fixed"):
        matrix.freeze_plan(report.model_dump_json().encode())
    with pytest.raises(ValueError, match="not the pilot"):
        matrix.freeze_plan(OLD_REPORT.read_bytes())


@pytest.mark.parametrize("mode, stable, changed, applied", [
    ("applied", 8, 8, True), ("ignored", 8, 0, False), ("unstable", 0, 0, False)])
def test_adapter_check_separates_effect_from_nondeterminism(mode, stable, changed, applied):
    def responder(index, body):
        text = {"applied": body["model"], "ignored": "same", "unstable": str(index)}[mode]
        return fake.stream([text, "."], tokens=2)
    with both(responder) as server:
        base, tuned, again = (run_benchmark(matrix.check_workload(model), server.url)
                              for model in (QWEN, matrix.ADAPTER_NAME, QWEN))
    assert matrix.compare_outputs(base, tuned, again) == {
        "prompts": 8, "base_reproduced": stable, "adapter_changed": changed, "adapter_applied": applied}
    with pytest.raises(ValueError, match="base, adapter, base"):
        matrix.compare_outputs(base, base, again)


def test_matrix_script_rehearses_every_step_against_the_fake_server(tmp_path):
    def step(*arguments):
        return subprocess.run([sys.executable, str(ROOT / "scripts/inference_matrix.py"), *map(str, arguments)],
                              cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=60)
    with both() as server:
        assert step("pilot", "--endpoint", server.url, "--output", tmp_path / "pilot.json").returncode == 0
        assert step("freeze", "--pilot", tmp_path / "pilot.json", "--output", tmp_path / "plan.json").returncode == 0
        cell = step("cell", "--endpoint", server.url, "--plan", tmp_path / "plan.json", "--index", 0,
                    "--output", tmp_path / "cell.json")
        check = step("adapter-check", "--endpoint", server.url, "--output", tmp_path / "check.json")
        assert step("pilot", "--endpoint", server.url, "--manual-gpu", "--output", tmp_path / "x").returncode == 2
    assert cell.returncode == 0, cell.stderr
    assert check.returncode == 0 and json.loads(check.stdout)["adapter_applied"] is True
    report = validate_report((tmp_path / "cell.json").read_bytes())
    plan = matrix.load_plan((tmp_path / "plan.json").read_bytes())
    assert report.workload_sha256 == plan.cells[0].workload_sha256 and report.evidence_class == "synthetic"


# Adapter export

CONFIG = {"peft_type": "LORA", "task_type": "CAUSAL_LM", "base_model_name_or_path": QWEN, "revision": QWEN_REVISION,
          "r": 8, "lora_alpha": 16, "bias": "none", "lora_bias": False, "use_dora": False, "use_rslora": False,
          "fan_in_fan_out": False, "modules_to_save": None, "target_modules": ["v_proj", "q_proj"]}


def tensors(change=lambda header: None, fill=b"\x01"):
    header, offset = {"__metadata__": {"format": "pt"}}, 0
    for layer in range(adapter.LAYERS):
        for name, shape in adapter.SHAPES.items():
            size = 4 * shape[0] * shape[1]
            header[f"base_model.model.model.layers.{layer}.self_attn.{name}.weight"] = {
                "dtype": "F32", "shape": shape, "data_offsets": [offset, offset + size]}
            offset += size
    change(header)
    encoded = json.dumps(header).encode()
    return struct.pack("<Q", len(encoded)) + encoded + fill * offset


def exported(root, config=CONFIG, weights=None):
    root.mkdir()
    data = dict(zip(adapter.ADAPTER_FILES, (json.dumps(config).encode(), weights or tensors())))
    for name, content in data.items():
        (root / name).write_bytes(content)
    (root / adapter.MANIFEST).write_text(json.dumps(dict(
        schema_version="1", base_model=QWEN, base_model_revision=QWEN_REVISION, source_step=8,
        source_manifest_sha256="0" * 64, source_checkpoint_sha256="0" * 64,
        files={name: {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
               for name, content in data.items()})))
    return root


def test_adapter_folder_verification_and_tampering(tmp_path):
    hashes = adapter.verify_adapter(exported(tmp_path / "good"))
    assert Provenance.model_validate(declared(adapter_sha256=hashes)).adapter_sha256 == hashes
    for name in adapter.ADAPTER_FILES:
        root = exported(tmp_path / f"changed-{name}")
        content = bytearray((root / name).read_bytes())
        content[-1] ^= 1
        (root / name).write_bytes(content)
        with pytest.raises(ValueError, match="integrity"):
            adapter.verify_adapter(root)
    extra = exported(tmp_path / "extra")
    (extra / "state.pt").write_bytes(b"x")
    with pytest.raises(ValueError, match="Unexpected or missing"):
        adapter.verify_adapter(extra)
    (extra / "state.pt").unlink()
    (extra / "adapter_config.json").unlink()
    (extra / "adapter_config.json").symlink_to(tmp_path / "good/adapter_config.json")
    with pytest.raises(ValueError, match="regular files"):
        adapter.verify_adapter(extra)


@pytest.mark.parametrize("change", [
    {"r": 16}, {"target_modules": ["q_proj"]}, {"base_model_name_or_path": "other"}, {"revision": None},
    {"use_dora": True}, {"modules_to_save": ["lm_head"]}, {"rank_pattern": {"q_proj": 4}}, {"bias": "all"}])
def test_incompatible_adapter_configuration_is_rejected(tmp_path, change):
    with pytest.raises(ValueError, match="Unsupported adapter configuration"):
        adapter.verify_adapter(exported(tmp_path / "a", {**CONFIG, **change}))


def test_incompatible_adapter_tensors_are_rejected():
    first = "base_model.model.model.layers.0.self_attn.q_proj.lora_A.weight"
    for change, message in ((lambda h: h.pop(first), "names"), (lambda h: h.update(extra=h[first]), "names"),
                            (lambda h: h[first].update(dtype="F16"), "type, shape"),
                            (lambda h: h[first].update(shape=[896, 8]), "type, shape")):
        with pytest.raises(ValueError, match=message):
            adapter.check_tensors(tensors(change))
    with pytest.raises(ValueError, match="all-zero"):
        adapter.check_tensors(tensors(fill=b"\x00"))
    for data in (b"", b"\xff" * 64, tensors() + b"x"):
        with pytest.raises(ValueError):
            adapter.check_tensors(data)


@pytest.mark.skipif(not EVIDENCE.is_dir(), reason="local v4 evidence not present")
def test_real_v4_adapter_exports_without_deserializing_state(tmp_path, monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("state.pt must not be deserialized")
    import torch                                    # imports unpicklers itself, so load it before blocking them
    for name in ("pickle.Unpickler", "pickle.load", "pickle.loads"):
        monkeypatch.setattr(name, refuse)
    monkeypatch.setattr(torch, "load", refuse)
    output = tmp_path / "adapter"
    hashes = adapter.export_adapter(EVIDENCE, output)
    assert hashes["adapter_model.safetensors"] == "02befcabd1466512e15f3f9a17e62c6d3b36bb62edde59984646dc50dae49528"
    assert {path.name for path in output.iterdir()} == {*adapter.ADAPTER_FILES, adapter.MANIFEST}
    with pytest.raises(FileExistsError):
        adapter.export_adapter(EVIDENCE, output)
    with pytest.raises(ValueError, match="uninterrupted"):
        adapter.export_adapter(EVIDENCE.parent / "resumed", tmp_path / "other")


# GPU memory sampler

def fake_smi(tmp_path, body):
    path = tmp_path / "fake-smi"
    path.write_text(f"#!/bin/sh\nn=$(cat '{tmp_path}/n' 2>/dev/null || echo 0); echo $((n+1)) > '{tmp_path}/n'\n{body}\n")
    path.chmod(0o755)
    return str(path)


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def wait_for(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_sampler_records_failures_without_inventing_values(tmp_path):
    command = fake_smi(tmp_path, f'case $n in 1) exit 9;; 2) echo garbage;; 3) echo "{GPUS[1]}, 1, 2, 3";; '
                                 f'*) echo "{GPUS[0]}, $((100+n)), 15360, 50";; esac')
    output = tmp_path / "memory.jsonl"
    sampler = GpuSampler(output, GPUS[0], command=(command,), interval=.01).start()
    wait_for(lambda: sampler.samples >= 3)
    summary = sampler.stop()
    rows = lines(output)
    assert [row.get("error") for row in rows[:5]] == [None, "exit_9", "unexpected_output", "unexpected_output", None]
    assert all(("used_mib" in row) != ("error" in row) for row in rows)
    assert summary == {"samples": len(rows) - 3, "errors": 3, "peak_used_mib": rows[-1]["used_mib"]}
    times = [row["monotonic_ns"] for row in rows]
    assert times == sorted(times)
    time.sleep(.05)
    assert len(lines(output)) == len(rows)          # nothing is written after stop
    with pytest.raises(FileExistsError):
        GpuSampler(output, GPUS[0], command=(command,)).start()


@pytest.mark.parametrize("body, error", [("exit 1", "exit_1"), ("exec sleep 5", "timeout"), (None, "FileNotFoundError")])
def test_sampler_start_fails_when_the_gpu_cannot_be_read(tmp_path, body, error):
    command = str(tmp_path / "missing") if body is None else fake_smi(tmp_path, body)
    sampler = GpuSampler(tmp_path / "memory.jsonl", GPUS[0], command=(command,), timeout=.3 if error == "timeout" else 10)
    with pytest.raises(RuntimeError, match=error):
        sampler.start()
    assert lines(tmp_path / "memory.jsonl")[0]["error"] == error
    assert sampler.stop() == {"samples": 0, "errors": 1, "peak_used_mib": None}


def test_sampler_process_stops_on_signal(tmp_path):
    command = fake_smi(tmp_path, f'echo "{GPUS[0]}, 12000, 15360, [N/A]"')
    process = subprocess.Popen([sys.executable, "-m", "tensorramp_ml.inference_gpu_sampler", "--gpu-uuid", GPUS[0],
                                "--output", str(tmp_path / "memory.jsonl"), "--command", command, "--interval", ".05"],
                               env=ENV, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "sampling\n"
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=10)
    finally:
        process.kill()
    assert process.returncode == 0 and json.loads(output)["peak_used_mib"] == 12000


# Client CPU accounting

def test_client_cpu_covers_only_the_measured_phase():
    ticks = iter([5_000_000_000, 5_250_000_000])
    with both() as server:
        report = run_benchmark(small(), server.url, cpu_clock=lambda: next(ticks))
        assert run_benchmark(small(), server.url, server_in_process=True).client_cpu.scope == "client_and_fake_server"
    cpu = report.client_cpu
    assert cpu.cpu_seconds == .25 and cpu.mean_cores == .25 / cpu.wall_seconds
    assert cpu.wall_seconds >= report.summary.window_seconds.value
    changed = report.model_dump(mode="json")
    changed["client_cpu"]["mean_cores"] = .001
    with pytest.raises(ValidationError, match="add up"):
        Report.model_validate(changed)


def test_overhead_command_uses_a_separate_server_process(tmp_path):
    output = tmp_path / "overhead.json"
    done = subprocess.run([sys.executable, str(ROOT / "scripts/inference_overhead.py"), "--output", str(output),
                           "--concurrency", "4", "--requests", "8", "--max-cores", "1"],
                          cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    result = json.loads(output.read_text())
    assert result["evidence_class"] == "synthetic" and result["levels"][0]["failed"] == 0
    assert 0 < result["levels"][0]["client_mean_cores"] <= 1

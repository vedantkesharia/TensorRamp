"""Offline CPU fixture tests for the portable CUDA comparison package."""
import ast
import hashlib
import json
import runpy
import zipfile
from pathlib import Path

import pytest

from tensorramp_ml.artifacts import write_json
from tensorramp_ml.cuda_comparison import (
    _validate_hardware_session,
    export_comparison,
    import_comparison,
    validate_comparison,
)
from tensorramp_ml.llm_runner import run_workload
from tensorramp_ml.spec import digest
from test_llm import llm_fixture
from tensorramp.comparison_import import _validate_outer_archive

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def comparison(llm_fixture, tmp_path, monkeypatch):
    _, tokenizer, _, prepared, manifest, model = llm_fixture
    root = tmp_path / "comparison"
    root.mkdir()
    from tensorramp_ml import llm_runner
    runtime_fingerprint = llm_runner.runtime_fingerprint

    def fixture_runtime_fingerprint(device):
        return {
            **runtime_fingerprint(device),
            "execution_environment": "offline-cpu-fixture",
        }

    monkeypatch.setattr(llm_runner, "runtime_fingerprint", fixture_runtime_fingerprint)

    def run(name, **kwargs):
        telemetry = {"restore_seconds": None, "restore_verified": [], "checkpoint_seconds": []}
        result = run_workload(manifest, prepared, tokenizer, model(), root / name, telemetry=telemetry, **kwargs)
        telemetry.update(experiment_id=str(result.experiment_id), manifest_sha256=result.manifest_sha256)
        write_json(root / f"{name}.telemetry.json", telemetry)
        return result
    smoke = run("smoke", stop_at=1)
    baseline = {"manifest_sha256": digest(manifest.model_dump(mode="json")),
                "runtime": smoke.hardware, "evaluation": smoke.baseline}
    run("uninterrupted", baseline_record=baseline)
    run("interrupted", stop_at=2, baseline_record=baseline)
    run("resumed", resume=root / "interrupted/checkpoints/step-000002", trusted=True)
    write_json(root / "hardware.json", {
        "device": "offline-cpu-fixture",
        "execution_environment": "offline-cpu-fixture",
    })
    write_json(root / "session.json", {"fixture": True})
    return root


def test_comparison_lineage_timing_and_archive(comparison, tmp_path):
    report = validate_comparison(comparison, final_step=3, split_step=2, require_cuda=False)
    assert report["steps"] == 3 and report["adapter_max_absolute_difference"] == 0
    assert report["loss_absolute_differences"] == [0, 0, 0]
    archive = tmp_path / "comparison.zip"
    export_comparison(comparison, archive, final_step=3, split_step=2,
                      require_cuda=False, max_session_minutes=120)
    unpacked = tmp_path / "unpacked"
    import_comparison(archive, unpacked, final_step=3, split_step=2,
                      require_cuda=False, max_session_minutes=120)
    assert validate_comparison(unpacked, final_step=3, split_step=2, require_cuda=False) == report
    with pytest.raises(FileExistsError):
        import_comparison(archive, unpacked, final_step=3, split_step=2, require_cuda=False)
    broken = tmp_path / "corrupt.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(broken, "x") as target:
        for item in source.infolist():
            data = source.read(item)
            if item.filename == "hardware.json":
                data = b'{"corrupted":true}'
            target.writestr(item.filename, data)
    with pytest.raises(ValueError, match="integrity"):
        import_comparison(broken, tmp_path / "rejected", final_step=3, split_step=2, require_cuda=False)
    assert not (tmp_path / "rejected").exists()


def test_paired_comparison_archive_manifest_and_directory_are_bound(tmp_path):
    root = tmp_path / "pair"
    root.mkdir()
    files = {
        "comparison.json": b"{}",
        "lora-comparison.zip": b"lora archive",
        "qlora-comparison.zip": b"qlora archive",
    }
    records = {}
    for name, data in files.items():
        (root / name).write_bytes(data)
        records[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest = json.dumps(
        {"schema_version": 1, "files": records}, sort_keys=True,
    ).encode()
    (root / "comparison-manifest.json").write_bytes(manifest)
    archive_path = tmp_path / "paired.zip"
    with zipfile.ZipFile(archive_path, "x", compression=zipfile.ZIP_STORED) as target:
        for name, data in files.items():
            target.writestr(name, data)
        target.writestr("comparison-manifest.json", manifest)
    assert _validate_outer_archive(root, archive_path) == hashlib.sha256(
        archive_path.read_bytes()
    ).hexdigest()

    (root / "comparison.json").write_bytes(b'{"changed":true}')
    with pytest.raises(ValueError, match="does not match its manifest"):
        _validate_outer_archive(root, archive_path)


def test_comparison_rejects_bad_lineage(comparison):
    result_path = comparison / "resumed/result.json"
    result = json.loads(result_path.read_text())
    result["parent_checkpoint_sha256"] = "0" * 64
    result_path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="lineage"):
        validate_comparison(comparison, final_step=3, split_step=2, require_cuda=False)


def test_cuda_comparison_requires_approved_inventory_and_session(tmp_path):
    uuids = ["GPU-00000000-0000-0000-0000-000000000001",
             "GPU-00000000-0000-0000-0000-000000000002"]
    models = ["Tesla T4", "Tesla T4"]
    hardware = {
        "assigned_gpu_count": 2,
        "assigned_gpus": [
            {"uuid": uuids[0], "name": models[0]},
            {"uuid": uuids[1], "name": models[1]},
        ],
        "assigned_gpu_models": models,
        "selected_gpu_uuid": uuids[0],
        "selected_gpu": "Tesla T4",
        "unselected_assigned_gpu_uuids": [uuids[1]],
        "cuda_visible_gpu_uuids": [uuids[0]],
        "visible_gpu_count": 1,
        "free_GiB": 8.0,
        "torch": "2.11.0+cu130",
        "CUDA_build": "13.0",
        "driver": "580.178.04\n580.178.04",
    }
    runtime = {
        "device": "cuda",
        "execution_environment": "kaggle",
        "visible_gpu_count": 1,
        "assigned_gpu_count": 2,
        "assigned_gpu_models": models,
        "assigned_gpu_uuids": uuids,
        "selected_gpu_uuid": uuids[0],
        "gpu": "Tesla T4",
        "torch": hardware["torch"],
        "cuda": hardware["CUDA_build"],
        "driver": hardware["driver"],
    }
    (tmp_path / "hardware.json").write_text(json.dumps(hardware))
    (tmp_path / "session.json").write_text(json.dumps({
        "started_utc": "2026-12-23T02:24:04+00:00",
        "deadline_utc": "2026-12-23T03:09:04+00:00",
    }))
    _validate_hardware_session(tmp_path, runtime)
    runtime["selected_gpu_uuid"] = uuids[1]
    with pytest.raises(ValueError, match="Runtime does not match"):
        _validate_hardware_session(tmp_path, runtime)
    runtime["selected_gpu_uuid"] = uuids[0]
    hardware["cuda_visible_gpu_uuids"] = uuids
    (tmp_path / "hardware.json").write_text(json.dumps(hardware))
    with pytest.raises(ValueError, match="inventory"):
        _validate_hardware_session(tmp_path, runtime)
    hardware["cuda_visible_gpu_uuids"] = [uuids[0]]
    (tmp_path / "hardware.json").write_text(json.dumps(hardware))
    (tmp_path / "session.json").write_text(json.dumps({
        "started_utc": "2026-12-23T02:24:04+00:00",
        "deadline_utc": "2026-12-23T03:09:05+00:00",
    }))
    with pytest.raises(ValueError, match="45-minute"):
        _validate_hardware_session(tmp_path, runtime)
    _validate_hardware_session(tmp_path, runtime, max_session_minutes=120)
    (tmp_path / "session.json").write_text(json.dumps({
        "started_utc": "2026-12-23T02:24:04+00:00",
        "deadline_utc": "2026-12-23T04:24:04+00:00",
    }))
    _validate_hardware_session(tmp_path, runtime, max_session_minutes=120)
    (tmp_path / "session.json").write_text(json.dumps({
        "started_utc": "2026-12-23T02:24:04+00:00",
        "deadline_utc": "2026-12-23T04:24:05+00:00",
    }))
    with pytest.raises(ValueError, match="120-minute"):
        _validate_hardware_session(tmp_path, runtime, max_session_minutes=120)
    for invalid in (0, 121, True, 120.0):
        with pytest.raises(ValueError, match="Invalid approved session limit"):
            _validate_hardware_session(tmp_path, runtime, max_session_minutes=invalid)


def test_comparison_registry_import_is_atomic_and_idempotent(comparison, tmp_path, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tensorramp.models import (
        Artifact,
        ExperimentComparison,
        ExperimentResult,
        Job,
        ExecutionAttempt,
        TrackingOutbox,
    )
    import tensorramp.comparison_import as registry
    import tensorramp_ml.cuda_comparison as comparison_module

    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    parsed = make_url(url)
    if (parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test"
            or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.port != 55439
            or parsed.query):
        pytest.fail("Refusing non-dedicated test database")

    original_validate = comparison_module.validate_comparison

    def validate_cpu_fixture(root, **kwargs):
        kwargs.pop("require_cuda", None)
        return original_validate(root, require_cuda=False, **kwargs)

    monkeypatch.setattr(comparison_module, "validate_comparison", validate_cpu_fixture)
    monkeypatch.setattr(registry, "validate_comparison", validate_cpu_fixture)
    bundle = tmp_path / "comparison.zip"
    export_comparison(
        comparison, bundle, final_step=3, split_step=2, require_cuda=False
    )
    validated = tmp_path / "validated"
    import_comparison(
        bundle, validated, final_step=3, split_step=2, require_cuda=False
    )

    stage_ids = {
        stage: json.loads((validated / stage / "result.json").read_text())["experiment_id"]
        for stage in ("smoke", "uninterrupted", "interrupted", "resumed")
    }
    original_import = registry.import_result
    calls = 0

    def fail_after_two(session, job_id, directory, **kwargs):
        nonlocal calls
        result_id = original_import(session, job_id, directory, **kwargs)
        calls += 1
        if calls == 2:
            raise RuntimeError("injected registry transaction failure")
        return result_id

    monkeypatch.setattr(registry, "import_result", fail_after_two)
    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})
    try:
        with pytest.raises(RuntimeError, match="injected"):
            with Session(engine) as session, session.begin():
                registry.import_cuda_comparison(session, validated, bundle)
        with Session(engine) as session:
            assert session.scalars(
                select(ExperimentResult).where(ExperimentResult.id.in_(stage_ids.values()))
            ).all() == []
            assert session.scalars(
                select(ExperimentComparison).where(
                    ExperimentComparison.control_result_id.in_(stage_ids.values())
                )
            ).all() == []
            assert session.scalars(
                select(TrackingOutbox).where(
                    TrackingOutbox.result_id.in_(stage_ids.values())
                )
            ).all() == []

        monkeypatch.setattr(registry, "import_result", original_import)

        def import_once():
            with Session(engine) as session, session.begin():
                return registry.import_cuda_comparison(session, validated, bundle)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: import_once(), range(2)))
        assert first == second
        with Session(engine) as session:
            job = session.get(Job, first["job_id"])
            comparison_row = session.get(ExperimentComparison, first["comparison_id"])
            assert job.state == "queued" and job.lease_token == 0
            assert job.managed_result_required is False
            assert session.scalar(
                select(func.count()).select_from(ExecutionAttempt).where(
                    ExecutionAttempt.job_id == job.id
                )
            ) == 0
            assert comparison_row.job_id == job.id
            assert comparison_row.smoke_result_id == first["stage_result_ids"]["smoke"]
            assert comparison_row.control_result_id == first["stage_result_ids"]["uninterrupted"]
            assert comparison_row.interrupted_result_id == first["stage_result_ids"]["interrupted"]
            assert comparison_row.resumed_result_id == first["stage_result_ids"]["resumed"]
            expected_artifacts = 1
            for stage in ("smoke", "uninterrupted", "interrupted", "resumed"):
                result = session.get(
                    ExperimentResult, first["stage_result_ids"][stage]
                )
                expected_artifacts += len(result.result_metadata["artifacts"])
            tracking_events = list(session.scalars(select(TrackingOutbox).where(
                TrackingOutbox.job_id == job.id,
                TrackingOutbox.result_kind == "manual",
            )))
            assert len(tracking_events) == 4
            assert {event.payload["comparison"]["stage"] for event in tracking_events} == {
                "smoke", "uninterrupted", "interrupted", "resumed"
            }
            assert all(event.payload["execution_mode"] == "manual" for event in tracking_events)
            assert session.scalar(
                select(func.count()).select_from(Artifact).where(Artifact.job_id == job.id)
            ) == expected_artifacts
    finally:
        engine.dispose()


def test_source_package_and_notebook_generation(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_cuda_comparison.py"))
    package = module["build_package"](tmp_path / "cuda-comparison-source.zip")
    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        assert any(name.endswith("/cuda_comparison.py") for name in names)
        assert not any(".env" in name or "PROJECT_HANDOFF" in name or name.endswith(".pt") for name in names)
    for platform in ("kaggle", "colab"):
        notebook = module["build_notebook"](platform)
        text = "\n".join("".join(cell["source"]) for cell in notebook["cells"])
        for cell in notebook["cells"]:
            if cell["cell_type"] == "code":
                ast.parse("".join(cell["source"]))
                assert cell["outputs"] == []
        assert "SESSION_MINUTES" in text and "RUN_COMPARISON = False" in text
        assert 'WORK/"uninterrupted"' in text and 'WORK/"interrupted"' in text
        assert 'WORK/"resumed"' in text and "cuda_comparison" in text
        assert "cuda-comparison-source.zip" in text
        assert "Reusing validated completed stage:" in text
        assert "Partial stage exists; preserve evidence" in text
        assert "Existing baseline does not match the approved manifest and runtime" in text
        assert "export_comparison_or_verify(COMBINED)" in text
    kaggle_text = "\n".join("".join(cell["source"]) for cell in module["build_notebook"]("kaggle")["cells"])
    assert "SESSION_MINUTES = 45" in kaggle_text and "SESSION_MINUTES <= 45" in kaggle_text
    assert "len(assigned) not in (1,2)" in kaggle_text
    assert '"selected_gpu_uuid":uuid' in kaggle_text and '"assigned_gpus":assigned' in kaggle_text
    assert '"unselected_assigned_gpu_uuids"' in kaggle_text
    assert 'torch.cuda.device_count()!=1' in kaggle_text
    assert 'CUDA_VISIBLE_DEVICES=selected_gpu' in kaggle_text
    assert 'SOURCE_SHA256 = "fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998"' in kaggle_text
    assert "RUN_COMPARISON = True" in kaggle_text and "No run is approved" not in kaggle_text
    assert 'ENV,reserve=480' in kaggle_text
    notebook = module["build_notebook"]("kaggle")
    source_cell = "".join(notebook["cells"][3]["source"]).replace(
        "fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998",
        hashlib.sha256(package.read_bytes()).hexdigest())
    nodes = ast.parse(source_cell).body
    selected = [node for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef))
                or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ALLOWED" for t in node.targets))
                or (isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == "ALLOWED")]
    namespace = {"Path": Path, "json": json}
    exec(compile(ast.Module(body=selected, type_ignores=[]), "<bootstrap>", "exec"), namespace)
    mount = tmp_path / "mount"
    mount.mkdir()
    package.rename(mount / "cuda-comparison-source.zip")
    assert namespace["materialize_source"](mount, tmp_path / "source") > 0
    assert (tmp_path / "source/ml/tensorramp_ml/cuda_comparison.py").is_file()

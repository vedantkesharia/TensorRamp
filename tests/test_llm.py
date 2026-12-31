"""Offline randomly initialized tiny Qwen fixtures, never pretrained weights."""
import copy
import json
import os
import time
import threading

import pytest
from pydantic import ValidationError
from tensorramp_ml.llm_data import prepare_dataset, tokenize_row, parse_row
from tensorramp_ml.llm_eval import score_prediction
from tensorramp_ml.llm_spec import LLMConfig, FIXTURE, make_llm_manifest, validate_llm_manifest
from tensorramp_ml.llm_artifacts import validate_llm_bundle, validate_checkpoint
from tensorramp_ml.llm_runtime import download_data


@pytest.fixture
def llm_fixture(monkeypatch):
    torch = pytest.importorskip("torch")
    pytest.importorskip("peft")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_DATASETS_OFFLINE", "1")
    from tensorramp_ml.llm_fixture import create_fixture
    from tensorramp_ml.llm_spec import LLMConfig
    config = LLMConfig(tokenizer_revision="0"*40, dataset_revision="0"*40, device="cpu", precision="fp32",
                       rank=2, alpha=4, dropout=0.1, steps=3, accumulation=2, max_sequence_length=128,
                       max_new_tokens=4, train_examples=4, validation_examples=2, test_examples=2,
                       unseen_examples=2, gradient_checkpointing=False)
    tokenizer, raw, prepared, model = create_fixture(config)
    manifest = make_llm_manifest(config, prepared.fingerprint, model=FIXTURE, every_steps=2)
    return raw, tokenizer, config, prepared, manifest, model


def test_schema_and_json_metrics():
    expected = {"a": 1, "b": "x"}
    schema = {"type": "object", "required": ["a", "b"], "additionalProperties": False,
              "properties": {"a":{"type":"integer"}, "b":{"type":"string"}}}
    good = score_prediction(' { "b": "x", "a": 1 } ', expected, schema)
    assert good["valid_json"] and good["schema_compliant"] and good["exact_match"]
    wrong = score_prediction('{"a":true,"extra":0}', expected, schema)
    assert wrong["valid_json"] and not wrong["schema_compliant"] and wrong["missing_fields"] == wrong["incorrect_fields"] == wrong["extra_fields"] == 1
    for invalid in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}', '```json\n{}\n```'):
        assert not score_prediction(invalid, expected, schema)["valid_json"]
    assert score_prediction("null", expected, schema)["valid_json"]


def test_split_integrity_and_mask(llm_fixture):
    raw, tokenizer, config, prepared, manifest, _ = llm_fixture
    assert prepare_dataset(raw, tokenizer, config).fingerprint == prepared.fingerprint
    assert set(prepared.selection["ids"]["train"]).isdisjoint(prepared.selection["ids"]["validation"])
    row = prepared.train[0]
    assert row["input_ids"][:len(row["prompt_ids"])] == row["prompt_ids"]
    assert row["labels"][:len(row["prompt_ids"])] == [-100]*len(row["prompt_ids"])
    assert row["labels"][len(row["prompt_ids"]):] == row["input_ids"][len(row["prompt_ids"]):]
    assert tokenize_row(tokenizer, parse_row(raw["train"][0]), config.model_copy(update={"max_sequence_length":32})) is None
    bad = copy.deepcopy(raw)
    bad["test"][0]["document"] = raw["train"][0]["document"]
    with pytest.raises(ValueError, match="Duplicate document"):
        prepare_dataset(bad, tokenizer, config)
    bad = copy.deepcopy(raw)
    bad["test_unseen"][0]["doc_type"] = "email"
    with pytest.raises(ValueError, match="Unseen"):
        prepare_dataset(bad, tokenizer, config)
    with pytest.raises(ValueError):
        validate_llm_manifest(manifest.model_copy(update={"model_revision":"main"}))
    with pytest.raises(ValidationError):
        LLMConfig(target_modules=["q_proj", "q_proj"])
    with pytest.raises(PermissionError):
        download_data(config, FIXTURE)


@pytest.fixture
def llm_bundles(llm_fixture, tmp_path):
    from tensorramp_ml.llm_runner import run_workload
    _, tokenizer, config, prepared, manifest, model = llm_fixture
    a, b, c = [tmp_path/name for name in ("a", "b", "c")]
    full = run_workload(manifest, prepared, tokenizer, model(), a)
    partial = run_workload(manifest, prepared, tokenizer, model(), b, stop_at=2)
    final = run_workload(manifest, prepared, tokenizer, model(), c, resume=b/"checkpoints/step-000002", trusted=True)
    return manifest, full, partial, final, a, b, c


@pytest.fixture
def managed_llm_context(llm_bundles, monkeypatch):
    import os
    import shutil
    from pathlib import Path
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tensorramp.app import create_app
    from tensorramp.local_supervision import enroll

    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    parsed = make_url(url)
    if (parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test"
            or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.query):
        pytest.fail("Refusing non-dedicated test database")
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", url)
    root = Path(__file__).resolve().parents[1] / ".local" / ("managed-llm-test-" + uuid4().hex)
    paths = {name: root / name for name in ("store", "staging", "logs")}
    for path in paths.values():
        path.mkdir(parents=True)
    test_client = TestClient(create_app(url))
    with test_client:
        manifest = llm_bundles[0]
        response = test_client.post("/jobs", json=manifest.model_dump(mode="json"))
        assert response.status_code == 201
        job_id = response.json()["id"]
        group_id = str(uuid4())
        with Session(test_client.app.state.engine) as session, session.begin():
            enroll(session, job_id, group_id, retry_base_seconds=0)
        yield {
            "engine": test_client.app.state.engine, "job_id": job_id,
            "group_id": group_id, "manifest": manifest, "root": root, **paths,
        }
        _cleanup_managed_llm_test_job({
            "engine": test_client.app.state.engine, "job_id": job_id, "logs": paths["logs"],
        })
    shutil.rmtree(root)


def _cleanup_managed_llm_test_job(context):
    import os
    from sqlalchemy import func, select, text
    from sqlalchemy.orm import Session
    from tensorramp.domain import validate_transition
    from tensorramp.leases import reconcile_expired
    from tensorramp.models import Job, ResourceReservation

    job_id = context["job_id"]
    worker_pids = set()
    for path in context["logs"].glob("*.jsonl"):
        for line in path.read_text(errors="replace").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "worker_spawned" and event.get("job_id") == job_id:
                if type(event.get("pid")) is not int or event["pid"] <= 0:
                    raise RuntimeError("Managed test recorded an invalid worker process ID")
                worker_pids.add(event["pid"])
    for pid in worker_pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except OSError as error:
            raise RuntimeError("Cannot verify managed test worker termination") from error
        raise RuntimeError("Managed test worker remains alive; refusing to settle its job")

    with Session(context["engine"]) as session, session.begin():
        job = session.get(Job, job_id, with_for_update=True)
        if job is None:
            raise RuntimeError("Managed test job disappeared")
        active = session.scalar(select(ResourceReservation).where(
            ResourceReservation.job_id == job_id,
            ResourceReservation.state.in_(("reserved", "claimed")),
        ).with_for_update())
        if active is not None:
            raise RuntimeError("Managed test job has an active resource reservation")
        if job.state == "running":
            job.lease_expires_at = session.scalar(
                select(func.clock_timestamp() - text("interval '1 second'"))
            )
            if reconcile_expired(session, job_id) is None:
                raise RuntimeError("Could not reconcile the stopped managed test attempt")
        if job.state == "queued":
            validate_transition(job.state, "cancelled")
            job.state = "cancelled"
        elif job.state not in ("cancelled", "failed", "succeeded"):
            raise RuntimeError("Managed test job has an unknown lifecycle state")


@pytest.mark.parametrize(
    ("running", "worker_alive"),
    [(False, False), (True, False), (True, True)],
)
def test_managed_llm_test_cleanup_cancels_its_own_job(monkeypatch, tmp_path, running, worker_alive):
    import os
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tensorramp.app import create_app
    from tensorramp.leases import claim, register_worker
    from tensorramp.local_supervision import _ensure_group, _reserve, enroll
    from tensorramp.models import ExecutionAttempt, Job, ResourceReservation

    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    parsed = make_url(url)
    if (parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test"
            or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.query):
        pytest.fail("Refusing non-dedicated test database")
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", url)
    config = LLMConfig(tokenizer_revision="0" * 40, dataset_revision="0" * 40,
                       device="cpu", precision="fp32")
    manifest = make_llm_manifest(config, "c" * 64, model=FIXTURE)
    with TestClient(create_app(url)) as client:
        response = client.post("/jobs", json=manifest.model_dump(mode="json"))
        assert response.status_code == 201, response.text
        job_id, group_id = response.json()["id"], str(uuid4())
        paths = {name: tmp_path / name for name in ("store", "staging", "logs")}
        for path in paths.values():
            path.mkdir()
        _ensure_group(
            client.app.state.engine, group_id, str(paths["store"]),
            str(paths["staging"]), str(paths["logs"]), "macos-sandbox", None, 1,
        )
        with Session(client.app.state.engine) as session, session.begin():
            enroll(session, job_id, group_id, retry_base_seconds=0)
        launch = _reserve(client.app.state.engine, job_id, group_id, 15) if running else None
        if running:
            assert launch is not None
            with Session(client.app.state.engine) as session, session.begin():
                register_worker(session, launch["worker_id"], 0, simulated=True)
                assert claim(session, job_id, launch["worker_id"], 30,
                             launch_id=launch["launch_id"]) == 1
        context = {"engine": client.app.state.engine, "job_id": job_id, "logs": paths["logs"]}
        if worker_alive:
            log = paths["logs"] / "worker.jsonl"
            log.write_text(json.dumps({"type": "worker_spawned", "job_id": job_id, "pid": 8675309}) + "\n")
            with monkeypatch.context() as patch:
                patch.setattr(os, "kill", lambda _pid, _signal: None)
                with pytest.raises(RuntimeError, match="remains alive"):
                    _cleanup_managed_llm_test_job(context)
            with Session(client.app.state.engine) as session:
                assert session.get(Job, job_id).state == "running"
            log.unlink()
        _cleanup_managed_llm_test_job(context)
        with Session(client.app.state.engine) as session:
            assert session.get(Job, job_id).state == "cancelled"
            attempts = list(session.scalars(select(ExecutionAttempt).where(
                ExecutionAttempt.job_id == job_id)))
            assert [attempt.state for attempt in attempts] == (["expired"] if running else [])
            assert session.scalar(select(ResourceReservation).where(
                ResourceReservation.job_id == job_id,
                ResourceReservation.state.in_(("reserved", "claimed")),
            )) is None


def _start_managed_service(context, *, checkpoint_pause_seconds=0):
    import threading
    from tensorramp.local_supervision import run_service

    stop = threading.Event()
    errors = []

    def serve():
        try:
            run_service(
                context["engine"], stop, group_id=context["group_id"],
                store=context["store"], staging=context["staging"],
                logs=context["logs"], runtime="macos-sandbox",
                interval_seconds=0.05, lease_seconds=30, heartbeat_seconds=0.1,
                startup_seconds=15, checkpoint_pause_seconds=checkpoint_pause_seconds,
                on_event=context.setdefault("events", []).append,
            )
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return stop, thread, errors


def _wait_for_managed_job(context, predicate, timeout=90):
    import time
    from sqlalchemy.orm import Session
    from tensorramp.models import Job

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with Session(context["engine"]) as session:
            job = session.get(Job, context["job_id"])
            if predicate(job.state):
                return job.state
        time.sleep(0.05)
    paths = list(context["logs"].glob("*.jsonl")) + list(context["logs"].glob("*.stderr"))
    details = "\n".join(path.read_text(errors="replace")[-4000:] for path in paths)
    raise AssertionError(f"Managed job did not reach expected state; logs:\n{details}")


def _stop_managed_service(stop, thread, errors):
    stop.set()
    thread.join(timeout=20)
    assert not thread.is_alive(), "Managed local service did not stop"
    assert not errors, f"Managed local service failed: {[type(error).__name__ for error in errors]}"


def _print_managed_llm_metrics(context, *, recovery_seconds=None):
    if os.getenv("TENSORRAMP_MANAGED_METRICS") != "1":
        return
    from datetime import datetime
    from sqlalchemy.orm import Session
    from tensorramp.models import Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult

    events = list(context.get("events", [])) + [
        json.loads(line)
        for path in context["logs"].glob("*.jsonl")
        for line in path.read_text().splitlines()
        if line.strip()
    ]
    events = [event for event in events if event.get("job_id") == context["job_id"]]

    def seconds_between(start, end):
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()

    ready = max((event for event in events if event["type"] == "worker_ready"),
                key=lambda event: event["fencing_token"])
    fence = ready["fencing_token"]
    dispatch = next(event for event in events
                    if event["type"] == "broker_started" and event["launch_count"] == fence)
    checkpoint_events = [event for event in events
                         if event["type"] == "checkpoint_published" and event["fencing_token"] == fence]
    spawned = next((event for event in events
                    if event["type"] == "worker_spawned" and event["fencing_token"] == fence), None)

    with Session(context["engine"]) as session:
        job = session.get(Job, context["job_id"])
        latest = session.get(LatestCheckpoint, context["job_id"])
        checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id)
        result = session.query(ManagedResult).filter_by(job_id=context["job_id"]).one()
    metadata = result.result_metadata["result"]
    compute_seconds = sum(event["compute_wall_seconds"] for event in checkpoint_events)
    checkpoint_save_seconds = sum(event["checkpoint_save_seconds"] for event in checkpoint_events)
    checkpoint_publish_seconds = sum(event["publication_seconds"] for event in checkpoint_events)
    overhead_seconds = checkpoint_save_seconds + checkpoint_publish_seconds
    measurements = {
        "submission_to_dispatch_seconds": (
            None if recovery_seconds is not None
            else seconds_between(job.created_at.isoformat(), dispatch["time"])
        ),
        "dispatch_to_worker_ready_seconds": seconds_between(dispatch["time"], ready["time"]),
        "worker_initialization_seconds": ready.get("initialization_seconds"),
        "training_seconds": metadata["performance"]["training_seconds"],
        "input_tokens_per_second": metadata["performance"]["input_tokens_per_second"],
        "checkpoint_save_seconds": checkpoint_save_seconds,
        "checkpoint_publication_seconds": checkpoint_publish_seconds,
        "checkpoint_payload_bytes": sum(item["size"] for item in checkpoint.artifact_manifest),
        "checkpoint_overhead_percent": 100 * overhead_seconds / (compute_seconds + overhead_seconds),
        "checkpoint_restore_seconds": ready["restore_seconds"],
        "checkpoint_recovery_copy_seconds": spawned["recovery_copy_seconds"] if spawned else None,
        "peak_gpu_memory_bytes": metadata["memory"].get("peak_allocated_bytes"),
        "preserved_optimizer_updates": (
            metadata["starting_step"] if recovery_seconds is not None else 0
        ),
        "recomputed_optimizer_updates": 0,
        "recovery_completion_seconds_after_explicit_expiry": recovery_seconds,
        "recovery_detection_seconds": None,
        "resource_reclamation_seconds": None,
        "completed_steps": metadata["final_step"],
        "evaluation": {
            split: {
                "baseline": metadata["baseline"][split]["summary"],
                "fine_tuned": metadata["evaluation"][split]["summary"],
            }
            for split in ("validation", "test", "unseen")
        },
    }
    print("MANAGED_LLM_METRICS=" + json.dumps(measurements, sort_keys=True))


def test_managed_llm_local_worker_completes_and_matches_uninterrupted(llm_bundles, managed_llm_context):
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from safetensors.torch import load_file
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from tensorramp.models import Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult, ResourceReservation
    from tensorramp_ml.compare import assert_equal

    context = managed_llm_context
    stop, thread, errors = _start_managed_service(context)
    try:
        assert _wait_for_managed_job(context, lambda state: state == "succeeded") == "succeeded"
    finally:
        _stop_managed_service(stop, thread, errors)

    with Session(context["engine"]) as session:
        job = session.get(Job, context["job_id"])
        latest = session.get(LatestCheckpoint, context["job_id"])
        checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id)
        result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == context["job_id"]))
        active = session.scalar(select(ResourceReservation).where(
            ResourceReservation.job_id == context["job_id"],
            ResourceReservation.state.in_(("reserved", "claimed")),
        ))
        assert job.state == "succeeded" and job.managed_result_required
        assert checkpoint.step == context["manifest"].training_config["steps"]
        assert result.fencing_token == job.lease_token
        assert active is None
        metadata = result.result_metadata["result"]
        assert metadata["status"] == "completed"
        assert metadata["parameters"]["adapter_changed"]
        assert metadata["parameters"]["frozen_versions_unchanged"]
        assert len(metadata["history"]) == context["manifest"].training_config["steps"]
        managed_adapter = Path(unquote(urlsplit(checkpoint.uri).path)) / "adapter_model.safetensors"
        reference_adapter = llm_bundles[4] / "checkpoints" / f"step-{checkpoint.step:06d}" / "adapter_model.safetensors"
        assert_equal(load_file(managed_adapter), load_file(reference_adapter))
        _print_managed_llm_metrics(context)


def test_managed_llm_process_recovery_uses_new_fence_and_complete_checkpoint(
    llm_bundles, managed_llm_context
):
    import time
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy import func, select, text
    from sqlalchemy.orm import Session
    from tensorramp.leases import reconcile_expired
    from tensorramp.models import (
        ExecutionAttempt, Job, LatestCheckpoint, ManagedCheckpoint,
        ManagedResult, ResourceReservation,
    )
    from tensorramp_ml.compare import assert_equal
    from safetensors.torch import load_file

    context = managed_llm_context
    stop, thread, errors = _start_managed_service(context, checkpoint_pause_seconds=5)
    try:
        deadline = time.monotonic() + 60
        checkpoint_id = None
        while time.monotonic() < deadline:
            with Session(context["engine"]) as session:
                checkpoint = session.scalar(select(ManagedCheckpoint).where(
                    ManagedCheckpoint.job_id == context["job_id"],
                    ManagedCheckpoint.step == 2,
                ))
                if checkpoint is not None:
                    checkpoint_id = checkpoint.id
                    break
            time.sleep(0.05)
        assert checkpoint_id is not None, "Worker failed before its first optimizer-boundary checkpoint"
    finally:
        _stop_managed_service(stop, thread, errors)

    with Session(context["engine"]) as session:
        job = session.get(Job, context["job_id"])
        assert job.state == "running" and job.lease_token == 1
        assert session.get(LatestCheckpoint, context["job_id"]).checkpoint_id == checkpoint_id
        assert session.scalar(select(ResourceReservation).where(
            ResourceReservation.job_id == context["job_id"],
            ResourceReservation.state.in_(("reserved", "claimed")),
        )) is None

    with Session(context["engine"]) as session, session.begin():
        job = session.get(Job, context["job_id"], with_for_update=True)
        job.lease_expires_at = session.scalar(
            select(func.clock_timestamp() - text("interval '1 second'"))
        )
        assert reconcile_expired(session, context["job_id"]) == "queued"
    recovery_started = time.monotonic()
    stop, thread, errors = _start_managed_service(context)
    try:
        assert _wait_for_managed_job(context, lambda state: state == "succeeded") == "succeeded"
    finally:
        _stop_managed_service(stop, thread, errors)
    recovery_seconds = time.monotonic() - recovery_started

    with Session(context["engine"]) as session:
        attempts = list(session.scalars(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == context["job_id"],
        ).order_by(ExecutionAttempt.fencing_token)))
        latest = session.get(LatestCheckpoint, context["job_id"])
        final_checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id)
        intermediate = session.get(ManagedCheckpoint, checkpoint_id)
        result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == context["job_id"]))
        assert [attempt.state for attempt in attempts] == ["expired", "succeeded"], "\n".join(   # the fixture deletes the logs
            path.name + ": " + path.read_text(errors="replace")[-3000:] for path in sorted(context["root"].rglob("*"))
            if path.suffix in (".jsonl", ".stderr") and path.is_file())
        assert [attempt.fencing_token for attempt in attempts] == [1, 2]
        assert intermediate.step == 2 and final_checkpoint.step == 3
        assert final_checkpoint.parent_id == intermediate.id
        metadata = result.result_metadata["result"]
        assert result.fencing_token == 2 and metadata["starting_step"] == 2 and metadata["final_step"] == 3
        assert [step["step"] for step in metadata["history"]] == [1, 2, 3]
        assert metadata["checkpoints"] == [3]
        assert metadata["parameters"]["frozen_versions_unchanged"]
        assert recovery_seconds > 0
        managed_adapter = Path(unquote(urlsplit(final_checkpoint.uri).path)) / "adapter_model.safetensors"
        reference_adapter = llm_bundles[4] / "checkpoints" / "step-000003" / "adapter_model.safetensors"
        assert_equal(load_file(managed_adapter), load_file(reference_adapter))
        _print_managed_llm_metrics(context, recovery_seconds=recovery_seconds)


def test_fixture_checkpoint_equivalence_and_results(llm_bundles):
    from safetensors.torch import load_file
    from tensorramp_ml.compare import assert_equal
    import torch
    manifest, full, partial, final, a, b, c = llm_bundles
    assert full.parameters["adapter_changed"] and full.parameters["frozen_versions_unchanged"]
    assert partial.final_step == 2 and final.starting_step == 2 and final.final_step == 3
    assert [{k:v for k,v in r.items() if k!="seconds"} for r in full.history] == [{k:v for k,v in r.items() if k!="seconds"} for r in final.history]
    paths = [p/"checkpoints/step-000003" for p in (a,c)]
    assert_equal(load_file(paths[0]/"adapter_model.safetensors"), load_file(paths[1]/"adapter_model.safetensors"))
    states = [torch.load(p/"state.pt", weights_only=True, map_location="cpu") for p in paths]
    for key in ("optimizer","scheduler","scaler","rng","cursor","step"):
        assert_equal(states[0][key], states[1][key])
    assert validate_llm_bundle(c)[1] == final
    assert final.evaluation is not None


def test_frozen_parameters_and_checkpoint_corruption(llm_fixture, tmp_path):
    import torch
    from tensorramp_ml.llm_training import LLMTrainer
    from tensorramp_ml.llm_checkpoint import save, restore
    from tensorramp_ml.llm_runtime import runtime_fingerprint
    _, tokenizer, _, prepared, manifest, model = llm_fixture
    trainer = LLMTrainer(model(), tokenizer, prepared, manifest)
    before = [p.detach().clone() for p in trainer.frozen]
    trainer.train_step()
    assert trainer.evidence()["adapter_changed"]
    assert all(torch.equal(a,b) for a,b in zip(before, trainer.frozen))
    runtime = runtime_fingerprint("cpu")
    path = save(trainer, tmp_path, runtime)
    with pytest.raises(ValueError, match="trusted"):
        restore(trainer, path, runtime)
    with pytest.raises(ValueError, match="runtime"):
        validate_checkpoint(path, manifest, {**runtime, "torch":"different"})
    (path/"state.pt").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="integrity"):
        validate_checkpoint(path, manifest)
    (path/"checkpoint.json").unlink()
    with pytest.raises(ValueError, match="Missing"):
        validate_checkpoint(path, manifest)


@pytest.mark.parametrize("problem", ["path", "duplicate", "corrupt", "missing", "version"])
def test_bundle_rejects_invalid_artifact(llm_bundles, problem):
    _, _, _, _, _, _, root = llm_bundles
    path = root/"result.json"
    data = json.loads(path.read_text())
    if problem == "path":
        data["artifacts"][0]["path"] = "../outside"
    elif problem == "duplicate":
        data["artifacts"].append(data["artifacts"][0])
    elif problem == "corrupt":
        (root/"selection.json").write_bytes(b"{}")
    elif problem == "missing":
        (root/"checkpoints/step-000003/state.pt").unlink()
    else:
        data["schema_version"] = "99"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        validate_llm_bundle(root)


def test_existing_registry_import(llm_bundles):
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tensorramp.app import create_app
    from tensorramp.models import Artifact, ExperimentResult, TrackingOutbox
    from tensorramp.result_import import import_result

    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    parsed = make_url(url)
    if parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test" or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.query:
        pytest.fail("Refusing non-dedicated test database")
    manifest, _, _, result, _, _, root = llm_bundles
    with TestClient(create_app(url)) as client:
        response = client.post("/jobs", json=manifest.model_dump(mode="json"))
        assert response.status_code == 201
        job_id = response.json()["id"]
        engine = client.app.state.engine
        for _ in range(2):
            with Session(engine) as session, session.begin():
                assert import_result(session, job_id, root) == str(result.experiment_id)
        with Session(engine) as session:
            stored = session.get(ExperimentResult, str(result.experiment_id))
            assert stored.job_id == job_id and stored.result_metadata["schema_version"] == "2"
            assert session.scalar(select(func.count()).select_from(Artifact).where(Artifact.job_id == job_id)) == len(result.artifacts)
            events = list(session.scalars(select(TrackingOutbox).where(
                TrackingOutbox.result_id == str(result.experiment_id)
            )))
            assert len(events) == 1
            assert events[0].payload["execution_mode"] == "manual"
            assert events[0].payload["manifest"]["model_revision"] == manifest.model_revision
        path = root/"result.json"
        metadata = json.loads(path.read_text())
        metadata["duration_seconds"] += 1
        path.write_text(json.dumps(metadata))
        with pytest.raises(ValueError, match="Conflicting experiment identifier"):
            with Session(engine) as session, session.begin():
                import_result(session, job_id, root)
        with Session(engine) as session:
            assert session.get(ExperimentResult, str(result.experiment_id)).result_metadata["duration_seconds"] == result.duration_seconds


def test_managed_llm_checkpoint_publication(llm_bundles, tmp_path):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tensorramp.app import create_app
    from tensorramp.checkpoints import latest_for_recovery, publish
    from tensorramp.leases import claim, register_worker

    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    parsed = make_url(url)
    if parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test" or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.query:
        pytest.fail("Refusing non-dedicated test database")
    manifest, _, _, _, _, root, _ = llm_bundles
    store = tmp_path / "private-store"
    store.mkdir()
    worker, checkpoint_id = str(uuid4()), str(uuid4())
    with TestClient(create_app(url)) as client:
        job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
        engine = client.app.state.engine
        with Session(engine) as session, session.begin():
            register_worker(session, worker, 0, simulated=True)
            assert claim(session, job_id, worker, 300) == 1
        with Session(engine) as session, session.begin():
            assert publish(session, job_id=job_id, worker_id=worker, token=1,
                           checkpoint_id=checkpoint_id, parent_id=None,
                           source=root / "checkpoints/step-000002", store=store) == checkpoint_id
        with Session(engine) as session:
            checkpoint = latest_for_recovery(session, job_id)
            assert checkpoint.id == checkpoint_id and checkpoint.step == 2 and checkpoint.format_version == "2"


def test_fenced_managed_llm_result_and_final_checkpoint_recovery(llm_bundles, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tensorramp.app import create_app
    from tensorramp.checkpoints import publish
    from tensorramp.leases import claim, reconcile_expired, register_worker
    from tensorramp.managed_results import publish_final_llm_result
    from tensorramp.models import Job, ManagedResult

    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    parsed = make_url(url)
    if parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test" or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.query:
        pytest.fail("Refusing non-dedicated test database")
    manifest, _, _, _, full, partial, bundle = llm_bundles
    store = tmp_path / "private-store"
    store.mkdir()
    workers, checkpoint_id = [str(uuid4()), str(uuid4())], str(uuid4())
    with TestClient(create_app(url)) as client:
        job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
        engine = client.app.state.engine
        with Session(engine) as session, session.begin():
            for worker in workers:
                register_worker(session, worker, 0, simulated=True)
            assert claim(session, job_id, workers[0], 300) == 1
        with Session(engine) as session, session.begin():
            publish(session, job_id=job_id, worker_id=workers[0], token=1, checkpoint_id=checkpoint_id,
                    parent_id=None, source=bundle / "checkpoints/step-000003", store=store,
                    with_result=True)  # a last checkpoint that an older control plane saved alone
        def result(session, worker=0, token=1, source=bundle):
            return publish_final_llm_result(session, job_id=job_id, worker_id=workers[worker],
                                            token=token, checkpoint_id=checkpoint_id, bundle=source)
        with pytest.raises(ValueError, match="Completed LLM result"):
            with Session(engine) as session, session.begin():
                result(session, source=partial)
        with pytest.raises(ValueError, match="does not match the authoritative snapshot"):
            with Session(engine) as session, session.begin():
                result(session, source=full)
        adapter = bundle / "checkpoints/step-000003/adapter_model.safetensors"
        original = adapter.read_bytes()
        adapter.write_bytes(b"corrupt")
        try:
            with pytest.raises(ValueError, match="integrity"):
                with Session(engine) as session, session.begin():
                    result(session)
        finally:
            adapter.write_bytes(original)
        with Session(engine) as session, session.begin():
            session.get(Job, job_id).lease_expires_at = session.scalar(
                select(func.clock_timestamp() - text("interval '1 second'")))
        with pytest.raises(ValueError, match="lease"):
            with Session(engine) as session, session.begin():
                result(session)
        with Session(engine) as session, session.begin():
            assert reconcile_expired(session, job_id) == "queued"
            assert claim(session, job_id, workers[1], 300) == 2
        with pytest.raises(ValueError, match="lease"):
            with Session(engine) as session, session.begin():
                result(session)
        with pytest.raises(RuntimeError, match="rollback fixture"):
            with Session(engine) as session, session.begin():
                result(session, worker=1, token=2)
                raise RuntimeError("rollback fixture")
        with Session(engine) as session:
            assert session.get(Job, job_id).state == "running"
            assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is None
        barrier = Barrier(2)
        def publish_retry(_):
            barrier.wait(timeout=10)
            with Session(engine) as session, session.begin():
                return result(session, worker=1, token=2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(publish_retry, range(2)))
        assert ids[0] == ids[1]
        with Session(engine) as session:
            stored = session.get(ManagedResult, ids[0])
            assert stored.fencing_token == 2 and stored.checkpoint_id == checkpoint_id
            assert stored.result_metadata["result"]["baseline"]
            assert stored.result_metadata["result"]["evaluation"]
            assert stored.result_metadata["manifest"]["model_revision"] == manifest.model_revision
            assert session.get(Job, job_id).state == "succeeded"
        path = bundle / "result.json"
        metadata = json.loads(path.read_text())
        metadata["duration_seconds"] += 1
        path.write_text(json.dumps(metadata))
        with pytest.raises(ValueError, match="Conflicting managed result"):
            with Session(engine) as session, session.begin():
                result(session, worker=1, token=2)


def test_last_checkpoint_and_result_become_valid_together(llm_bundles, tmp_path):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp import managed_results, snapshot_lifecycle
    from tensorramp.app import create_app
    from tensorramp.checkpoints import publish
    from tensorramp.leases import claim, reconcile_expired, register_worker
    from tensorramp.models import Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult, SnapshotReservation
    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    assert make_url(url).database == "tensorramp_test"
    manifest, *_, bundle = llm_bundles
    store = (tmp_path / "store").resolve()
    store.mkdir()
    first_step = bundle / "checkpoints/step-000002"
    with TestClient(create_app(url)) as client:
        engine = client.app.state.engine
        store_id = snapshot_lifecycle.register_store(engine, store)

        def start():
            job_id, worker = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"], str(uuid4())
            with Session(engine) as session, session.begin():
                register_worker(session, worker, 0, simulated=True)
                assert claim(session, job_id, worker, 300) == 1
            return job_id, worker

        def complete(job_id, worker, checkpoint_id, parent_id, *, token=1, source=bundle, spoil=None):
            with Session(engine) as session, session.begin():
                done = managed_results.publish_llm_completion(session, job_id=job_id, worker_id=worker, token=token,
                    checkpoint_id=checkpoint_id, parent_id=parent_id, bundle=source, store=store)
                if spoil:
                    spoil(session, job_id)
                return done

        def state(job_id):
            with Session(engine) as session:
                latest = session.get(LatestCheckpoint, job_id)
                return (session.get(Job, job_id).state, latest and latest.checkpoint_id,
                        session.scalar(select(func.count()).select_from(ManagedCheckpoint).where(ManagedCheckpoint.job_id == job_id)),
                        session.scalar(select(func.count()).select_from(ManagedResult).where(ManagedResult.job_id == job_id)))

        def expire(session, job_id):
            session.get(Job, job_id, with_for_update=True).lease_expires_at = session.scalar(
                select(func.clock_timestamp() - text("interval '1 second'")))

        # A job whose only checkpoint is its last one, and an exact repeat after a lost answer.
        job_id, worker = start()
        only = str(uuid4())
        result = complete(job_id, worker, only, None)
        assert state(job_id) == ("succeeded", only, 1, 1)
        assert complete(job_id, worker, only, None) == result and state(job_id) == ("succeeded", only, 1, 1)
        # Repeats that say something else.
        for change in ({"checkpoint_id": str(uuid4())}, {"parent_id": str(uuid4())}, {"worker": str(uuid4())}, {"token": 2}):
            wrong = {"job_id": job_id, "worker": worker, "checkpoint_id": only, "parent_id": None, **change}
            with pytest.raises(ValueError):
                complete(**wrong)
        assert state(job_id) == ("succeeded", only, 1, 1)

        # Neither becomes visible when the transaction ends after both were written.
        job_id, worker = start()
        earlier, last = str(uuid4()), str(uuid4())
        if first_step.is_dir():
            with Session(engine) as session, session.begin():
                publish(session, job_id=job_id, worker_id=worker, token=1, checkpoint_id=earlier, parent_id=None, source=first_step, store=store)
        else:
            earlier = None
        before = state(job_id)

        def lose(*_):
            raise RuntimeError("connection lost")
        with pytest.raises(RuntimeError, match="connection lost"):
            complete(job_id, worker, last, earlier, spoil=lose)
        assert state(job_id) == before and before[0] == "running"
        # The wrong parent, an incomplete bundle, and authority that ended.
        with pytest.raises(ValueError):
            complete(job_id, worker, last, str(uuid4()))
        with pytest.raises(ValueError):
            complete(job_id, worker, last, earlier, source=llm_bundles[-2])
        with Session(engine) as session, session.begin():
            expire(session, job_id)
        with pytest.raises(ValueError, match="lease"):
            complete(job_id, worker, last, earlier)
        with Session(engine) as session, session.begin():
            assert reconcile_expired(session, job_id) == "queued"
        with pytest.raises(ValueError, match="lease"):
            complete(job_id, worker, last, earlier)
        assert state(job_id)[1:] == before[1:]
        with Session(engine) as session, session.begin():
            assert claim(session, job_id, worker, 300) == 2
        # The database itself refuses if the lease runs out between the last check and the commit.
        with pytest.raises(IntegrityError, match="lease is not current"):
            with Session(engine) as session, session.begin():
                session.execute(text("UPDATE training_jobs SET lease_expires_at = clock_timestamp() + interval '2 seconds' WHERE id = :id"), {"id": job_id})
                managed_results.publish_llm_completion(session, job_id=job_id, worker_id=worker, token=2, checkpoint_id=last,
                                                       parent_id=earlier, bundle=bundle, store=store)
                session.execute(text("SELECT pg_sleep(2.2)"))
        assert state(job_id)[1:] == before[1:]
        assert complete(job_id, worker, last, earlier, token=2) and state(job_id)[:2] == ("succeeded", last)

        # A cancellation at the very end. It locks the job like every cancellation: whoever comes second sees what the first one did.
        from concurrent.futures import ThreadPoolExecutor
        from tensorramp.models import ExecutionAttempt

        def cancel(hold=0):
            with Session(engine) as session, session.begin():
                job = session.get(Job, job_id, with_for_update=True)
                if job.state != "running":
                    return job.state
                attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id).with_for_update())
                job.state, attempt.state, job.lease_worker_id, job.lease_expires_at = "cancelled", "cancelled", None, None
                attempt.ended_at = session.scalar(select(func.clock_timestamp()))
                session.flush()
                locked.set()
                time.sleep(hold)
                return "cancelled"
        with ThreadPoolExecutor(1) as pool:
            job_id, worker = start()
            only, asked, locked = str(uuid4()), [], threading.Event()

            def between(*_):
                asked.append(pool.submit(cancel))
                time.sleep(0.5)
                assert not asked[0].done(), "it has to wait for the end of the publication"
            assert complete(job_id, worker, only, None, spoil=between)
            assert asked[0].result(timeout=10) == "succeeded" and state(job_id) == ("succeeded", only, 1, 1)

            job_id, worker = start()
            first = pool.submit(cancel, 0.5)
            assert locked.wait(10)
            with pytest.raises(ValueError, match="lease"):
                complete(job_id, worker, str(uuid4()), None)
            assert first.result(timeout=10) == "cancelled" and state(job_id) == ("cancelled", None, 0, 0)

        # Copies of refused publications are known, unused and can be reclaimed; the ones in use stay.
        with Session(engine) as session, session.begin():
            rows = session.scalars(select(SnapshotReservation).where(SnapshotReservation.store_id == store_id)).all()
            used = set(session.scalars(select(ManagedCheckpoint.uri).where(ManagedCheckpoint.uri.in_([row.uri for row in rows]))))
            assert len(rows) > len(used) > 0
            for row in rows:
                row.created_at = session.scalar(select(func.clock_timestamp() - text("interval '1 day'")))
        report = snapshot_lifecycle.collect(engine, store, dry_run=False, grace_seconds=60)
        assert {item["status"] for item in report["items"]} == {"deleted"} and len(report["items"]) == len(rows) - len(used)
        assert {path.as_uri() for path in store.iterdir()} == used


def test_a_last_checkpoint_alone_is_refused_by_the_control_plane(llm_bundles, tmp_path):
    """An agent from before the correction sends it alone. Taken, it would end the job: no program can start at its last step."""
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session
    from tensorramp import managed_results, snapshot_lifecycle
    from tensorramp.app import create_app
    from tensorramp.checkpoints import publish
    from tensorramp.leases import claim, register_worker
    from tensorramp.models import Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult
    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL test URL not configured")
    manifest, _, _, _, _, partial, bundle = llm_bundles
    first, final = partial / "checkpoints/step-000002", bundle / "checkpoints/step-000003"
    store = (tmp_path / "store").resolve()
    store.mkdir()
    with TestClient(create_app(url)) as client:
        engine = client.app.state.engine
        snapshot_lifecycle.register_store(engine, store)
        for earlier in (None, str(uuid4())):  # also a job with a single checkpoint
            job, worker, last = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"], str(uuid4()), str(uuid4())
            with Session(engine) as session, session.begin():
                register_worker(session, worker, 0, simulated=True)
                assert claim(session, job, worker, 300) == 1

            def save(checkpoint, parent, source):
                with Session(engine) as session, session.begin():
                    publish(session, job_id=job, worker_id=worker, token=1, checkpoint_id=checkpoint, parent_id=parent, source=source, store=store)
            if earlier:
                save(earlier, None, first)
            before = set(store.iterdir())
            with pytest.raises(ValueError, match="only together with its result"):
                save(last, earlier, final)
            assert set(store.iterdir()) == before, "nothing of a refused checkpoint is copied"
            with Session(engine) as session:
                latest = session.get(LatestCheckpoint, job)
                assert (latest and latest.checkpoint_id) == earlier and session.get(Job, job).state == "running"
                assert session.get(ManagedCheckpoint, last) is None
            with Session(engine) as session, session.begin():
                assert managed_results.publish_llm_completion(session, job_id=job, worker_id=worker, token=1, checkpoint_id=last,
                                                              parent_id=earlier, bundle=bundle, store=store)
            with Session(engine) as session:
                assert session.get(Job, job).state == "succeeded" and session.get(LatestCheckpoint, job).checkpoint_id == last
                assert session.scalar(select(func.count()).select_from(ManagedResult).where(ManagedResult.job_id == job)) == 1

        # The control plane was replaced after the old one took the last checkpoint and before the old agent sent its result,
        # which names no parent. It is accepted, but only with exactly the bytes of that checkpoint.
        job, worker, one, last = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"], str(uuid4()), str(uuid4()), str(uuid4())
        with Session(engine) as session, session.begin():
            register_worker(session, worker, 0, simulated=True)
            assert claim(session, job, worker, 300) == 1
        save(one, None, first)
        with Session(engine) as session, session.begin():
            publish(session, job_id=job, worker_id=worker, token=1, checkpoint_id=last, parent_id=one, source=final, store=store, with_result=True)

        def complete(parent, source=bundle):
            with Session(engine) as session, session.begin():
                return managed_results.publish_llm_completion(session, job_id=job, worker_id=worker, token=1, checkpoint_id=last,
                                                              parent_id=parent, bundle=source, store=store)
        with pytest.raises(ValueError, match="Conflicting checkpoint publication"):
            complete(str(uuid4()))
        with pytest.raises(ValueError, match="does not match the authoritative snapshot"):
            complete(None, llm_bundles[4])
        assert complete(None) == complete(None)
        with Session(engine) as session:
            assert session.get(Job, job).state == "succeeded" and session.get(ManagedCheckpoint, last).parent_id == one


def test_safe_archive_transfer(llm_bundles, tmp_path):
    import zipfile
    from tensorramp_ml.llm_transfer import export_bundle, import_archive
    root = llm_bundles[-1]
    package = tmp_path/"valid.zip"
    output = tmp_path/"unpacked"
    export_bundle(root, package)
    import_archive(package, output)
    assert validate_llm_bundle(root) == validate_llm_bundle(output)
    bad = tmp_path/"bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("../outside.txt", "bad")
    with pytest.raises(ValueError, match="Unsafe ZIP"):
        import_archive(bad, tmp_path/"rejected")
    assert not (tmp_path/"outside.txt").exists()


def test_kaggle_chain_verifies_actual_cpu_fixture_ancestry_without_claiming_gpu(llm_bundles, tmp_path):
    from tensorramp_ml.kaggle_pilot import validate_chain, _export_chain, _unpack_chain
    manifest, _, partial, final, _, b, c = llm_bundles
    actual, results = validate_chain(b.parent, (b.name,c.name), ((0,2),(2,3)), require_kaggle=False)
    assert actual == manifest and results == [partial, final]
    package, output = tmp_path/"combined.zip", tmp_path/"verified"
    _export_chain(b.parent, package, (b.name,c.name), ((0,2),(2,3)), require_kaggle=False)
    _unpack_chain(package, output, (b.name,c.name), ((0,2),(2,3)), require_kaggle=False)
    assert validate_chain(output, (b.name,c.name), ((0,2),(2,3)), require_kaggle=False) == (actual,results)
    with pytest.raises(ValueError, match="approved Kaggle"):
        validate_chain(b.parent, (b.name,c.name), ((0,2),(2,3)))
    path = c/"result.json"
    result = json.loads(path.read_text())
    result["parent_checkpoint_sha256"] = "0"*64
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="ancestry"):
        validate_chain(b.parent, (b.name,c.name), ((0,2),(2,3)), require_kaggle=False)

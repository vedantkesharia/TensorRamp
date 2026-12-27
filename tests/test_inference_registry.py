"""Inference registry and its tracking events on real PostgreSQL, with a rehearsed archive from the stand-in server.

Registered evidence cannot be deleted, so each test uses new random identities instead of cleaning up.
"""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import uuid
import zipfile

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tensorramp import inference_import_cli, tracking
from tensorramp import inference_registry as registry
from tensorramp.app import create_app
from tensorramp.models import (Artifact, ExperimentResult, InferenceBenchmark, InferenceBenchmarkCell, Job, TrackingOutbox)
from tensorramp_ml import inference_archive as archive
from test_mlflow_tracking import _new_event, local_mlflow  # noqa: F401
from test_vllm_kaggle import REAL_ADAPTER, ROOT, edit, finished, no_leftover_servers, other_revision, patched  # noqa: F401

TEST_URL = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_URL, reason="dedicated PostgreSQL test URL not configured")
V1 = ROOT / "vllm output/tensorramp-vllm-benchmark-v1-20261226T062238Z-partial.zip"
V2 = ROOT / "vllm output/tensorramp-vllm-benchmark-v2-20261226T232400Z-complete.zip"
real_archives = pytest.mark.skipif(not (V1.is_file() and V2.is_file()), reason="private Kaggle evidence is not present")


@pytest.fixture
def engine():
    url = make_url(TEST_URL)
    if (url.drivername != "postgresql+psycopg" or url.database != "tensorramp_test"
            or url.host not in ("localhost", "127.0.0.1", "::1") or url.query):
        pytest.fail("Refusing non-dedicated TensorRamp test database")
    result = create_engine(TEST_URL, connect_args={"connect_timeout": 3})
    yield result
    result.dispose()


@pytest.fixture
def reviewed(finished, monkeypatch):
    """Accept the rehearsal's packages; outside tests only the two reviewed uploads are accepted."""
    context, path, _ = finished
    session = json.loads((context.work / "session.json").read_bytes())
    monkeypatch.setattr(registry, "SOURCE_PACKAGES", {"v2": session["source_package_sha256"]})
    monkeypatch.setattr(registry, "ADAPTER_PACKAGE", session["adapter_package_sha256"])
    return context, path


def exported(context, tmp_path, change):
    """Change unpacked evidence, make its hashes consistent again and export it like the notebook does."""
    work = shutil.copytree(context.work, tmp_path / "work")
    change(work)
    for record in work.glob("stages/*/stage.json"):
        edit(record, lambda value: value.update(files=archive.stage_files(record.parent)))
    return archive.export_archive(work, tmp_path)[0]


def rewritten(path, target, changes, rehash=True):
    """The same ZIP with changed members, and matching manifest hashes if `rehash`."""
    with zipfile.ZipFile(path) as source:
        members = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(members["archive-manifest.json"])
    for name, change in changes.items():
        value = json.loads(members[name]) if name != "archive-manifest.json" else manifest
        change(value)
        if name != "archive-manifest.json":
            members[name] = json.dumps(value).encode()
            if rehash:
                manifest["files"][name] = {"sha256": archive.hashlib.sha256(members[name]).hexdigest(),
                                           "size": len(members[name])}
    members["archive-manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(target, "w") as out:
        for name, data in members.items():
            out.writestr(name, data)
    return target


def fresh(evidence, **changes):
    """The same measurements under a new random identity."""
    unique = lambda: uuid.uuid4().hex * 2
    return registry.seal({**copy.deepcopy(evidence.benchmark), "id": str(uuid.uuid4()), "run_sha256": unique(),
                          "archive_sha256": unique(), "adapter_model_sha256": unique(), **changes}, copy.deepcopy(evidence.cells))


def add_training(session, model_sha256):
    """A registered training result whose checkpoint has these adapter weights."""
    result_id, path = str(uuid.uuid4()), "checkpoints/step-000008/adapter_model.safetensors"
    job = Job(id=str(uuid.uuid4()), idempotency_key=f"inference-test:{uuid.uuid4()}", request_hash="b" * 64, state="queued",
              specification={})
    session.add(job)
    session.flush()
    session.add(ExperimentResult(id=result_id, job_id=job.id, result_sha256="c" * 64,
                                 result_metadata={"artifacts": [{"path": path, "sha256": model_sha256}]}))
    artifact_id = str(uuid.uuid5(uuid.UUID(result_id), path))
    session.add(Artifact(id=artifact_id, job_id=job.id, uri="file:///private/adapter", sha256=model_sha256))
    session.flush()
    return result_id, artifact_id


def store(engine, evidence):
    with Session(engine) as session, session.begin():
        add_training(session, evidence.benchmark["adapter_model_sha256"])
    with Session(engine) as session, session.begin():
        return registry.register(session, evidence)


def counts(engine, benchmark_id):
    with Session(engine) as session:
        return tuple(session.scalar(select(func.count()).select_from(table).where(column == benchmark_id)) for table, column in (
            (InferenceBenchmark, InferenceBenchmark.id), (InferenceBenchmarkCell, InferenceBenchmarkCell.benchmark_id),
            (TrackingOutbox, TrackingOutbox.result_id)))


@pytest.fixture
def evidence(reviewed):
    return registry.read_evidence(reviewed[1])


# Reading and refusing archives (no database)

def test_complete_archive_becomes_registry_rows(reviewed, finished):
    evidence = registry.read_evidence(reviewed[1])
    row, analysis = evidence.benchmark, finished[2]["analysis"]
    assert (row["completeness"], row["evidence_class"], row["cell_count"]) == ("complete", "manual_gpu", 21)
    assert row["archive_sha256"] == archive.sha256(reviewed[1])
    assert {(c["server"], c["target"], c["concurrency"], c["repeat"]) for c in evidence.cells} == {
        *(("lora", t, c, r) for t in ("base", "adapter") for c in (1, 4, 16) for r in (1, 2, 3)),
        *(("base", "base", c, 1) for c in (1, 4, 16))}
    by_name = {cell["name"]: cell for cell in evidence.cells}
    assert [by_name[name]["metrics"] for name in archive.CELLS] == json.loads(json.dumps([c["metrics"] for c in analysis["cells"]]))
    report = json.loads((reviewed[0].work / "stages/cell-07/report.json").read_bytes())
    assert by_name["cell-07"]["workload_id"] == report["workload"]["workload_id"]
    assert by_name["cell-07"]["report_sha256"] == archive.sha256(reviewed[0].work / "stages/cell-07/report.json")


def test_reading_twice_gives_the_same_identity(reviewed, tmp_path):
    moved = shutil.copyfile(reviewed[1], tmp_path / "renamed.zip")
    first, second = registry.read_evidence(reviewed[1]), registry.read_evidence(moved)
    assert first.cells == second.cells
    assert {k for k in first.benchmark if first.benchmark[k] != second.benchmark[k]} == {"archive_name", "archive_uri"}


def test_corrupted_and_foreign_files_are_rejected(reviewed, tmp_path):
    path, target = reviewed[1], tmp_path / "x.zip"
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    cases = [bytes(data), path.read_bytes()[:-200], b"", b"not a zip",
             (ROOT / "tests/fixtures/inference-report-synthetic-3a7f03c.json").read_bytes()]
    for content in cases:
        target.write_bytes(content)
        with pytest.raises(registry.RejectedEvidence):
            registry.read_evidence(target, allow_partial=True)
    link = tmp_path / "link.zip"
    link.symlink_to(path)
    with pytest.raises(registry.RejectedEvidence):
        registry.read_evidence(link)


@pytest.mark.parametrize("changes, rehash", [
    ({"stages/cell-03/report.json": lambda v: v["summary"].update(succeeded=1)}, False),        # hash no longer matches
    ({"evaluation.json": lambda v: v["analysis"]["levels"][0].update(concurrency=2)}, True),    # summary was edited
    ({"evaluation.json": lambda v: v.update(status="partial")}, True),
    ({"archive-manifest.json": lambda v: v.update(evidence_class="synthetic")}, True),
    ({"archive-manifest.json": lambda v: v.update(execution="managed")}, True),
])
def test_altered_archives_are_rejected(reviewed, tmp_path, changes, rehash):
    with pytest.raises(registry.RejectedEvidence, match="validation failed"):
        registry.read_evidence(rewritten(reviewed[1], tmp_path / "x.zip", changes, rehash), allow_partial=True)


@pytest.mark.parametrize("change, reason", [
    (other_revision, "inconsistent"),
    (lambda work: edit(work / "stages/inputs/adapter.json", lambda v: v["files"].update({"adapter_config.json": "0" * 64})),
     "inconsistent"),
    (lambda work: edit(work / "stages/cell-03/report.json", lambda v: v.update(evidence_class="synthetic")), "inconsistent"),
    (lambda work: shutil.rmtree(work / "stages/adapter-check"), "lacks the checks"),
])
def test_consistent_looking_but_wrong_evidence_is_rejected_even_as_partial(reviewed, tmp_path, change, reason):
    with pytest.raises(registry.RejectedEvidence, match=reason):
        registry.read_evidence(exported(reviewed[0], tmp_path, change), allow_partial=True)


def test_only_reviewed_packages_are_accepted(finished):
    with pytest.raises(registry.RejectedEvidence, match="reviewed source"):
        registry.read_evidence(finished[1])


def test_missing_cells_need_an_explicit_choice(reviewed, tmp_path):
    path = exported(reviewed[0], tmp_path, lambda work: shutil.rmtree(work / "stages/cell-05"))
    with pytest.raises(registry.RejectedEvidence, match="partial"):
        registry.read_evidence(path)
    evidence = registry.read_evidence(path, allow_partial=True)
    assert evidence.benchmark["completeness"] == "partial" and evidence.benchmark["cell_count"] == 20
    assert evidence.benchmark["id"] != registry.read_evidence(reviewed[1]).benchmark["id"]


# Registration

@needs_database
def test_registration_is_atomic_and_repeatable(engine, evidence):
    evidence = fresh(evidence)
    benchmark_id, created = store(engine, evidence)
    assert created and counts(engine, benchmark_id) == (1, 21, 1)
    with Session(engine) as session, session.begin():
        assert registry.register(session, evidence) == (benchmark_id, False)
    assert counts(engine, benchmark_id) == (1, 21, 1)
    with Session(engine) as session:
        stored = registry.detail(session, benchmark_id)
        assert all(stored[key] == value for key, value in evidence.benchmark.items() if key not in registry.HIDDEN)
        assert session.get(InferenceBenchmark, benchmark_id).serving == evidence.benchmark["serving"]
        event = session.scalar(select(TrackingOutbox).where(TrackingOutbox.result_id == benchmark_id))
        assert (event.result_kind, event.job_id, event.state) == ("inference", None, "pending")
        assert "file://" not in json.dumps(event.payload) and "/Users/" not in json.dumps(event.payload)


@needs_database
def test_concurrent_imports_create_one_record(engine, evidence):
    evidence = fresh(evidence)
    with Session(engine) as session, session.begin():
        add_training(session, evidence.benchmark["adapter_model_sha256"])

    def attempt(_):
        with Session(engine) as session, session.begin():
            return registry.register(session, evidence)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert {identity for identity, _ in results} == {evidence.benchmark["id"]}
    assert sorted(created for _, created in results) == [False] * 7 + [True]
    assert counts(engine, evidence.benchmark["id"]) == (1, 21, 1)


@needs_database
def test_conflicting_content_is_refused_and_changes_nothing(engine, evidence):
    first = fresh(evidence)
    benchmark_id, _ = store(engine, first)
    same = {key: first.benchmark[key] for key in ("id", "run_sha256", "archive_sha256", "adapter_model_sha256")}
    other_archive = fresh(evidence, **{**same, "archive_sha256": uuid.uuid4().hex * 2})
    other_identity = fresh(evidence, archive_sha256=same["archive_sha256"], adapter_model_sha256=same["adapter_model_sha256"])
    changed = copy.deepcopy(first)
    changed.cells[0]["metrics"]["ttft_ms_p50"] = 1.
    for conflict in (other_archive, other_identity, registry.seal(changed.benchmark, changed.cells)):
        with pytest.raises(registry.ConflictingEvidence):
            with Session(engine) as session, session.begin():
                registry.register(session, conflict)
    with Session(engine) as session:
        assert registry.detail(session, benchmark_id)["evidence_sha256"] == first.benchmark["evidence_sha256"]
    assert counts(engine, benchmark_id) == (1, 21, 1)


@needs_database
@pytest.mark.parametrize("step", ["cells", "event"])
def test_failure_during_registration_leaves_nothing(engine, evidence, monkeypatch, step):
    evidence = fresh(evidence)
    if step == "cells":
        evidence.cells[-1]["succeeded"] = evidence.cells[-1]["offered"] + 1       # the last row breaks a constraint
    else:
        real = registry.enqueue_inference
        monkeypatch.setattr(registry, "enqueue_inference", lambda *a, **k: (real(*a, **k), 1 / 0))
    with pytest.raises((DBAPIError, ZeroDivisionError)):
        store(engine, evidence)
    assert counts(engine, evidence.benchmark["id"]) == (0, 0, 0)


@needs_database
def test_unknown_adapter_has_no_lineage_and_is_refused(engine, evidence):
    evidence = fresh(evidence)
    with pytest.raises(registry.RejectedEvidence, match="training result"):
        with Session(engine) as session, session.begin():
            registry.register(session, evidence)
    assert counts(engine, evidence.benchmark["id"]) == (0, 0, 0)


@needs_database
def test_registered_evidence_is_immutable(engine, evidence):
    benchmark_id, _ = store(engine, fresh(evidence))
    with Session(engine) as session:
        cell = {column.name: getattr(session.get(InferenceBenchmarkCell, (benchmark_id, "cell-00")), column.name)
                for column in InferenceBenchmarkCell.__table__.columns}
    statements = [
        text("UPDATE inference_benchmarks SET completeness='partial' WHERE id=:id"),
        text("DELETE FROM inference_benchmarks WHERE id=:id"),
        text("UPDATE inference_benchmark_cells SET succeeded=0 WHERE benchmark_id=:id"),
        text("DELETE FROM inference_benchmark_cells WHERE benchmark_id=:id"),
        text("UPDATE tracking_outbox SET payload='{}' WHERE result_id=:id"),
        text("TRUNCATE inference_benchmark_cells"),
    ]
    for statement in statements:
        with pytest.raises(DBAPIError, match="immutable"):
            with engine.begin() as connection:
                connection.execute(statement, {"id": benchmark_id} if ":id" in str(statement) else {})
    with pytest.raises(DBAPIError, match="cells do not match"):     # a later extra cell
        with Session(engine) as session, session.begin():
            session.add(InferenceBenchmarkCell(**{**cell, "name": "extra", "repeat": 4}))
    assert counts(engine, benchmark_id) == (1, 21, 1)


@needs_database
def test_database_refuses_mislabelled_benchmarks(engine, evidence):
    def cut(item):
        item.cells[0]["state"] = "cut_off"

    cases = [(dict(evidence_class="synthetic"), None, "evidence_class"), (dict(evidence_class="managed_gpu"), None, "evidence_class"),
             (dict(cell_count=20), lambda item: item.cells.pop(), "complete_cells"),
             (dict(completeness="partial", cell_count=20), None, "cells do not match"), ({}, cut, "cells do not match")]
    for changes, change, message in cases:
        item = fresh(evidence, **changes)
        if change:
            change(item)
        with pytest.raises(DBAPIError, match=message):
            store(engine, item)
        assert counts(engine, item.benchmark["id"]) == (0, 0, 0)
    with pytest.raises(DBAPIError, match="tracking_outbox_job_required"):       # training events still need a job
        with Session(engine) as session, session.begin():
            tracking._insert_event(session, {"event_key": f"manual-result:{uuid.uuid4()}", "result_kind": "manual",
                                             "job_id": None, "result_id": str(uuid.uuid4())})


@needs_database
def test_command_registers_once_and_reports_refusals(engine, reviewed, tmp_path, monkeypatch, capsys):
    with Session(engine) as session, session.begin():
        add_training(session, archive.ADAPTER_SHA256["adapter_model.safetensors"])
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", TEST_URL)
    assert [inference_import_cli.main([str(reviewed[1])]) for _ in range(2)] == [0, 0]
    first, second = map(json.loads, capsys.readouterr().out.splitlines())
    assert first["created"] and not second["created"] and first["benchmark_id"] == second["benchmark_id"]
    (tmp_path / "bad.zip").write_bytes(b"bad")
    assert inference_import_cli.main([str(tmp_path / "bad.zip")]) == 1
    assert "Not registered" in capsys.readouterr().err


# Tracking

def runs_of(state, benchmark_id):
    found = {}
    for run_id, run in state.runs.items():
        tags = {item["key"]: item["value"] for item in run["data"]["tags"]}
        if tags.get("tensorramp.result_id") == benchmark_id:
            found[run["info"]["run_id"]] = (run, tags)
    return found


def event_of(engine, benchmark_id):
    with Session(engine) as session:
        return session.scalar(select(TrackingOutbox).where(TrackingOutbox.result_id == benchmark_id))


@needs_database
def test_delivery_builds_one_run_tree_and_keeps_training_apart(engine, evidence, local_mlflow):
    state, uri = local_mlflow
    evidence = fresh(evidence)
    benchmark_id, _ = store(engine, evidence)
    training_job, training_result, training_event, *_ = _new_event(engine)
    event = event_of(engine, benchmark_id)
    report = tracking.drain_outbox(engine, uri, limit=2, backfill=False, event_ids=[event.id, training_event])
    assert (report["delivered"], report["retried"], report["dead"]) == (2, 0, 0)
    parent = event_of(engine, benchmark_id).remote_run_id
    runs = runs_of(state, benchmark_id)
    assert len(runs) == 10 and len(state.runs) == 11
    assert "mlflow.parentRunId" not in runs[parent][1]
    children = {run_id: value for run_id, value in runs.items() if run_id != parent}
    assert all(tags["mlflow.parentRunId"] == parent for _, tags in children.values())
    names = {experiment["name"]: experiment["experiment_id"] for experiment in state.experiments.values()}
    assert set(names) == {tracking.INFERENCE_EXPERIMENT, f"TensorRamp/{training_job}"}
    assert {run["info"]["experiment_id"] for run, _ in runs.values()} == {names[tracking.INFERENCE_EXPERIMENT]}
    seen = set()
    for run, tags in children.values():
        params = {item["key"]: item["value"] for item in run["data"]["params"]}
        server, target = ("lora" if params["serving.lora_enabled"] == "true" else "base"), params["serving.target"]
        seen.add((server, target, int(params["serving.concurrency"])))
        cells = [c for c in evidence.cells if (c["server"], c["target"], str(c["concurrency"])) == (
            server, target, params["serving.concurrency"])]
        logged = {(m["key"], m["step"]): m["value"] for m in run["data"]["metrics"]}
        assert {(k, c["repeat"]): v for c in cells for k, v in c["metrics"].items() if v is not None}.items() <= logged.items()
        assert all(params[f"repeat.{c['repeat']}.report_sha256"] == c["report_sha256"] for c in cells)
        assert ("adapter.name" in params) == (target == "adapter")
        assert tags["tensorramp.workload_type"] == "inference" and tags["tensorramp.execution_mode"] == "manual"
    assert len(seen) == 9
    # Publishing the same event again changes nothing.
    before = copy.deepcopy(state.runs)
    assert tracking.MLflowRESTClient(uri).publish(event.payload, event.payload_sha256) == parent
    assert state.runs == before


@needs_database
def test_interrupted_delivery_resumes_without_duplicates(engine, evidence, local_mlflow, monkeypatch):
    state, uri = local_mlflow
    benchmark_id, _ = store(engine, fresh(evidence))
    event = event_of(engine, benchmark_id)
    state.outage = True
    assert tracking.drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event.id])["retried"] == 1
    assert counts(engine, benchmark_id) == (1, 21, 1) and event_of(engine, benchmark_id).state == "pending"
    state.outage, applied, real = False, [], tracking.MLflowRESTClient._apply_payload

    def dies_at_the_fifth_run(self, run_id, payload, payload_hash):
        applied.append(run_id)
        if len(applied) == 5:
            raise tracking.TrackingError("tracking-transport-error")
        real(self, run_id, payload, payload_hash)

    def ready_again():
        with engine.begin() as connection:
            connection.execute(text("UPDATE tracking_outbox SET available_at=clock_timestamp() WHERE id=:id"), {"id": event.id})
    monkeypatch.setattr(tracking.MLflowRESTClient, "_apply_payload", dies_at_the_fifth_run)
    ready_again()
    assert tracking.drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event.id])["retried"] == 1
    assert len(state.runs) == 5
    monkeypatch.setattr(tracking.MLflowRESTClient, "_apply_payload", real)
    ready_again()
    assert tracking.drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event.id])["delivered"] == 1
    assert len(runs_of(state, benchmark_id)) == len(state.runs) == 10
    assert all(run["info"]["status"] == "FINISHED" for run in state.runs.values())
    row = event_of(engine, benchmark_id)
    assert (row.state, row.attempts, row.last_error) == ("delivered", 3, None)


def test_partial_evidence_is_labelled_and_publishes_only_complete_levels(reviewed, tmp_path):
    path = exported(reviewed[0], tmp_path, lambda work: shutil.rmtree(work / "stages/cell-05"))
    evidence = registry.read_evidence(path, allow_partial=True)
    missing = next(c for c in registry.read_evidence(reviewed[1]).cells if c["name"] == "cell-05")
    runs = registry.tracking_runs({**evidence.benchmark, "training_result_id": "r", "training_artifact_id": "a"}, evidence.cells)
    level = f"{missing['target']}-c{missing['concurrency']}"
    assert level not in [run["key"] for run in runs] and len(runs) == 9
    assert runs[0]["tags"]["tensorramp.incomplete_levels"] == level
    assert all(run["tags"]["tensorramp.completeness"] == "partial" for run in runs)
    assert all(metric["key"].startswith("partial.") for run in runs for metric in run["metrics"])


# Reading

@needs_database
def test_api_read_paths(engine, evidence, reviewed, tmp_path):
    complete = fresh(evidence)
    benchmark_id, _ = store(engine, complete)
    partial = registry.read_evidence(exported(reviewed[0], tmp_path, lambda work: shutil.rmtree(work / "stages/cell-05")),
                                     allow_partial=True)
    partial_id, _ = store(engine, fresh(partial))
    with TestClient(create_app(TEST_URL)) as client:
        root = "/inference/benchmarks"
        listed = client.get(root, params={"limit": 2}).json()
        assert [row["id"] for row in listed] == [partial_id, benchmark_id]
        assert all(row["execution"] == "manual" and row["evidence_class"] == "manual_gpu" for row in listed)
        assert client.get(root, params={"completeness": "partial", "limit": 1}).json()[0]["id"] == partial_id
        assert client.get(root, params={"completeness": "complete", "evidence_class": "manual_gpu", "limit": 1}).json()[0]["id"] == benchmark_id
        detail, refs = client.get(f"{root}/{benchmark_id}"), client.get(f"{root}/{benchmark_id}/artifacts")
        assert detail.json()["archive_sha256"] == refs.json()["archive"]["sha256"] == complete.benchmark["archive_sha256"]
        assert len(refs.json()["reports"]) == 21
        arguments = detail.json()["serving"]["lora"]["arguments"]
        assert "tensorramp-lora-v4=adapter" in arguments and "Qwen/Qwen2.5-0.5B-Instruct" in arguments
        cells = client.get(f"{root}/{benchmark_id}/cells", params={"target": "adapter", "concurrency": 16}).json()
        assert [cell["repeat"] for cell in cells] == [1, 2, 3]
        compared = client.get(f"{root}/{benchmark_id}/comparison")
        analysis = registry._analysis(complete.cells, complete.benchmark["serving"])
        assert compared.json()["adapter_relative_to_base"] == json.loads(json.dumps(analysis["adapter_relative_to_base"]))
        for response in (detail, refs, compared):
            assert response.status_code == 200 and "file://" not in response.text and str(Path.home()) not in response.text
        assert client.get(f"{root}/{partial_id}/comparison").status_code == 409
        for suffix in ("", "/cells", "/comparison", "/artifacts"):
            assert client.get(f"{root}/unknown{suffix}").status_code == 404
        assert client.get(root, params={"evidence_class": "synthetic"}).status_code == 422
        assert client.get(root, params={"limit": 101}).status_code == 422
        assert {client.post(root, json={}).status_code, client.delete(f"{root}/{benchmark_id}").status_code} == {405}


# The private Kaggle archives, where present. Rolled back: they are registered for real only in development.

class Rollback(Exception):
    pass


@needs_database
@real_archives
@pytest.mark.parametrize("path, status", [(V2, "complete"), (V1, "partial")])
def test_returned_kaggle_archives(engine, monkeypatch, path, status):
    monkeypatch.setattr(archive, "ADAPTER_SHA256", REAL_ADAPTER)
    if status == "partial":
        with pytest.raises(registry.RejectedEvidence, match="partial"):
            registry.read_evidence(path)
    evidence = registry.read_evidence(path, allow_partial=True)
    assert evidence.benchmark["completeness"] == status and len(evidence.cells) == 21
    assert sum(cell["state"] == "cut_off" for cell in evidence.cells) == (0 if status == "complete" else 6)
    with pytest.raises(Rollback):
        with Session(engine) as session, session.begin():
            add_training(session, REAL_ADAPTER["adapter_model.safetensors"])
            benchmark_id, created = registry.register(session, evidence)
            session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            assert created
            if status == "partial":
                with pytest.raises(ValueError, match="Partial"):
                    registry.comparison(session, benchmark_id)
            else:
                ratio = registry.comparison(session, benchmark_id)["adapter_relative_to_base"]["16"]["latency_ms_p95"]
                assert ratio["ratio"] == pytest.approx(2.5866, abs=1e-4) and not ratio["ranges_overlap"]
            raise Rollback

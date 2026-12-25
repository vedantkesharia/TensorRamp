import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from tensorramp.models import (
    Artifact,
    ExperimentComparison,
    ExperimentComparisonPair,
    ExperimentResult,
    Job,
    TrackingOutbox,
)
from tensorramp.tracking import (
    MLflowRESTClient,
    drain_outbox,
    enqueue_result,
    requeue_dead_event,
    validate_tracking_uri,
)

TEST_URL = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="dedicated PostgreSQL test URL not configured")


@pytest.fixture
def engine():
    url = make_url(TEST_URL)
    if (url.drivername != "postgresql+psycopg" or url.database != "tensorramp_test"
            or url.host not in ("localhost", "127.0.0.1", "::1") or url.query):
        pytest.fail("Refusing non-dedicated TensorRamp test database")
    result = create_engine(TEST_URL, connect_args={"connect_timeout": 3})
    yield result
    result.dispose()


def _new_event(engine, *, result_kind="manual"):
    job_id = str(uuid.uuid4())
    result_id = str(uuid.uuid4())
    manifest = {
        "schema_version": "1",
        "model_reference": "Qwen/Qwen2.5-0.5B-Instruct",
        "model_revision": "7ae557604adf67be50417f59c2c2f167def9a775",
        "dataset_reference": "LiquidAI/structured-extraction",
        "dataset_fingerprint": "a" * 64,
        "training_method": "lora",
        "training_config": {
            "dataset_revision": "8e75ddc465f0785ff1030eb2e0aecfce695e3130",
            "steps": 2,
            "rank": 8,
        },
        "seed": 42,
        "required_capabilities": ["cuda"],
        "expected_artifacts": ["adapter", "checkpoint", "result"],
        "checkpoint_config": {"every_steps": 1},
        "environment": {"device": "cuda", "precision": "fp16"},
    }
    artifact = {
        "path": "adapter_model.safetensors",
        "sha256": "d" * 64,
        "size": 128,
    }
    metadata = {
        "artifacts": [artifact],
        "hardware": {
            "execution_environment": "kaggle",
            "torch": "2.11.0+cu130",
        },
        "history": [{"step": 1, "loss": 0.25, "lr": 0.0002, "input_tokens": 64,
                     "supervised_tokens": 16, "seconds": 0.5}],
        "performance": {"input_tokens_per_second": 128.0},
        "baseline": {"test": {"summary": {"exact_match": 0.25}}},
        "evaluation": {"test": {"summary": {"exact_match": 0.5}}},
    }
    created_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with Session(engine) as session, session.begin():
        session.add(Job(
            id=job_id,
            idempotency_key=f"tracking-test:{uuid.uuid4()}",
            request_hash="b" * 64,
            state="queued",
            specification=manifest,
        ))
        session.flush()
        session.add(Artifact(
            id=str(uuid.uuid5(uuid.UUID(result_id), artifact["path"])),
            job_id=job_id,
            uri=f"file:///local-artifacts/{result_id}/{artifact['path']}",
            sha256=artifact["sha256"],
        ))
        session.flush()
        event_id, inserted = enqueue_result(
            session,
            job_id=job_id,
            result_id=result_id,
            result_kind=result_kind,
            result_metadata=metadata,
            created_at=created_at,
            attempt_id=str(uuid.uuid4()) if result_kind == "managed" else None,
            fencing_token=3 if result_kind == "managed" else None,
        )
        assert inserted
    return job_id, result_id, event_id, metadata, manifest, created_at


def test_paired_comparison_outbox_links_are_transactional(engine):
    class RollbackProbe(Exception):
        pass

    methods = ("lora", "qlora")
    stages = ("smoke", "uninterrupted", "interrupted", "resumed")
    created = {"jobs": [], "results": [], "events": [], "pair": None}
    with pytest.raises(RollbackProbe):
        with Session(engine) as session, session.begin():
            comparison_ids = {}
            result_ids = {}
            job_ids = {}
            for method in methods:
                job_id = str(uuid.uuid4())
                job_ids[method] = job_id
                created["jobs"].append(job_id)
                manifest = {
                    "schema_version": "1",
                    "model_reference": "Qwen/Qwen2.5-0.5B-Instruct",
                    "model_revision": "7ae557604adf67be50417f59c2c2f167def9a775",
                    "dataset_reference": "LiquidAI/structured-extraction",
                    "dataset_fingerprint": "a" * 64,
                    "training_method": method,
                    "training_config": {
                        "dataset_revision": "8e75ddc465f0785ff1030eb2e0aecfce695e3130",
                        "steps": 8,
                        "rank": 8,
                    },
                    "seed": 42,
                    "required_capabilities": ["cuda"],
                    "expected_artifacts": ["adapter", "checkpoint", "result"],
                    "checkpoint_config": {"every_steps": 4},
                    "environment": {"device": "cuda", "precision": "fp16"},
                }
                session.add(Job(
                    id=job_id,
                    idempotency_key=f"tracking-pair-test:{uuid.uuid4()}",
                    request_hash="b" * 64,
                    state="queued",
                    specification=manifest,
                ))
                session.flush()
                stage_result_ids = {}
                for stage in stages:
                    result_id = str(uuid.uuid4())
                    created["results"].append(result_id)
                    stage_result_ids[stage] = result_id
                    session.add(ExperimentResult(
                        id=result_id,
                        job_id=job_id,
                        result_sha256="c" * 64,
                        result_metadata={
                            "artifacts": [],
                            "hardware": {
                                "execution_environment": "kaggle",
                                "torch": "2.11.0+cu130",
                            },
                            "history": [{
                                "step": 1, "loss": 0.25, "lr": 0.0002,
                                "input_tokens": 64, "supervised_tokens": 16,
                                "seconds": 0.5,
                            }],
                            "performance": {"input_tokens_per_second": 128.0},
                            "baseline": {"test": {"summary": {"exact_match": 0.25}}},
                            "evaluation": {"test": {"summary": {"exact_match": 0.5}}},
                        },
                    ))
                session.flush()
                comparison_id = str(uuid.uuid4())
                comparison_ids[method] = comparison_id
                result_ids[method] = stage_result_ids
                session.add(ExperimentComparison(
                    id=comparison_id,
                    job_id=job_id,
                    smoke_result_id=stage_result_ids["smoke"],
                    control_result_id=stage_result_ids["uninterrupted"],
                    interrupted_result_id=stage_result_ids["interrupted"],
                    resumed_result_id=stage_result_ids["resumed"],
                    report_sha256="d" * 64,
                    bundle_sha256="e" * 64,
                    bundle_uri=f"file:///comparison/{method}.zip",
                    comparison_metadata={"execution_mode": "manual"},
                ))
            pair_id = str(uuid.uuid4())
            created["pair"] = pair_id
            session.add(ExperimentComparisonPair(
                id=pair_id,
                lora_comparison_id=comparison_ids["lora"],
                qlora_comparison_id=comparison_ids["qlora"],
                report_sha256="f" * 64,
                bundle_sha256="1" * 64,
                bundle_uri="file:///comparison/paired.zip",
                comparison_metadata={"execution_mode": "manual"},
            ))
            session.flush()
            for method in methods:
                job_id = job_ids[method]
                for stage in stages:
                    result_id = result_ids[method][stage]
                    event_id, inserted = enqueue_result(
                        session,
                        job_id=job_id,
                        result_id=result_id,
                        result_kind="manual",
                        result_metadata=session.get(
                            ExperimentResult, result_id,
                        ).result_metadata,
                        created_at=datetime.now(timezone.utc),
                    )
                    assert inserted
                    created["events"].append(event_id)
                    event = session.get(TrackingOutbox, event_id)
                    assert event.payload["comparison"] == {
                        "comparison_id": comparison_ids[method],
                        "stage": stage,
                        "comparison_pair_id": pair_id,
                        "comparison_method": method,
                    }
            raise RollbackProbe()
    with Session(engine) as session:
        assert session.get(ExperimentComparisonPair, created["pair"]) is None
        assert session.scalars(
            select(Job).where(Job.id.in_(created["jobs"]))
        ).all() == []
        assert session.scalars(
            select(ExperimentResult).where(ExperimentResult.id.in_(created["results"]))
        ).all() == []
        assert session.scalars(
            select(TrackingOutbox).where(TrackingOutbox.id.in_(created["events"]))
        ).all() == []


class _MLflowState:
    def __init__(self):
        self.lock = threading.Lock()
        self.experiments = {}
        self.runs = {}
        self.outage = False
        self.lose_create_response = False


class _MLflowHandler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, *_args):
        return

    def _send(self, status, value):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))

    def do_GET(self):
        with self.state.lock:
            if self.state.outage:
                self._send(503, {"error_code": "TEMPORARY"})
                return
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            if parsed.path.endswith("/experiments/get-by-name"):
                name = query.get("experiment_name", [""])[0]
                found = next((value for value in self.state.experiments.values()
                              if value["name"] == name), None)
                self._send(200 if found else 404,
                           {"experiment": found} if found else {"error_code": "NOT_FOUND"})
                if found is None:
                    self.close_connection = True
                    return
            elif parsed.path.endswith("/runs/get"):
                run = self.state.runs.get(query.get("run_id", [""])[0])
                self._send(200, {"run": run} if run else {"error_code": "NOT_FOUND"})
            elif parsed.path.endswith("/metrics/get-history"):
                run = self.state.runs.get(query.get("run_id", [""])[0])
                key = query.get("metric_key", [""])[0]
                metrics = [item for item in run["data"]["metrics"] if item["key"] == key] if run else []
                self._send(200, {"metrics": metrics})
            else:
                self._send(404, {"error_code": "NOT_FOUND"})

    def do_POST(self):
        with self.state.lock:
            if self.state.outage:
                self._send(503, {"error_code": "TEMPORARY"})
                return
            path = urlsplit(self.path).path
            body = self._body()
            if path.endswith("/experiments/create"):
                if any(value["name"] == body["name"] for value in self.state.experiments.values()):
                    self._send(409, {"error_code": "ALREADY_EXISTS"})
                    return
                experiment_id = str(len(self.state.experiments) + 1)
                self.state.experiments[experiment_id] = {
                    "experiment_id": experiment_id,
                    "name": body["name"],
                    "lifecycle_stage": "active",
                    "tags": body.get("tags", []),
                }
                self._send(200, {"experiment_id": experiment_id})
            elif path.endswith("/runs/search"):
                event_id = re.search(r"= '([^']+)'", body.get("filter", "")).group(1)
                runs = [
                    item for item in self.state.runs.values()
                    if item["info"]["experiment_id"] in body["experiment_ids"]
                    and any(tag["key"] == "tensorramp.event_id" and tag["value"] == event_id
                            for tag in item["data"]["tags"])
                ]
                self._send(200, {"runs": runs, "next_page_token": ""})
            elif path.endswith("/runs/create"):
                run_id = uuid.uuid4().hex
                run = {
                    "info": {
                        "run_id": run_id,
                        "experiment_id": body["experiment_id"],
                        "status": "RUNNING",
                        "start_time": body["start_time"],
                        "end_time": None,
                    },
                    "data": {
                        "metrics": [],
                        "params": [],
                        "tags": body.get("tags", []),
                    },
                }
                self.state.runs[run_id] = run
                if self.state.lose_create_response:
                    self.state.lose_create_response = False
                    self._send(503, {"error_code": "LOST_RESPONSE"})
                else:
                    self._send(200, {"run": run})
            elif path.endswith("/runs/set-tag"):
                run = self.state.runs[body["run_id"]]
                tags = run["data"]["tags"]
                tag = next((item for item in tags if item["key"] == body["key"]), None)
                if tag is None:
                    tags.append({"key": body["key"], "value": body["value"]})
                else:
                    tag["value"] = body["value"]
                self._send(200, {})
            elif path.endswith("/runs/log-batch"):
                run = self.state.runs[body["run_id"]]
                for param in body.get("params", []):
                    prior = next((item for item in run["data"]["params"]
                                  if item["key"] == param["key"]), None)
                    if prior is None:
                        run["data"]["params"].append(param)
                    elif prior["value"] != param["value"]:
                        self._send(400, {"error_code": "PARAM_CONFLICT"})
                        return
                run["data"]["metrics"].extend(body.get("metrics", []))
                self._send(200, {})
            elif path.endswith("/runs/update"):
                run = self.state.runs[body["run_id"]]
                run["info"]["status"] = body.get("status", run["info"]["status"])
                run["info"]["end_time"] = body.get("end_time", run["info"]["end_time"])
                self._send(200, {"run_info": run["info"]})
            else:
                self._send(404, {"error_code": "NOT_FOUND"})


@pytest.fixture
def local_mlflow():
    state = _MLflowState()
    handler = type("BoundMLflowHandler", (_MLflowHandler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_tracking_uri_fails_closed_outside_loopback():
    assert validate_tracking_uri("http://127.0.0.1:5000/") == "http://127.0.0.1:5000"
    assert validate_tracking_uri("http://localhost:5000/mlflow") == "http://localhost:5000/mlflow"
    for uri in (
        "http://example.com:5000",
        "http://user:password@127.0.0.1:5000",
        "http://127.0.0.1:5000/?token=secret",
        "file:///tmp/mlruns",
    ):
        with pytest.raises(ValueError):
            validate_tracking_uri(uri)


def test_outbox_creation_and_payload_rollback_are_transactional(engine):
    job_id = str(uuid.uuid4())
    result_id = str(uuid.uuid4())
    manifest = {
        "model_reference": "test/model",
        "model_revision": "test-revision",
        "dataset_reference": "test/data",
        "dataset_fingerprint": "test-fingerprint",
        "training_method": "lora",
        "seed": 1,
    }
    with pytest.raises(RuntimeError, match="rollback"):
        with Session(engine) as session, session.begin():
            session.add(Job(
                id=job_id,
                idempotency_key=f"tracking-rollback:{uuid.uuid4()}",
                request_hash="c" * 64,
                state="queued",
                specification=manifest,
            ))
            session.flush()
            enqueue_result(
                session,
                job_id=job_id,
                result_id=result_id,
                result_kind="manual",
                result_metadata={"artifacts": [], "performance": {"tokens_per_second": 4}},
                created_at=datetime.now(timezone.utc),
            )
            raise RuntimeError("rollback")
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(Job).where(Job.id == job_id)) == 0
        assert connection.scalar(
            select(func.count()).select_from(TrackingOutbox).where(TrackingOutbox.result_id == result_id)
        ) == 0


def test_duplicate_enqueue_backfill_metadata_and_run_delivery(engine, local_mlflow):
    state, uri = local_mlflow
    job_id, result_id, event_id, metadata, _manifest, created_at = _new_event(engine)
    with Session(engine) as session, session.begin():
        row = session.get(TrackingOutbox, event_id)
        assert row.payload["execution_mode"] == "manual"
        assert row.payload["metrics"]
        second_id, inserted = enqueue_result(
            session,
            job_id=job_id,
            result_id=result_id,
            result_kind="manual",
            result_metadata=metadata,
            created_at=created_at,
        )
        assert second_id == event_id
        assert not inserted

    report = drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event_id])
    assert report == {"delivered": 1, "retried": 0, "dead": 0, "locked": False, "backfilled": 0}, report
    assert len(state.runs) == 1
    run = next(iter(state.runs.values()))
    tags = {item["key"]: item["value"] for item in run["data"]["tags"]}
    assert tags["tensorramp.execution_mode"] == "manual"
    assert tags["tensorramp.source"] == "manual registry"
    assert tags["tensorramp.job_id"] == job_id
    assert tags["tensorramp.result_id"] == result_id
    assert tags["tensorramp.model_revision"] == "7ae557604adf67be50417f59c2c2f167def9a775"
    assert run["info"]["status"] == "FINISHED"
    params = {item["key"]: item["value"] for item in run["data"]["params"]}
    assert params["artifact.000.path"] == "adapter_model.safetensors"
    assert params["artifact.000.uri"].endswith("adapter_model.safetensors")
    assert any(item["key"] == "training.loss" and item["step"] == 1
               for item in run["data"]["metrics"])
    duplicate = drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event_id])
    assert duplicate["delivered"] == 0
    assert len(state.runs) == 1
    with Session(engine) as session:
        row = session.get(TrackingOutbox, event_id)
        assert row.state == "delivered"
        assert row.remote_run_id == run["info"]["run_id"]


def test_outage_and_create_response_loss_survive_drain_restart(engine, local_mlflow):
    state, uri = local_mlflow
    job_id, _result_id, event_id, _metadata, _manifest, _created_at = _new_event(engine)
    state.outage = True
    failed = drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event_id])
    assert failed["retried"] == 1
    with Session(engine) as session:
        row = session.get(TrackingOutbox, event_id)
        assert row.state == "pending"
        assert row.attempts == 1
        assert row.last_error == "tracking-http-503"
        assert row.payload["job_id"] == job_id

    state.outage = False
    state.lose_create_response = True
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE tracking_outbox SET state='leased', lease_owner=:owner, "
                "lease_expires_at=clock_timestamp() - interval '1 second', "
                "available_at=clock_timestamp() WHERE id=:event_id"
            ),
            {"owner": str(uuid.uuid4()), "event_id": event_id},
        )
    recovered = drain_outbox(engine, uri, limit=1, backfill=False, event_ids=[event_id])
    assert recovered["delivered"] == 1
    assert len(state.runs) == 1
    with Session(engine) as session:
        row = session.get(TrackingOutbox, event_id)
        assert row.state == "delivered"
        assert row.attempts == 2
        assert row.remote_run_id in state.runs


def test_explicit_requeue_only_accepts_dead_events(engine, local_mlflow):
    _state, _uri = local_mlflow
    job_id, _result_id, event_id, _metadata, _manifest, _created_at = _new_event(engine)
    with Session(engine) as session, session.begin():
        row = session.get(TrackingOutbox, event_id)
        row.state = "dead"
        row.attempts = 12
        row.last_error = "tracking-http-400"
    requeue_dead_event(engine, event_id)
    with Session(engine) as session:
        row = session.get(TrackingOutbox, event_id)
        assert row.state == "pending"
        assert row.attempts == 0
        assert row.last_error is None
    with pytest.raises(ValueError, match="Dead tracking event"):
        requeue_dead_event(engine, event_id)

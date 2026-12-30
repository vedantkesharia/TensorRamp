"""PostgreSQL-authoritative, local-only MLflow synchronization."""
import hashlib
import ipaddress
import json
import math
import re
from datetime import datetime, timedelta, timezone
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tensorramp.domain import Manifest
from tensorramp_ml.spec import digest

from . import mlflow_guard, oplog
from .models import (
    Artifact,
    ExperimentComparison,
    ExperimentComparisonPair,
    ExperimentResult,
    Job,
    ManagedCheckpoint,
    ManagedResult,
    TrackingOutbox,
)

MAX_EVENT_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ATTEMPTS = 12
LEASE_SECONDS = 120
INFERENCE_EXPERIMENT = "TensorRamp/inference-benchmarks"
_SAFE_METRIC_KEY = re.compile(r"[^A-Za-z0-9_.\-/]")


class TrackingError(RuntimeError):
    """A tracking-server failure with no URL, credential or response-body details."""

    def __init__(self, code, *, retryable=True):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _event_key(result_kind, result_id):
    return f"{result_kind}-result:{result_id}"


def _event_id(event_key):
    return str(uuid5(NAMESPACE_URL, f"tensorramp:mlflow-outbox:v1:{event_key}"))


def _checked_artifact_refs(session, result_id, result_kind, metadata):
    refs = []
    if result_kind == "manual":
        try:
            result_uuid = UUID(result_id)
        except ValueError as exc:
            raise ValueError("Manual result identity is invalid") from exc
        for item in metadata.get("artifacts", []):
            artifact_id = str(uuid5(result_uuid, item["path"]))
            artifact = session.get(Artifact, artifact_id)
            if artifact is None or artifact.sha256 != item["sha256"]:
                raise ValueError("Registered manual artifact reference is missing or inconsistent")
            refs.append({
                "path": item["path"],
                "uri": artifact.uri,
                "sha256": artifact.sha256,
                "size": item.get("size"),
            })
    else:
        checkpoint_id = metadata.get("checkpoint_id")
        checkpoint = session.get(ManagedCheckpoint, checkpoint_id) if checkpoint_id else None
        if checkpoint is None:
            raise ValueError("Managed result checkpoint reference is missing")
        for item in checkpoint.artifact_manifest:
            refs.append({
                "path": item["path"],
                "uri": f"{checkpoint.uri.rstrip('/')}/{item['path']}",
                "sha256": item["sha256"],
                "size": item["size"],
            })
    return sorted(refs, key=lambda item: item["path"])


def _comparison_link(session, job_id, result_id):
    comparison = session.scalar(
        select(ExperimentComparison).where(ExperimentComparison.job_id == job_id)
    )
    if comparison is None:
        return None
    stages = {
        comparison.smoke_result_id: "smoke",
        comparison.control_result_id: "uninterrupted",
        comparison.interrupted_result_id: "interrupted",
        comparison.resumed_result_id: "resumed",
    }
    stage = stages.get(result_id)
    if stage is None:
        raise ValueError("Comparison result is not linked to its registered stage")
    link = {"comparison_id": comparison.id, "stage": stage}
    pair = session.scalar(
        select(ExperimentComparisonPair).where(
            or_(
                ExperimentComparisonPair.lora_comparison_id == comparison.id,
                ExperimentComparisonPair.qlora_comparison_id == comparison.id,
            )
        )
    )
    if pair is not None:
        link.update(
            comparison_pair_id=pair.id,
            comparison_method=(
                "lora" if pair.lora_comparison_id == comparison.id else "qlora"
            ),
        )
    return link


def _metric_rows(metadata):
    result = metadata.get("result", metadata)
    rows = []

    def add(key, value, step):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("Non-finite metric in registered result")
        key = _SAFE_METRIC_KEY.sub("_", key)[:250].strip("._-/")
        if key:
            rows.append({"key": key, "value": value, "step": int(step)})

    for section in ("performance", "memory", "validation"):
        values = result.get(section)
        if isinstance(values, dict):
            for key, value in values.items():
                add(f"{section}.{key}", value, 0)

    for section in ("baseline", "evaluation"):
        splits = result.get(section)
        if not isinstance(splits, dict):
            continue
        for split, evidence in splits.items():
            summary = evidence.get("summary") if isinstance(evidence, dict) else None
            if isinstance(summary, dict):
                for key, value in summary.items():
                    add(f"{section}.{split}.{key}", value, 0)

    history = result.get("history")
    if isinstance(history, list):
        for entry in history:
            if not isinstance(entry, dict):
                continue
            step = entry.get("step")
            if type(step) is not int or step < 0:
                continue
            for key in ("loss", "lr", "input_tokens", "supervised_tokens", "seconds"):
                add(f"training.{key}", entry.get(key), step)

    if len(rows) > 900:
        raise ValueError("Registered result contains too many metrics for one tracking event")
    return rows


def _runtime_metadata(metadata):
    runtime = metadata.get("hardware") or metadata.get("runtime")
    if runtime is None and isinstance(metadata.get("result"), dict):
        result = metadata["result"]
        runtime = result.get("hardware") or result.get("runtime")
    return runtime if isinstance(runtime, dict) else {}


def _tracking_params(manifest, metadata, artifacts):
    params = {
        "model.reference": manifest["model_reference"],
        "model.revision": manifest["model_revision"],
        "dataset.reference": manifest["dataset_reference"],
        "dataset.revision": manifest.get("training_config", {}).get("dataset_revision", "unspecified"),
        "dataset.fingerprint": manifest["dataset_fingerprint"],
        "training.method": manifest["training_method"],
        "training.seed": manifest["seed"],
        "artifacts.count": len(artifacts),
        "artifacts.manifest_sha256": hashlib.sha256(_canonical(artifacts).encode("utf-8")).hexdigest(),
    }
    config = manifest.get("training_config", {})
    if isinstance(config, dict):
        for key, value in config.items():
            params[f"config.{key}"] = value
    runtime = _runtime_metadata(metadata)
    for key in ("execution_environment", "gpu", "torch", "cuda", "driver", "precision"):
        if key in runtime and isinstance(runtime[key], (str, int, float, bool)):
            params[f"runtime.{key}"] = runtime[key]
    clean = {}
    for key, value in sorted(params.items()):
        key = key[:255]
        encoded = value if isinstance(value, str) else _canonical(value)
        if len(encoded.encode("utf-8")) > 250:
            encoded = "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        clean[key] = encoded

    artifact_refs = sorted(
        artifacts,
        key=lambda item: (
            0 if "adapter_model" in item["path"] else 1,
            item["path"],
        ),
    )
    slots = max(0, (100 - len(clean)) // 3)
    for index, item in enumerate(artifact_refs[:slots]):
        prefix = f"artifact.{index:03d}"
        clean[f"{prefix}.path"] = item["path"][:250]
        uri = item["uri"]
        clean[f"{prefix}.uri"] = uri if len(uri.encode("utf-8")) <= 250 else (
            "sha256:" + hashlib.sha256(uri.encode("utf-8")).hexdigest()
        )
        clean[f"{prefix}.sha256"] = item["sha256"]
    return clean


def _event_tags(payload, payload_hash):
    if "tags" in payload:       # one run of an inference event; its tags were fixed at registration
        return {"tensorramp.event_id": payload["event_id"], "tensorramp.event_sha256": payload_hash, **payload["tags"]}
    tags = {
        "tensorramp.event_id": payload["event_id"],
        "tensorramp.event_sha256": payload_hash,
        "tensorramp.job_id": payload["job_id"],
        "tensorramp.result_id": payload["result_id"],
        "tensorramp.execution_mode": payload["execution_mode"],
        "tensorramp.source": "manual registry" if payload["result_kind"] == "manual" else "managed execution",
        "tensorramp.manifest_sha256": payload["manifest_sha256"],
        "tensorramp.model_revision": payload["manifest"]["model_revision"],
        "tensorramp.dataset_revision": payload["params"]["dataset.revision"],
        "tensorramp.dataset_fingerprint": payload["manifest"]["dataset_fingerprint"],
        "tensorramp.artifact_count": str(len(payload["artifacts"])),
        "tensorramp.artifact_manifest_sha256": hashlib.sha256(
            _canonical(payload["artifacts"]).encode("utf-8")
        ).hexdigest(),
    }
    if payload["attempt_id"] is not None:
        tags["tensorramp.attempt_id"] = payload["attempt_id"]
        tags["tensorramp.fencing_token"] = str(payload["fencing_token"])
    if payload["comparison"] is not None:
        tags["tensorramp.comparison_id"] = payload["comparison"]["comparison_id"]
        tags["tensorramp.comparison_stage"] = payload["comparison"]["stage"]
        if "comparison_pair_id" in payload["comparison"]:
            tags["tensorramp.comparison_pair_id"] = payload["comparison"]["comparison_pair_id"]
            tags["tensorramp.comparison_method"] = payload["comparison"]["comparison_method"]
    runtime = _runtime_metadata(payload["result_metadata"])
    if isinstance(runtime.get("execution_environment"), str):
        tags["tensorramp.execution_environment"] = runtime["execution_environment"][:250]
    return tags


def enqueue_result(
    session,
    *,
    job_id,
    result_id,
    result_kind,
    result_metadata,
    created_at,
    attempt_id=None,
    fencing_token=None,
):
    if result_kind not in ("manual", "managed"):
        raise ValueError("Unsupported tracking result kind")
    job = session.get(Job, job_id)
    if job is None:
        raise ValueError("Tracking result job does not exist")
    manifest = Manifest.model_validate(job.specification).model_dump(mode="json")
    artifacts = _checked_artifact_refs(session, result_id, result_kind, result_metadata)
    comparison = _comparison_link(session, job_id, result_id) if result_kind == "manual" else None
    event_key = _event_key(result_kind, result_id)
    event_id = _event_id(event_key)
    timestamp = created_at or datetime.now(timezone.utc)
    started_at_ms = int(timestamp.timestamp() * 1000)
    payload = {
        "schema_version": 1,
        "event_id": event_id,
        "event_key": event_key,
        "job_id": job_id,
        "result_id": result_id,
        "result_kind": result_kind,
        "execution_mode": "manual" if result_kind == "manual" else "managed",
        "experiment_name": f"TensorRamp/{job_id}",
        "run_name": f"{result_kind}-{result_id[:12]}",
        "started_at_ms": started_at_ms,
        "manifest": manifest,
        "manifest_sha256": digest(manifest),
        "result_metadata": result_metadata,
        "attempt_id": attempt_id,
        "fencing_token": fencing_token,
        "comparison": comparison,
        "artifacts": artifacts,
        "params": _tracking_params(manifest, result_metadata, artifacts),
        "metrics": _metric_rows(result_metadata),
    }
    return _insert_event(session, payload)


def _insert_event(session, payload):
    event_key, result_kind = payload["event_key"], payload["result_kind"]
    job_id, result_id = payload["job_id"], payload["result_id"]
    encoded = _canonical(payload)
    if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
        raise ValueError("Tracking event exceeds its bounded payload size")
    payload_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    row_id = str(uuid5(NAMESPACE_URL, f"tensorramp:mlflow-outbox:v1:{event_key}"))
    created = session.scalar(
        insert(TrackingOutbox)
        .values(
            id=row_id,
            event_key=event_key,
            job_id=job_id,
            result_kind=result_kind,
            result_id=result_id,
            payload=payload,
            payload_sha256=payload_hash,
        )
        .on_conflict_do_nothing(index_elements=["event_key"])
        .returning(TrackingOutbox.id)
    )
    if created is not None:
        oplog.stage(session, "outbox_enqueued", job_id=job_id, result_id=result_id, result_kind=result_kind,
                    outbox_id=created, outcome="pending")
        return created, True
    existing = session.scalar(
        select(TrackingOutbox).where(TrackingOutbox.event_key == event_key).with_for_update()
    )
    if (existing is None or existing.id != row_id or existing.job_id != job_id
            or existing.result_kind != result_kind or existing.result_id != result_id
            or existing.payload_sha256 != payload_hash or existing.payload != payload):
        raise ValueError("Conflicting durable tracking event")
    return existing.id, False


def enqueue_inference(session, *, benchmark_id, runs):
    """One event for the whole benchmark: a parent run, then its child runs. Call it in the registering transaction."""
    event_key = _event_key("inference", benchmark_id)
    return _insert_event(session, {
        "schema_version": 1,
        "event_id": _event_id(event_key),
        "event_key": event_key,
        "job_id": None,
        "result_id": benchmark_id,
        "result_kind": "inference",
        "experiment_name": INFERENCE_EXPERIMENT,
        "runs": [{**run, "event_id": _event_id(f"{event_key}:{run['key']}")} for run in runs],
    })


def enqueue_untracked_results(session, *, limit=100):
    """Backfill validated registry rows created before the outbox existed."""
    if not 1 <= limit <= 500:
        raise ValueError("Tracking backfill limit must be between 1 and 500")
    inserted = 0
    manual = session.execute(
        select(ExperimentResult, Job)
        .join(Job, Job.id == ExperimentResult.job_id)
        .where(~select(TrackingOutbox.id).where(
            TrackingOutbox.event_key == "manual-result:" + ExperimentResult.id
        ).exists())
        .order_by(ExperimentResult.created_at, ExperimentResult.id)
        .limit(limit)
    ).all()
    for result, _job in manual:
        if result.created_at is None:
            session.refresh(result)
        _, created = enqueue_result(
            session,
            job_id=result.job_id,
            result_id=result.id,
            result_kind="manual",
            result_metadata=result.result_metadata,
            created_at=result.created_at,
        )
        inserted += int(created)
        if inserted >= limit:
            return inserted

    remaining = limit - inserted
    if not remaining:
        return inserted
    managed = session.execute(
        select(ManagedResult, Job)
        .join(Job, Job.id == ManagedResult.job_id)
        .where(~select(TrackingOutbox.id).where(
            TrackingOutbox.event_key == "managed-result:" + ManagedResult.id
        ).exists())
        .order_by(ManagedResult.created_at, ManagedResult.id)
        .limit(remaining)
    ).all()
    for result, _job in managed:
        if result.created_at is None:
            session.refresh(result)
        _, created = enqueue_result(
            session,
            job_id=result.job_id,
            result_id=result.id,
            result_kind="managed",
            result_metadata=result.result_metadata,
            created_at=result.created_at,
            attempt_id=result.attempt_id,
            fencing_token=result.fencing_token,
        )
        inserted += int(created)
    return inserted


def validate_tracking_uri(uri):
    parsed = urlsplit(uri)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ValueError("MLflow tracking URI must be a local HTTP(S) URL without credentials or query data")
    hostname = parsed.hostname.lower()
    if hostname != "localhost":
        try:
            if not ipaddress.ip_address(hostname).is_loopback:
                raise ValueError
        except ValueError as exc:
            raise ValueError("MLflow tracking URI must resolve to a loopback address") from exc
    base_path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, base_path, "", ""))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# The address was checked to be this machine. A proxy from the environment or a redirect would lead somewhere else.
_opener = build_opener(ProxyHandler({}), _NoRedirect())


class MLflowRESTClient:
    def __init__(self, tracking_uri, *, timeout=5):
        self.base = validate_tracking_uri(tracking_uri)
        self.timeout = timeout
        self.login = mlflow_guard.expected()  # the server reads the same file

    def _request(self, method, path, *, query=None, body=None):
        url = f"{self.base}/api/2.0/mlflow/{path}"
        if query:
            url += "?" + urlencode(query)
        data = _canonical(body).encode("utf-8") if body is not None else None
        if data is not None and len(data) > MAX_EVENT_BYTES:
            raise TrackingError("tracking-request-too-large", retryable=False)
        request = Request(
            url,
            data=data,
            method=method,
            headers={"Accept": "application/json", "Content-Type": "application/json", **({"Authorization": self.login} if self.login else {})},
        )
        try:
            with _opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise TrackingError("tracking-response-too-large", retryable=False)
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            raise TrackingError(f"tracking-http-{exc.code}", retryable=exc.code >= 500 or exc.code in (401, 403, 408, 429)) from None
        except (URLError, TimeoutError, OSError):
            raise TrackingError("tracking-transport-error") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TrackingError("tracking-invalid-json") from None

    def _experiment_id(self, name, job_id):
        try:
            data = self._request("GET", "experiments/get-by-name", query={"experiment_name": name})
            return str(data["experiment"]["experiment_id"])
        except TrackingError as exc:
            if exc.code != "tracking-http-404":
                raise
        tags = [{"key": "tensorramp.managed_by", "value": "TensorRamp"}]
        if job_id is not None:
            tags.append({"key": "tensorramp.job_id", "value": job_id})
        try:
            result = self._request("POST", "experiments/create", body={"name": name, "tags": tags})
            return str(result["experiment_id"])
        except TrackingError as exc:
            if exc.code != "tracking-http-409":
                raise
            result = self._request("GET", "experiments/get-by-name", query={"experiment_name": name})
            return str(result["experiment"]["experiment_id"])

    def _find_run(self, experiment_id, event_id):
        response = self._request(
            "POST",
            "runs/search",
            body={
                "experiment_ids": [experiment_id],
                "filter": f"tags.tensorramp.event_id = '{event_id}'",
                "max_results": 2,
            },
        )
        runs = response.get("runs", [])
        if len(runs) > 1:
            raise TrackingError("tracking-duplicate-event-runs", retryable=False)
        return runs[0] if runs else None

    def _get_run(self, run_id):
        return self._request("GET", "runs/get", query={"run_id": run_id})["run"]

    def _create_or_find_run(self, experiment_id, payload, payload_hash):
        existing = self._find_run(experiment_id, payload["event_id"])
        if existing is not None:
            info = existing.get("info", {})
            if info.get("experiment_id") != experiment_id:
                raise TrackingError("tracking-run-experiment-conflict", retryable=False)
            return str(info["run_id"])
        tags = _event_tags(payload, payload_hash)
        if len(tags) > 100 or any(len(value.encode("utf-8")) > 250 for value in tags.values()):
            raise TrackingError("tracking-tag-too-large", retryable=False)
        try:
            created = self._request(
                "POST",
                "runs/create",
                body={
                    "experiment_id": experiment_id,
                    "run_name": payload["run_name"],
                    "start_time": payload["started_at_ms"],
                    "tags": [{"key": key, "value": value} for key, value in sorted(tags.items())],
                },
            )
            return str(created["run"]["info"]["run_id"])
        except TrackingError:
            # A response can be lost after MLflow committed the run. The event tag
            # lets the next bounded retry find and continue that same run.
            found = self._find_run(experiment_id, payload["event_id"])
            if found is not None:
                return str(found["info"]["run_id"])
            raise

    def _apply_payload(self, run_id, payload, payload_hash):
        # Only differences are written, so repeating a delivery changes nothing and stays cheap.
        data = self._get_run(run_id).get("data", {})
        existing_tags = {item["key"]: item["value"] for item in data.get("tags", [])}
        logged_metrics = {item["key"] for item in data.get("metrics", [])}
        existing_params = {item["key"]: item["value"] for item in data.get("params", [])}
        params = [{"key": key, "value": value} for key, value in payload["params"].items()]
        missing_params = []
        for item in params:
            previous = existing_params.get(item["key"])
            if previous is not None and previous != item["value"]:
                raise TrackingError("tracking-parameter-conflict", retryable=False)
            if previous is None:
                missing_params.append(item)

        tags = _event_tags(payload, payload_hash)
        for key, value in tags.items():
            if existing_tags.get(key) == value:
                continue
            self._request(
                "POST",
                "runs/set-tag",
                body={"run_id": run_id, "key": key, "value": value},
            )

        metric_groups = {}
        for item in payload["metrics"]:
            metric_groups.setdefault(item["key"], []).append({
                "key": item["key"],
                "value": item["value"],
                "timestamp": payload["started_at_ms"],
                "step": item["step"],
            })
        missing_metrics = []
        for key, expected in metric_groups.items():
            history = self._request(
                "GET",
                "metrics/get-history",
                query={"run_id": run_id, "metric_key": key},
            ).get("metrics", []) if key in logged_metrics else []
            known = {(row["timestamp"], row["step"]): row["value"] for row in history}
            for metric in expected:
                identity = (metric["timestamp"], metric["step"])
                if identity in known:
                    if float(known[identity]) != metric["value"]:
                        raise TrackingError("tracking-metric-conflict", retryable=False)
                else:
                    missing_metrics.append(metric)

        if missing_params or missing_metrics:
            self._request(
                "POST",
                "runs/log-batch",
                body={
                    "run_id": run_id,
                    "params": missing_params,
                    "metrics": missing_metrics,
                    "tags": [],
                },
            )
        info = self._get_run(run_id).get("info", {})
        if info.get("status") != "FINISHED":
            self._request(
                "POST",
                "runs/update",
                body={
                    "run_id": run_id,
                    "status": "FINISHED",
                    "end_time": payload.get("ended_at_ms", payload["started_at_ms"]),
                },
            )

    def publish(self, payload, payload_hash):
        if hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest() != payload_hash:
            raise TrackingError("tracking-event-integrity-error", retryable=False)
        experiment_id = self._experiment_id(payload["experiment_name"], payload["job_id"])
        if payload["result_kind"] == "inference":
            parent_id = None
            for run in payload["runs"]:
                if parent_id is not None:
                    run = {**run, "tags": {**run["tags"], "mlflow.parentRunId": parent_id}}
                run_id = self._create_or_find_run(experiment_id, run, payload_hash)
                self._apply_payload(run_id, run, payload_hash)
                parent_id = parent_id or run_id
            return parent_id
        run_id = self._create_or_find_run(experiment_id, payload, payload_hash)
        self._apply_payload(run_id, payload, payload_hash)
        return run_id


def _safe_error(exc):
    if isinstance(exc, TrackingError):
        return exc.code[:128]
    return "tracking-internal-error"


def _claim_one(session, owner, event_ids=None):
    now = session.scalar(select(func.clock_timestamp()))
    criteria = [
        or_(
            and_(TrackingOutbox.state == "pending", TrackingOutbox.available_at <= now),
            and_(TrackingOutbox.state == "leased", TrackingOutbox.lease_expires_at <= now),
        )
    ]
    if event_ids is not None:
        criteria.append(TrackingOutbox.id.in_(event_ids))
    row = session.scalar(
        select(TrackingOutbox)
        .where(*criteria)
        .order_by(TrackingOutbox.available_at, TrackingOutbox.created_at, TrackingOutbox.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if row is None:
        return None
    row.state = "leased"
    row.lease_owner = owner
    row.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    row.attempts += 1
    session.flush()
    return row.id, row.payload, row.payload_sha256, row.attempts


def _log_fields(row):
    return {"job_id": row.job_id, "result_id": row.result_id, "result_kind": row.result_kind,
            "outbox_id": row.id, "delivery_attempt": row.attempts}


def _record_delivery(engine, outbox_id, owner, run_id, duration=None):
    with Session(engine) as session, session.begin():
        row = session.scalar(
            select(TrackingOutbox)
            .where(
                TrackingOutbox.id == outbox_id,
                TrackingOutbox.state == "leased",
                TrackingOutbox.lease_owner == owner,
            )
            .with_for_update()
        )
        if row is None:
            raise RuntimeError("Tracking outbox lease was lost before acknowledgement")
        row.state = "delivered"
        row.remote_run_id = run_id
        row.delivered_at = session.scalar(select(func.clock_timestamp()))
        row.lease_owner = None
        row.lease_expires_at = None
        row.last_error = None
        oplog.stage(session, "outbox_delivered", outcome="delivered", duration_seconds=duration, **_log_fields(row))


def _record_failure(engine, outbox_id, owner, attempts, exc, duration=None):
    now_delta = min(900, 2 ** min(attempts, 9))
    with Session(engine) as session, session.begin():
        row = session.scalar(
            select(TrackingOutbox)
            .where(
                TrackingOutbox.id == outbox_id,
                TrackingOutbox.state == "leased",
                TrackingOutbox.lease_owner == owner,
            )
            .with_for_update()
        )
        if row is None:
            return
        row.state = "dead" if attempts >= MAX_ATTEMPTS or (
            isinstance(exc, TrackingError) and not exc.retryable
        ) else "pending"
        row.available_at = session.scalar(select(func.clock_timestamp())) + timedelta(seconds=now_delta)
        row.lease_owner = None
        row.lease_expires_at = None
        row.last_error = _safe_error(exc)
        oplog.stage(session, "outbox_delivery_failed", outcome="dead" if row.state == "dead" else "retry",
                    error_class=type(exc).__name__, reason=getattr(exc, "code", "").replace("-", "_"), duration_seconds=duration,
                    **_log_fields(row))


def drain_outbox(engine, tracking_uri, *, limit=25, backfill=True, event_ids=None):
    """Deliver a bounded batch; tracking failures never alter TensorRamp results."""
    if not 1 <= limit <= 100:
        raise ValueError("Outbox drain limit must be between 1 and 100")
    if event_ids is not None:
        if backfill or not event_ids or len(event_ids) > 100:
            raise ValueError("Targeted outbox delivery requires backfill disabled and 1-100 event IDs")
        try:
            event_ids = [str(UUID(event_id)) for event_id in event_ids]
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid tracking event ID") from exc
    client = MLflowRESTClient(tracking_uri)
    owner = str(uuid4())
    counts = {"delivered": 0, "retried": 0, "dead": 0, "locked": False, "backfilled": 0}
    with engine.connect() as lock_connection:
        locked = lock_connection.scalar(
            select(func.pg_try_advisory_lock(1414812754, 1296849484))
        )
        if not locked:
            counts["locked"] = True
            return counts
        lock_connection.commit()
        try:
            if backfill:
                with Session(engine) as session, session.begin():
                    counts["backfilled"] = enqueue_untracked_results(session, limit=500)
            for _ in range(limit):
                with Session(engine) as session, session.begin():
                    claimed = _claim_one(session, owner, event_ids)
                if claimed is None:
                    break
                outbox_id, payload, payload_hash, attempts = claimed
                started = perf_counter()
                try:
                    run_id = client.publish(payload, payload_hash)
                    _record_delivery(engine, outbox_id, owner, run_id, perf_counter() - started)
                    counts["delivered"] += 1
                except Exception as exc:
                    _record_failure(engine, outbox_id, owner, attempts, exc, perf_counter() - started)
                    state = "dead" if attempts >= MAX_ATTEMPTS or (
                        isinstance(exc, TrackingError) and not exc.retryable
                    ) else "retried"
                    counts[state] += 1
        finally:
            lock_connection.scalar(
                select(func.pg_advisory_unlock(1414812754, 1296849484))
            )
            lock_connection.commit()
    return counts


def requeue_dead_event(engine, event_id):
    with Session(engine) as session, session.begin():
        row = session.scalar(
            select(TrackingOutbox).where(
                TrackingOutbox.id == event_id,
                TrackingOutbox.state == "dead",
            ).with_for_update()
        )
        if row is None:
            raise ValueError("Dead tracking event not found")
        row.state = "pending"
        row.attempts = 0
        row.available_at = session.scalar(select(func.clock_timestamp()))
        row.last_error = None
        oplog.stage(session, "outbox_requeued", outcome="pending", **_log_fields(row))

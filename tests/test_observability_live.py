"""End-to-end drills against the running drill stack (observability/drill): real Prometheus, Grafana, exporter, worker
containers and MLflow. Skipped unless TENSORRAMP_LIVE_PROMETHEUS names that stack. See docs/OBSERVABILITY.md.

Alerts use the normal rules, except where a name starts with "DrillAccelerated".
"""
import base64
import json
import os
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from observability_support import ROOT
from tensorramp import resources
from tensorramp.models import ExecutionAttempt, Job, ResourceReservation, TrackingOutbox
from tensorramp.tracking import drain_outbox, requeue_dead_event
from test_mlflow_tracking import _new_event
from test_observability import records  # noqa: F401 (fixture)
from test_observability_drills import WORKER_IMAGE, is_order, log_records
from test_physical_cpu import REQUEST, _row, pool  # noqa: F401 (fixture)
from test_postgres_integration import URL, _linux_worker_manifest, client, local_supervisor_process  # noqa: F401
from test_preemption import policy_cpu  # noqa: F401 (fixture)

PROMETHEUS, GRAFANA = os.getenv("TENSORRAMP_LIVE_PROMETHEUS"), os.getenv("TENSORRAMP_LIVE_GRAFANA")
DRILL_DATABASE, RESULTS = os.getenv("TENSORRAMP_LIVE_DRILL_DATABASE_URL"), os.getenv("TENSORRAMP_LIVE_RESULTS")
PROJECT = "tensorramp-observability-drill"
pytestmark = pytest.mark.skipif(not (PROMETHEUS and GRAFANA and DRILL_DATABASE and RESULTS and URL and WORKER_IMAGE),
                                reason="the live drill stack is not running")


def fetch(url, headers=None, body=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}, data=body), timeout=15) as response:
        return json.load(response)


def query(expression):
    """The latest scraped values, as {labels: number}."""
    found = fetch(f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": expression}))["data"]["result"]
    return {tuple(sorted(item["metric"].items())): float(item["value"][1]) for item in found}


def number(expression):
    found = query(expression)
    return sum(found.values()) if found else None


def grafana_firing(environment):
    password = (ROOT / ".local/observability/grafana-admin-password").read_text()
    headers = {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode(), "Content-Type": "application/json"}
    body = {"from": "now-5m", "to": "now", "queries": [{"refId": "A", "instant": True, "datasource": {"uid": "tensorramp-prometheus"},
            "expr": f'count(ALERTS{{alertstate="firing",environment="{environment}"}}) or vector(0)'}]}
    frames = fetch(f"{GRAFANA}/api/ds/query", headers, json.dumps(body).encode())["results"]["A"]["frames"]
    return frames[0]["data"]["values"][-1][-1]


class Watch:
    """Records when Prometheus itself changes the state of an alert, polled every 0.5 s."""

    def __init__(self, environment, name):
        assert {t["labels"].get("environment") for t in fetch(f"{PROMETHEUS}/api/v1/targets")["data"]["activeTargets"]} == {"test", "drill"}
        self.environment, self.name, self.marks, self.alerts, self.current = environment, name, {}, [], {}
        self.stopped = threading.Event()
        self.initial = self.states()
        self.thread = threading.Thread(target=self.follow, daemon=True)
        self.thread.start()

    def states(self):
        return {a["labels"]["alertname"]: a["state"] for a in fetch(f"{PROMETHEUS}/api/v1/alerts")["data"]["alerts"]
                if a["labels"].get("environment") == self.environment}

    def follow(self):
        while not self.stopped.wait(0.5):
            try:
                found = self.states()
            except OSError:
                continue
            for alert in set(found) | set(self.current):
                state = found.get(alert, "resolved")
                if state != self.current.get(alert, "resolved"):
                    self.alerts.append((time.time(), alert, state))
            self.current = found

    def mark(self, name):
        self.marks[name] = time.time()

    def until(self, name, condition, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if condition():
                self.mark(name)
                return
            time.sleep(0.25)
        pytest.fail(f"{self.name}: timed out waiting for {name}; alerts: {self.alerts}")

    def alert(self, alert, state, timeout):
        self.until(f"{alert} {state}", lambda: any(a == alert and s == state for _, a, s in self.alerts), timeout)

    def save(self, start, **more):
        self.stopped.set()
        self.thread.join()
        result = {"drill": self.name, "environment": self.environment, "alerts_before": self.initial,
                  "seconds_after_injection": {name: round(at - self.marks[start], 1) for name, at in self.marks.items()},
                  "alert_transitions": [[round(at - self.marks[start], 1), alert, state] for at, alert, state in self.alerts], **more}
        Path(RESULTS, f"{self.name}.json").write_text(json.dumps(result, indent=1))


def docker(*arguments):
    subprocess.run(["docker", *arguments], check=True, capture_output=True, timeout=30)


def drill_container(service):
    """Only containers of the drill project can be touched."""
    name = subprocess.run(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}", "--filter",
                           f"label=com.docker.compose.service={service}", "--format", "{{.Names}}"], check=True,
                          capture_output=True, text=True, timeout=15).stdout.split()
    assert len(name) == 1
    return name[0]


def finished(engine, *jobs):
    with Session(engine) as session:
        held = session.scalar(select(func.count()).select_from(ResourceReservation).where(
            ResourceReservation.job_id.in_(jobs), ResourceReservation.state.in_(resources.ACTIVE)))
        return not held and {session.get(Job, job).state for job in jobs} == {"succeeded"}


def test_live_lost_worker_and_supervisor(client, pool, local_supervisor_process, tmp_path):  # noqa: F811
    """A and B: worker and supervisor die, alerts fire at normal thresholds, a new supervisor resumes from the checkpoint."""
    engine, worker_id = pool
    register, start, wait, *_ = local_supervisor_process
    watch = Watch("test", "worker-and-supervisor-lost")
    assert not {"TensorRampLeaseNotRecovered", "TensorRampExpiredLeaseHoldsReservation"} & set(watch.initial), watch.initial
    counted = {name: number(f'{name}{{environment="test"}}') for name in (
        'tensorramp_execution_failures_total', "tensorramp_restored_updates_total", "tensorramp_restore_seconds_count")}
    job_id = client.post("/jobs", json=_linux_worker_manifest(WORKER_IMAGE, steps=12, checkpoint_every=4).model_dump(mode="json")).json()["id"]
    register(job_id, cpu_request=REQUEST)
    service = start(image_id=WORKER_IMAGE, cpu_worker_id=worker_id)
    wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
    service.send_signal(signal.SIGKILL)  # this test's own supervisor
    service.wait(timeout=10)
    docker("container", "kill", "--signal", "KILL", _row(engine, job_id).container_id)
    watch.mark("injected")

    def lease_expired():
        with Session(engine) as session:
            return session.scalar(select(Job.lease_expires_at <= func.clock_timestamp()).where(Job.id == job_id))
    watch.until("lease expired in PostgreSQL", lease_expired)
    watch.until("expired lease visible in Prometheus",
                lambda: number('tensorramp_reservations{environment="test",class="physical",occupancy="overdue"}'))
    watch.alert("TensorRampExpiredLeaseHoldsReservation", "firing", 200)
    watch.alert("TensorRampLeaseNotRecovered", "firing", 60)
    watch.until("firing alerts visible in Grafana", lambda: grafana_firing("test") >= 2)
    watch.mark("supervisor started again")
    start(image_id=WORKER_IMAGE, cpu_worker_id=worker_id)
    watch.until("job succeeded, reservation released", lambda: finished(engine, job_id), 90)
    watch.alert("TensorRampExpiredLeaseHoldsReservation", "resolved", 60)
    watch.alert("TensorRampLeaseNotRecovered", "resolved", 60)
    change = {name: number(f'{name}{{environment="test"}}') - before for name, before in counted.items()}
    assert change == {"tensorramp_execution_failures_total": 1, "tensorramp_restored_updates_total": 4, "tensorramp_restore_seconds_count": 1}
    with Session(engine) as session:
        attempts = [a.state for a in session.scalars(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id)
                                                     .order_by(ExecutionAttempt.fencing_token))]
    names = [record["event"] for record in log_records(tmp_path, job_id)]
    watch.save("injected", attempts=attempts, metric_changes=change, log_events=names)
    assert attempts == ["expired", "succeeded"]
    assert is_order(names, ["checkpoint_published", "attempt_expired", "job_requeued", "attempt_claimed", "worker_ready", "result_registered"]), names


def test_live_preemption(policy_cpu, tmp_path):  # noqa: F811
    """C: an urgent job preempts a running one. Nothing should alert."""
    engine, _, _, submit, service, wait, *_ = policy_cpu
    watch = Watch("test", "preemption")
    completed = 'tensorramp_preemptions_finished_total{environment="test",outcome="completed"}'
    before, failures = number(completed), number('tensorramp_execution_failures_total{environment="test"}')
    victim = submit(32, 0, max_attempts=1)
    process = service()
    wait("checkpoint_published", job_id=victim, predicate=lambda e: e["step"] == 8)
    urgent = submit(4, 100)
    watch.mark("injected")
    watch.until("both jobs succeeded, reservations released", lambda: finished(engine, victim, urgent), 90)
    watch.until("completed preemption visible in Prometheus", lambda: number(completed) == before + 1)
    assert number('tensorramp_execution_failures_total{environment="test"}') == failures  # a preemption is not a failure
    process.terminate()
    process.wait(timeout=15)
    found = [r for r in log_records(tmp_path, victim) if r["event"].startswith("preemption_")]
    new = [alert for _, alert, state in watch.alerts if state == "firing" and alert not in watch.initial]
    watch.save("injected", log_events=[r["event"] for r in found])
    assert [r["event"] for r in found][0] == "preemption_requested" and "preemption_completed" in {r["event"] for r in found}
    assert not {alert for alert in new if "Preemption" in alert or "Reservation" in alert or "Capacity" in alert}


def test_live_exporter_outage(client, pool, local_supervisor_process, tmp_path):  # noqa: F811
    """E: the exporter dies; the alert fires at its normal threshold and a job still completes."""
    engine, worker_id = pool
    register, start, *_ = local_supervisor_process
    exporter, watch = drill_container("exporter"), Watch("test", "exporter-outage")
    docker("kill", exporter)
    watch.mark("injected")
    try:
        watch.until("target down in Prometheus", lambda: number('up{environment="test"}') == 0)
        assert number('tensorramp_jobs{environment="test"}') is None  # absent, not zero
        job_id = client.post("/jobs", json=_linux_worker_manifest(WORKER_IMAGE, steps=4, checkpoint_every=4).model_dump(mode="json")).json()["id"]
        register(job_id, cpu_request=REQUEST)
        start(image_id=WORKER_IMAGE, cpu_worker_id=worker_id)
        watch.until("job completed without the exporter", lambda: finished(engine, job_id), 60)
        watch.alert("TensorRampExporterDown", "firing", 150)
        watch.until("firing alert visible in Grafana", lambda: grafana_firing("test") >= 1)
    finally:
        docker("start", exporter)
        watch.mark("exporter started again")
    watch.until("first successful scrape", lambda: number('tensorramp_exporter_collection_success{environment="test"}') == 1)
    watch.alert("TensorRampExporterDown", "resolved", 60)
    names = [record["event"] for record in log_records(tmp_path, job_id)]
    watch.save("injected", log_events=names)
    assert "result_registered" in names


@pytest.fixture
def mlflow(tmp_path):
    """A real MLflow server on its own temporary store."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    store, uri, running = tmp_path / "mlflow.db", f"http://127.0.0.1:{port}", []

    def start():
        with (tmp_path / "mlflow.log").open("a") as log:
            running.append(subprocess.Popen(
                [ROOT / ".local/mlflow-venv/bin/python", "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", str(port), "--workers", "1",
                 "--backend-store-uri", f"sqlite:///{store}", "--artifacts-destination", str(tmp_path / "artifacts")],
                env={"PATH": f"{ROOT}/.local/mlflow-venv/bin:/usr/bin:/bin", "HOME": str(tmp_path), "MLFLOW_DISABLE_TELEMETRY": "true"},
                cwd=tmp_path, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True))
        for _ in range(240):
            try:
                urllib.request.urlopen(uri + "/health", timeout=1).close()
                return
            except OSError:
                time.sleep(0.25)
        pytest.fail("MLflow did not start")

    def stop():
        process = running.pop()
        os.killpg(process.pid, signal.SIGKILL)  # the whole group started above
        process.wait(timeout=10)
    start()
    yield uri, start, stop, store
    if running:
        stop()


def test_live_tracking_outage_then_database_outage(mlflow, records):  # noqa: F811
    """D: MLflow dies, events wait, one is given up, everything drains once. Then the exporter loses its database."""
    uri, start, stop, store = mlflow
    engine, watch = create_engine(DRILL_DATABASE), Watch("drill", "tracking-outage")
    drain = lambda: drain_outbox(engine, uri, backfill=False, event_ids=events)
    events = [_new_event(engine, result_kind=kind)[2] for kind in ("manual", "manual")]
    assert drain()["delivered"] == 2  # the server works first
    stop()
    events += [_new_event(engine)[2] for _ in range(4)]
    watch.mark("injected")
    assert drain()["retried"] == 4
    pending = 'tensorramp_outbox_events{environment="drill",kind="manual",state="pending"}'
    watch.until("backlog visible in Prometheus", lambda: number(pending) == 4)
    given_up = events[-1]
    for _ in range(11):  # skips only the waiting between retries; every attempt is a real failed connection
        with Session(engine) as session, session.begin():
            session.execute(text("UPDATE tracking_outbox SET available_at = now() WHERE id = :id"), {"id": given_up})
        drain_outbox(engine, uri, backfill=False, event_ids=[given_up])
    watch.mark("event given up after 12 attempts")
    watch.alert("TensorRampOutboxDead", "firing", 60)
    watch.alert("DrillAcceleratedOutboxOld", "firing", 180)
    watch.until("firing alerts visible in Grafana", lambda: grafana_firing("drill") >= 2)
    watch.mark("MLflow start requested")
    start()
    watch.mark("MLflow healthy")
    requeue_dead_event(engine, given_up)
    with Session(engine) as session, session.begin():
        session.execute(text("UPDATE tracking_outbox SET available_at = now() WHERE state = 'pending'"))
    assert drain()["delivered"] == 4
    watch.mark("backlog delivered")
    assert drain()["delivered"] == 0
    watch.until("empty backlog visible in Prometheus", lambda: number(pending) == 0)
    watch.alert("TensorRampOutboxDead", "resolved", 60)
    watch.alert("DrillAcceleratedOutboxOld", "resolved", 60)
    with sqlite3.connect(store) as database:
        runs = Counter(value for value, in database.execute("SELECT value FROM tags WHERE key = 'tensorramp.event_id'"))
        total = database.execute("SELECT count(*) FROM runs").fetchone()[0]
    with Session(engine) as session:
        remote = session.scalars(select(TrackingOutbox.remote_run_id).where(TrackingOutbox.id.in_(events))).all()
    watch.save("injected", mlflow_runs=total, log_events=dict(Counter(r["event"] for r in records)))
    assert runs == Counter(events) and total == 6 == len(set(remote))

    watch = Watch("drill", "database-outage")
    database = drill_container("drill-db")
    docker("pause", database)
    watch.mark("injected")
    try:
        watch.until("failed collection visible in Prometheus",
                    lambda: number('tensorramp_exporter_collection_success{environment="drill"}') == 0)
        assert number('tensorramp_jobs{environment="drill"}') is None and number('up{environment="drill"}') == 1
        reasons = {dict(labels)["reason"] for labels, count in query('tensorramp_exporter_failures_total{environment="drill"}').items() if count}
        watch.alert("TensorRampCollectionFailing", "firing", 150)
    finally:
        docker("unpause", database)
        watch.mark("database resumed")
    watch.until("first successful collection", lambda: number('tensorramp_exporter_collection_success{environment="drill"}') == 1)
    watch.alert("TensorRampCollectionFailing", "resolved", 60)
    watch.save("injected", reasons=sorted(reasons))
    engine.dispose()

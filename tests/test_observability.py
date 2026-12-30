"""Exporter, logs, role and monitoring files. Database tests use their own disposable PostgreSQL (docker, local image)."""
import json
import logging
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from observability_support import ROOT, condition, disposable_postgres, exporter_process, parse, value
from tensorramp import exporter, leases, oplog, resources, worker_metrics
from tensorramp.admission import configure_tenant
from tensorramp.console_api import METRICS as CONSOLE
from tensorramp.exporter import METRICS, SELF, Collector, Samples, database_url, render
from tensorramp.local_supervision import configure_simulated_group, enroll, reserve_next_simulated
from tensorramp.models import (ExecutionAttempt, Job, LatestCheckpoint, ManagedCheckpoint, ResourceReservation,
                               SchedulingEvent, SupervisedJob, TrackingOutbox, Worker, WorkerAgent, WorkerCredential)
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.tracking import drain_outbox, requeue_dead_event
from test_mlflow_tracking import _new_event, local_mlflow  # noqa: F401 (fixture)

yaml = pytest.importorskip("yaml")
RULES = yaml.safe_load((ROOT / "observability/prometheus/rules.yml").read_text())
ALERTS = {rule["alert"]: rule for group in RULES["groups"] for rule in group["rules"] if "alert" in rule}
DASHBOARDS = {path.stem: json.loads(path.read_text()) for path in (ROOT / "observability/grafana/dashboards").glob("*.json")}
GIB = 1024**3


@pytest.fixture(scope="module")
def server():
    probe = subprocess.run(["docker", "image", "inspect", "postgres:17"], capture_output=True, timeout=30)
    if probe.returncode:
        pytest.skip("local docker image postgres:17 not available")
    with disposable_postgres() as instance:
        yield instance


class Database:
    def __init__(self, server):
        self.server, self.name = server, server.database()
        self.url, self.monitor = server.url(self.name), server.url(self.name, "tensorramp_monitor")
        self.engine = create_engine(self.url)
        self.collectors = []

    def collector(self, **options):
        self.collectors.append(Collector(database_url({"TENSORRAMP_EXPORTER_DATABASE_URL": self.monitor}), **options))
        return self.collectors[-1]

    def read(self):
        """One fresh collection through the restricted role."""
        one = self.collector()
        values, _ = parse(one.collect())
        one.close()
        assert values[("tensorramp_exporter_collection_success", frozenset())] == 1, values
        return values


@pytest.fixture
def database(server):
    item = Database(server)
    yield item
    for one in item.collectors:
        one.close()
    item.engine.dispose()


@pytest.fixture
def records():
    """Records written by the control plane during the test."""
    lines = []

    class Capture(logging.Handler):
        def emit(self, record):
            lines.append(json.loads(record.getMessage()))

    handler, level = Capture(), oplog.LOGGER.level
    oplog.LOGGER.addHandler(handler)
    oplog.LOGGER.setLevel(logging.DEBUG)
    yield lines
    oplog.LOGGER.removeHandler(handler)
    oplog.LOGGER.setLevel(level)


def add_job(session, state="queued", **changes):
    job = Job(id=str(uuid.uuid4()), idempotency_key=str(uuid.uuid4()), request_hash="0" * 64, state=state,
              specification=changes.pop("specification", {}), **changes)
    session.add(job)
    session.flush()
    return job


def simulated_worker(engine, gpus=1, cpu=8000):
    worker = str(uuid.uuid4())
    with Session(engine) as session, session.begin():
        resources.report_inventory(session, HardwareInventory(
            worker_id=worker, execution_environment="simulation", architecture="arm64", cpu_millicores=cpu, ram_bytes=16 * GIB,
            classification="simulated", health="healthy", generation=1,
            devices=[{"id": f"sim-{uuid.uuid4()}", "vendor": "sim", "model": "sim", "total_vram_bytes": 16 * GIB,
                      "allocatable_vram_bytes": 15 * GIB, "precisions": ["fp16"]} for _ in range(gpus)]))
    return worker


GPU_JOB = {"resources": {"cpu_millicores": 2000, "ram_bytes": 4 * GIB, "gpu_count": 1, "min_vram_bytes": 8 * GIB}}


def manifest():
    return {"schema_version": "1", "model_reference": "local/tiny", "model_revision": "1", "dataset_reference": "local/d",
            "dataset_fingerprint": "0" * 64, "training_method": "full", "training_config": {}, "seed": 1,
            "required_capabilities": [], "expected_artifacts": [], "checkpoint_config": {}, "environment": {}, **GPU_JOB}


def launch(engine, group=None, lease_seconds=1, **enrollment):
    """Enroll one simulated GPU job and claim it with a short lease, through the normal control-plane functions."""
    group = group or str(uuid.uuid4())
    configure_simulated_group(engine, group, 4)
    with Session(engine) as session, session.begin():
        job = add_job(session, specification=manifest()).id
        enroll(session, job, group, retry_base_seconds=0, **enrollment)
    started = reserve_next_simulated(engine, group)
    with Session(engine) as session, session.begin():
        token = leases.claim(session, job, started["worker_id"], lease_seconds, launch_id=started["launch_id"])
    return group, job, started["worker_id"], token


# Metric values

def test_empty_database_reports_true_zeros_and_leaves_unavailable_values_out(database):
    page = database.collector().collect()
    values, declared = parse(page)
    control = {key: number for key, number in values.items() if not key[0].startswith("tensorramp_exporter_")}
    assert set(control.values()) == {0.0}
    absent = set(METRICS) - set(declared)
    assert absent == {"tensorramp_backup_last_success_timestamp_seconds", "tensorramp_backup_last_failure_timestamp_seconds", "tensorramp_queue_oldest_age_seconds", "tensorramp_queue_oldest_ready_seconds",
                      "tensorramp_active_checkpoint_age_seconds", "tensorramp_active_heartbeat_age_seconds",
                      "tensorramp_outbox_oldest_undelivered_seconds"}
    assert all(kind == {**METRICS, **SELF}[name][0] for name, kind in declared.items())


def test_known_state_gives_exact_values(database):
    now = datetime.now(timezone.utc)
    ago = lambda **delta: now - timedelta(**delta)
    identity = lambda: str(uuid.uuid4())
    with Session(database.engine) as session, session.begin():
        physical, simulated = identity(), identity()
        for worker, flag in ((physical, False), (simulated, True)):
            session.add(Worker(id=worker, gpu_memory_mb=0, simulated=flag, heartbeat_at=now))
        session.add(Worker(id=identity(), gpu_memory_mb=0, simulated=True, heartbeat_at=ago(minutes=30)))
        session.add(Worker(id=identity(), gpu_memory_mb=0, simulated=True, heartbeat_at=ago(days=2)))
        session.flush()
        for worker, kind, reported, health in ((physical, "physical", now, "healthy"), (simulated, "simulated", ago(hours=1), "healthy")):
            session.execute(text("INSERT INTO worker_inventories (worker_id, report, reported_at) VALUES (:w, :r, :t)"), {
                "w": worker, "t": reported, "r": json.dumps({
                    "cpu_millicores": 4000, "ram_bytes": 8 * GIB, "classification": kind, "health": health,
                    "devices": [] if kind == "physical" else [{"id": "sim-0", "allocatable_vram_bytes": 10 * GIB}] })})
        session.execute(text("INSERT INTO gpu_devices VALUES ('sim-0', :w)"), {"w": simulated})
        session.execute(text("INSERT INTO local_cpu_pools VALUES (:w, 'daemon', 'unix:///x', 10000, :m)"), {"w": physical, "m": 16 * GIB})

        add_job(session, "succeeded")
        add_job(session, "failed", execution_failures=3)
        add_job(session)  # never enrolled
        waiting = [add_job(session, execution_failures=1), add_job(session)]
        for job, submitted, eligible in ((waiting[0], ago(hours=2), ago(minutes=10)), (waiting[1], ago(hours=1), now + timedelta(hours=1))):
            session.add(SupervisedJob(job_id=job.id, group_id=identity(), retry_base_seconds=1, submitted_at=submitted,
                                      next_attempt_at=eligible, preemptions_completed=1 if job is waiting[0] else 0))

        def running(worker, expires, device=None, runtime=None, state="claimed", published=None):
            job = add_job(session, "running", lease_worker_id=worker, lease_token=1, lease_expires_at=expires)
            attempt = ExecutionAttempt(id=identity(), job_id=job.id, worker_id=worker, fencing_token=1, state="running")
            session.add(attempt)
            session.flush()
            session.add(ResourceReservation(
                id=identity(), job_id=job.id, worker_id=worker, device_id=device, launch_id=identity(), attempt_id=attempt.id,
                fencing_token=1, cpu_millicores=1500, ram_bytes=GIB, vram_bytes=8 * GIB if device else 0, state=state,
                reserved_at=ago(hours=3), runtime_state=runtime, container_id=identity() if runtime else None))
            if published is not None:
                checkpoint = ManagedCheckpoint(id=identity(), job_id=job.id, attempt_id=attempt.id, worker_id=worker, fencing_token=1,
                                               step=1, format_version="1", metadata_sha256="0" * 64, artifact_manifest=[], uri="file:///private/x",
                                               created_at=published)
                session.add(checkpoint)
                session.flush()
                session.add(LatestCheckpoint(job_id=job.id, checkpoint_id=checkpoint.id))
            return job

        live = running(physical, now + timedelta(minutes=5), runtime="running", published=ago(seconds=400))
        running(physical, ago(minutes=5), runtime="quarantined")
        running(simulated, ago(minutes=5))
        running(simulated, ago(hours=5), device="sim-0")

        def event(job, kind, when, **details):
            session.add(SchedulingEvent(job_id=job.id, kind=kind, details=details, occurred_at=when))
            session.flush()
        event(live, "resource_admitted", ago(seconds=90), queue_wait_seconds=2.5)
        event(live, "attempt_claimed", ago(seconds=89))
        event(live, "worker_ready", ago(seconds=88), restore_step=0, restore_seconds=0.0)
        event(live, "attempt_expired", ago(seconds=60))
        event(live, "resource_admitted", ago(seconds=50), queue_wait_seconds=99)  # a retry is not first admission
        event(live, "attempt_claimed", ago(seconds=48))
        event(live, "worker_ready", ago(seconds=47), restore_step=8, restore_seconds=0.25)
        event(waiting[1], "admission_rejected", now, reason="quota_jobs")
        event(waiting[1], "admission_rejected", now, reason="private: /Users/someone")
        event(waiting[1], "a_future_kind", now)

        for revoked, expires in ((None, now + timedelta(hours=1)), (None, ago(hours=1)), (now, now + timedelta(hours=1))):
            agent = WorkerAgent(id=identity())
            session.add(agent)
            session.flush()
            session.add(WorkerCredential(worker_id=agent.id, secret_hash="f" * 64, expires_at=expires, revoked_at=revoked))
        for state, delivered, attempts, created in (("delivered", now, 1, ago(seconds=30)), ("pending", None, 4, ago(hours=2)), ("dead", None, 12, ago(hours=9))):
            session.add(TrackingOutbox(id=identity(), event_key=identity(), job_id=live.id, result_kind="managed", result_id=identity(),
                                       payload={}, payload_sha256="0" * 64, state=state, attempts=attempts, created_at=created,
                                       delivered_at=delivered, remote_run_id="r" if delivered else None))
    v = database.read()
    exact = {
        ("tensorramp_jobs", "queued"): 3, ("tensorramp_jobs", "running"): 4, ("tensorramp_jobs", "succeeded"): 1,
        ("tensorramp_jobs", "failed"): 1, ("tensorramp_jobs", "cancelled"): 0,
        ("tensorramp_running_jobs", "live"): 1, ("tensorramp_running_jobs", "overdue"): 2, ("tensorramp_running_jobs", "stale"): 1,
        ("tensorramp_execution_failures_total",): 4, ("tensorramp_jobs_awaiting_retry",): 1,
        ("tensorramp_queue_jobs", "ready"): 1, ("tensorramp_queue_jobs", "deferred"): 1, ("tensorramp_queue_jobs", "unenrolled"): 1,
        ("tensorramp_first_admission_wait_seconds_count",): 1, ("tensorramp_first_admission_wait_seconds_sum",): 2.5,
        ("tensorramp_next_claim_delay_seconds_count", "lease_expired"): 1, ("tensorramp_next_claim_delay_seconds_sum", "lease_expired"): 12,
        ("tensorramp_restore_seconds_count",): 1, ("tensorramp_restore_seconds_sum",): 0.25, ("tensorramp_restored_updates_total",): 8,
        ("tensorramp_admission_rejections_total", "quota_jobs"): 1, ("tensorramp_admission_rejections_total", "other"): 1,
        ("tensorramp_scheduling_events_total", "other"): 1, ("tensorramp_scheduling_events_total", "attempt_claimed"): 2,
        ("tensorramp_reservations", "physical", "live"): 1, ("tensorramp_reservations", "physical", "quarantined"): 1,
        ("tensorramp_reservations", "simulated", "overdue"): 1, ("tensorramp_reservations", "simulated", "stale"): 1,
        ("tensorramp_reserved_cpu_cores", "physical"): 3, ("tensorramp_reserved_cpu_cores", "simulated"): 3,
        ("tensorramp_reserved_memory_bytes", "physical", "live"): GIB,
        ("tensorramp_reserved_gpus", "simulated", "stale"): 1, ("tensorramp_reserved_gpus", "physical"): 0,
        ("tensorramp_reserved_vram_bytes", "simulated", "stale"): 8 * GIB, ("tensorramp_reserved_vram_bytes", "physical"): 0,
        ("tensorramp_capacity_cpu_cores", "physical", "usable"): 4, ("tensorramp_capacity_cpu_cores", "simulated", "unusable"): 4,
        ("tensorramp_capacity_gpus", "physical"): 0, ("tensorramp_capacity_vram_bytes", "simulated", "unusable"): 10 * GIB,
        ("tensorramp_host_detected_cpu_cores", "usable"): 10, ("tensorramp_host_detected_memory_bytes", "usable"): 16 * GIB,
        ("tensorramp_attempts_running",): 4, ("tensorramp_checkpoints_published_total",): 1,
        ("tensorramp_active_jobs", "physical", "present"): 1, ("tensorramp_active_jobs",): 1,
        ("tensorramp_voluntary_preemptions_total",): 1,
        ("tensorramp_workers", "physical", "healthy", "fresh"): 1, ("tensorramp_workers", "simulated", "healthy", "fresh"): 1,
        ("tensorramp_workers", "simulated", "unreported", "late"): 1, ("tensorramp_workers", "simulated", "unreported", "historical"): 1,
        ("tensorramp_worker_credentials", "valid"): 1, ("tensorramp_worker_credentials", "expired"): 1, ("tensorramp_worker_credentials", "revoked"): 1,
        ("tensorramp_outbox_events", "managed", "pending"): 1, ("tensorramp_outbox_events", "managed", "dead"): 1,
        ("tensorramp_outbox_undelivered_attempts", "managed"): 16,
        ("tensorramp_outbox_delivery_delay_seconds_count", "managed"): 1, ("tensorramp_outbox_delivery_delay_seconds_sum", "managed"): 30,
    }
    for (name, *labels), expected in exact.items():
        found = sum(number for (series, pairs), number in v.items() if series == name and set(labels) <= {item for _, item in pairs})
        assert found == pytest.approx(expected), (name, labels)
    for name, expected, labels in (("tensorramp_queue_oldest_age_seconds", 7200, {}), ("tensorramp_queue_oldest_ready_seconds", 600, {}),
                                   ("tensorramp_active_checkpoint_age_seconds", 400, {"class_": "physical"}),
                                   ("tensorramp_outbox_oldest_undelivered_seconds", 7200, {"kind": "managed"})):
        assert value(v, name, **labels) == pytest.approx(expected, abs=20), name
    assert value(v, "tensorramp_active_checkpoint_age_seconds", class_="simulated") is None


def test_series_do_not_grow_with_data_and_never_carry_identities(database):
    before = database.read()
    launches = []
    for _ in range(3):
        simulated_worker(database.engine)
        launches.append(launch(database.engine))
    for _ in range(4):
        _new_event(database.engine)
    after = database.read()
    optional = {name for name in METRICS if METRICS[name][1].endswith("Absent if none.")}
    keys = lambda values: {key for key in values if key[0] not in optional and not key[0].startswith("tensorramp_exporter_")}
    assert keys(before) == keys(after)
    allowed = {label: set(options) for name in (*METRICS, *SELF) for label, options in {**METRICS, **SELF}[name][2].items()}
    for name, spec in {**METRICS, **SELF}.items():
        for label, options in spec[2].items():
            allowed[label] |= set(options)
            assert label not in ("job", "instance") and not label.endswith("_id")
            assert all(re.fullmatch(r"[a-z][a-z_0-9]*", option) for option in options)
    assert all(item in allowed[label] for _, pairs in after for label, item in pairs)
    assert len(after) < 320
    ids = {item for launched in launches for item in launched if isinstance(item, str)}
    page = database.collector().collect()
    assert not any(item in page for item in ids) and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}", page)


def test_people_quotas_and_targets_are_counted_without_names(database):
    from tensorramp.models import ConsoleAccount, ConsoleAuditEvent, SubmissionTarget
    simulated_worker(database.engine)
    group, _, _, _ = launch(database.engine)
    person, secret_name = str(uuid.uuid4()), "somebody-private"
    with Session(database.engine) as session, session.begin():
        session.add(ConsoleAccount(id=person, username=secret_name, password_hash="$argon2id$" + "x" * 80, role="operator", must_change_password=False, password_changed_at=datetime.now(timezone.utc)))
        session.flush()
        for action, outcome, reason in (("job_submitted", "done", None), ("job_cancelled", "done", None), ("job_retried", "done", None), ("policy_changed", "done", "ordering"),
                                        ("something_new", "done", None), ("login", "refused", "invalid_credentials"), ("login", "refused", "invalid_credentials"),
                                        ("jobs", "refused", "not_allowed")):
            session.add(ConsoleAuditEvent(account_id=person, origin="browser", action=action, outcome=outcome, reason=reason))
        job = add_job(session)
        session.add(SupervisedJob(job_id=job.id, group_id=group, retry_base_seconds=1, last_admission_reason="quota_jobs"))
        session.add(SubmissionTarget(group_id=group, name=secret_name, image_id="sha256:" + "0" * 64, workloads={}, approved_at=None))
    values = database.read()
    seen = lambda name, **labels: values[(name, frozenset(labels.items()))]
    assert [seen("tensorramp_console_actions_total", action=name) for name in ("job_submitted", "job_cancelled", "job_retried", "policy_changed", "other")] == [1] * 5
    assert seen("tensorramp_console_refusals_total", kind="authentication") == 2 and seen("tensorramp_console_refusals_total", kind="authorization") == 1
    assert seen("tensorramp_queue_blocked_jobs", reason="quota_jobs") == 1 and seen("tensorramp_execution_targets", state="awaiting_approval") == 1
    assert secret_name not in database.collector().collect() and person not in database.collector().collect()


def test_counters_only_increase(database):
    simulated_worker(database.engine)
    counters = {name for name, spec in METRICS.items() if spec[0] in ("counter", "summary")}
    previous = {}
    group = None
    for _ in range(3):
        group, job, worker, token = launch(database.engine, group)
        with Session(database.engine) as session, session.begin():
            assert leases.finish(session, job, worker, token)
        current = {key: number for key, number in database.read().items() if re.sub("_(sum|count)$", "", key[0]) in counters or key[0] in counters}
        assert all(number >= previous.get(key, 0) for key, number in current.items())
        previous = current
    assert previous[("tensorramp_attempts_finished_total", frozenset({("outcome", "succeeded")}))] == 3


def test_text_format_escapes_and_refuses_undeclared_labels():
    declared = {"m": ("gauge", "a \\ b\nc", {"l": ('x"y\\z\n',)})}
    samples = Samples(declared)
    samples.set("m", 1.5, l='x"y\\z\n')
    assert render(samples) == '# HELP m a \\\\ b\\nc\n# TYPE m gauge\nm{l="x\\"y\\\\z\\n"} 1.5\n'
    for wrong in ({}, {"l": "other"}, {"l": 'x"y\\z\n', "job": "1"}):
        with pytest.raises(ValueError):
            samples.set("m", 1, **wrong)
    with pytest.raises(ValueError):
        samples.set("m", float("nan"), l='x"y\\z\n')


def test_scheduler_and_exporter_agree_on_inventory_freshness():
    assert exporter.FRESH_SECONDS == resources.FRESH_SECONDS


# Database access

def test_role_reads_what_is_needed_and_nothing_else(database):
    database.read()  # every query works with the column grants
    with psycopg.connect(database.monitor.replace("+psycopg", ""), autocommit=True) as connection:
        for statement in ("SELECT secret_hash FROM worker_credentials", "SELECT specification FROM training_jobs",
                          "SELECT uri FROM managed_checkpoints", "SELECT payload FROM tracking_outbox", "SELECT details FROM scheduling_events",
                          "SELECT report FROM worker_inventories", "SELECT * FROM artifacts",
                          "SELECT container_id FROM resource_reservations", "SELECT id FROM tenant_quotas"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)
        connection.execute("SET default_transaction_read_only = off")  # a session may do this; the grants still hold
        for statement in ("UPDATE training_jobs SET state = 'failed'", "DELETE FROM scheduling_events", "TRUNCATE artifacts",
                          "INSERT INTO workers VALUES ('x', 0, true, now())", "CREATE TABLE extra (id int)",
                          "SELECT state FROM training_jobs FOR UPDATE",
                          "DO $$ BEGIN LOCK TABLE training_jobs IN EXCLUSIVE MODE; END $$",
                          "CREATE ROLE other", "ALTER TABLE workers ADD extra int"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)


def role_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("monitoring_role", ROOT / "scripts/monitoring_role.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_role_opens_one_database_and_can_be_removed(server, tmp_path):
    script = role_script()
    own, other, role = server.database(), server.database(), "tensorramp_monitor_test"
    path = script.create(server.container, own, role, tmp_path / "private")
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(FileExistsError):
        script.create(server.container, own, role, path.parent)
    url = path.read_text().strip().replace(f"{server.container}:5432", f"127.0.0.1:{server.port}")
    collector = Collector(url)
    collector.collect()
    assert collector.succeeded
    collector.close()
    for database in (other, "postgres", "template1", "tensorramp_test"):
        with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
            psycopg.connect(url.replace(own, database), connect_timeout=3)
    with psycopg.connect(url, autocommit=True) as connection:
        shown = lambda name: connection.execute(f"SHOW {name}").fetchone()[0]
        assert [shown(name) for name in ("default_transaction_read_only", "statement_timeout", "transaction_timeout",
                                         "lock_timeout")] == ["on", "2s", "10s", "100ms"]
        connection.execute("SET default_transaction_read_only = off")
        for statement in ("CREATE TEMP TABLE x (id int)", "CREATE SCHEMA x", "SELECT pg_read_file('/etc/passwd')",
                          "SET ROLE tensorramp", "SELECT rolpassword FROM pg_authid", "COPY workers (id) TO PROGRAM 'cat'"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)
    # Another monitoring role still exists on this server, so its isolation must survive.
    with pytest.raises(SystemExit, match="another monitoring role"):
        script.remove(server.container, own, role, path.parent, True)
    assert not path.exists()
    assert server.sql(f"SELECT count(*) FROM pg_roles WHERE rolname = '{role}'") == "0"
    assert server.sql("SELECT to_regnamespace('tensorramp_monitoring') IS NULL", own) == "t"


def test_removing_the_last_role_restores_the_recorded_privileges_exactly(tmp_path):
    from observability_support import disposable_postgres
    script = role_script()
    with disposable_postgres(monitoring=False) as fresh:
        fresh.sql("REVOKE TEMPORARY ON DATABASE postgres FROM PUBLIC")  # a server that was already partly restricted
        effective = "SELECT datname, coalesce(datacl, acldefault('d', datdba)) FROM pg_database ORDER BY 1"
        before = fresh.sql(effective)
        assert "template1|{=c/" in before  # PostgreSQL gives PUBLIC no TEMPORARY here; it must not appear afterwards
        for name in ("tensorramp_monitor", "tensorramp_monitor_second"):
            script.create(fresh.container, "tensorramp_test", name, tmp_path / "private")
        assert script.public_privileges(fresh.container) == []
        # The application role keeps working everywhere.
        assert [fresh.sql("SELECT 1", name) for name in ("postgres", "template1", "tensorramp_test")] == ["1"] * 3
        fresh.sql("DROP OWNED BY tensorramp_monitor_second; DROP ROLE tensorramp_monitor_second")
        script.remove(fresh.container, "tensorramp_test", "tensorramp_monitor", tmp_path / "private", True)
        normal = lambda text: sorted("".join(sorted(line)) for line in text.splitlines())
        assert normal(fresh.sql(effective)) == normal(before)


def test_role_file_grants_exactly_the_columns_the_queries_use(server):
    granted = {tuple(line.split("|")) for line in server.sql(
        "SELECT table_name, column_name, privilege_type FROM information_schema.column_privileges WHERE grantee = 'tensorramp_monitor'").splitlines()}
    assert {privilege for _, _, privilege in granted} == {"SELECT"}
    text_ = " ".join(exporter.QUERIES.values())
    assert all(re.search(rf"\b{table}\b", text_) for table, _, _ in granted)
    # `id` and `name` are only granted so that rows can be counted.
    assert all(re.search(rf"\b{column}\b", text_) or column in ("id", "name") for _, column, _ in granted)


def test_privileged_role_is_refused_and_writes_are_impossible_even_for_it(database):
    owner = database_url({"TENSORRAMP_EXPORTER_DATABASE_URL": database.url})
    refused = Collector(owner)
    values, declared = parse(refused.collect())
    assert value(values, "tensorramp_exporter_failures_total", reason="role") == 1
    assert not set(declared) & set(METRICS)
    refused.close()
    allowed = Collector(owner, allow_privileged=True)
    allowed.collect()
    original = dict(exporter.QUERIES)
    try:
        exporter.QUERIES["jobs"] = "UPDATE training_jobs SET state = 'x' RETURNING state, state, 1, 1"
        time.sleep(exporter.MIN_INTERVAL_SECONDS)
        allowed.collect()
        assert not allowed.succeeded
    finally:
        exporter.QUERIES.clear()
        exporter.QUERIES.update(original)
        allowed.close()


def test_collection_takes_no_row_or_advisory_locks_and_ignores_lock_holders(database):
    simulated_worker(database.engine)
    launch(database.engine)
    with Session(database.engine) as holder, holder.begin():
        holder.execute(select(Job).with_for_update())
        holder.execute(select(ResourceReservation).with_for_update())
        assert value(database.read(), "tensorramp_running_jobs", lease="live") == 1  # row locks do not delay it
    one = database.collector()
    connection = one._connect()
    connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    for query in exporter.QUERIES.values():
        connection.execute(query, exporter.PARAMETERS).fetchall()
    with database.engine.connect() as other:
        modes = set(other.execute(text("SELECT locktype, mode FROM pg_locks WHERE pid = :p"), {"p": connection.info.backend_pid}).all())
    connection.close()
    assert modes == {("relation", "AccessShareLock"), ("virtualxid", "ExclusiveLock")}


def failed_with(collector, reason):
    values, declared = parse(collector.collect(max_age=0))
    assert value(values, "tensorramp_exporter_collection_success") == 0
    assert value(values, "tensorramp_exporter_failures_total", reason=reason) >= 1, values
    assert not set(declared) & set(METRICS), "a failed collection must not publish control-plane values"
    return values


def test_slow_query_and_long_transaction_time_out(database, monkeypatch):
    one = database.collector()
    one.collect()
    success = value(parse(one.collect())[0], "tensorramp_exporter_last_success_timestamp_seconds")
    monkeypatch.setattr(exporter, "STATEMENT_MS", 200)
    monkeypatch.setitem(exporter.QUERIES, "jobs", "SELECT pg_sleep(5)::text, '', 0, 0")
    started = time.monotonic()
    values = failed_with(one, "timeout")
    assert time.monotonic() - started < 2
    assert value(values, "tensorramp_exporter_last_success_timestamp_seconds") == success  # the old time stays visible
    monkeypatch.setattr(exporter, "STATEMENT_MS", 2000)
    monkeypatch.setattr(exporter, "COLLECTION_MS", 200)
    failed_with(one, "timeout")


def test_missing_table_and_missing_grant_are_reported(database):
    one = database.collector()
    database.server.sql("REVOKE SELECT (state) ON dispatches FROM tensorramp_monitor", database.name)
    failed_with(one, "privilege")
    database.server.sql("ALTER TABLE dispatches RENAME TO moved", database.name)
    failed_with(one, "schema")


def test_too_many_rows_fail_instead_of_being_cut(database, monkeypatch):
    monkeypatch.setitem(exporter.QUERIES, "jobs", "SELECT 'queued', NULL, 1, 0 FROM generate_series(1, 500)")
    failed_with(database.collector(), "other")


def test_database_outage_and_a_frozen_server_end_within_the_limit(server, database, monkeypatch):
    one = database.collector()
    one.collect()
    server.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = 'tensorramp-exporter'", "postgres")
    failed_with(one, "connection")
    assert value(parse(one.collect(max_age=0))[0], "tensorramp_exporter_collection_success") == 1  # reconnects by itself
    monkeypatch.setattr(exporter, "HARD_LIMIT_SECONDS", 1)
    subprocess.run(["docker", "pause", server.container], check=True, capture_output=True, timeout=10)
    try:
        started = time.monotonic()
        failed_with(one, "timeout")
        assert time.monotonic() - started < 3
    finally:
        subprocess.run(["docker", "unpause", server.container], check=True, capture_output=True, timeout=10)
    assert value(parse(one.collect(max_age=0))[0], "tensorramp_exporter_collection_success") == 1


# Process

def get(port, path="/metrics"):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as response:
            return response.status, response.read().decode(), response.headers["Content-Type"]
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), None


def test_process_endpoints_restart_and_secrecy(database):
    simulated_worker(database.engine)
    launch(database.engine, lease_seconds=60)  # the lease must stay live across the exporter restart
    control = lambda page: {key: number for key, number in parse(page)[0].items()
                            if not key[0].startswith("tensorramp_exporter_") and "age_seconds" not in key[0]}
    with exporter_process(database.monitor) as (process, port):
        assert get(port, "/healthz")[:2] == (200, "ok\n")
        status, first, kind = get(port)
        assert status == 200 and kind.startswith("text/plain; version=0.0.4")
        assert get(port, "/readyz")[0] == 200 and get(port, "/jobs")[0] == 404
        with ThreadPoolExecutor(8) as pool:
            assert all(status in (200,) for status, *_ in pool.map(lambda _: get(port), range(8)))
        process.kill()
        process.wait(timeout=5)
    with pytest.raises(urllib.error.URLError):
        get(port)
    with exporter_process(database.monitor) as (process, port):
        assert control(get(port)[1]) == control(first)  # everything is rebuilt from PostgreSQL
    broken = database.monitor.replace(database.server.password, "wrong-secret-value")
    with exporter_process(broken) as (process, port):
        assert get(port, "/healthz")[0] == 200 and get(port, "/readyz")[0] == 503
        page = get(port)[1]
        assert "tensorramp_exporter_collection_success 0" in page and "wrong-secret-value" not in page
        process.terminate()
        assert "wrong-secret-value" not in process.stderr.read()


@pytest.mark.parametrize("arguments, environment", [
    (["--host", "0.0.0.0"], {"TENSORRAMP_EXPORTER_DATABASE_URL": "postgresql://u:hunter2@h/d"}),
    ([], {}), ([], {"TENSORRAMP_DATABASE_URL": "postgresql://u:hunter2@h/d"}),
    ([], {"TENSORRAMP_EXPORTER_DATABASE_URL": "postgresql://u:hunter2@h/d?options=-c"}),
    ([], {"TENSORRAMP_EXPORTER_DATABASE_URL_FILE": "/nonexistent/hunter2"}),
])
def test_unsafe_or_missing_configuration_is_refused(monkeypatch, capsys, arguments, environment):
    for name in ("TENSORRAMP_DATABASE_URL", "TENSORRAMP_EXPORTER_DATABASE_URL", "TENSORRAMP_EXPORTER_DATABASE_URL_FILE"):
        monkeypatch.delenv(name, raising=False)
    for name, item in environment.items():
        monkeypatch.setenv(name, item)
    assert exporter.main(arguments) == 2
    assert "hunter2" not in "".join(capsys.readouterr())


# Logs

def test_records_follow_commit_and_rollback(database, records):
    with Session(database.engine) as session:
        oplog.stage(session, "job_enrolled", job_id=str(uuid.uuid4()))
        session.execute(text("SELECT 1"))
        assert not records
        session.rollback()
        session.commit()
        assert not records
        job = str(uuid.uuid4())
        oplog.stage(session, "job_enrolled", job_id=job)
        session.execute(text("SELECT 1"))
        with session.begin_nested():
            session.execute(text("SELECT 1"))
        assert not records  # a savepoint is not a commit
        session.commit()
    record, = records
    assert record["durability"] == "committed" and record["job_id"] == record["correlation_id"] == job
    assert datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).utcoffset() == timedelta(0)
    assert list(record)[:5] == ["timestamp", "severity", "component", "event", "durability"]


def test_unlisted_and_malformed_values_are_dropped(records):
    token = f"{uuid.uuid4()}.{'A' * 43}"
    oplog.observed("worker_failed", job_id="postgresql://u:hunter2@h/d", worker_id=token, reason="/Users/private/path",
                   error_class="A" * 43, duration_seconds=float("nan"), step="8", authorization="Bearer " + token,
                   prompt="hello", outcome="failed", fencing_token=2)
    record, = records
    assert set(record) == {"timestamp", "severity", "component", "event", "durability", "outcome", "fencing_epoch"}
    assert record["severity"] == "WARNING" and record["durability"] == "observed"


def test_failing_log_output_does_not_reach_the_caller(database, records, monkeypatch):
    monkeypatch.setattr(oplog, "_write", lambda *_: 1 / 0)
    with Session(database.engine) as session, session.begin():
        job = add_job(session).id
        oplog.stage(session, "job_enrolled", job_id=job)
    oplog.observed("worker_failed")
    with Session(database.engine) as session:
        assert session.get(Job, job) is not None


def test_process_failure_leaves_a_record(monkeypatch, records):
    from tensorramp import supervisor
    monkeypatch.setattr(supervisor, "_local_engine", lambda: (_ for _ in ()).throw(RuntimeError("/private/path")))
    monkeypatch.setattr(supervisor.oplog, "configure", lambda _: None)
    job = str(uuid.uuid4())
    with pytest.raises(RuntimeError):
        supervisor.main(["reconcile", "--job-id", job])
    record, = records
    assert (record["event"], record["error_class"], record["job_id"]) == ("process_failed", "RuntimeError", job)
    assert "private" not in json.dumps(record)


def test_one_job_can_be_followed_through_its_lifecycle(database, records):
    simulated_worker(database.engine)
    group, job, worker, token = launch(database.engine)
    with Session(database.engine) as session, session.begin():
        assert leases.renew(session, job, worker, token, 1)
    time.sleep(1.1)
    with Session(database.engine) as session, session.begin():
        assert leases.reconcile_expired(session, job) == "queued"
    mine = [record for record in records if record.get("correlation_id") == job]
    assert [record["event"] for record in mine] == ["job_enrolled", "resource_admitted", "attempt_claimed", "lease_renewed",
                                                    "attempt_expired", "resource_released", "job_requeued"]
    claimed, renewed, expired, released = (next(r for r in mine if r["event"] == name) for name in (
        "attempt_claimed", "lease_renewed", "attempt_expired", "resource_released"))
    assert claimed["attempt_id"] == renewed["attempt_id"] == expired["attempt_id"] and claimed["fencing_epoch"] == token
    assert renewed["severity"] == "DEBUG"  # hidden at the default level
    assert claimed["reservation_id"] == released["reservation_id"] and released["reason"] == "lease_expired"
    assert all(record["durability"] == "committed" for record in mine)


# Drills on simulated workers and a scripted MLflow server. Drills with real containers: test_observability_drills.py

def matching(values):
    """Alerts whose condition holds in one snapshot. Prometheus itself is not involved."""
    return {name for name, rule in ALERTS.items() if condition(rule["expr"], values, time.time())}


def test_drill_expired_heartbeat_becomes_visible_and_clears(database, records):
    simulated_worker(database.engine)
    _, job, *_ = launch(database.engine)
    v = database.read()
    assert value(v, "tensorramp_running_jobs", lease="live") == 1 and not matching(v)
    assert value(v, "tensorramp_active_heartbeat_age_seconds", class_="simulated") < 5
    time.sleep(1.1)
    v = database.read()
    assert value(v, "tensorramp_running_jobs", lease="overdue") == 1
    assert value(v, "tensorramp_reservations", class_="simulated", occupancy="overdue") == 1
    assert value(v, "tensorramp_active_heartbeat_age_seconds") is None
    assert matching(v) == {"TensorRampLeaseNotRecovered", "TensorRampExpiredLeaseHoldsReservation"}
    with Session(database.engine) as session, session.begin():
        leases.reconcile_expired(session, job)
    v = database.read()
    assert not matching(v) and value(v, "tensorramp_reservations") == 0
    assert value(v, "tensorramp_attempts_finished_total", outcome="expired") == 1
    assert value(v, "tensorramp_jobs_awaiting_retry") == 1
    assert {"attempt_expired", "job_requeued"} <= {record["event"] for record in records}


def test_old_simulated_reservation_is_history_not_an_alert(database):
    simulated_worker(database.engine)
    _, job, *_ = launch(database.engine)
    with Session(database.engine) as session, session.begin():
        session.get(Job, job).lease_expires_at = datetime.now(timezone.utc) - timedelta(hours=2)
    v = database.read()
    assert value(v, "tensorramp_reservations", class_="simulated", occupancy="stale") == 1
    assert value(v, "tensorramp_reservations", occupancy="live") == 0 and value(v, "tensorramp_reserved_gpus", class_="physical") == 0
    assert not matching(v)


def test_drill_tracking_server_offline_then_back(database, records, local_mlflow):  # noqa: F811
    _, uri = local_mlflow
    events = [_new_event(database.engine)[2] for _ in range(3)]
    dead_port = "http://127.0.0.1:9"  # nothing listens here
    counts = drain_outbox(database.engine, dead_port, backfill=False, event_ids=events)
    assert counts["retried"] == 3
    v = database.read()
    assert value(v, "tensorramp_outbox_events", kind="manual", state="pending") == 3
    assert value(v, "tensorramp_outbox_undelivered_attempts", kind="manual") == 3
    failures = [record for record in records if record["event"] == "outbox_delivery_failed"]
    assert len(failures) == 3 and {record["outcome"] for record in failures} == {"retry"}
    assert all(record["error_class"] == "TrackingError" and record["reason"] == "tracking_transport_error"
               and record["delivery_attempt"] == 1 and record["duration_seconds"] >= 0 for record in failures)
    with Session(database.engine) as session, session.begin():
        # Make the outage two hours old. Creation times are immutable, so this disposable database skips its triggers.
        session.execute(text("SET LOCAL session_replication_role = replica"))
        session.execute(text("UPDATE tracking_outbox SET available_at = available_at - interval '2 hours', "
                             "created_at = created_at - interval '2 hours'"))
    assert matching(database.read()) == {"TensorRampOutboxOld"}
    with Session(database.engine) as session, session.begin():
        session.get(TrackingOutbox, events[0]).attempts = 11
    drain_outbox(database.engine, dead_port, backfill=False, event_ids=events[:1])
    v = database.read()
    assert value(v, "tensorramp_outbox_events", state="dead") == 1
    assert matching(v) == {"TensorRampOutboxOld", "TensorRampOutboxDead"}
    requeue_dead_event(database.engine, events[0])
    assert drain_outbox(database.engine, uri, backfill=False, event_ids=events)["delivered"] == 3
    v = database.read()
    assert value(v, "tensorramp_outbox_events", state="delivered") == 3 and not matching(v)
    assert value(v, "tensorramp_outbox_oldest_undelivered_seconds") is None
    names = [record["event"] for record in records]
    assert names.count("outbox_delivered") == 3 and names.count("outbox_requeued") == 1


def test_drill_scheduling_continues_without_the_exporter(database):
    simulated_worker(database.engine, gpus=4, cpu=64000)
    with exporter_process(database.monitor) as (process, port):
        get(port)
        process.kill()
        process.wait(timeout=5)
        with pytest.raises(urllib.error.URLError):
            get(port)
        group, job, worker, token = launch(database.engine)  # nothing in the control plane notices
        with Session(database.engine) as session, session.begin():
            assert leases.finish(session, job, worker, token)
    with exporter_process(database.monitor) as (_, port):
        values = parse(get(port)[1])[0]
        assert value(values, "tensorramp_jobs", state="succeeded") == 1  # work done while it was down is counted


# Files

METRIC = re.compile(r"\btensorramp_[a-z_]+\b")


def series_names():
    names = {}
    for name, (kind, _, labels) in {**METRICS, **SELF, **CONSOLE}.items():
        for suffix in ("_sum", "_count") if kind == "summary" else ("",):
            names[name + suffix] = labels
    worker = worker_metrics.P
    for metric in worker_metrics._metrics:
        labels = {metric.label: metric.values} if metric.label else {}
        for suffix in ("_bucket", "_sum", "_count") if metric.kind == "histogram" else ("",):
            names[metric.name + suffix] = {**labels, **({"le": ()} if suffix == "_bucket" else {})}
    device = {"device": (), "source": ("nvidia-smi", "simulated")}
    for name in ("memory_total_bytes", "memory_used_bytes", "utilization_ratio", "observation_age_seconds", "quarantine_seconds"):
        names[f"{worker}gpu_{name}"] = device
    return {**names, worker + "gpu_status": {**device, "status": ("ready", "in_use", "blocked", "missing", "stale")},
            worker + "gpu_reserved_bytes": {**device, "state": ("active", "reclaiming", "quarantined")},
            worker + "agents": {"status": ("connected", "silent", "invited", "revoked")},
            worker + "certificates": {"status": ("valid", "expired", "revoked")},
            worker + "reservations": {"status": ("pending", "created", "running", "reclaiming", "quarantined")}}


def check_expression(expression):
    known = series_names()
    used = METRIC.findall(expression)
    assert used or "up{" in expression or "prometheus_notifications_errors_total" in expression or "ALERTS" in expression or "tensorramp:" in expression, expression
    assert set(used) <= set(known), expression
    for name, matchers in re.findall(r"\b(tensorramp_[a-z_]+)\{([^}]*)\}", expression):
        for label, how, wanted in re.findall(r'(\w+)(=~|!=|=)"([^"]*)"', matchers):
            assert label in known[name], (name, label)
            for option in wanted.split("|"):
                assert option in known[name][label], (name, label, option)
    for labels in re.findall(r"by \(([^)]*)\)", expression):
        own = {"environment"} | ({"alertmanager"} if "prometheus_notifications_errors_total" in expression else set())  # labels that Prometheus sets
        assert all(any(label.strip() in known[name] for name in used) or label.strip() in own for label in labels.split(","))
    assert expression.count("(") == expression.count(")") and expression.count("{") == expression.count("}")
    for name in re.findall(r"(?:rate|increase)\((tensorramp_[a-z_]+)", expression):
        if name.startswith(worker_metrics.P):
            assert re.search("_(total|bucket|sum|count)$", name), f"rate of a gauge: {name}"
            continue
        base = re.sub("_(sum|count)$", "", name)
        assert {**METRICS, **SELF, **CONSOLE}.get(name, {**METRICS, **SELF}.get(base))[0] in ("counter", "summary"), f"rate of a gauge: {name}"


def test_the_time_of_a_backup_comes_from_its_own_record(database, monkeypatch):
    """The monitoring role reads it through the view it already has. A record with another form is ignored."""
    from datetime import datetime, timezone
    success, failure = ("tensorramp_backup_last_" + name + "_timestamp_seconds" for name in ("success", "failure"))
    first = database.read()
    assert (value(first, "tensorramp_backup_scheduled"), value(first, success), value(first, failure)) == (0, None, None)
    with database.engine.begin() as connection:
        for action, reason in (("platform_backed_up", "backup 20261229T023000Z"), ("platform_backed_up", "backup 20261230T023000Z"),
                               ("platform_backed_up", "backup 20269930T023000Z"), ("platform_backed_up", "backup now"), ("platform_backup_failed", "backup 20261228T023000Z")):
            connection.execute(text("INSERT INTO console_audit_events (origin, action, outcome, reason) VALUES ('command_line', :action, 'done', :reason)"), {"action": action, "reason": reason})
    monkeypatch.setenv("TENSORRAMP_BACKUPS_SCHEDULED", "true")
    found = database.read()
    assert value(found, "tensorramp_backup_scheduled") == 1
    assert value(found, success) == datetime(2026, 12, 30, 2, 30, tzinfo=timezone.utc).timestamp()
    assert value(found, failure) == datetime(2026, 12, 28, 2, 30, tzinfo=timezone.utc).timestamp()


def test_alert_rules_are_complete_and_use_existing_series():
    names = [rule.get("alert") or rule["record"] for group in RULES["groups"] for rule in group["rules"]]
    assert len(names) == len(set(names)) and len(ALERTS) == 29
    for name, rule in ALERTS.items():
        check_expression(rule["expr"])
        assert set(rule) <= {"alert", "expr", "for", "labels", "annotations"}
        assert rule["labels"]["severity"] in ("warning", "critical")
        assert rule["annotations"]["summary"] and rule["annotations"]["threshold_basis"]
        assert re.fullmatch(r"\d+[sm]", rule.get("for", "1m"))


def test_conditions_only_claim_what_one_snapshot_can_show():
    healthy, _ = parse('# HELP tensorramp_preemptions_overdue x\n# TYPE tensorramp_preemptions_overdue gauge\ntensorramp_preemptions_overdue 1\n')
    assert condition(ALERTS["TensorRampPreemptionOverdue"]["expr"], healthy) is True
    assert condition(ALERTS["TensorRampOutboxGrowing"]["expr"], healthy) is None
    assert condition(ALERTS["TensorRampRepeatedExpiry"]["expr"], healthy) is None


def test_prometheus_is_local_and_collects_only_known_services():
    config = yaml.safe_load((ROOT / "observability/prometheus/prometheus.yml").read_text())
    assert set(config) == {"global", "rule_files", "scrape_configs", "alerting"}  # no remote_write
    receiver, = config["alerting"]["alertmanagers"]
    assert receiver == {"api_version": "v2", "static_configs": [{"targets": ["host.docker.internal:9095"]}]}  # this machine only
    targets = {target for job in config["scrape_configs"] for entry in job.get("static_configs", ()) for target in entry["targets"]}
    assert targets == {"exporter:9464", "localhost:9090", "host.docker.internal:8010"}
    listed, = [entry["files"] for job in config["scrape_configs"] for entry in job.get("file_sd_configs", ())]
    assert listed == ["/etc/prometheus/targets/worker-server*.json"]
    assert json.loads((ROOT / "observability/prometheus/targets/worker-server.json").read_text()) == []  # nothing by default


def test_dashboards_use_existing_series_and_the_provisioned_datasource():
    source = yaml.safe_load((ROOT / "observability/grafana/provisioning/datasources/prometheus.yml").read_text())["datasources"][0]
    provider = yaml.safe_load((ROOT / "observability/grafana/provisioning/dashboards/tensorramp.yml").read_text())["providers"][0]
    compose = yaml.safe_load((ROOT / "compose.observability.yaml").read_text())
    assert f"./observability/grafana/dashboards:{provider['options']['path']}:ro" in compose["services"]["grafana"]["volumes"]
    assert set(DASHBOARDS) == {"tensorramp-control-plane", "tensorramp-reliability", "tensorramp-tracking", "tensorramp-evidence",
                               "tensorramp-workers", "tensorramp-console"}
    recorded = {rule["record"] for group in RULES["groups"] for rule in group["rules"] if "record" in rule}
    for name, board in DASHBOARDS.items():
        assert board["uid"] == name and board["title"]
        ids = [panel["id"] for panel in board["panels"]]
        assert len(ids) == len(set(ids))
        cells = set()
        for panel in board["panels"]:
            grid = panel["gridPos"]
            assert grid["x"] + grid["w"] <= 24
            area = {(x, y) for x in range(grid["x"], grid["x"] + grid["w"]) for y in range(grid["y"], grid["y"] + grid["h"])}
            assert not area & cells, f"{panel['title']} overlaps"
            cells |= area
            for target in panel.get("targets", ()):
                assert target["datasource"]["uid"] == panel["datasource"]["uid"] == source["uid"]
                assert set(re.findall(r"tensorramp:[a-z_:]+", target["expr"])) <= recorded
                # Prometheus adds this label. Without the filter, two exporters would be added together.
                own, chosen = r'environment="\$environment"', r"\b(?:tensorramp[_:][a-z_:]+|ALERTS|up)\b"
                assert len(re.findall(chosen + r"\{[^}]*" + own + r"\}", target["expr"])) == len(re.findall(chosen, target["expr"]))
                check_expression(re.sub(",?" + own, "", target["expr"]))
                assert panel["fieldConfig"]["defaults"]["unit"] and panel["fieldConfig"]["defaults"]["noValue"]
        for expression in (target["expr"] for panel in board["panels"] for target in panel.get("targets", ())):
            for selector in re.findall(r"tensorramp_worker_server_gpu_(?:memory|utilization|observation|quarantine|status|reserved)[a-z_]*(\{[^}]*\})", expression):
                assert 'source="nvidia-smi"' in selector  # a simulated device never looks like a real one
        text_ = json.dumps(board)
        assert "simulated" not in text_ or "physical" in text_


def test_stack_is_local_and_unprivileged():
    compose = yaml.safe_load((ROOT / "compose.observability.yaml").read_text())
    for name, service in compose["services"].items():
        assert "@sha256:" in service["image"] or (name == "exporter" and "build" in service)
        assert service["read_only"] and service["cap_drop"] == ["ALL"] and "no-new-privileges:true" in service["security_opt"]
        assert not {"privileged", "network_mode", "pid", "devices", "env_file"} & set(service)
        assert all(port.startswith("127.0.0.1:") for port in service.get("ports", []))
        for volume in service.get("volumes", []):
            assert "docker.sock" not in volume and (volume.endswith(":ro") or not volume.startswith((".", "/")))
        assert "database" not in service["networks"] or name == "exporter"
    assert "ports" not in compose["services"]["exporter"]
    assert compose["networks"]["metrics"]["internal"] and compose["networks"]["database"]["external"]
    base = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert compose["name"] != base["name"] and compose["networks"]["database"]["name"] == base["networks"]["database"]["name"]
    assert all(entry["file"].startswith("./.local/") for entry in compose["secrets"].values())  # ignored by Git

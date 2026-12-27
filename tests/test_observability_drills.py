"""Failure drills with real local CPU worker containers. The database is shared, so counters are compared as changes.

Alert conditions are checked against single snapshots; no Prometheus is involved.
"""
import json
import os
import subprocess
import time

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from observability_support import ROOT, parse, value
from tensorramp import resources
from tensorramp.exporter import Collector, database_url
from tensorramp.models import Job, ResourceReservation
from test_observability import matching
from test_physical_cpu import REQUEST, _row, pool  # noqa: F401 (fixture)
from test_postgres_integration import URL, _linux_worker_manifest, client, local_supervisor_process  # noqa: F401
from test_preemption import IMAGE as PREEMPTION_IMAGE, policy_cpu  # noqa: F401 (fixture)

WORKER_IMAGE = os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID")
pytestmark = pytest.mark.skipif(not URL or not WORKER_IMAGE or not PREEMPTION_IMAGE,
                                reason="dedicated test database and CPU worker images not configured")


@pytest.fixture
def metrics():
    # The application role is acceptable only here: this is the dedicated test database. The monitoring views exist there
    # only while a monitoring role does, so they are added and removed again if necessary.
    engine = create_engine(URL)
    with engine.begin() as connection:
        added = connection.scalar(text("SELECT to_regnamespace('tensorramp_monitoring') IS NULL"))
        if added:
            connection.exec_driver_sql((ROOT / "observability/monitoring_views.sql").read_text().replace("%", "%%"))
    collector = Collector(database_url({"TENSORRAMP_EXPORTER_DATABASE_URL": URL}), allow_privileged=True)

    def read():
        values, _ = parse(collector.collect(max_age=0))
        assert value(values, "tensorramp_exporter_collection_success") == 1
        return values
    yield read
    collector.close()
    if added:
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP SCHEMA tensorramp_monitoring CASCADE")
    engine.dispose()


def sample_until(metrics, finished, timeout=60):
    """Snapshots every 0.2 s until finished(); like a scraper, only much faster."""
    snapshots, deadline = [], time.monotonic() + timeout
    while time.monotonic() < deadline:
        snapshots.append(metrics())
        if finished():
            return [*snapshots, metrics()]
        time.sleep(0.2)
    pytest.fail("Timed out during the drill")


def log_records(tmp_path, job_id):
    found = []
    for path in [*tmp_path.glob("service-*.stderr"), *(tmp_path / "supervisor-logs").glob("*.stderr")]:
        for line in path.read_text().splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("correlation_id") == job_id:
                found.append(record)
    return sorted(found, key=lambda record: record["timestamp"])


def is_order(names, wanted):
    rest = iter(names)
    return all(name in rest for name in wanted)


def change(before, after, name, /, **labels):
    return value(after, name, **labels) - value(before, name, **labels)


def test_drill_worker_termination_and_checkpoint_recovery(client, pool, local_supervisor_process, metrics, tmp_path):  # noqa: F811
    engine, worker_id = pool
    register, start, wait, *_ = local_supervisor_process
    before = metrics()
    alerts_before = matching(before)
    manifest = _linux_worker_manifest(WORKER_IMAGE, steps=12, checkpoint_every=4)
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    register(job_id, cpu_request=REQUEST)
    service = start(image_id=WORKER_IMAGE, cpu_worker_id=worker_id)
    try:
        wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
        running = metrics()
        assert value(running, "tensorramp_active_jobs", class_="physical", checkpoint="present") == 1
        assert value(running, "tensorramp_reservations", class_="physical", occupancy="live") == 1
        assert value(running, "tensorramp_reserved_cpu_cores", class_="physical", occupancy="live") == 1
        assert value(running, "tensorramp_active_heartbeat_age_seconds", class_="physical") < 5
        first = _row(engine, job_id)
        # Exactly this test's own container, by its immutable ID.
        subprocess.run(["docker", "container", "kill", "--signal", "KILL", first.container_id], check=True,
                       capture_output=True, timeout=10)

        def recovered():
            with Session(engine) as session:
                return session.get(Job, job_id).state == "succeeded" and _row(engine, job_id).state == "released"
        during = sample_until(metrics, recovered)
        after = during[-1]
        assert any(value(v, "tensorramp_jobs_awaiting_retry") > value(before, "tensorramp_jobs_awaiting_retry") for v in during)
        assert change(before, after, "tensorramp_attempts_finished_total", outcome="expired") == 1
        assert change(before, after, "tensorramp_attempts_finished_total", outcome="succeeded") == 1
        assert change(before, after, "tensorramp_execution_failures_total") == 1
        assert change(before, after, "tensorramp_voluntary_preemptions_total") == 0
        assert change(before, after, "tensorramp_next_claim_delay_seconds_count", after="lease_expired") == 1
        assert change(before, after, "tensorramp_next_claim_delay_seconds_sum", after="lease_expired") > 0
        assert change(before, after, "tensorramp_restore_seconds_count") == 1
        assert change(before, after, "tensorramp_restored_updates_total") == 4
        assert value(after, "tensorramp_reservations", class_="physical", occupancy="live") == 0
        # The supervisor recovers within seconds, so nothing outlasts an alert's waiting time.
        assert matching(after) == alerts_before
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=15)
    records = log_records(tmp_path, job_id)
    names = [record["event"] for record in records]
    assert is_order(names, ["resource_admitted", "attempt_claimed", "container_created", "worker_ready", "checkpoint_published",
                            "worker_failed", "container_removed", "attempt_expired", "resource_released", "job_requeued",
                            "resource_admitted", "attempt_claimed", "worker_ready", "checkpoint_published",
                            "result_registered"]), names
    failed = next(record for record in records if record["event"] == "worker_failed")
    expired = next(record for record in records if record["event"] == "attempt_expired")
    assert (failed["durability"], expired["durability"]) == ("observed", "committed")
    assert failed["fencing_epoch"] == expired["fencing_epoch"] == 1
    assert {record["component"] for record in records} == {"supervisor", "broker"}
    written = "\n".join(json.dumps(record) for record in records)
    assert URL not in written and str(tmp_path) not in written and "/" not in written


def test_drill_preemption_and_reclamation(policy_cpu, metrics, tmp_path):  # noqa: F811
    engine, worker, group, submit, service, wait, events, _ = policy_cpu
    before = metrics()
    alerts_before = matching(before)
    victim = submit(32, 0, max_attempts=1)
    process = service()
    wait("checkpoint_published", job_id=victim, predicate=lambda e: e["step"] == 8)
    urgent = submit(4, 100)

    def done():
        with Session(engine) as session:
            open_ = session.scalar(select(func.count()).select_from(ResourceReservation).where(
                ResourceReservation.job_id.in_((victim, urgent)), ResourceReservation.state.in_(resources.ACTIVE)))
            return not open_ and {session.get(Job, job).state for job in (victim, urgent)} == {"succeeded"}
    during = sample_until(metrics, done, timeout=90)
    after = during[-1]
    assert any(value(v, "tensorramp_preemptions_active") for v in during)
    assert change(before, after, "tensorramp_preemptions_finished_total", outcome="completed") == 1
    assert change(before, after, "tensorramp_voluntary_preemptions_total") == 1
    assert change(before, after, "tensorramp_execution_failures_total") == 0  # a preemption is not a failure
    assert change(before, after, "tensorramp_attempts_finished_total", outcome="preempted") == 1
    assert change(before, after, "tensorramp_next_claim_delay_seconds_count", after="preemption") == 1
    for phase in ("checkpoint", "termination", "reclamation"):
        assert change(before, after, "tensorramp_preemption_phase_seconds_count", phase=phase) == 1
        assert change(before, after, "tensorramp_preemption_phase_seconds_sum", phase=phase) > 0
    assert change(before, after, "tensorramp_restored_updates_total") > 0
    assert value(after, "tensorramp_preemptions_active") == 0 and matching(after) == alerts_before
    process.terminate()
    process.wait(timeout=15)
    records = log_records(tmp_path, victim)
    names = [record["event"] for record in records]
    assert is_order(names, ["preemption_requested", "preemption_checkpoint_accepted", "preemption_termination_confirmed",
                            "container_removed", "resource_released", "preemption_completed", "attempt_claimed",
                            "worker_ready", "result_registered"]), names
    linked = {record.get("request_id") for record in records if record["event"].startswith("preemption_")}
    assert len(linked) == 1 and None not in linked
    assert "worker_failed" not in names and "attempt_expired" not in names

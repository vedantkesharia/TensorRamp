"""Tenants, quotas, targets, policies, remote workers, the readiness list and the explanation of a waiting job."""
import os
import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from console_support import FINGERPRINTS, GIB, ORIGIN, Person, key, request, rows, start, target, tenant
from observability_support import disposable_postgres, parse, value
from tensorramp import console_api, console_commands as commands, worker_identity
from tensorramp.console_api import create_console
from tensorramp.models import SupervisorGroup
from tensorramp.scheduling import reserve_next

pytestmark = pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_DATABASE_URL"), reason="needs the local PostgreSQL image")
LIMITS = {"max_jobs": 2, "max_cpu_millicores": 2000, "max_ram_bytes": 2 * GIB, "max_gpus": 0, "max_vram_bytes": 0, "budget_microusd": 0, "weight": 1}
POLICY = {"ordering": "aging", "placement": "best_fit", "aging_seconds": 20, "starvation_seconds": 200, "window_seconds": 1000, "preemption_enabled": False}


@pytest.fixture(scope="module")
def server():
    with disposable_postgres() as found:
        yield found


@pytest.fixture
def world(server, monkeypatch):
    url = server.url(server.database())
    engine = create_engine(url)
    monkeypatch.setattr(console_api, "probe", lambda: {"services": [{"name": name, "status": "up", "detail": "", "url": None} for name in (
        "Prometheus", "Metrics exporter", "Grafana", "MLflow")], "alerts": [], "alert_rules": 0, "alerts_available": True, "checked_at": "2026-01-01T00:00:00Z", "dashboards": []})
    with TestClient(create_console(url, origin=ORIGIN)) as client:
        yield type("World", (), {"client": client, "engine": engine, "boss": Person(client, engine), "person": lambda self, *a: Person(client, engine, *a)})()
    engine.dispose()


def refused(answer, status, code):
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text


def audit(world, action):
    return [row["reason"] for row in rows(world.engine, "SELECT reason FROM console_audit_events WHERE action = :action AND outcome = 'done' ORDER BY id", action=action)]


# Tenants and quotas ---------------------------------------------------------------------------------------------------

def test_a_tenant_is_created_changed_and_every_change_is_recorded(world):
    made = world.boss.post("tenants", {"name": "  Applied   research ", "limits": LIMITS})
    assert made.status_code == 201 and made.json()["version"] == 1
    home = made.json()["tenant_id"]
    changed = world.boss.post(f"tenants/{home}", {"name": "Applied research", "expected_version": 1, "limits": {**LIMITS, "max_jobs": 5, "budget_microusd": 7}})
    assert changed.json() == {"tenant_id": home, "version": 2, "notes": []}
    shown = next(item for item in world.boss.get("tenants").json()["items"] if item["id"] == home)
    assert (shown["name"], shown["version"], shown["max_jobs"], shown["budget_microusd"]) == ("Applied research", 2, 5, 7)
    assert audit(world, "tenant_created") == [None] and sorted(audit(world, "tenant_changed")) == ["budget_microusd 0 to 7", "max_jobs 2 to 5"]
    same = world.boss.post(f"tenants/{home}", {"name": "Applied research", "expected_version": 2, "limits": {**LIMITS, "max_jobs": 5, "budget_microusd": 7}})
    assert same.json()["version"] == 2, "nothing changed, so nothing is recorded"


def test_two_people_cannot_overwrite_each_other(world):
    home, answers = tenant(world.engine), []
    people = [world.boss, world.person()]
    gate = threading.Barrier(2)

    def change(person, jobs):
        gate.wait()
        answers.append(person.post(f"tenants/{home}", {"name": "One", "expected_version": 1, "limits": {**LIMITS, "max_jobs": jobs}}).status_code)

    threads = [threading.Thread(target=change, args=(person, 10 + number)) for number, person in enumerate(people)]
    [thread.start() for thread in threads], [thread.join() for thread in threads]
    assert sorted(answers) == [200, 409]
    refused(world.boss.post(f"tenants/{home}", {"name": "One", "expected_version": 1, "limits": LIMITS}), 409, "changed_meanwhile")


def test_names_are_unique_and_values_are_checked(world):
    assert world.boss.post("tenants", {"name": "Same", "limits": LIMITS}).status_code == 201
    refused(world.boss.post("tenants", {"name": "Same", "limits": LIMITS}), 409, "name_taken")
    refused(world.boss.post("tenants", {"name": "   ", "limits": LIMITS}), 422, "invalid_name")
    for wrong in ({"max_jobs": 0}, {"max_jobs": "2"}, {"max_jobs": True}, {"max_cpu_millicores": -1}, {"max_ram_bytes": 2**60}, {"weight": 101}, {"max_gpus": 1.5}, {"unknown": 1}):
        answer = world.boss.post("tenants", {"name": "Wrong", "limits": {**LIMITS, **wrong}})
        assert answer.status_code == 422, wrong
    refused(world.boss.post(f"tenants/{uuid.uuid4()}", {"name": "None", "expected_version": 1, "limits": LIMITS}), 404, "not_found")


def test_a_smaller_quota_stops_no_running_job_but_the_next_one(world):
    home, (worker, group) = tenant(world.engine), target(world.engine)
    first, second = (world.boss.post("jobs", request(home, group), key()).json()["job_id"] for _ in range(2))
    running, _ = start(world.engine, group, worker)
    small = world.boss.post(f"tenants/{home}", {"name": "Small", "expected_version": 1, "limits": {**LIMITS, "max_jobs": 1, "max_cpu_millicores": 500}})
    assert "They continue" in small.json()["notes"][0]
    assert reserve_next(world.engine, group) is None
    waiting = world.boss.get(f"jobs/{second if running == first else first}").json()["waiting"]
    assert waiting["code"] == "quota_jobs" and waiting["fit"][0] == {"resource": "jobs", "requested": 1, "quota": 1, "quota_used": 1, "capacity": None, "capacity_reserved": None}
    assert world.boss.get(f"jobs/{running}").json()["job"]["status"] == "running"


def test_a_gpu_quota_approves_no_gpu(world):
    """The number is stored and shown. It adds no capacity, no target and no workload."""
    made = world.boss.post("tenants", {"name": "GPU", "limits": {**LIMITS, "max_gpus": 4, "max_vram_bytes": 64 * GIB}}).json()
    assert "only a limit" in made["notes"][-1]
    assert world.boss.get("capacity").json()["gpu_execution"] == "unavailable" and rows(world.engine, "SELECT count(*) AS n FROM gpu_devices")[0]["n"] == 0
    options = world.boss.get("submission").json()
    assert {item["id"] for item in options["workloads"]} == {"cpu-mlp", "lora-fixture"} and any("GPU" in item["title"] for item in options["unavailable"])
    _, group = target(world.engine)
    refused(world.boss.post("jobs", {**request(made["tenant_id"], group), "workload": "gpu"}, key()), 422, "invalid_request")


def test_only_administrators_manage(world):
    home, (worker, group) = tenant(world.engine), target(world.engine)
    changes = {"tenants": {"name": "x", "limits": LIMITS}, f"tenants/{home}": {"name": "x", "expected_version": 1, "limits": LIMITS}, f"targets/{group}": {"approved": False},
               f"scheduler/pools/{worker}": {**POLICY, "expected_version": 1}, f"agents/{uuid.uuid4()}/revoke": {}}
    for role in ("viewer", "operator"):
        person = world.person(role, [home])
        for path, body in changes.items():
            refused(person.post(path, body), 403, "not_allowed")
        for path in ("readiness", "management", "accounts", "audit"):
            refused(person.get(path), 403, "not_allowed")
    assert rows(world.engine, "SELECT count(*) AS n FROM console_audit_events WHERE outcome = 'refused' AND reason = 'not_allowed'")[0]["n"] == 2 * len(changes)
    for path, body in changes.items():
        refused(world.boss.post(path, body, x_csrf_token="wrong"), 403, "csrf")


def test_memberships_change_only_from_the_state_the_person_saw(world):
    one, two = tenant(world.engine), tenant(world.engine)
    member = world.person("operator", [one])
    refused(world.boss.post(f"accounts/{member.id}", {"tenants": [two], "expected_tenants": []}), 409, "changed_meanwhile")
    assert world.boss.post(f"accounts/{member.id}", {"tenants": [two], "expected_tenants": [one]}).status_code == 200
    assert [item["id"] for item in member.get("tenants").json()["items"]] == [two]


# Targets, policies, remote workers ------------------------------------------------------------------------------------

def waiting_target(world):
    """A target as the command line leaves it: checked, and waiting for an administrator."""
    worker, group = target(world.engine)
    second = str(uuid.uuid4())
    with Session(world.engine) as session, session.begin():
        old = session.get(SupervisorGroup, group)
        session.add(SupervisorGroup(id=second, store="", staging="", logs="", runtime=old.runtime, image_id=old.image_id, concurrency=1, cpu_worker_id=worker, scheduler_pool_id=worker))
        session.flush()
        commands.check_target(session, second, "Waiting", probe=lambda _: dict(FINGERPRINTS))
    return worker, second


def test_a_target_takes_jobs_only_after_approval_and_not_after_withdrawal(world):
    home, (_, group) = tenant(world.engine), waiting_target(world)
    state = lambda: next(item for item in world.boss.get("management").json()["targets"] if item["id"] == group)["state"]  # noqa: E731
    assert state() == "awaiting_approval" and group not in {item["id"] for item in world.boss.get("submission").json()["targets"]}
    refused(world.boss.post("jobs", request(home, group), key()), 422, "target_not_available")
    assert world.boss.post(f"targets/{group}", {"approved": False}).json()["changed"] is False
    assert world.boss.post(f"targets/{group}", {"approved": True}).json()["changed"] is True and state() == "approved"
    assert world.boss.post(f"targets/{group}", {"approved": True}).json()["changed"] is False, "a second click changes nothing"
    assert world.boss.post("jobs", request(home, group), key()).status_code == 201
    assert world.boss.post(f"targets/{group}", {"approved": False}).json()["changed"] is True and state() == "withdrawn"
    refused(world.boss.post("jobs", request(home, group), key()), 422, "target_not_available")
    refused(world.boss.post(f"targets/{uuid.uuid4()}", {"approved": True}), 404, "not_found")


def test_an_approval_ends_with_the_image_it_was_given_for(world):
    _, group = waiting_target(world)
    world.boss.post(f"targets/{group}", {"approved": True})
    check = lambda session: commands.check_target(session, group, "Waiting", probe=lambda _: dict(FINGERPRINTS))  # noqa: E731
    with Session(world.engine) as opened, opened.begin():
        check(opened)
    assert next(item for item in world.boss.get("management").json()["targets"] if item["id"] == group)["state"] == "approved", "the same check keeps the approval"
    with Session(world.engine) as opened, opened.begin():
        opened.get(SupervisorGroup, group).image_id = "sha256:" + "2" * 64
    world.boss.post(f"targets/{group}", {"approved": False})
    refused(world.boss.post(f"targets/{group}", {"approved": True}), 409, "check_again")
    with Session(world.engine) as opened, opened.begin():
        check(opened)
    assert next(item for item in world.boss.get("management").json()["targets"] if item["id"] == group)["state"] == "awaiting_approval"


def test_a_policy_changes_with_its_version_and_only_to_valid_values(world):
    worker, _ = target(world.engine)
    assert world.boss.post(f"scheduler/pools/{worker}", {**POLICY, "expected_version": 1}).json() == {"pool_id": worker, "version": 2}
    refused(world.boss.post(f"scheduler/pools/{worker}", {**POLICY, "expected_version": 1}), 409, "changed_meanwhile")
    refused(world.boss.post(f"scheduler/pools/{worker}", {**POLICY, "expected_version": 2, "preemption_enabled": True}), 422, "invalid_policy")
    refused(world.boss.post(f"scheduler/pools/{worker}", {**POLICY, "expected_version": 2, "aging_seconds": 300}), 422, "invalid_policy")
    refused(world.boss.post(f"scheduler/pools/{uuid.uuid4()}", {**POLICY, "expected_version": 1}), 404, "not_found")
    assert "ordering priority to aging" in audit(world, "policy_changed")


def test_a_remote_worker_is_revoked_at_once(world):
    with Session(world.engine) as session, session.begin():
        agent, _ = worker_identity.invite(session, 600)
    assert [(item["id"], item["state"]) for item in world.boss.get("management").json()["agents"]] == [(agent, "invited")]
    assert world.boss.post(f"agents/{agent}/revoke").json() == {"agent_id": agent, "changed": True}
    assert world.boss.post(f"agents/{agent}/revoke").json()["changed"] is False
    assert world.boss.get("management").json()["agents"][0]["state"] == "revoked" and len(audit(world, "worker_revoked")) == 1
    refused(world.boss.post(f"agents/{uuid.uuid4()}/revoke"), 404, "not_found")


# Readiness and waiting jobs -------------------------------------------------------------------------------------------

def test_the_readiness_list_follows_the_real_state(world):
    def look():
        answer = world.boss.get("readiness").json()
        return answer["accepts_jobs"], {item["key"]: item["state"] for item in answer["steps"]}

    assert look() == (False, {"schema": "done", "roles": "attention", "tenant": "needed", "worker": "needed", "target": "needed", "scheduler": "needed",
                              "tracking": "done", "monitoring": "done", "first_job": "needed"})
    home, (_, group) = tenant(world.engine), waiting_target(world)
    with world.engine.begin() as connection:
        connection.exec_driver_sql("UPDATE submission_targets SET withdrawn_at = now() WHERE approved_at IS NOT NULL")
    assert look()[1]["worker"] == "done" and look()[1]["target"] == "needed"
    world.boss.post(f"targets/{group}", {"approved": True})
    ready, steps = look()
    assert not ready and steps["target"] == "done" and steps["scheduler"] == "needed", "nobody asks for work yet"
    reserve_next(world.engine, group)
    assert look()[0] is True
    world.boss.post("jobs", request(home, group), key())
    assert look()[1]["first_job"] == "done"
    with world.engine.begin() as connection:
        connection.exec_driver_sql("UPDATE worker_inventories SET reported_at = now() - interval '5 minutes'")
    assert look()[0] is False and look()[1]["worker"] == "needed", "a silent worker is no worker"


def test_a_waiting_job_says_why(world):
    home, (_, group) = tenant(world.engine, max_cpu_millicores=1500), target(world.engine)
    job = world.boss.post("jobs", request(home, group), key()).json()["job_id"]
    why = lambda who=world.boss: who.get(f"jobs/{job}").json()["waiting"]  # noqa: E731
    assert why()["code"] == "no_scheduler"
    with world.engine.begin() as connection:
        connection.exec_driver_sql(f"UPDATE supervisor_groups SET scheduler_poll_until = now() + interval '1 minute' WHERE id = '{group}'")
    assert why()["code"] == "next_round" and why(world.person("viewer", [home]))["fit"] == why()["fit"]
    cpu = next(row for row in why()["fit"] if row["resource"] == "cpu_millicores")
    assert cpu == {"resource": "cpu_millicores", "requested": 1000, "quota": 1500, "quota_used": 0, "capacity": 2000, "capacity_reserved": 0}
    # Somebody else's reservation is visible as used capacity, never as a job.
    for reason, set_ in (("compatible_capacity_busy", "last_admission_reason = 'compatible_capacity_busy'"), ("retry_backoff", "next_attempt_at = now() + interval '1 hour'")):
        with world.engine.begin() as connection:
            connection.exec_driver_sql(f"UPDATE supervised_jobs SET {set_} WHERE job_id = '{job}'")
            connection.exec_driver_sql(f"UPDATE training_jobs SET execution_failures = 1 WHERE id = '{job}'")
        assert why()["code"] == reason
    world.boss.post(f"jobs/{job}/cancel")
    assert why() is None


def test_console_metrics_have_no_names(world):
    world.client.get("/v1/jobs", headers={"origin": ORIGIN})
    answer = world.client.get("/metrics")
    values, kinds = parse(answer.text)
    assert value(values, "tensorramp_console_database_up", connection="changes") == 1 and value(values, "tensorramp_console_service_up", service="mlflow") == 1
    assert value(values, "tensorramp_console_responses_total", result="signed_out") >= 1 and world.boss.username not in answer.text
    assert world.client.get("/metrics", headers={"host": "host.docker.internal:8010"}).status_code == 200


def test_two_administrators_who_change_each_other_do_not_block_each_other(world, monkeypatch):
    """Each request used to lock its own account before it waited for the other's: a deadlock, which PostgreSQL ends with an error."""
    people, answers = [world.boss, world.person()], []
    both, existing = threading.Barrier(2), console_api.auth._existing

    def meet(session, account_id):
        try:
            both.wait(timeout=1)  # passes only if two changes hold their first locks at once
        except threading.BrokenBarrierError:
            pass
        return existing(session, account_id)
    monkeypatch.setattr(console_api.auth, "_existing", meet)

    def change(person, other):
        answers.append(person.post(f"accounts/{other.id}", {"role": "administrator", "disabled": False}).status_code)
    threads = [threading.Thread(target=change, args=(person, other)) for person, other in (people, people[::-1])]
    [thread.start() for thread in threads], [thread.join() for thread in threads]
    assert answers == [200, 200]


def test_the_same_browser_can_end_its_sessions_twice_at_once(world):
    for _ in range(5):
        person, answers, gate = world.person(), [], threading.Barrier(2)

        def leave():
            gate.wait()
            answers.append(person.post("session/logout", {"everywhere": True}).status_code)
        threads = [threading.Thread(target=leave) for _ in range(2)]
        [thread.start() for thread in threads], [thread.join() for thread in threads]
        assert 200 in answers and set(answers) <= {200, 401}

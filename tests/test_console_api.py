"""The reading half of the console API: what it answers, what it refuses and what it never shows."""
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from observability_support import ROOT
from console_support import signed_in
from tensorramp import console_api, console_queries as q
from tensorramp.console_api import create_console, local_url
from test_observability import add_job, launch, server, simulated_worker  # noqa: F401 (fixture)

PRIVATE = re.compile(r"/Users/|/private/|/home/|/kaggle|file:|postgresql|GPU-[0-9a-f]{8}-|PRIVATE KEY|secret_hash|idempotency", re.I)
MISSING = str(uuid.uuid4())
LISTS = ["jobs", "workers", "reservations", "tenants", "scheduler/pools", "scheduler/events", "scheduler/dispatches", "scheduler/preemptions",
         "checkpoints", "recoveries", "experiments", "tracking/events"]
SINGLE = ["system", "evidence", "overview", "capacity", "scheduler", "recovery", "tracking", "experiment-pairs", "inference/benchmarks"]


@pytest.fixture
def console(server):  # noqa: F811
    """A console on an empty migrated database, and an ordinary engine to write to it."""
    url = server.url(server.database())
    engine = create_engine(url)
    with TestClient(create_console(url, environment="development")) as client:
        client.engine, client.url = engine, url
        with signed_in(client, engine):
            yield client
    engine.dispose()


@pytest.fixture(scope="module")
def registry():
    """The real test registry with the history of all test runs."""
    url = os.getenv("TENSORRAMP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("TENSORRAMP_TEST_DATABASE_URL is not set")
    with TestClient(create_console(url, environment="test-fixtures")) as client, signed_in(client, client.app.state.writer, retire=True):
        yield client


def ok(client, path):
    answer = client.get("/v1/" + path)
    assert answer.status_code == 200, (path, answer.text[:300])
    return answer.json()


def fails(client, path, status, code):
    answer = client.get("/v1/" + path)
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text
    assert set(answer.json()) == {"code", "message"}


# Boundaries

def test_reading_routes_only_read_and_changes_are_a_short_list():
    app = create_console("unused")
    routes = {(method, route.path) for route in app.routes for method in route.methods - {"HEAD"}}
    changes = {(method, path) for method, path in routes if method != "GET"}
    assert len(routes - changes) == 35 and {method for method, _ in changes} == {"POST"}
    assert {path for _, path in changes} == {"/v1/session/login", "/v1/session/logout", "/v1/session/password", "/v1/accounts", "/v1/accounts/{account_id}",
                                             "/v1/accounts/{account_id}/reset-password", "/v1/jobs", "/v1/jobs/preview", "/v1/jobs/{job_id}/cancel", "/v1/jobs/{job_id}/retry",
                                             "/v1/tenants", "/v1/tenants/{tenant_id}", "/v1/targets/{target_id}", "/v1/scheduler/pools/{pool_id}", "/v1/agents/{agent_id}/revoke"}


def test_other_write_requests_are_refused_and_change_nothing(console):
    for method in ("put", "patch"):
        for path in ("jobs", f"jobs/{MISSING}", "workers", "tracking"):
            answer = getattr(console, method)("/v1/" + path, json={})
            assert (answer.status_code, answer.json()["code"]) == (405, "not_supported")
    assert console.post("/v1/workers", json={}).status_code == 405 and console.request("DELETE", "/v1/jobs", json={}).status_code == 405
    assert ok(console, "jobs")["total"] == 0


def test_the_database_session_itself_cannot_write(console):
    assert ok(console, "system")["read_only"] is True
    with console.app.state.engine.connect() as connection:
        with pytest.raises(Exception, match="read-only transaction"):
            connection.execute(text("DELETE FROM training_jobs"))


def test_foreign_host_names_are_refused(console):
    assert console.get("/v1/system", headers={"host": "evil.example"}).status_code == 400
    assert console.get("/v1/system", headers={"host": "127.0.0.1:8010"}).status_code == 200


def test_the_server_has_no_option_to_listen_elsewhere(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        console_api.main(["--host", "0.0.0.0"])
    assert "unrecognized arguments" in capsys.readouterr().err
    called = {}
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: called.update(options))
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1/none")
    console_api.main([])
    assert (called["host"], called["port"]) == ("127.0.0.1", 8010)


@pytest.mark.parametrize("url", ["http://example.com:9090", "https://127.0.0.1:9090", "http://user:x@127.0.0.1:9090", "http://169.254.169.254", "http://127.0.0.1:9090/x", "http://127.0.0.1.evil.example"])
def test_only_loopback_services_are_probed(monkeypatch, url):
    monkeypatch.setenv("TENSORRAMP_CONSOLE_PROMETHEUS_URL", url)
    with pytest.raises(ValueError):
        local_url("prometheus")


# Empty state, errors, paging

def test_an_empty_registry_gives_empty_answers_and_no_invented_values(console):
    for path in LISTS:
        page = ok(console, path)
        assert (page["items"], page["total"], page["next_cursor"]) == ([], 0, None), path
    overview = ok(console, "overview")
    assert overview["jobs"] == overview["workers"] == overview["activity"] == overview["recent_events"] == []
    assert overview["capacity"]["gpu_execution"] == "unavailable" and overview["latest_attempt_ended_at"] is None
    summary = ok(console, "scheduler")
    assert summary["oldest_ready_seconds"] is None and summary["first_admission_average_seconds"] is None
    assert ok(console, "recovery")["restore_average_seconds"] is None


def test_missing_and_malformed_requests(console):
    for path in ("jobs", "experiments", "inference/benchmarks"):
        fails(console, f"{path}/{MISSING}", 404, "not_found")
        fails(console, f"{path}/not-an-id", 422, "invalid_request")
    fails(console, "nothing", 404, "not_found")
    for query in ("limit=0", "limit=101", "limit=x", "status=unknown", "origin=x", "method=x", "order=x", "q=" + "x" * 101):
        fails(console, f"jobs?{query}", 422, "invalid_request")
    for cursor in ("x", "AAAA", "e30", "W10", "%27%3B--"):
        for path in LISTS:
            fails(console, f"{path}?cursor={cursor}", 400, "bad_request")
    fails(console, "scheduler/events?kind=DROP%20TABLE", 422, "invalid_request")


def test_an_unreachable_database_is_a_clear_error_without_its_address():
    secret = "postgresql+psycopg://someone:hidden-password@127.0.0.1:1/none"
    with TestClient(create_console(secret)) as client:
        client.headers["cookie"] = "tensorramp_session_3100=x"
        for path in ("system", "overview", "jobs", "inference/benchmarks"):
            fails(client, path, 503, "database_unavailable")
            assert "hidden" not in client.get("/v1/" + path).text and "someone" not in client.get("/v1/" + path).text


def test_a_slow_query_is_stopped(console, monkeypatch):
    monkeypatch.setattr(q, "overview", lambda connection: (connection.execute(text("SET LOCAL statement_timeout = 50")), connection.execute(text("SELECT pg_sleep(5)"))))
    fails(console, "overview", 503, "query_too_slow")


def walk(client, path, limit, separator="?"):
    items, cursor = [], None
    for _ in range(100):
        page = ok(client, f"{path}{separator}limit={limit}" + (f"&cursor={cursor}" if cursor else ""))
        assert len(page["items"]) <= limit
        items += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            return items
    raise AssertionError("no end")


def test_pages_are_complete_and_stable_while_rows_arrive(console):
    moment = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with Session(console.engine) as session, session.begin():  # equal times: the identifier has to decide
        known = {add_job(session, created_at=moment + timedelta(seconds=index // 5)).id for index in range(23)}
    first = ok(console, "jobs?limit=5")
    with Session(console.engine) as session, session.begin():
        late = add_job(session, created_at=moment + timedelta(days=1)).id
    seen = [row["id"] for row in first["items"]]
    cursor = first["next_cursor"]
    while cursor:
        page = ok(console, f"jobs?limit=5&cursor={cursor}")
        seen += [row["id"] for row in page["items"]]
        cursor = page["next_cursor"]
    assert len(seen) == 23 and set(seen) == known and late not in seen
    oldest = [row["id"] for row in walk(console, "jobs", 7, "?order=oldest&")]
    assert oldest == [row["id"] for row in walk(console, "jobs", 100)][::-1] and len(oldest) == 24


def test_filters_and_search(console):
    def specification(model, method):
        return {"model_reference": model, "dataset_reference": "local/data_set", "training_method": method, "training_config": {"steps": 4, "device": "cpu"}}
    with Session(console.engine) as session, session.begin():
        one = add_job(session, specification=specification("local/alpha_1", "lora")).id
        add_job(session, specification=specification("local/alphaX1", "full"))
    assert [row["id"] for row in ok(console, "jobs?q=alpha_1")["items"]] == [one], "_ is a character, not a wildcard"
    assert ok(console, "jobs?q=ALPHA")["total"] == 2 and ok(console, "jobs?q=%25")["total"] == 0
    assert [row["id"] for row in ok(console, f"jobs?q={one[:8]}")["items"]] == [one]
    assert [row["id"] for row in ok(console, "jobs?method=lora")["items"]] == [one]
    assert ok(console, "jobs?q=%27%20OR%201%3D1--")["total"] == 0


# Meaning of states

def test_jobs_are_classified_by_what_really_happened(console):
    """The job table says "queued" for all of these. Only one of them waits for a worker."""
    with Session(console.engine) as session, session.begin():
        never = add_job(session).id
    simulated_worker(console.engine)
    _, running, worker, token = launch(console.engine, lease_seconds=60)
    rows = {row["id"]: row for row in ok(console, "jobs")["items"]}
    assert (rows[never]["origin"], rows[never]["status"]) == ("unscheduled", "not_scheduled")
    assert (rows[running]["origin"], rows[running]["status"]) == ("managed", "running")
    detail = ok(console, f"jobs/{running}")
    assert detail["fencing_token"] == token and len(detail["attempts"]) == 1
    attempt = detail["attempts"][0]
    assert attempt["simulated"] is True and attempt["worker_id"] == worker and attempt["claimed_at"] and attempt["ready_at"] is None
    assert detail["reservations"][0]["classification"] == "simulated"
    capacity = ok(console, "capacity")
    assert {row["classification"] for row in capacity["inventory"]} == {"simulated"} and capacity["gpu_execution"] == "unavailable"


def test_an_old_simulated_reservation_is_history_and_not_capacity_in_use(console):
    simulated_worker(console.engine)
    _, job, worker, _ = launch(console.engine)
    with console.engine.begin() as connection:
        connection.execute(text("UPDATE workers SET heartbeat_at = now() - interval '3 days'"))  # a report updates both times
        connection.execute(text("UPDATE worker_inventories SET reported_at = now() - interval '3 days'"))
        connection.execute(text("UPDATE training_jobs SET lease_expires_at = now() - interval '3 days' WHERE lease_expires_at IS NOT NULL"))
    row = next(item for item in ok(console, "reservations")["items"] if item["job_id"] == job)
    assert row["occupancy"] == "stale"
    assert all(item["occupancy"] == "stale" for item in ok(console, "capacity")["occupancy"])
    seen = next(item for item in ok(console, "workers")["items"] if item["id"] == worker)
    assert seen["usable"] is False and seen["heartbeat"] == "historical"


def test_the_scrubber_removes_private_values_and_keeps_the_rest():
    value = {"a": {"path": "/x/y", "uri": "s3://b"}, "log": "failed at /Users/me/file.py", "url": "postgresql://u:p@h/d", "home": "file:///tmp/x",
             "model": "Qwen/Qwen2.5-0.5B", "ratio": 0.5, "list": ["C:\\data", "fp16"], "uuid": "GPU-1", "key": "-----BEGIN PRIVATE KEY-----"}
    assert q.public(value) == {"a": {}, "log": "[removed]", "url": "[removed]", "home": "[removed]", "model": "Qwen/Qwen2.5-0.5B", "ratio": 0.5,
                               "list": ["[removed]", "fp16"], "key": "[removed]"}
    device = "GPU-789497ea-712f-4059-970e-e861136c7dbc"  # results of GPU jobs name their devices under other keys
    assert q.public({"assigned_gpu_uuids": [device], "note": f"ran on {device}"}) == {
        "assigned_gpu_uuids": [q.gpu_label(device)], "note": f"ran on {q.gpu_label(device)}"}


# Services

def test_stopped_services_are_reported_as_stopped_and_alerts_as_unknown(console, monkeypatch):
    monkeypatch.setattr(console_api, "fetch", lambda url: None)
    found = ok(console, "services")
    assert {item["status"] for item in found["services"]} == {"down"} and all(item["url"] is None for item in found["services"])
    assert found["alerts_available"] is False and found["alerts"] == [] and found["dashboards"] == []


def test_running_services_are_read_once_for_many_pages(console, monkeypatch):
    calls = []
    answers = {"/-/healthy": b"ok", "/api/v1/targets?state=active": b'{"data":{"activeTargets":[{"labels":{"job":"tensorramp"},"health":"down"}]}}',
               "/api/v1/rules?type=alert": json.dumps({"data": {"groups": [{"rules": [{"name": "Lost", "labels": {"severity": "critical"}, "alerts": [
                   {"state": "firing", "activeAt": "2026-01-01T00:00:00Z", "annotations": {"summary": "see /Users/me/x"}}]}]}]}}).encode(),
               "/api/health": b'{"database":"ok"}', "/health": b"OK"}
    def fetch(url):
        calls.append(url)
        return answers["/" + url.split("/", 3)[3]]
    monkeypatch.setattr(console_api, "fetch", fetch)
    found = ok(console, "services")
    assert {item["name"]: item["status"] for item in found["services"]} == {"Prometheus": "up", "Metrics exporter": "down", "Grafana": "up", "MLflow": "up"}
    assert found["alerts"] == [{"name": "Lost", "state": "firing", "severity": "critical", "summary": "[removed]", "active_at": "2026-01-01T00:00:00Z"}]
    assert len(found["dashboards"]) == 6 and all(item["url"].startswith("http://127.0.0.1:3000/d/") for item in found["dashboards"])
    before = len(calls)
    ok(console, "services")
    assert len(calls) == before


# The real registry

def test_all_lists_of_the_registry_are_bounded_and_private(registry):
    for path in SINGLE + [f"{name}?limit={10 if name == 'recoveries' else 100}" for name in LISTS]:
        answer = registry.get("/v1/" + path)
        assert answer.status_code == 200, (path, answer.text[:300])
        assert not PRIVATE.search(answer.text), (path, PRIVATE.search(answer.text))
        assert len(answer.content) < 1_000_000, path


def test_details_of_the_registry_are_private(registry):
    jobs = [row["job"]["id"] for row in ok(registry, "recoveries?limit=5")["items"]] + [row["job_id"] for row in ok(registry, "experiments?limit=3")["items"]]
    paths = [f"jobs/{job}" for job in jobs] + [f"experiments/{row['job_id']}" for row in ok(registry, "experiments?limit=3")["items"]]
    for item in ok(registry, "inference/benchmarks?limit=2"):
        paths += [f"inference/benchmarks/{item['id']}{part}" for part in ("", "/cells")]
    for path in paths:
        answer = registry.get("/v1/" + path)
        assert answer.status_code == 200 and not PRIVATE.search(answer.text), path


def test_imported_and_managed_jobs_do_not_mix(registry):
    for origin in ("managed", "imported", "unscheduled"):
        assert {row["origin"] for row in ok(registry, f"jobs?origin={origin}&limit=50")["items"]} <= {origin}
    for row in ok(registry, "jobs?origin=imported&limit=50")["items"]:
        assert row["status"] == "imported" and row["attempts"] == 0
    def agree():  # other tests may add a job to the same database between the two questions
        counts, listed = {row["key"]: row["count"] for row in ok(registry, "overview")["jobs"]}, ok(registry, "jobs?status=queued")
        return counts.get("queued", 0) == listed["total"] or listed["total_is_minimum"]
    assert any(agree() for _ in range(8))


def test_events_name_a_gpu_only_by_its_label():
    from datetime import datetime, timezone
    from tensorramp import console_queries
    device = "GPU-60e6f43a-d1a3-4a77-9c53-e4eb89c48076"
    row = {"id": 1, "sort_key": 1, "job_id": "a", "kind": "resource_admitted", "occurred_at": datetime.now(timezone.utc), "details": {"device_id": device, "vram_bytes": 4}}
    found = console_queries._event(row)
    assert found["details"] == {"gpu": console_queries.gpu_label(device), "vram_bytes": 4} and not PRIVATE.search(json.dumps(found["details"]))


# Files that belong together

def test_the_frontend_types_come_from_this_api():
    """If this fails: python -m tensorramp.console_api --openapi frontend/lib/openapi.json, then npm run types."""
    stored = json.loads((ROOT / "frontend/lib/openapi.json").read_text())
    assert stored == json.loads(json.dumps(create_console("unused", environment="development").openapi()))


def test_evidence_is_labelled_and_makes_no_physical_gpu_claim():
    from tensorramp.console_schemas import EvidenceCatalogue
    data = json.loads(console_api.CATALOGUE.read_text())
    EvidenceCatalogue.model_validate(data)
    assert not PRIVATE.search(json.dumps(data))
    for record in data["records"]:
        assert record["scope"] in data["scopes"] and record["limitations"] and (ROOT / record["source"]).is_file(), record["id"]
    assert {record["id"] for record in data["records"] if record["scope"] == "manual_gpu"} == {"vllm-lora", "lora-qlora", "cuda-resume"}


def test_the_recorded_recovery_equals_the_drill_file():
    """The published times belong to one drill, on the published day. Later drills are kept beside it and do not replace it."""
    record = next(item for item in json.loads(console_api.CATALOGUE.read_text())["records"] if item["id"] == "kubernetes-recovery")
    drills = [json.loads(path.read_text()) for path in (ROOT / ".local/k8s/evidence").rglob("*-recovery.json")]
    if not drills:
        pytest.skip("the private drill files exist only on the development machine")
    published = [[event["kind"], event["seconds"]] for event in record["timeline"]["events"]]
    that_day = [drill["checks"]["recovered_on_other_node"]["value"] for drill in drills if drill["passed"] and drill["finished_at"].startswith(record["date"])]
    raw = [value for value in that_day if [list(event) for event in value["event_kinds"]] == published]
    assert len(raw) == 1
    assert record["timeline"]["attempts"][1]["restored_step"] == raw[0]["accepted_checkpoint_step"]

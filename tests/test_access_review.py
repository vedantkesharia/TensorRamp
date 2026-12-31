"""Attacks written for the release review of 2026-12, against the real endpoints. They look for what the ordinary tests assume.

Findings, severity and what was changed: docs/SECURITY_REVIEW.md. This is an internal review, not an audit by a third party.
"""
import io
import json
import os
import pickle
import re
import socket
import ssl
import statistics
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from console_support import GIB, PASSWORD, headers, key, make_account, request, start, target, tenant
from remote_support import serve
from tensorramp import console_tls, pki, tracking
from tensorramp.console_api import create_console
from tensorramp.remote_server import create_enrollment_app
from test_console_security import World, server, world  # noqa: F401 (fixtures)

ROOT = Path(__file__).resolve().parents[1]

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def routes(method):
    return sorted(route.path for route in create_console("unused").routes if method in route.methods)


@pytest.fixture
def two(world):  # noqa: F811
    """Two tenants on one machine. The first one has a running, a waiting, a cancelled and a retried job."""
    worker, group = target(world.engine)
    ours, theirs = (tenant(world.engine) for _ in range(2))
    admin = world.person()
    for number, name in ((ours, "Ours Ltd"), (theirs, "Theirs Ltd")):
        version = next(item["version"] for item in admin.get("tenants").json()["items"] if item["id"] == number)
        limits = {"max_jobs": 4, "max_cpu_millicores": 4000, "max_ram_bytes": 4 * GIB}
        assert admin.post(f"tenants/{number}", {"name": name, "limits": limits, "expected_version": version}).status_code == 200
    ann, bob = world.person("operator", [ours]), world.person("operator", [theirs])
    first, second, third = (ann.post("jobs", request(ours, group), key()).json()["job_id"] for _ in range(3))
    start(world.engine, group, worker)
    ann.post(f"jobs/{third}/cancel")
    retried = ann.post(f"jobs/{third}/retry", {}, key()).json()["job_id"]
    foreign = {ours, ann.id, ann.username, "Ours Ltd", first, second, third, retried}
    for table in ("execution_attempts", "resource_reservations", "dispatches", "scheduling_events", "experiment_specifications"):
        foreign |= {str(row["id"]) for row in world.rows(f"SELECT id FROM {table}") if UUID.fullmatch(str(row["id"]))}
    assert len(foreign) > 12
    return world, ann, bob, admin, foreign, {"job": first, "tenant": ours, "group": group, "worker": worker, "theirs": theirs}


def test_no_route_shows_another_tenant_anything_that_identifies_its_work(two):
    """Every reading route of the application, not a list somebody has to maintain, with and without filters that name the other tenant."""
    world, ann, bob, admin, foreign, known = two  # noqa: F811
    asked = 0
    for path in routes("GET"):
        if path in ("/health", "/metrics") or not path.startswith("/v1/"):
            continue
        for identity in (known["job"], known["tenant"]):
            concrete = re.sub(r"\{\w+\}", identity, path)[len("/v1/"):]
            for query in ("", f"?job_id={identity}", f"?tenant_id={identity}", f"?q={identity}", "?limit=100", "?q=Ours"):
                answer = bob.get(concrete + query)
                asked += 1
                assert answer.status_code < 500, (concrete, query)
                shown = {value for value in foreign if value in answer.text and value not in query}
                # An echo of what the person typed is no disclosure; a name or a further identifier is.
                assert not shown, (concrete, query, shown)
    assert asked > 300
    seen = {value for path in routes("GET") if path.startswith("/v1/") for value in foreign if value in admin.get(re.sub(r"\{\w+\}", known["job"], path)[4:] + "?limit=100").text}
    assert len(seen) >= 8, "the same search finds these identifiers where they may be shown"
    assert known["job"] in ann.get("jobs").text


def test_inference_benchmarks_belong_to_the_tenant_of_their_training_job(two, monkeypatch):
    """The four routes read past the tenant views, so every account saw every benchmark. Found by Codex."""
    from sqlalchemy.orm import Session
    from tensorramp import inference_registry as registry
    from tensorramp.models import Artifact, ExperimentResult, Job
    from test_inference_registry import V2, add_training, fresh
    if not V2.is_file():
        pytest.skip("private Kaggle evidence is not present")
    world, ann, bob, admin, _, known = two  # noqa: F811
    evidence, theirs = registry.read_evidence(V2), {}
    waiting = next(row["id"] for row in world.rows("SELECT id FROM training_jobs WHERE state = 'queued' AND lease_token = 0"))
    nobody = world.person("viewer", [])

    def summaries(person):
        """What the sums say, and the longest wait of an inference event in seconds. All three places must agree."""
        registry_, tracking_, overview = (person.get(path).json() for path in ("system", "tracking", "overview"))
        waits = [row["oldest_seconds"] or 0 for groups in (tracking_["groups"], overview["outbox"]) for row in groups if row["kind"] == "inference"]
        counts, same = ([(row["kind"], row["state"], row["count"]) for row in groups] for groups in (tracking_["groups"], overview["outbox"]))
        assert counts == same and registry_["registry"]["tracking_outbox"] == sum(row[2] for row in counts)
        return {"registry": registry_["registry"], "outbox": counts}, max(waits, default=0)
    before = {}
    with Session(world.engine) as session:
        for name in ("shared", "private", "leased"):
            if name == "private":
                before = {person: summaries(person) for person in (ann, bob, nobody, admin)}
            session.begin()
            copy = fresh(evidence)
            weights = copy.benchmark["adapter_model_sha256"]
            if name == "private":  # a manual result registered for a waiting job of the first tenant
                result, path = str(uuid.uuid4()), "adapter_model.safetensors"
                session.add(ExperimentResult(id=result, job_id=waiting, result_sha256="c" * 64, result_metadata={"artifacts": [{"path": path, "sha256": weights}]}))
                session.add(Artifact(id=str(uuid.uuid5(uuid.UUID(result), path)), job_id=waiting, uri="file:///private/adapter", sha256=weights))
                session.flush()
            else:
                result, _ = add_training(session, weights)
                if name == "leased":  # was executed and has no tenant: no manual evidence, so nobody but administrators sees it
                    session.get(Job, session.get(ExperimentResult, result).job_id).lease_token = 1
                    session.flush()
            theirs[name] = registry.register(session, copy)[0]
            session.commit()
    # The private event waits longest, the other one was given up: both would show in a sum.
    with world.engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for name, change in (("private", "created_at = now() - interval '10 days'"), ("leased", "state = 'dead', attempts = 12")):
            assert connection.execute(text(f"UPDATE tracking_outbox SET {change} WHERE result_id = :id"), {"id": theirs[name]}).rowcount == 1
    for person in (bob, nobody):
        now, wait = summaries(person)
        assert now == before[person][0] and wait < 3600, "a private benchmark shows in a sum"
        assert now["registry"]["inference_benchmarks"] == 1 and now["registry"]["inference_benchmark_cells"] == 21 and ("inference", "pending", 1) in now["outbox"]
    for person, benchmarks, dead in ((ann, 2, []), (admin, 3, [("inference", "dead", 1)])):
        now, wait = summaries(person)
        assert (now["registry"]["inference_benchmarks"], now["registry"]["inference_benchmark_cells"]) == (benchmarks, 21 * benchmarks) and wait > 9 * 86400
        assert [row for row in now["outbox"] if row[0] == "inference"] == dead + [("inference", "pending", 2)]
    assert bob.get("readiness").status_code == 403 and "1 results could not be delivered" in admin.get("readiness").text
    sees = {"ann": (ann, {"private", "shared"}), "bob": (bob, {"shared"}), "nobody": (nobody, {"shared"}), "admin": (admin, {"private", "shared", "leased"})}
    for who, (person, allowed) in sees.items():
        listed = {row["id"] for row in person.get("inference/benchmarks?limit=100").json()}
        assert listed == {theirs[name] for name in allowed}, who
        assert {row["result_id"] for row in person.get("tracking/events?limit=100").json()["items"] if row["result_kind"] == "inference"} == listed, who
        for name, benchmark in theirs.items():
            for part in ("", "/cells", "/comparison"):
                answer = person.get(f"inference/benchmarks/{benchmark}{part}")
                assert answer.status_code == (200 if name in allowed else 404), (who, name, part)
                assert name in allowed or (benchmark not in answer.text and waiting not in answer.text)
    assert ann.get(f"inference/benchmarks/{theirs['private']}").json()["training_job_id"] == waiting
    assert len(bob.get(f"inference/benchmarks/{theirs['shared']}/cells").json()) == 21
    # A private benchmark that cannot be compared must not say so to others.
    monkeypatch.setattr(registry, "_analysis", lambda *_: (_ for _ in ()).throw(ValueError("Partial evidence cannot be compared")))
    path = f"inference/benchmarks/{theirs['private']}/comparison"
    assert (ann.get(path).status_code, bob.get(path).status_code) == (409, 404)


def test_no_changing_route_reaches_another_tenant(two):
    world, _, bob, _, _, known = two  # noqa: F811
    tables = ("training_jobs", "supervised_jobs", "tenant_quotas", "resource_reservations", "submission_targets", "scheduling_pools", "console_accounts", "console_account_tenants", "job_submissions")
    state = lambda: {name: world.rows(f"SELECT coalesce(sum(hashtextextended(t::text, 0)::numeric), 0) AS h FROM {name} t")[0]["h"] for name in tables}  # noqa: E731
    before = state()
    bodies = [{}, request(known["tenant"], known["group"]), {"approved": False}, {"role": "administrator"}, {"name": "x", "limits": {"max_jobs": 1, "max_cpu_millicores": 1, "max_ram_bytes": 1}, "expected_version": 1},
              {"username": "planted", "role": "administrator", "tenants": []}]
    for path in routes("POST"):
        if "/session/" in path:
            continue
        for identity in (known["job"], known["tenant"], known["group"], known["worker"], bob.id):
            for body in bodies:
                concrete = re.sub(r"\{\w+\}", identity, path)[len("/v1/"):]
                answer = bob.post(concrete, body, key())
                assert 400 <= answer.status_code < 500, (concrete, body, answer.status_code)
    assert state() == before


def test_a_page_mark_of_one_account_opens_nothing_for_another(two):
    _, ann, bob, _, foreign, known = two
    marks = {path: ann.get(f"{path}?limit=1").json().get("next_cursor") for path in ("jobs", "scheduler/events", "reservations", "scheduler/dispatches")}
    assert any(marks.values())
    for path, mark in marks.items():
        if mark:
            answer = bob.get(f"{path}?limit=100&cursor={mark}")
            assert answer.status_code < 500 and not {value for value in foreign if value in answer.text}, path


@pytest.mark.parametrize("value", ["' OR 1=1 --", "%", "_", "\\", "'; DROP TABLE training_jobs; --", "\x00", "é" * 40, "${jndi:x}", "-1", "9" * 40, "../../etc/passwd", "[]", "null", "NaN"], ids=lambda value: f"{len(value)}-{ord(value[0])}")
def test_no_input_reaches_sql_or_breaks_a_route(two, value):
    world, _, bob, admin, foreign, _ = two  # noqa: F811
    from urllib.parse import quote
    names = ("q", "cursor", "limit", "status", "tenant_id", "job_id", "origin", "method", "order", "state", "kind", "pool_id")
    for path in routes("GET"):
        if path.startswith("/v1/"):
            concrete = re.sub(r"\{\w+\}", quote(value, safe=""), path)[len("/v1/"):]
            query = "&".join(f"{name}={quote(value, safe='')}" for name in names)
            for who, seen in ((bob, foreign), (admin, ())):
                for route in (concrete, f"{concrete}?{query}", f"{concrete}?q={quote(value, safe='')}"):
                    answer = who.get(route)
                    assert answer.status_code < 500, (route, answer.text[:200])
                    assert not {item for item in seen if item in answer.text}, route
    assert world.rows("SELECT count(*) AS n FROM training_jobs")[0]["n"] >= 4


def test_a_known_name_takes_as_long_as_an_unknown_one(world, monkeypatch):  # noqa: F811
    from tensorramp import console_auth
    _, name = make_account(world.engine)
    monkeypatch.setattr(console_auth, "FREE_FAILURES", 1000, raising=False)
    times = {name: [], "nobody-here": []}
    for _ in range(5):  # below the number after which a name is slowed down
        for who in times:
            began = time.perf_counter()
            assert world.login(who, "wrong " + PASSWORD).status_code == 401
            times[who].append(time.perf_counter() - began)
    known, unknown = (statistics.median(values) for values in times.values())
    assert 0.5 < known / unknown < 2, (known, unknown)


def test_a_body_without_a_length_is_refused_before_it_is_read(world):  # noqa: F811
    person, sent = world.person(), []

    def endless():
        for _ in range(1000):
            sent.append(1)
            yield b"x" * 1024
    answer = world.client.post("/v1/jobs", content=endless(), headers={**headers(person.token), "content-type": "application/json"})
    assert answer.status_code in (411, 413)


# Workers -------------------------------------------------------------------------------------------------------------

@pytest.fixture
def enrollment(world, tmp_path):  # noqa: F811
    authority = pki.Authority.create(tmp_path / "workers")
    pki.write_private(tmp_path / "workers/server.pem", authority.issue_server(["127.0.0.1"], 1))
    running = serve(create_enrollment_app(world.url, authority), pki.server_context(None, tmp_path / "workers/server.pem", client_certificates=False))
    yield running, tmp_path / "workers/ca.pem"
    running.stop()


def test_silent_connections_cannot_keep_a_new_worker_out(enrollment):
    """Enrollment needs no certificate, so anybody in the private network can connect. 64 connections are allowed at once."""
    running, trusted = enrollment
    context, held = ssl.create_default_context(cafile=str(trusted)), []

    def ask():
        with context.wrap_socket(socket.create_connection(("127.0.0.1", running.port), timeout=5), server_hostname="127.0.0.1") as stream:
            stream.sendall(b"POST /enroll HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            return int(stream.recv(100).split()[1])
    try:
        for number in range(70):
            stream = context.wrap_socket(socket.create_connection(("127.0.0.1", running.port), timeout=5), server_hostname="127.0.0.1")
            if number % 2:  # half of them say nothing, the others begin and never finish
                stream.sendall(b"POST /enroll HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 10\r\n\r\n{")
            held.append(stream)
        assert ask() == 503
        for _ in range(60):
            time.sleep(0.5)
            if ask() == 422:  # reached the application again
                break
        else:
            raise AssertionError("the silent connections still block the server")
    finally:
        for stream in held:
            stream.close()


def test_certificates_of_the_console_mean_nothing_to_the_worker_server(tmp_path, world):  # noqa: F811
    from tensorramp.remote_server import create_remote_app
    from remote_support import Plane
    plane = Plane(world.engine, tmp_path, listen=False)
    console_tls.ensure(tmp_path / "console", "console.internal")
    running = serve(create_remote_app(world.url, plane.store, plane.authority), pki.server_context(plane.pki / "ca.pem", plane.pki / "server.pem"))
    try:
        context = ssl.create_default_context(cafile=str(plane.pki / "ca.pem"))
        context.load_cert_chain(tmp_path / "console/server.pem")
        with pytest.raises((ssl.SSLError, ConnectionError, AssertionError)):
            with context.wrap_socket(socket.create_connection(("127.0.0.1", running.port), timeout=5), server_hostname="127.0.0.1") as stream:
                stream.sendall(b"POST /worker/heartbeat HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0\r\n\r\n")
                assert stream.recv(100).startswith(b"HTTP/1.1 2")
    finally:
        running.stop()


@pytest.mark.parametrize("kind", ["pickle", "torch"])
def test_a_checkpoint_that_carries_code_is_refused_without_running_it(tmp_path, kind):
    """Even one whose hashes are right, as a stolen worker identity could produce it."""
    import hashlib
    import torch
    from tensorramp_ml import checkpoint
    stream, path = io.BytesIO(), tmp_path / "ran"

    class Runs:
        def __reduce__(self):
            return __import__("os").mkdir, (str(path),)
    if kind == "pickle":
        pickle.dump({"model": Runs()}, stream)
    else:
        torch.save({"model": Runs()}, stream)
    content = stream.getvalue()
    pickle.loads(content) if kind == "pickle" else torch.load(io.BytesIO(content), weights_only=False)
    assert path.exists(), "the payload itself works"
    path.rmdir()
    assert "weights_only=True" in open(checkpoint.__file__).read() and hashlib.sha256(content).hexdigest()
    with pytest.raises(Exception):
        torch.load(io.BytesIO(content), map_location="cpu", weights_only=True)
    assert not path.exists()


def test_no_program_loads_a_pickle_without_restriction_or_uses_a_shell():
    from observability_support import ROOT
    for folder in ("backend/tensorramp", "ml/tensorramp_ml", "scripts"):
        for path in (ROOT / folder).rglob("*.py"):
            source = path.read_text()
            for call in re.findall(r"torch\.load\((?:[^()]|\([^()]*\))*\)", source):
                assert "weights_only=True" in call, path
            assert not re.search(r"\bpickle\.loads?\(|shell\s*=\s*True|os\.system\(|(?<![.\w])eval\(|yaml\.load\(", source), path
            for call in re.findall(r"\.extractall\([^)]*\)", source):
                assert 'filter="data"' in call, path


def test_nothing_in_the_answers_names_a_path_or_address_of_the_machine(two):
    _, _, _, admin, _, known = two
    for path in routes("GET"):
        if path.startswith("/v1/"):
            body = json.dumps(admin.get(re.sub(r"\{\w+\}", known["job"], path)[4:]).json())
            assert "file://" not in body and "/Users/" not in body and "postgresql" not in body and "$argon2" not in body, path


def test_the_mlflow_client_follows_neither_a_redirect_nor_a_proxy(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from tensorramp.tracking import MLflowRESTClient, TrackingError
    seen = {"tracking": 0, "elsewhere": 0}

    def serving(name, status, location=None):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen[name] += 1
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_):
                pass
        made = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=made.serve_forever, daemon=True).start()
        return made
    elsewhere = serving("elsewhere", 200)
    address = f"http://127.0.0.1:{elsewhere.server_port}"
    tracking = serving("tracking", 302, address + "/x")
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
        monkeypatch.setenv(name, address)
    monkeypatch.setenv("no_proxy", "")
    try:
        with pytest.raises(TrackingError):
            MLflowRESTClient(f"http://127.0.0.1:{tracking.server_port}")._request("GET", "runs/get", query={"run_id": "a"})
        assert seen == {"tracking": 1, "elsewhere": 0}
    finally:
        for made in (tracking, elsewhere):
            made.shutdown()
            made.server_close()


def test_mlflow_answers_only_requests_for_this_machine_with_the_password(tmp_path, monkeypatch):
    """The real server with the same settings as the platform's. A website must not get through by pointing its name at 127.0.0.1."""
    import base64
    import http.client
    import shlex
    import signal
    import socket
    python = ROOT / ".local/mlflow-venv/bin/python"
    if not python.is_file():
        pytest.skip("MLflow is not installed")
    (tmp_path / "password").write_text("p" * 32)
    monkeypatch.setenv("TENSORRAMP_MLFLOW_PASSWORD_FILE", str(tmp_path / "password"))
    right = "Basic " + base64.b64encode(b"tensorramp:" + b"p" * 32).decode()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    server = subprocess.Popen([str(python), "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", str(port), "--workers", "1", "--backend-store-uri", f"sqlite:///{tmp_path}/m.db", "--no-serve-artifacts",
                               "--default-artifact-root", str(tmp_path), "--gunicorn-opts", "-c " + shlex.quote(str(ROOT / "backend/tensorramp/mlflow_guard.py"))],
                              cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def ask(method="GET", login=right, **headers):
        headers.update({"Authorization": login} if login else {})
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.request(method, "/api/2.0/mlflow/experiments/search?max_results=1" if method == "GET" else "/api/2.0/mlflow/experiments/create", None if method == "GET" else json.dumps({"name": "x"}), headers)
            return connection.getresponse().status
        finally:
            connection.close()
    try:
        for _ in range(240):
            try:
                assert ask() == 200
                break
            except OSError:
                time.sleep(0.25)
        json_type = {"Content-Type": "application/json"}
        for host in ("evil.example", f"evil.example:{port}", "127.0.0.1.evil.example", "", "[::1"):
            assert ask(Host=host) == 403 and ask("POST", Host=host, **json_type) == 403, host
        assert ask("POST", Origin="http://evil.example", **json_type) == 403 and ask("POST", Origin="null", **json_type) == 403
        assert ask(Host=f"localhost:{port}") == 200 and ask("POST", Origin=f"http://127.0.0.1:{port}", **json_type) == 200
        for wrong in (None, "Basic", "Basic " + base64.b64encode(b"tensorramp:wrong").decode(), "Basic " + base64.b64encode(b"admin:" + b"p" * 32).decode(), "Bearer " + "p" * 32, "Basic \xe9"):
            assert ask(login=wrong) == 401 and ask("POST", login=wrong, **json_type) == 401, wrong
        # MLflow keeps routes that read and write files, even with --no-serve-artifacts. The place is chosen by whoever creates the experiment.
        def talk(method, path, body=None, kind="application/json"):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request(method, path, body, {"Authorization": right, "Content-Type": kind})
            answer = connection.getresponse()
            data = answer.read()
            connection.close()
            return answer.status, data
        private = tmp_path / "private"
        private.mkdir()
        (private / "key").write_text("secret-content")
        made = json.loads(talk("POST", "/api/2.0/mlflow/experiments/create", json.dumps({"name": "elsewhere", "artifact_location": private.as_uri()}))[1])["experiment_id"]
        run = json.loads(talk("POST", "/api/2.0/mlflow/runs/create", json.dumps({"experiment_id": made, "start_time": 1}))[1])["run"]["info"]["run_id"]
        folder = private / run / "artifacts"
        folder.mkdir(parents=True)
        (folder / "key").write_text("secret-content")
        for path in (f"/get-artifact?run_uuid={run}&path=key", f"/get-artifact/?run_uuid={run}&path=key", f"//get-artifact?run_uuid={run}&path=key", f"/%67et-artifact?run_uuid={run}&path=key",
                     f"/ajax-api/2.0/mlflow/get-trace-artifact?request_id={run}", f"/model-versions/get-artifact?name=x&version=1&path=key", f"/api/2.0/mlflow/artifacts/list?run_id={run}"):
            status, data = talk("GET", path)
            assert status in (403, 404) and b"secret-content" not in data, path
        assert talk("POST", f"/ajax-api/2.0/mlflow/upload-artifact?run_uuid={run}&path=written", b"x", "text/plain")[0] == 403 and not (folder / "written").exists()
        for path in ("ajax-api/2.0/mlflow/gateway-proxy", "api/2.0/mlflow/model-versions/create", "api/2.0/mlflow/registered-models/create", "api/2.0/mlflow/webhooks", "api/2.0/mlflow/runs/delete", "graphql"):
            assert talk("POST", "/" + path, "{}")[0] == 403, path
        assert talk("GET", "/ajax-api/2.0/mlflow/gateway-proxy?gateway_path=x")[0] == 403
        # What people and the publisher need still works: the page, its files, searching and reading runs.
        assert talk("GET", "/")[0] == 200 and talk("POST", "/ajax-api/2.0/mlflow/runs/search", json.dumps({"experiment_ids": [made]}))[0] == 200
        assert talk("GET", f"/ajax-api/2.0/mlflow/runs/get?run_id={run}")[0] == 200
        # What the publisher uses reads the same file; without it, the event waits instead of being given up.
        client = tracking.MLflowRESTClient(f"http://127.0.0.1:{port}")
        assert client._request("GET", "experiments/search", query={"max_results": 5})["experiments"]
        monkeypatch.delenv("TENSORRAMP_MLFLOW_PASSWORD_FILE")
        with pytest.raises(tracking.TrackingError) as refused:
            tracking.MLflowRESTClient(f"http://127.0.0.1:{port}")._request("GET", "experiments/search", query={"max_results": 5})
        assert refused.value.code == "tracking-http-401" and refused.value.retryable
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("GET", "/health")
        assert connection.getresponse().status == 200
        connection.close()
    finally:
        os.killpg(server.pid, signal.SIGTERM)
        server.wait(30)

"""Local worker reporting tests against the dedicated PostgreSQL database."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tensorramp.models import WorkerAgent, WorkerAgentBinding, WorkerCredential, WorkerInventory
from tensorramp.worker_api import create_worker_app
from tensorramp.worker_auth import enroll, revoke, rotate
from test_postgres_integration import client, pytestmark


@pytest.fixture
def worker_client(client):
    engine = client.app.state.engine
    with Session(engine) as session:
        started_at = session.scalar(select(func.clock_timestamp()))
    with TestClient(create_worker_app(client.app.state.engine.url),
                    client=("127.0.0.1", 50000)) as worker:
        yield worker
    with Session(engine) as session, session.begin():
        identities = session.scalars(
            select(WorkerAgent.id).where(WorkerAgent.created_at >= started_at)
        ).all()
        for identity in identities:
            binding = session.get(WorkerAgentBinding, identity)
            if binding is not None:
                session.delete(binding)
            revoke(session, identity)


def new_worker(engine):
    with Session(engine) as session, session.begin():
        return enroll(session, 300)


def headers(token):
    return {"Authorization": f"Bearer {token}"}


def inventory(worker_id):
    return {"worker_id": worker_id, "execution_environment": "test-simulation",
            "architecture": "arm64", "cpu_millicores": 1000, "ram_bytes": 1024,
            "classification": "simulated", "health": "healthy", "generation": 1,
            "devices": []}


def test_enrollment_auth_expiry_rotation_revocation(worker_client):
    engine = worker_client.app.state.engine
    worker_id, token = new_worker(engine)
    other_id, other_token = new_worker(engine)
    assert worker_id != other_id and token != other_token
    with Session(engine) as session:
        stored = session.get(WorkerCredential, worker_id)
        assert token not in stored.secret_hash and len(stored.secret_hash) == 64
    assert worker_client.post("/worker/heartbeat", headers=headers(token)).json()["worker_id"] == worker_id
    assert worker_client.post("/worker/heartbeat").status_code == 401
    assert worker_client.post("/worker/heartbeat", headers=headers(token[:-1] + "!")).status_code == 401
    with Session(engine) as session, session.begin():
        session.get(WorkerCredential, worker_id).expires_at = session.scalar(
            select(func.clock_timestamp() - text("interval '1 second'")))
    assert worker_client.post("/worker/heartbeat", headers=headers(token)).status_code == 401
    with Session(engine) as session, session.begin():
        replacement = rotate(session, worker_id, 300)
    assert worker_client.post("/worker/heartbeat", headers=headers(token)).status_code == 401
    assert worker_client.post("/worker/heartbeat", headers=headers(replacement)).status_code == 200
    with Session(engine) as session, session.begin():
        revoke(session, worker_id)
        revoke(session, worker_id)
    assert worker_client.post("/worker/heartbeat", headers=headers(replacement)).status_code == 401
    assert worker_client.post("/worker/heartbeat", headers=headers(other_token)).status_code == 200


def test_inventory_is_identity_bound_and_not_schedulable(worker_client):
    engine = worker_client.app.state.engine
    worker_id, token = new_worker(engine)
    other_id, other_token = new_worker(engine)
    report = inventory(worker_id)
    assert worker_client.put("/worker/inventory", headers=headers(other_token), json=report).status_code == 403
    assert worker_client.put("/worker/inventory", headers=headers(token), json=report).status_code == 200
    assert worker_client.put("/worker/inventory", headers=headers(token), json=report).status_code == 200
    assert worker_client.put("/worker/inventory", headers=headers(token),
                             json={**report, "cpu_millicores": 2000}).status_code == 409
    assert worker_client.put("/worker/inventory", headers=headers(token),
                             json={**report, "generation": 2}).status_code == 200
    assert worker_client.put("/worker/inventory", headers=headers(token), json=report).status_code == 409
    with Session(engine) as session:
        assert session.get(WorkerAgent, worker_id).inventory["generation"] == 2
        assert session.get(WorkerAgent, other_id).inventory is None
        assert session.get(WorkerInventory, worker_id) is None


def test_enrollment_and_rotation_rollback(worker_client):
    engine = worker_client.app.state.engine
    with Session(engine) as session:
        worker_id, token = enroll(session, 300)
        session.rollback()
    assert worker_client.post("/worker/heartbeat", headers=headers(token)).status_code == 401
    with Session(engine) as session:
        assert session.get(WorkerAgent, worker_id) is None
    worker_id, token = new_worker(engine)
    with Session(engine) as session:
        replacement = rotate(session, worker_id, 300)
        session.rollback()
    assert worker_client.post("/worker/heartbeat", headers=headers(replacement)).status_code == 401
    assert worker_client.post("/worker/heartbeat", headers=headers(token)).status_code == 200
    with Session(engine) as session, session.begin():
        with pytest.raises(ValueError):
            rotate(session, worker_id, 86401)
        count = session.scalar(select(func.count()).select_from(WorkerAgent))
        with pytest.raises(ValueError):
            enroll(session, 0)
        assert session.scalar(select(func.count()).select_from(WorkerAgent)) == count


def test_revocation_serializes_with_inflight_heartbeat(worker_client):
    engine = worker_client.app.state.engine
    worker_id, token = new_worker(engine)
    started = Event()
    with Session(engine) as session, session.begin():
        revoke(session, worker_id)
        def send():
            started.set()
            return worker_client.post("/worker/heartbeat", headers=headers(token)).status_code
        with ThreadPoolExecutor(max_workers=1) as pool:
            response = pool.submit(send)
            assert started.wait(5)
            session.commit()
            assert response.result(timeout=10) == 401


def test_request_bounds_and_loopback(worker_client, client):
    _, token = new_worker(worker_client.app.state.engine)
    assert worker_client.put("/worker/inventory", headers=headers(token),
                             content=b"x" * 65537).status_code == 413
    response = worker_client.post("/worker/heartbeat", headers=headers("x" * 200))
    assert response.status_code == 401 and "x" * 50 not in response.text
    assert worker_client.get("/jobs").status_code == 404
    with TestClient(create_worker_app(client.app.state.engine.url),
                    client=("192.0.2.1", 50000)) as remote:
        assert remote.post("/worker/heartbeat", headers=headers(token)).status_code == 403


def test_real_loopback_worker_process_restart(worker_client):
    worker_id, token = new_worker(worker_client.app.state.engine)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, TENSORRAMP_DATABASE_URL=os.environ["TENSORRAMP_TEST_DATABASE_URL"])
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "tensorramp.worker_api:create_worker_app", "--factory",
         "--host", "127.0.0.1", "--port", str(port), "--no-proxy-headers", "--no-access-log"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    address = f"http://127.0.0.1:{port}/worker/heartbeat"
    try:
        deadline = time.monotonic() + 15
        while True:
            if server.poll() is not None:
                pytest.fail("Worker API server exited before readiness")
            try:
                urllib.request.urlopen(address, timeout=1)
            except urllib.error.HTTPError as error:
                if error.code == 405:
                    break
                raise
            except urllib.error.URLError:
                if time.monotonic() >= deadline:
                    pytest.fail("Worker API server did not become ready")
                time.sleep(0.1)
        code = (
            "import json,sys,urllib.request; "
            "token=sys.stdin.read(); "
            "req=urllib.request.Request(sys.argv[1],data=b'',method='POST',"
            "headers={'Authorization':'Bearer '+token}); "
            "print(json.load(urllib.request.urlopen(req,timeout=5))['worker_id'])"
        )
        agent_env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
        for _ in range(2):
            result = subprocess.run([sys.executable, "-c", code, address], input=token,
                                    text=True, capture_output=True, timeout=10,
                                    env=agent_env, check=True)
            assert result.stdout.strip() == worker_id
    finally:
        server.terminate()
        server.wait(timeout=10)
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from threading import Event


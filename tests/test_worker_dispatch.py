"""Worker-authenticated access to the existing local CPU dispatch ledger."""
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tensorramp import physical_cpu, resources, worker_dispatch
from tensorramp.models import Dispatch, Job, ResourceReservation, WorkerCredential
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.scheduling import reserve_next
from tensorramp.worker_auth import authenticate, enroll, revoke, rotate
from test_dispatch import _setup
from test_postgres_integration import client, local_supervisor_process
from test_preemption import policy_cpu, pytestmark
from test_worker_auth import headers, worker_client


def test_authenticated_claim_reassignment_ack_and_reclaim(policy_cpu, local_supervisor_process, worker_client):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    with Session(engine) as session, session.begin():
        agent, token = enroll(session, 300)
        other, other_token = enroll(session, 300)
        other_worker = str(uuid4())
        resources.report_inventory(session, HardwareInventory.model_validate({
            "worker_id": other_worker, "execution_environment": "test-simulation",
            "architecture": "arm64", "cpu_millicores": 1000, "ram_bytes": 1024,
            "classification": "simulated", "health": "healthy", "generation": 1, "devices": []}))
        worker_dispatch.bind_inventory(session, agent, worker)
        worker_dispatch.bind_inventory(session, other, other_worker)
    try:
        job = submit(4, 10)
        launch = reserve_next(engine, group, startup_seconds=40, durable_dispatch=True)
        with Session(engine) as session:
            row = session.scalar(select(Dispatch).where(Dispatch.launch_id == launch["launch_id"]))
            dispatch_id = row.id
        url = f"/worker/dispatches/{dispatch_id}"
        assert worker_client.get("/worker/dispatches", headers=headers(other_token)).json() == {"dispatches": []}
        assert worker_client.get("/worker/dispatches", headers=headers(token)).json() == {
            "dispatches": [{"dispatch_id": dispatch_id, "state": "pending"}]}
        assert worker_client.post(url + "/claim", headers=headers(other_token),
                                  json={"owner_id": str(uuid4())}).status_code == 404
        assert worker_client.post(url + "/claim", json={"owner_id": str(uuid4())}).status_code == 401
        with Session(engine) as session:
            assert worker_dispatch.claim(session, agent, dispatch_id, str(uuid4()))
            session.rollback()
        with Session(engine) as session:
            assert session.get(Dispatch, dispatch_id).state == "pending"
        gate = Barrier(2)
        def claim(_):
            gate.wait(timeout=10)
            return worker_client.post(url + "/claim", headers=headers(token), json={"owner_id": str(uuid4())})
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, range(2)))
        assert sorted(r.status_code for r in results) == [200, 404]
        first = next(r.json() for r in results if r.status_code == 200)
        discovered = worker_client.get("/worker/dispatches", headers=headers(token)).json()["dispatches"]
        assert discovered[0]["owner_id"] == first["owner_id"] and discovered[0]["epoch"] == first["epoch"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            with Session(engine) as session:
                row = session.get(Dispatch, dispatch_id)
                if session.scalar(select(func.clock_timestamp())) >= row.owner_expires_at:
                    break
            time.sleep(.1)
        else:
            raise AssertionError("Dispatch ownership did not expire")
        owner = str(uuid4())
        replacement = worker_client.post(url + "/claim", headers=headers(token), json={"owner_id": owner})
        assert replacement.status_code == 200
        second = replacement.json()
        assert second["epoch"] == first["epoch"] + 1
        old_ack = {key: first[key] for key in ("owner_id", "epoch", "reservation_id", "launch_id")}
        assert worker_client.post(url + "/acknowledge", headers=headers(token), json=old_ack).status_code == 404
        ack_body = {key: second[key] for key in ("owner_id", "epoch", "reservation_id", "launch_id")}
        ack = worker_client.post(url + "/acknowledge", headers=headers(token), json=ack_body)
        assert ack.status_code == 200, ack.text
        assert worker_client.post(url + "/acknowledge", headers=headers(token), json=ack_body).json() == ack.json()
        attach_args = (
            agent, dispatch_id, owner, second["epoch"], second["reservation_id"],
            second["launch_id"], second["receiver_group_id"], ack.json()["attempt_id"],
            ack.json()["fencing_token"], headers(token)["Authorization"],
        )
        with Session(engine) as session, session.begin():
            assert worker_dispatch.attach_acknowledged(session, *attach_args) == ack.json()["fencing_token"]
            assert worker_dispatch.attach_acknowledged(
                session, agent, dispatch_id, first["owner_id"], first["epoch"],
                first["reservation_id"], first["launch_id"], first["receiver_group_id"],
                ack.json()["attempt_id"], ack.json()["fencing_token"],
                headers(token)["Authorization"],
            ) is None
        discovered = worker_client.get("/worker/dispatches", headers=headers(token)).json()["dispatches"]
        assert discovered[0]["attempt_id"] == ack.json()["attempt_id"]
        renewal = {"owner_id": owner, "epoch": second["epoch"], "fencing_token": ack.json()["fencing_token"]}
        assert worker_client.post(url + "/renew", headers=headers(other_token), json=renewal).status_code == 404
        assert worker_client.post(url + "/renew", headers=headers(token), json={**renewal, "fencing_token": 999}).status_code == 404
        assert worker_client.post(url + "/renew", headers=headers(token), json=renewal).status_code == 200
        from datetime import timedelta
        with Session(engine) as session, session.begin():
            session.get(WorkerCredential, agent).expires_at = session.scalar(select(func.clock_timestamp())) + timedelta(seconds=2)
            before = session.get(Job, job).lease_expires_at
        with pytest.raises(IntegrityError, match="worker lease authority expired"):
            with Session(engine) as session, session.begin():
                assert authenticate(session, "Bearer " + token)
                assert worker_dispatch.renew(session, agent, dispatch_id, owner,
                                             second["epoch"], renewal["fencing_token"])
                time.sleep(2.2)
        with Session(engine) as session, session.begin():
            assert session.get(Job, job).lease_expires_at == before
            token = rotate(session, agent, 300)
        with Session(engine) as session, session.begin():
            revoke(session, agent)
        with Session(engine) as session, session.begin():
            assert worker_dispatch.attach_acknowledged(session, *attach_args) is None
        assert worker_client.post(url + "/renew", headers=headers(token), json=renewal).status_code == 401
        with Session(engine) as session, session.begin():
            assert resources.cancel_running(session, job, launch["launch_id"], renewal["fencing_token"])
            reservation = session.get(ResourceReservation, second["reservation_id"])
            assert reservation.state == "claimed" and reservation.runtime_state == "reclaiming"
        assert physical_cpu.reclaim(engine, job, launch["launch_id"], renewal["fencing_token"])
        with Session(engine) as session:
            assert session.get(ResourceReservation, second["reservation_id"]).state == "released"
    finally:
        from tensorramp.models import WorkerAgentBinding
        with Session(engine) as session, session.begin():
            for identity in (agent, other):
                binding = session.get(WorkerAgentBinding, identity)
                if binding is not None:
                    session.delete(binding)


def test_credential_expiry_at_dispatch_commit_rolls_back(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    job = submit(4, 10)
    launch = reserve_next(engine, group, startup_seconds=30, durable_dispatch=True)
    with Session(engine) as session, session.begin():
        agent, token = enroll(session, 3)
        worker_dispatch.bind_inventory(session, agent, worker)
    try:
        with Session(engine) as session:
            row = session.scalar(select(Dispatch).where(Dispatch.launch_id == launch["launch_id"]))
            dispatch_id = row.id
        with pytest.raises(IntegrityError, match="worker dispatch authority expired"):
            with Session(engine) as session, session.begin():
                assert authenticate(session, "Bearer " + token)
                assert worker_dispatch.claim(session, agent, dispatch_id, str(uuid4()))
                time.sleep(3.2)
        with Session(engine) as session:
            assert session.get(Dispatch, dispatch_id).state == "pending"
    finally:
        from tensorramp.models import WorkerAgentBinding
        with Session(engine) as session, session.begin():
            binding = session.get(WorkerAgentBinding, agent)
            if binding is not None:
                session.delete(binding)
            revoke(session, agent)


def test_separate_agent_restart_claims_and_acknowledges(policy_cpu, local_supervisor_process):
    engine, worker, group, submit, _, _ = _setup(policy_cpu, local_supervisor_process)
    with Session(engine) as session, session.begin():
        agent, token = enroll(session, 3600)
        worker_dispatch.bind_inventory(session, agent, worker)
    server = None
    try:
        job = submit(4, 10)
        launch = reserve_next(engine, group, startup_seconds=40, durable_dispatch=True)
        with Session(engine) as session:
            dispatch_id = session.scalar(select(Dispatch.id).where(Dispatch.launch_id == launch["launch_id"]))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "tensorramp.worker_api:create_worker_app", "--factory",
             "--host", "127.0.0.1", "--port", str(port), "--no-proxy-headers", "--no-access-log"],
            env=dict(os.environ, TENSORRAMP_DATABASE_URL=os.environ["TENSORRAMP_TEST_DATABASE_URL"]),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{port}/worker/dispatches/{dispatch_id}"
        deadline = time.monotonic() + 15
        while True:
            if server.poll() is not None:
                pytest.fail("Worker API exited before readiness")
            try:
                urllib.request.urlopen(base + "/claim", timeout=1)
            except urllib.error.HTTPError as error:
                if error.code == 405:
                    break
                raise
            except urllib.error.URLError:
                if time.monotonic() >= deadline:
                    pytest.fail("Worker API did not become ready")
                time.sleep(.1)
        code = (
            "import json,sys,urllib.request; p=json.load(sys.stdin); "
            "req=urllib.request.Request(sys.argv[1],data=json.dumps(p['body']).encode(),"
            "headers={'Authorization':'Bearer '+p['token'],'Content-Type':'application/json'},method='POST'); "
            "print(urllib.request.urlopen(req,timeout=10).read().decode())"
        )
        import json
        def agent_request(suffix, body):
            result = subprocess.run([sys.executable, "-c", code, base + suffix],
                input=json.dumps({"token": token, "body": body}), text=True, capture_output=True,
                timeout=15, check=False, env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"})
            if result.returncode:
                raise RuntimeError("Authenticated worker subprocess request failed")
            return json.loads(result.stdout)
        owner = str(uuid4())
        claim = agent_request("/claim", {"owner_id": owner})
        ack_body = {key: claim[key] for key in ("owner_id", "epoch", "reservation_id", "launch_id")}
        ack = agent_request("/acknowledge", ack_body)
        assert ack["fencing_token"] == 1
        with Session(engine) as session, session.begin():
            assert resources.cancel_running(session, job, launch["launch_id"], ack["fencing_token"])
        assert physical_cpu.reclaim(engine, job, launch["launch_id"], ack["fencing_token"])
    finally:
        if server is not None:
            server.terminate()
            server.wait(timeout=10)
        from tensorramp.models import WorkerAgentBinding
        with Session(engine) as session, session.begin():
            binding = session.get(WorkerAgentBinding, agent)
            if binding is not None:
                session.delete(binding)
            revoke(session, agent)

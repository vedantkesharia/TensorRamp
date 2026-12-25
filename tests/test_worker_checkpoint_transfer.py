"""PostgreSQL and loopback integration coverage for worker checkpoint transfer."""
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tensorramp.models import (
    Dispatch,
    ExecutionAttempt,
    Job,
    LatestCheckpoint,
    LocalCPUPool,
    ManagedCheckpoint,
    ResourceReservation,
    SchedulingPool,
    SupervisorGroup,
    WorkerCredential,
    WorkerAgentBinding,
    WorkerInventory,
)
from tensorramp.domain import Manifest
from tensorramp.snapshot_lifecycle import register_store
from tensorramp.worker_auth import enroll, revoke, rotate
from tensorramp.worker_dispatch import bind_inventory
from tensorramp.worker_api import create_worker_app
from test_postgres_integration import checkpoint_context, client
from test_llm import llm_bundles, llm_fixture


def _transfer_context(checkpoint_context):
    engine, job_id, workers, sources, store = checkpoint_context
    dispatch_id, reservation_id, launch_id = map(lambda _: str(uuid4()), range(3))
    owner_id, group_id = str(uuid4()), str(uuid4())
    with Session(engine) as session, session.begin():
        attempt = session.scalar(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id
        ).with_for_update())
        attempt_id, fencing_token = attempt.id, attempt.fencing_token
        manifest = Manifest.model_validate(session.get(Job, job_id).specification)
        now = session.scalar(select(func.clock_timestamp()))
        session.add_all([
            WorkerInventory(
                worker_id=worker,
                report={"worker_id": worker, "classification": "simulated", "health": "healthy"},
                reported_at=now,
            )
            for worker in workers
        ])
        session.flush()
        session.add_all([
            SchedulingPool(
                worker_id=workers[0], ordering="fifo", placement="first_fit",
                version=1, aging_seconds=60, starvation_seconds=120,
                window_seconds=3600,
            ),
            LocalCPUPool(
                worker_id=workers[0], daemon_id=f"test-daemon-{workers[0]}",
                socket="/tmp/test-docker.sock", detected_cpu_millicores=1000,
                detected_ram_bytes=1024,
            ),
        ])
        agent_id, token = enroll(session, 3600)
        other_agent_id, other_token = enroll(session, 3600)
        bind_inventory(session, agent_id, workers[0])
        bind_inventory(session, other_agent_id, workers[1])
        session.add(SupervisorGroup(
            id=group_id, store=str(store), staging=str(store), logs=str(store),
            runtime="resource-cpu", concurrency=1, cpu_worker_id=workers[0],
            scheduler_pool_id=workers[0], image_id="test-image",
        ))
        session.flush()
        session.add(ResourceReservation(
            id=reservation_id, job_id=job_id, worker_id=workers[0],
            launch_id=launch_id, attempt_id=attempt_id, fencing_token=fencing_token,
            cpu_millicores=1000, ram_bytes=1024, vram_bytes=0, state="claimed",
            reserved_at=now,
        ))
        session.flush()
        session.add(Dispatch(
            id=dispatch_id, job_id=job_id, group_id=group_id,
            reservation_id=reservation_id, worker_id=workers[0],
            launch_id=launch_id, state="acknowledged", epoch=1, owner_id=owner_id,
            owner_expires_at=now + timedelta(seconds=30), receiver_group_id=group_id,
            agent_id=agent_id, attempt_id=attempt_id,
            fencing_token=fencing_token, acknowledged_at=now,
        ))
    register_store(engine, store)
    return {
        "engine": engine,
        "store": store,
        "source": sources[0],
        "dispatch_id": dispatch_id,
        "reservation_id": reservation_id,
        "launch_id": launch_id,
        "owner_id": owner_id,
        "attempt_id": attempt_id,
        "token": fencing_token,
        "agent_id": agent_id,
        "other_agent_id": other_agent_id,
        "credential": token,
        "other_credential": other_token,
        "job_id": job_id,
        "manifest": manifest,
    }


@pytest.fixture
def transfer_context(checkpoint_context, monkeypatch):
    from tensorramp import resources

    # These transfer fixtures use simulated execution attempts, not Docker containers.
    monkeypatch.setattr(resources, "require_runtime_authority", lambda *args, **kwargs: None)
    context = _transfer_context(checkpoint_context)
    yield context
    with Session(context["engine"]) as session, session.begin():
        assert resources.cancel_running(
            session, context["job_id"], context["launch_id"], context["token"]
        )
    with Session(context["engine"]) as session, session.begin():
        revoke(session, context["agent_id"])
        revoke(session, context["other_agent_id"])
    with Session(context["engine"]) as session:
        reservation = session.get(ResourceReservation, context["reservation_id"])
        assert reservation.state == "released"


def _route(context, checkpoint_id, *, epoch=1, parent_id=None, fencing_token=None):
    params = {
        "owner_id": context["owner_id"],
        "epoch": epoch,
        "reservation_id": context["reservation_id"],
        "launch_id": context["launch_id"],
        "attempt_id": context["attempt_id"],
        "fencing_token": (
            context["token"] if fencing_token is None else fencing_token
        ),
    }
    if parent_id is not None:
        params["parent_id"] = parent_id
    return (
        f"/worker/dispatches/{context['dispatch_id']}/checkpoints/{checkpoint_id}"
        f"?{urlencode(params)}"
    )


def _archive(source, destination):
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_STORED) as target:
        for path in source.iterdir():
            target.write(path, path.name)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _worker_api_process(engine, store, port):
    env = {
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.environ.get("PYTHONPATH", "backend:ml"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TENSORRAMP_DATABASE_URL": engine.url.render_as_string(hide_password=False),
        "TENSORRAMP_WORKER_CHECKPOINT_STORE": str(store),
    }
    code = (
        "from tensorramp import resources; "
        "resources.require_runtime_authority=lambda *args, **kwargs: None; "
        "import uvicorn; from tensorramp.worker_api import create_worker_app; "
        f"uvicorn.run(create_worker_app(),host='127.0.0.1',port={port},"
        "proxy_headers=False,access_log=False)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return process


def _agent_upload(url, archive, credential, *, empty=False):
    code = (
        "import json,sys,urllib.request; p=json.load(sys.stdin); "
        "data=b'' if p['empty'] else open(p['archive'],'rb').read(); "
        "headers={'Authorization':'Bearer '+p['credential']}; "
        "headers.update({} if p['empty'] else {'Content-Type':'application/zip'}); "
        "request=urllib.request.Request(p['url'],data=data,headers=headers,method='PUT'); "
        "print(urllib.request.urlopen(request,timeout=15).read().decode())"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        input=json.dumps({
            "url": url, "archive": str(archive), "credential": credential,
            "empty": empty,
        }),
        text=True, capture_output=True, timeout=20, check=True,
        env={
            "HOME": os.environ.get("HOME", ""),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    return json.loads(result.stdout)


def _wait_worker_api(process, base_url):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError("Worker control API exited before readiness")
        try:
            urlopen(base_url + "/worker/heartbeat", timeout=1)
        except HTTPError as error:
            if error.code == 405:
                return
            raise
        except URLError:
            time.sleep(0.1)
    raise AssertionError("Worker control API did not become ready")


def test_authenticated_worker_checkpoint_upload_retrieval_and_fencing(
    transfer_context, tmp_path
):
    context = transfer_context
    checkpoint_id = str(uuid4())
    archive = tmp_path / "checkpoint.zip"
    _archive(context["source"], archive)
    app = create_worker_app(
        context["engine"].url, checkpoint_store=context["store"]
    )
    headers = {"Authorization": f"Bearer {context['credential']}"}
    route = _route(context, checkpoint_id)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        gate = Barrier(2)

        def upload(_):
            gate.wait(timeout=10)
            return client.put(
                route, headers={**headers, "Content-Type": "application/zip"},
                content=archive.read_bytes(),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(upload, range(2)))
        assert [response.status_code for response in responses] == [200, 200]
        assert responses[0].json() == responses[1].json()
        response = responses[0]
        assert response.status_code == 200, response.text
        assert response.json()["checkpoint_id"] == checkpoint_id

        with Session(context["engine"]) as session:
            checkpoint = session.get(ManagedCheckpoint, checkpoint_id)
            latest = session.get(LatestCheckpoint, context["job_id"])
            assert checkpoint is not None and latest.checkpoint_id == checkpoint_id
            assert checkpoint.attempt_id == context["attempt_id"]
            assert checkpoint.worker_id
            assert checkpoint.fencing_token == context["token"]

        downloaded = client.get(route, headers=headers)
        assert downloaded.status_code == 200, downloaded.text
        assert hashlib.sha256(downloaded.content).hexdigest() == downloaded.headers["x-checkpoint-sha256"]
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as bundle:
            assert set(bundle.namelist()) == {path.name for path in context["source"].iterdir()}
            for path in context["source"].iterdir():
                assert bundle.read(path.name) == path.read_bytes()

        duplicate = client.put(
            route, headers={**headers, "Content-Type": "application/zip"},
            content=archive.read_bytes(),
        )
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json() == response.json()
        empty_retry = client.put(route, headers=headers, content=b"")
        assert empty_retry.status_code == 200, empty_retry.text
        assert empty_retry.json() == response.json()

        stale = client.get(_route(context, checkpoint_id, epoch=2), headers=headers)
        assert stale.status_code == 404
        stale_token = client.get(
            _route(context, checkpoint_id, fencing_token=context["token"] + 1),
            headers=headers,
        )
        assert stale_token.status_code == 404
        wrong_worker = client.get(
            route, headers={"Authorization": f"Bearer {context['other_credential']}"}
        )
        assert wrong_worker.status_code == 404

        with Session(context["engine"]) as session, session.begin():
            credential = session.get(WorkerCredential, context["agent_id"])
            credential.expires_at = session.scalar(
                select(func.clock_timestamp() - text("interval '1 second'"))
            )
        expired = client.get(route, headers=headers)
        assert expired.status_code == 401
        with Session(context["engine"]) as session, session.begin():
            replacement = rotate(session, context["agent_id"], 3600)
        headers = {"Authorization": f"Bearer {replacement}"}
        assert client.get(route, headers=headers).status_code == 200
        with Session(context["engine"]) as session, session.begin():
            revoke(session, context["agent_id"])
        revoked = client.get(route, headers=headers)
        assert revoked.status_code == 401


def test_corrupt_checkpoint_rejected_and_staged_publication_recovers_after_restart(
    transfer_context, tmp_path, monkeypatch
):
    from tensorramp import checkpoints, worker_checkpoint_transfer

    context = transfer_context
    checkpoint_id = str(uuid4())
    archive = tmp_path / "checkpoint.zip"
    _archive(context["source"], archive)
    app = create_worker_app(
        context["engine"].url, checkpoint_store=context["store"]
    )
    headers = {"Authorization": f"Bearer {context['credential']}"}
    route = _route(context, checkpoint_id)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        corrupted = client.put(
            route, headers={**headers, "Content-Type": "application/zip"},
            content=b"not a zip",
        )
        assert corrupted.status_code == 422
        truncated = client.put(
            route, headers={**headers, "Content-Type": "application/zip"},
            content=archive.read_bytes()[:-22],
        )
        assert truncated.status_code == 422
        with Session(context["engine"]) as session:
            assert session.get(ManagedCheckpoint, checkpoint_id) is None

    staged = worker_checkpoint_transfer.stage_archive(
        archive, context["store"], context["attempt_id"], context["token"],
        checkpoint_id, context["manifest"],
    )
    original_publish = checkpoints.publish

    def fail_after_publish(*args, **kwargs):
        original_publish(*args, **kwargs)
        raise RuntimeError("simulated control-plane crash before commit")

    monkeypatch.setattr(checkpoints, "publish", fail_after_publish)
    with pytest.raises(RuntimeError, match="simulated control-plane crash"):
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            client.put(
                route, headers={**headers, "Content-Type": "application/zip"},
                content=archive.read_bytes(),
            )
    assert staged.is_dir()
    with Session(context["engine"]) as session:
        assert session.get(ManagedCheckpoint, checkpoint_id) is None

    monkeypatch.setattr(checkpoints, "publish", original_publish)
    restarted_app = create_worker_app(
        context["engine"].url, checkpoint_store=context["store"]
    )
    with TestClient(restarted_app, client=("127.0.0.1", 50000)) as client:
        recovered = client.put(route, headers=headers, content=b"")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["checkpoint_id"] == checkpoint_id
    assert not staged.exists()
    with Session(context["engine"]) as session:
        assert session.get(ManagedCheckpoint, checkpoint_id) is not None


def test_separate_worker_process_and_control_plane_restart_resume_publication(
    transfer_context, tmp_path
):
    context = transfer_context
    checkpoint_id = str(uuid4())
    archive = tmp_path / "checkpoint.zip"
    _archive(context["source"], archive)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    route = _route(context, checkpoint_id)
    response = None

    for empty_retry in (False, True):
        process = _worker_api_process(context["engine"], context["store"], port)
        try:
            _wait_worker_api(process, base_url)
            response = _agent_upload(
                base_url + route, archive, context["credential"],
                empty=empty_retry,
            )
        finally:
            process.terminate()
            process.wait(timeout=10)

    with Session(context["engine"]) as session:
        checkpoint = session.get(ManagedCheckpoint, checkpoint_id)
        assert checkpoint is not None
        assert response == {
            "checkpoint_id": checkpoint_id,
            "step": checkpoint.step,
            "parent_id": checkpoint.parent_id,
        }


def test_llm_checkpoint_archive_uses_existing_format_validation(
    llm_bundles, client, tmp_path
):
    from tensorramp import worker_checkpoint_transfer

    manifest, _, _, final, _, _, root = llm_bundles
    source = root / "checkpoints" / f"step-{final.final_step:06d}"
    store = tmp_path / "llm-checkpoint-store"
    store.mkdir()
    register_store(client.app.state.engine, store)
    archive = tmp_path / "llm-checkpoint.zip"
    _archive(source, archive)
    staged = worker_checkpoint_transfer.stage_archive(
        archive, store, str(uuid4()), 1, str(uuid4()), manifest
    )
    try:
        records = worker_checkpoint_transfer._records(staged, manifest)
        assert {record["path"] for record in records} == {
            "adapter_config.json",
            "adapter_model.safetensors",
            "checkpoint.json",
            "state.pt",
        }
    finally:
        worker_checkpoint_transfer.remove_staged(staged)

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


def _serve(context, scenario):
    """Run `scenario(client, app)` in the event loop that also serves the requests."""
    import asyncio
    import httpx
    from tensorramp.worker_api import create_worker_app
    app = create_worker_app(context["engine"].url.render_as_string(hide_password=False), context["store"])

    async def main():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://worker", timeout=30) as client:
            return await scenario(client, app)
    return asyncio.run(main())


def test_a_slow_disk_does_not_stop_the_requests_of_other_workers(transfer_context, tmp_path, monkeypatch):
    """Unpacking, checking and publishing used to run inside the event loop: every lease renewal waited for them."""
    import asyncio
    from tensorramp import worker_checkpoint_transfer as transfer
    archive, checkpoint = tmp_path / "c.zip", str(uuid4())
    _archive(transfer_context["source"], archive)
    for name in ("stage_archive", "publish_staged", "export_checkpoint"):
        real = getattr(transfer, name)

        def slow(*args, _real=real, **options):
            time.sleep(0.8)
            return _real(*args, **options)
        monkeypatch.setattr(transfer, name, slow)
    mine = {"Authorization": "Bearer " + transfer_context["credential"]}
    other = {"Authorization": "Bearer " + transfer_context["other_credential"]}

    async def scenario(client, _):
        async def beats(until):
            longest = 0
            while not until.done():
                began = time.monotonic()
                assert (await client.post("/worker/heartbeat", headers=other)).status_code == 200
                longest = max(longest, time.monotonic() - began)
                await asyncio.sleep(0.02)
            return longest
        put = asyncio.create_task(client.put(_route(transfer_context, checkpoint), content=archive.read_bytes(),
                                             headers={**mine, "Content-Type": "application/zip"}))
        waited = await beats(put)
        assert put.result().status_code == 200, put.result().text
        get = asyncio.create_task(client.get(_route(transfer_context, checkpoint), headers=mine))
        waited = max(waited, await beats(get))
        assert get.result().status_code == 200
        return waited
    assert _serve(transfer_context, scenario) < 0.5


def test_a_large_transfer_stays_bounded_and_does_not_stop_other_workers(transfer_context):
    """512 MiB really pass through the service to the disk. They are no checkpoint, so nothing of them may stay."""
    import asyncio
    import tracemalloc
    from tensorramp.worker_checkpoint_transfer import stage_root
    size, block = 512 * 1024**2, os.urandom(1024**2)
    headers = {"Authorization": "Bearer " + transfer_context["credential"], "Content-Type": "application/zip", "Content-Length": str(size)}
    other = {"Authorization": "Bearer " + transfer_context["other_credential"]}
    root = stage_root(transfer_context["store"])
    before, seen = set(root.iterdir()), []

    async def body():
        for _ in range(size // len(block)):
            yield block
            await asyncio.sleep(0)

    async def scenario(client, _):
        put = asyncio.create_task(client.put(_route(transfer_context, str(uuid4())), content=body(), headers=headers))
        longest = beats = 0
        while not put.done():
            began = time.monotonic()
            assert (await client.post("/worker/heartbeat", headers=other)).status_code == 200
            longest, beats = max(longest, time.monotonic() - began), beats + 1
            seen.append(max((path.stat().st_size for path in set(root.iterdir()) - before if path.is_file()), default=0))
            await asyncio.sleep(0.02)
        assert put.result().status_code == 422, "refused for its contents, after all of it was read"
        return longest, beats
    tracemalloc.start()
    try:
        longest, beats = _serve(transfer_context, scenario)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert max(seen) > size // 4, "the bytes really reached the disk"
    assert longest < 0.5 and beats > 5
    assert peak < 64 * 1024**2, "the transfer is not collected in memory"
    assert set(root.iterdir()) == before


def test_what_a_crashed_control_plane_leaves_in_staging_is_removed(transfer_context):
    from tensorramp.worker_checkpoint_transfer import stage_root, sweep_staging
    root = stage_root(transfer_context["store"])
    for name in (".result-old", ".checkpoint-download-old", ".result-new", "foreign"):
        (root / name / "bundle").mkdir(parents=True)
        (root / name / "bundle/file").write_text("x")
        (root / name / "bundle").chmod(0o500)
        if name != ".result-new":
            os.utime(root / name, (1, 1))
    assert sweep_staging(transfer_context["engine"], transfer_context["store"]) == 2
    assert {path.name for path in root.iterdir()} == {".result-new", "foreign"}


def test_transfers_are_bounded_for_each_worker_and_in_total(tmp_path, monkeypatch):
    from collections import namedtuple
    from tensorramp import worker_checkpoint_transfer as transfer
    usage, free = namedtuple("usage", "total used free"), [100 * transfer.MAX_BUNDLE]
    monkeypatch.setattr(transfer.shutil, "disk_usage", lambda _: usage(0, 0, free[0]))
    limits, open_ones, small = transfer.Transfers(), [], 1024

    def enter(agent, size=small, attempt=None):
        one = limits.admitted(agent, tmp_path, size, attempt)
        one.__enter__()
        open_ones.append(one)

    def refused(why, *args):
        with pytest.raises(transfer.Busy, match=f"^{why}$"):
            enter(*args)
    enter("a"), enter("a")
    refused("transfers", "a")
    for agent in "bcd":  # one busy worker does not take the places of the others
        enter(agent), enter(agent)
    refused("transfers", "e")
    while open_ones:
        open_ones.pop().__exit__(None, None, None)
    # Copies that were uploaded but never published count for their attempt.
    attempt = str(uuid4())
    staged = tmp_path / f"attempt-{attempt}-fence-1-checkpoint-{uuid4()}"
    staged.mkdir()
    with (staged / "state.pt").open("wb") as stream:
        stream.truncate(transfer.MAX_BUNDLE + 1)
    refused("worker_storage", "a", transfer.MAX_BUNDLE, attempt)
    refused("worker_storage", "a", None, attempt)  # no declared size counts as the largest one
    enter("a", small, attempt), open_ones.pop().__exit__(None, None, None)
    # The disk of the store never fills up, also not through transfers that only began.
    free[0] = transfer.FREE_BYTES + 3 * transfer.MAX_BUNDLE
    enter("a", transfer.MAX_BUNDLE)
    refused("storage", "b", small)
    open_ones.pop().__exit__(None, None, None)
    enter("b", small)


def test_a_refused_transfer_tells_the_worker_to_come_again(transfer_context, tmp_path, monkeypatch):
    from tensorramp import worker_checkpoint_transfer as transfer
    archive, checkpoint = tmp_path / "c.zip", str(uuid4())
    _archive(transfer_context["source"], archive)
    headers = {"Authorization": "Bearer " + transfer_context["credential"], "Content-Type": "application/zip"}

    async def scenario(client, _):
        monkeypatch.setattr(transfer, "MAX_AGENT_TRANSFERS", 0)
        first = await client.put(_route(transfer_context, checkpoint), content=archive.read_bytes(), headers=headers)
        assert list(transfer.stage_root(transfer_context["store"]).iterdir()) == []
        monkeypatch.setattr(transfer, "MAX_AGENT_TRANSFERS", 2)
        second = await client.put(_route(transfer_context, checkpoint), content=archive.read_bytes(), headers=headers)
        return first, second
    first, second = _serve(transfer_context, scenario)
    assert (first.status_code, first.headers["retry-after"], second.status_code) == (503, "1", 200)


def _published(context, tmp_path):
    """Upload one checkpoint and return its ID."""
    archive, checkpoint = tmp_path / f"{uuid4()}.zip", str(uuid4())
    _archive(context["source"], archive)

    async def scenario(client, _):
        answer = await client.put(_route(context, checkpoint), content=archive.read_bytes(),
                                  headers={"Authorization": "Bearer " + context["credential"], "Content-Type": "application/zip"})
        assert answer.status_code == 200, answer.text
    _serve(context, scenario)
    return checkpoint


async def _download(app, context, checkpoint, send, *, headers=()):
    """One download as the server runs it. `send` is the connection: it may be slow, break, or be cancelled."""
    path, _, query = _route(context, checkpoint).partition("?")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": query.encode(), "root_path": "", "client": ("127.0.0.1", 50000), "server": ("worker", 80),
             "headers": [(b"authorization", ("Bearer " + context["credential"]).encode()), *headers]}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    await app(scope, receive, send)


class _Wire:
    """A client that reads nothing after the head of the answer until `gate` is open."""

    def __init__(self, gate=None, error=None):
        self.gate, self.error, self.status, self.body, self.done = gate, error, None, b"", False

    async def __call__(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
            return
        if self.error:
            raise self.error
        if self.gate and self.status == 200:
            await self.gate.wait()
        self.body, self.done = self.body + message.get("body", b""), not message.get("more_body")


async def _until(condition, seconds=5):
    import asyncio
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "did not happen in time"
        await asyncio.sleep(0.01)


def _archives(context):
    from tensorramp.worker_checkpoint_transfer import stage_root
    return [path for path in stage_root(context["store"]).iterdir() if path.name.startswith(".checkpoint-download-")]


def test_a_download_keeps_its_place_until_it_was_sent(transfer_context, tmp_path, monkeypatch):
    """The place used to be given back before the first byte: slow readers held any number of archives. Found by Codex."""
    import asyncio
    from tensorramp import worker_checkpoint_transfer as transfer
    checkpoint = _published(transfer_context, tmp_path)
    other = {"Authorization": "Bearer " + transfer_context["other_credential"]}

    async def scenario(client, app):
        gate, active = asyncio.Event(), app.state.transfers._active
        slow = [_Wire(gate) for _ in range(5)]
        tasks = [asyncio.create_task(_download(app, transfer_context, checkpoint, wire)) for wire in slow]
        await _until(lambda: all(wire.status for wire in slow))
        assert sorted(wire.status for wire in slow) == [200, 200, 503, 503, 503]
        assert len(active) == len(_archives(transfer_context)) == transfer.MAX_AGENT_TRANSFERS == 2
        # Upload and download share the places of a worker, and all workers share the total.
        refused = await client.put(_route(transfer_context, str(uuid4())), content=b"x", headers={
            "Authorization": "Bearer " + transfer_context["credential"], "Content-Type": "application/zip"})
        assert refused.status_code == 503
        monkeypatch.setattr(transfer, "MAX_TRANSFERS", 2)
        with pytest.raises(transfer.Busy), app.state.transfers.admitted("another worker", tmp_path, 1):
            pass
        longest = 0
        for _ in range(40):
            began = time.monotonic()
            assert (await client.post("/worker/heartbeat", headers=other)).status_code == 200
            longest = max(longest, time.monotonic() - began)
        assert longest < 0.5
        gate.set()
        await asyncio.gather(*tasks)
        sent = [wire for wire in slow if wire.status == 200]
        assert all(wire.done and zipfile.ZipFile(io.BytesIO(wire.body)).testzip() is None for wire in sent)
        assert active == {} and _archives(transfer_context) == []
        again = _Wire()
        await _download(app, transfer_context, checkpoint, again)
        assert again.status == 200 and again.body and active == {} and _archives(transfer_context) == []
    _serve(transfer_context, scenario)


@pytest.mark.parametrize("ending", ["disconnected", "cancelled while sending", "cancelled while packing", "packing failed", "reader stopped"])
def test_a_download_that_ends_early_gives_everything_back(transfer_context, tmp_path, monkeypatch, ending):
    import asyncio
    from tensorramp import worker_api, worker_checkpoint_transfer as transfer
    checkpoint, real, packing = _published(transfer_context, tmp_path), transfer.export_checkpoint, []

    def export(*args):
        packing.append("began")
        if ending == "packing failed":
            raise OSError("disk")
        if ending == "cancelled while packing":
            time.sleep(0.5)
        found = real(*args)
        packing.append("ended")
        return found
    monkeypatch.setattr(transfer, "export_checkpoint", export)
    if ending == "reader stopped":
        monkeypatch.setattr(worker_api, "SEND_IDLE_SECONDS", 0.2)

    async def scenario(_, app):
        active = app.state.transfers._active
        wire = _Wire(asyncio.Event(), ConnectionResetError() if ending == "disconnected" else None)
        task = asyncio.create_task(_download(app, transfer_context, checkpoint, wire))
        if ending.startswith("cancelled"):
            await _until(lambda: packing == ["began"] if "packing" in ending else wire.status == 200)
            assert len(active) == 1
            task.cancel()
            await asyncio.sleep(0.05)
            if "packing" in ending:  # the thread cannot be stopped and still writes, so its place must stay taken
                assert packing == ["began"] and len(active) == 1
        with pytest.raises((ConnectionResetError, asyncio.CancelledError, OSError, asyncio.TimeoutError)):
            await task
        assert active == {} and _archives(transfer_context) == []
    _serve(transfer_context, scenario)


def test_all_checks_busy_a_download_without_a_place_is_still_refused_at_once(transfer_context, tmp_path, monkeypatch):
    import asyncio
    import threading
    from tensorramp import checkpoints, worker_api, worker_checkpoint_transfer as transfer
    checkpoint, real, began, go = _published(transfer_context, tmp_path), checkpoints._validate_snapshot, [], threading.Event()

    def paused(*arguments):
        began.append(1)
        assert go.wait(20)
        return real(*arguments)
    monkeypatch.setattr(checkpoints, "_validate_snapshot", paused)
    monkeypatch.setattr(transfer, "MAX_AGENT_TRANSFERS", worker_api.TRANSFER_THREADS)

    async def scenario(_, app):
        wires = [_Wire() for _ in range(worker_api.TRANSFER_THREADS)]
        tasks = [asyncio.create_task(_download(app, transfer_context, checkpoint, wire)) for wire in wires]
        try:
            await _until(lambda: len(began) == worker_api.TRANSFER_THREADS)
            late = _Wire()
            await asyncio.wait_for(_download(app, transfer_context, checkpoint, late), 2)
            assert late.status == 503 and len(began) == worker_api.TRANSFER_THREADS
        finally:
            go.set()
            await asyncio.gather(*tasks)
        assert [wire.status for wire in wires] == [200] * len(wires) and app.state.transfers._active == {}
    _serve(transfer_context, scenario)


def test_no_byte_is_sent_once_the_authority_ended_during_the_check(transfer_context, tmp_path, monkeypatch):
    """The files are read without a lock, so lease and token are asked again before the first byte."""
    from tensorramp import worker_checkpoint_transfer as transfer
    checkpoint, real = _published(transfer_context, tmp_path), transfer.export_checkpoint

    def export(*arguments):
        found = real(*arguments)
        with transfer_context["engine"].begin() as connection:
            connection.execute(text("UPDATE training_jobs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = :id"), {"id": transfer_context["job_id"]})
        return found
    monkeypatch.setattr(transfer, "export_checkpoint", export)

    async def scenario(_, app):
        wire = _Wire()
        await _download(app, transfer_context, checkpoint, wire)
        assert wire.status == 404 and b"PK" not in wire.body
        assert app.state.transfers._active == {} and _archives(transfer_context) == []
    _serve(transfer_context, scenario)


def test_an_upload_cancelled_while_it_is_unpacked_keeps_its_place_until_the_thread_ends(transfer_context, tmp_path, monkeypatch):
    import asyncio
    from tensorramp import worker_checkpoint_transfer as transfer
    archive, real, steps = tmp_path / "c.zip", transfer.stage_archive, []
    _archive(transfer_context["source"], archive)

    def slow(*args):
        steps.append("began")
        time.sleep(0.5)
        found = real(*args)  # the archive must still be there
        steps.append("ended")
        return found
    monkeypatch.setattr(transfer, "stage_archive", slow)

    async def scenario(client, app):
        put = asyncio.create_task(client.put(_route(transfer_context, str(uuid4())), content=archive.read_bytes(), headers={
            "Authorization": "Bearer " + transfer_context["credential"], "Content-Type": "application/zip"}))
        await _until(lambda: steps == ["began"])
        put.cancel()
        await asyncio.sleep(0.05)
        assert steps == ["began"] and len(app.state.transfers._active) == 1
        with pytest.raises(asyncio.CancelledError):
            await put
        assert steps == ["began", "ended"] and app.state.transfers._active == {}
        assert not [path for path in transfer.stage_root(transfer_context["store"]).iterdir() if path.name.startswith(".")]
    _serve(transfer_context, scenario)


def test_ranges_are_ignored_for_a_checkpoint(transfer_context, tmp_path):
    """The agent never asks for a part. Sorting thousands of ranges would stop the requests of all workers for seconds."""
    checkpoint = _published(transfer_context, tmp_path)
    many = b"bytes=" + b",".join(b"%d-%d" % (i, i) for i in range(0, 20000, 2))

    async def scenario(_, app):
        whole, part = _Wire(), _Wire()
        await _download(app, transfer_context, checkpoint, whole)
        began = time.monotonic()
        await _download(app, transfer_context, checkpoint, part, headers=[(b"range", many)])
        assert (part.status, part.body) == (200, whole.body) and time.monotonic() - began < 0.5
    _serve(transfer_context, scenario)

"""Compare the encrypted worker transport with the plain loopback one, and time real lifecycles. About 90 seconds.

    . .local/obs-env.sh; .venv/bin/python scripts/measure_remote_worker.py > result.json

One machine, loopback only, one disposable PostgreSQL. Servers and client of the transport part share one Python process;
the lifecycle part uses separate processes and containers. Nothing here says anything about a wide-area network.
"""
import http.client
import json
import math
import os
import platform
import shutil
import signal
import ssl
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "backend"), str(ROOT / "ml")]

from observability_support import disposable_postgres

BLOCKS, REQUESTS, HANDSHAKES, TRANSFERS, BULK_MIB = 5, 60, 20, 12, 64


def spread(samples, scale=1000, digits=2):
    ordered = sorted(samples)
    pick = lambda q: round(ordered[math.ceil(q * len(ordered)) - 1] * scale, digits)
    result = {"samples": len(ordered), "min": pick(1e-9), "p50": pick(0.5)}
    if len(ordered) >= 20:
        result["p95"] = pick(0.95)
    if len(ordered) >= 200:
        result["p99"] = pick(0.99)
    return {**result, "max": pick(1)}


def timed(call):
    started = time.perf_counter()
    call()
    return time.perf_counter() - started


class Wire:
    """The same standard-library client for both transports."""

    def __init__(self, port, authorization, context=None):
        self.port, self.context, self.headers = port, context, {"Authorization": authorization}
        self.connection = self.open()

    def open(self):
        options = dict(timeout=30)
        connection = (http.client.HTTPSConnection("127.0.0.1", self.port, context=self.context, **options) if self.context
                      else http.client.HTTPConnection("127.0.0.1", self.port, **options))
        connection.connect()
        return connection

    def send(self, method, path, body=b"", expected=200, **headers):
        self.connection.request(method, path, body=body, headers={**self.headers, "Content-Length": str(len(body)), **headers})
        response = self.connection.getresponse()
        data = response.read()
        if response.status != expected:
            raise RuntimeError(f"{method} on {'TLS' if self.context else 'HTTP'} answered {response.status}: {data[:200]}")
        return data


def transport(url, root):
    import uvicorn
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from sqlalchemy import func
    from sqlalchemy.orm import Session
    import test_postgres_integration as fixtures
    import test_worker_checkpoint_transfer as local
    from remote_support import Plane, free_port, serve
    from tensorramp import pki
    from tensorramp.app import create_app
    from tensorramp.models import ResourceReservation, WorkerInventory
    from tensorramp.worker_api import create_worker_app
    from tensorramp.worker_checkpoint_transfer import pack

    def plain(app):
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=free_port(), log_level="warning", access_log=False,
                                               proxy_headers=False, timeout_graceful_shutdown=3))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.02)

        def stop():
            server.should_exit = True
            thread.join(timeout=15)
        return server.config.port, stop

    bulk = FastAPI()

    @bulk.put("/bulk")
    async def receive(request: Request):
        async for _ in request.stream():
            pass
        return {}

    results = {}
    with TestClient(create_app(url, trusted=True)) as client:
        (root / "local").mkdir()
        context = local._transfer_context(fixtures.checkpoint_context.__pytest_wrapped__.obj(client, root / "local"))
        for state in ("created", "running"):  # both sides then pass the same runtime check
            with Session(client.app.state.engine) as session, session.begin():
                row = session.get(ResourceReservation, context["reservation_id"])
                row.container_id, row.runtime_state = row.container_id or uuid4().hex * 2, state
        plane = Plane(client.app.state.engine, root)
        worker = plane.join()
        manifest = context["manifest"].model_dump(mode="json")
        plane.submit(client, manifest, worker)
        plane.step()
        base, authority, _ = plane.begin(worker)
        package = root / "checkpoint.zip"
        streams = [(context["source"] / name).open("rb") for name in ("checkpoint.json", "state.pt")]
        pack(zip(("checkpoint.json", "state.pt"), streams), package)
        body = package.read_bytes()
        port, stop = plain(create_worker_app(url, context["store"]))
        bulk_port, bulk_stop = plain(bulk)
        secure = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
        bulk_tls = serve(bulk, pki.server_context(plane.pki / "ca.pem", plane.pki / "server.pem"))
        local_route = local._route(context, str(uuid4()))
        renew = lambda d, a: (f"/worker/dispatches/{d}/renew", json.dumps({k: a[k] for k in ("owner_id", "epoch", "fencing_token")}).encode())
        sides = {
            "loopback_http": (Wire(port, "Bearer " + context["credential"]), local_route,
                              renew(context["dispatch_id"], {**context, "epoch": 1, "fencing_token": context["token"]})),
            "mutual_tls": (Wire(plane.server.port, worker.identity.authorization, secure),
                           f"{base}checkpoints/{uuid4()}?{urlencode(authority)}",
                           renew(base.split("/")[3], authority)),
        }
        bulks = {"loopback_http": Wire(bulk_port, "x"), "mutual_tls": Wire(bulk_tls.port, "x", secure)}
        samples = {name: {k: [] for k in ("connect", "no_authorization_needed", "heartbeat", "lease_renewal", "upload", "download", "bulk")}
                   for name in sides}
        blob = os.urandom(BULK_MIB * 1024 * 1024)
        with Session(plane.engine) as session:
            context["worker_id"] = session.get(ResourceReservation, context["reservation_id"]).worker_id
            plane_report = dict(session.get(WorkerInventory, worker.worker_id).report)
        report = {**plane_report, "worker_id": context["worker_id"]}
        for block in range(BLOCKS + 1):  # the first block only warms up
            with Session(plane.engine) as session, session.begin():  # both inventories stay fresh and physical
                for worker_id, value in ((context["worker_id"], report), (worker.worker_id, plane_report)):
                    row = session.get(WorkerInventory, worker_id)
                    row.report, row.reported_at = value, func.clock_timestamp()
            for name in (list(sides) if block % 2 else list(sides)[::-1]):
                wire, route, (path, payload) = sides[name]
                own = {k: [] for k in samples[name]}

                def connect():
                    connection = wire.open()
                    own["connect"].append(time.perf_counter() - started)
                    connection.close()
                for _ in range(HANDSHAKES):
                    started = time.perf_counter()
                    connect()
                wire.connection.close()
                wire.connection = wire.open()
                for _ in range(REQUESTS):
                    own["no_authorization_needed"].append(timed(lambda: wire.send("GET", "/nothing", expected=404)))
                    own["heartbeat"].append(timed(lambda: wire.send("POST", "/worker/heartbeat")))
                    own["lease_renewal"].append(timed(lambda: wire.send("POST", path, payload, **{"Content-Type": "application/json"})))
                for _ in range(TRANSFERS):
                    own["upload"].append(timed(lambda: wire.send("PUT", route, body, **{"Content-Type": "application/zip"})))
                    own["download"].append(timed(lambda: wire.send("GET", route)))
                own["bulk"].append(timed(lambda: bulks[name].send("PUT", "/bulk", blob)))
                if block:
                    for key, values in own.items():
                        samples[name][key] += values
        tls = sides["mutual_tls"][0].connection.sock
        results = {"tls": {"version": tls.version(), "cipher": tls.cipher()[0], "library": ssl.OPENSSL_VERSION},
                   "checkpoint_archive_bytes": len(body), "unit": "ms"}
        for name, values in samples.items():
            speed = [BULK_MIB / t for t in values.pop("bulk")]
            results[name] = {**{k: spread(v) for k, v in values.items()},
                             "bulk_upload_mib_per_second": spread(speed, scale=1, digits=0)}
        for wire in [side[0] for side in sides.values()] + list(bulks.values()):
            wire.connection.close()
        for end in (stop, bulk_stop, bulk_tls.stop, plane.close):
            end()
    return results


def lifecycle(url, root):
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session
    from test_postgres_integration import _linux_worker_manifest
    from test_remote_agents import CPU_IMAGE, Site, docker
    from tensorramp.app import create_app
    from tensorramp.models import Dispatch, ExecutionAttempt, SchedulingEvent
    keys = ("dispatch_to_acknowledgement", "submission_to_ready", "acknowledgement_to_ready", "killed_container_to_failure_recorded",
            "failure_recorded_to_confirmed_release", "release_to_ready_again", "restore_in_worker", "ready_again_to_completion",
            "completion_to_confirmed_release", "silent_agent_to_expired_lease")
    samples = {key: [] for key in keys}
    seconds = lambda later, earlier: (later - earlier).total_seconds()
    with TestClient(create_app(url, trusted=True)) as client:
        site = Site(client.app.state.engine, root, lease_seconds=6)
        try:
            now = lambda: _now(site.engine)
            def _now(engine):
                with Session(engine) as session:
                    return session.scalar(select(func.clock_timestamp()))
            worker = site.member(CPU_IMAGE)
            agent = site.start_agent(worker, pause=0.6)
            site.wait(lambda: "agents{status=\"connected\"} 1" in (site.metrics() or ""), "agent")
            for cycle in range(8):
                silent = cycle >= 6
                manifest = _linux_worker_manifest(CPU_IMAGE, steps=12, checkpoint_every=4).model_dump(mode="json")
                job = site.submit(client, manifest, worker)
                site.wait(lambda: site.checkpoint(job, 4), "checkpoint")
                container = site.running(job).container_id
                stopped = now()
                if silent:
                    agent.send_signal(signal.SIGSTOP)
                    site.wait(lambda: site.attempts(job)[0].state == "expired", "expiry", 20)
                    agent.send_signal(signal.SIGCONT)
                else:
                    docker("kill", container)
                site.wait(lambda: site.job(job).state == "succeeded" and all(
                    r.state == "released" for r in site.reservations(job)), "completion")
                with Session(site.engine) as session:
                    events = session.scalars(select(SchedulingEvent).where(SchedulingEvent.job_id == job).order_by(SchedulingEvent.id)).all()
                    at = {}
                    for event in events:
                        at.setdefault(event.kind, []).append(event.occurred_at)
                    attempts = session.scalars(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job)
                                               .order_by(ExecutionAttempt.fencing_token)).all()
                    dispatches = session.scalars(select(Dispatch).where(Dispatch.job_id == job).order_by(Dispatch.created_at)).all()
                    restore = [e.details["restore_seconds"] for e in events if e.kind == "worker_ready"][-1]
                samples["dispatch_to_acknowledgement"] += [seconds(d.acknowledged_at, d.created_at) for d in dispatches]
                samples["submission_to_ready"].append(seconds(at["worker_ready"][0], at["job_enrolled"][0]))
                samples["acknowledgement_to_ready"].append(seconds(at["worker_ready"][0], dispatches[0].acknowledged_at))
                if silent:
                    samples["silent_agent_to_expired_lease"].append(seconds(at["attempt_expired"][0], stopped))
                    continue
                samples["killed_container_to_failure_recorded"].append(seconds(at["attempt_failed"][0], stopped))
                samples["failure_recorded_to_confirmed_release"].append(seconds(at["resource_released"][0], at["attempt_failed"][0]))
                samples["release_to_ready_again"].append(seconds(at["worker_ready"][-1], at["resource_released"][0]))
                samples["restore_in_worker"].append(restore)
                samples["ready_again_to_completion"].append(seconds(attempts[-1].ended_at, at["worker_ready"][-1]))
                samples["completion_to_confirmed_release"].append(seconds(at["resource_released"][-1], attempts[-1].ended_at))
        finally:
            site.close()
    return {"unit": "ms", "lease_seconds": 6, "checkpoint_pause_seconds": 0.6, "control_interval_seconds": 0.2,
            "agent_poll_seconds": 0.2, "cycles": "6 killed containers, 2 silent agents",
            **{key: spread(value) for key, value in samples.items()}}


def main():
    started = time.monotonic()
    root = ROOT / ".local" / ("remote-measure-" + uuid4().hex)
    root.mkdir(mode=0o700)
    results = {"machine": platform.platform(), "python": platform.python_version(), "cpus": os.cpu_count()}
    sys.stderr = open(os.devnull, "w") if "--quiet" in sys.argv else sys.stderr
    try:
        with disposable_postgres(monitoring=False) as server:
            url = os.environ["TENSORRAMP_TEST_DATABASE_URL"] = server.url("tensorramp_test")
            for part in (transport, lifecycle):
                (root / part.__name__).mkdir(mode=0o700)
                results[part.__name__] = part(url, root / part.__name__)
    finally:
        for path in root.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o700)
        shutil.rmtree(root)
    results["duration_seconds"] = round(time.monotonic() - started)
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()

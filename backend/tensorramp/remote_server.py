"""Worker API over mutual TLS, plus the control loop for remote pools. A separate process from the public API.

Three listeners, on loopback unless --private-network is given:
  worker port      requires a client certificate during the handshake and a scoped credential in every request
  enrollment port  optional; server-authenticated TLS with one route that exchanges a one-time invitation
  metrics port     optional; plain HTTP, counters only
"""
import argparse
import asyncio
import ipaddress
import signal
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Literal, Optional
from uuid import UUID

import h11
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from uvicorn.protocols.http.h11_impl import H11Protocol

from . import nvidia, oplog, pki, remote_dispatch, worker_identity, worker_metrics
from . import worker_checkpoint_transfer as transfer
from .config import Settings
from .worker_api import MAX_BODY_BYTES, PEER_CERTIFICATE, Caller, create_worker_app, declared_size, receive_archive


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Authority(_Body):
    owner_id: UUID
    epoch: int = Field(strict=True, ge=1)
    reservation_id: UUID
    launch_id: UUID
    attempt_id: UUID
    fencing_token: int = Field(strict=True, ge=1)

    def values(self):
        return {name: value if type(value) is int else str(value)
                for name, value in ((name, getattr(self, name)) for name in remote_dispatch.AUTHORITY)}


CONTAINER = r"^[0-9a-f]{64}$"


class GpuEvidence(_Body):
    uuid: str = Field(max_length=64)
    runtime_generation: str = Field(pattern=CONTAINER)


class GpuClear(GpuEvidence):
    clear: bool = Field(strict=True)
    reason: Optional[Literal[nvidia.REASONS]] = None

    @model_validator(mode="after")
    def explained(self):
        if self.clear == (self.reason is not None):
            raise ValueError("Exactly the unclear case has a reason")
        return self


def _gpu(request):
    return request.gpu.model_dump() if request.gpu is not None else None


class ObservedGpu(_Body):
    uuid: str = Field(pattern=nvidia.UUID.pattern, max_length=64)
    model: str = Field(min_length=1, max_length=128)
    compute_capability: str = Field(pattern=r"^\d+\.\d+$", max_length=16)
    total_bytes: int = Field(strict=True, gt=0, le=2**50)
    used_bytes: int = Field(strict=True, ge=0, le=2**50)
    free_bytes: int = Field(strict=True, ge=0, le=2**50)
    utilization_percent: Optional[int] = Field(default=None, strict=True, ge=0, le=100)
    process_count: Optional[int] = Field(default=None, strict=True, ge=0, le=100000)
    status: Literal["ready", "in_use", "blocked"]
    reason: Optional[Literal[nvidia.REASONS]] = None

    @model_validator(mode="after")
    def explained(self):
        if (self.status == "blocked") != (self.reason is not None):
            raise ValueError("Exactly a blocked device has a reason")
        return self


class GpuReport(_Body):
    source: Literal["nvidia-smi", "simulated"]
    runtime_generation: str = Field(pattern=CONTAINER)
    driver_version: str = Field(max_length=32)
    cuda_version: str = Field(max_length=16)
    problem: Optional[Literal[nvidia.REASONS]] = None  # why nothing could be observed
    devices: List[ObservedGpu] = Field(max_length=32)


class Container(Authority):
    container_id: str = Field(pattern=CONTAINER)
    gpu: Optional[GpuEvidence] = None


class Ready(Authority):
    restore_step: int = Field(strict=True, ge=0)
    restore_seconds: float = Field(ge=0, allow_inf_nan=False)
    initialization_seconds: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    gpu: Optional[GpuEvidence] = None


class Checkpointed(Authority):
    checkpoint_id: UUID


class Validated(Checkpointed):
    validation: dict


class Failure(Authority):
    reason: Literal[remote_dispatch.FAILURES]


class Termination(Authority):
    confirmed: bool = Field(strict=True)
    container_id: Optional[str] = Field(default=None, pattern=CONTAINER)
    gpu: Optional[GpuClear] = None


class CertificateRequest(_Body):
    csr: str = Field(max_length=pki.MAX_CSR_BYTES)


class CredentialRequest(_Body):
    secret_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Enrollment(CertificateRequest, CredentialRequest):
    invitation: str = Field(max_length=128)


class Measured:
    """Counts and times every request by the name of its route function, which is a fixed list."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started, status = time.perf_counter(), 500

        async def record(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
        try:
            await self.app(scope, receive, record)
        finally:
            endpoint = scope.get("endpoint")
            worker_metrics.request_seconds.observe(time.perf_counter() - started, getattr(endpoint, "__name__", "other"))
            worker_metrics.requests.add("ok" if status < 400 else {401: "unauthenticated", 403: "refused", 404: "refused",
                                        409: "conflict"}.get(status, "invalid" if status < 500 else "error"))


def _guarded(app):
    @app.exception_handler(IntegrityError)
    def conflict(request, error):
        # A commit-time guard refused: authority, certificate or credential ended during this request.
        return JSONResponse({"detail": "Authority changed before commit"}, status_code=409)

    @app.exception_handler(SQLAlchemyError)
    def unavailable(request, error):
        oplog.observed("control_plane_database_error", error_class=type(error).__name__)
        return JSONResponse({"detail": "Temporarily unavailable"}, status_code=503)
    app.add_middleware(Measured)
    return app


def create_remote_app(database_url, store, authority, *, lease_seconds=30,
                      certificate_seconds=worker_identity.CERTIFICATE_SECONDS,
                      credential_seconds=worker_identity.CREDENTIAL_SECONDS):
    if type(lease_seconds) is not int or not 3 <= lease_seconds <= 300:
        raise ValueError("Invalid lease duration")
    app = create_worker_app(database_url, store, remote=True, lease_seconds=lease_seconds)

    def perform(caller, operation, dispatch_id, request, *arguments):
        """Run one operation of an attempt in one transaction, after authenticating both factors."""
        try:
            with Session(app.state.engine) as session, session.begin():
                agent = caller.agent(session)
                return operation(session, agent.id, str(dispatch_id), request.values(), *arguments)
        except PermissionError:
            raise HTTPException(404, "Dispatch unavailable")
        except ValueError:
            raise HTTPException(409, "Conflicting or outdated request")

    @app.post("/worker/confirm")
    def confirm(caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            agent = caller.agent(session, confirmed=False)
            worker_identity.confirm(session, agent.id, caller.certificate)
            return {"agent_id": agent.id, "lease_seconds": lease_seconds}

    @app.post("/worker/certificate")
    def certificate(request: CertificateRequest, caller: Caller = Depends()):
        try:
            with Session(app.state.engine) as session, session.begin():
                agent = caller.agent(session)
                issued = worker_identity.rotate_certificate(session, agent.id, caller.certificate, request.csr, authority,
                                                            certificate_seconds=certificate_seconds)
        except ValueError:
            raise HTTPException(422, "Certificate request refused")
        worker_metrics.certificates_issued.add("rotation")
        return {"certificate": issued}

    @app.post("/worker/credential")
    def credential(request: CredentialRequest, caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            agent = caller.agent(session)
            worker_identity.rotate_credential(session, agent.id, request.secret_sha256, credential_seconds)
            return {"expires_in": credential_seconds}

    @app.put("/worker/gpus")
    def gpus(report: GpuReport, caller: Caller = Depends()):
        try:
            with Session(app.state.engine) as session, session.begin():
                remote_dispatch.observe_gpus(session, caller.agent(session).id, report.model_dump())
        except ValueError:
            raise HTTPException(409, "Conflicting GPU report")
        return {"recorded": True}

    @app.get("/worker/reclamations")
    def reclamations(caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            return {"reclamations": remote_dispatch.reclamations(session, caller.agent(session).id)}

    base = "/worker/dispatches/{dispatch_id}/"

    @app.post(base + "workload")
    def workload(dispatch_id: UUID, request: Authority, caller: Caller = Depends()):
        return {**perform(caller, remote_dispatch.workload, dispatch_id, request), "lease_seconds": lease_seconds}

    @app.post(base + "container")
    def container(dispatch_id: UUID, request: Container, caller: Caller = Depends()):
        perform(caller, remote_dispatch.container_created, dispatch_id, request, request.container_id, _gpu(request))
        return {"recorded": True}

    @app.post(base + "ready")
    def ready(dispatch_id: UUID, request: Ready, caller: Caller = Depends()):
        perform(caller, remote_dispatch.ready, dispatch_id, request, request.restore_step, request.restore_seconds,
                request.initialization_seconds, _gpu(request))
        return {"recorded": True}

    @app.post(base + "pause")
    def pause(dispatch_id: UUID, request: Checkpointed, caller: Caller = Depends()):
        return {"request_id": perform(caller, remote_dispatch.pause, dispatch_id, request, str(request.checkpoint_id))}

    @app.post(base + "exited")
    def exited(dispatch_id: UUID, request: Container, caller: Caller = Depends()):
        return {"confirmed": perform(caller, remote_dispatch.exited, dispatch_id, request, request.container_id)}

    @app.post(base + "failure")
    def failure(dispatch_id: UUID, request: Failure, caller: Caller = Depends()):
        return {"ended": perform(caller, remote_dispatch.fail, dispatch_id, request, request.reason)}

    @app.post(base + "termination")
    def termination(dispatch_id: UUID, request: Termination, caller: Caller = Depends()):
        return {"reservation": perform(caller, remote_dispatch.report_termination, dispatch_id, request,
                                       request.confirmed, request.container_id, _gpu(request))}

    @app.post(base + "result")
    def result_metrics(dispatch_id: UUID, request: Validated, caller: Caller = Depends()):
        return {"result_id": perform(caller, remote_dispatch.publish_validation, dispatch_id, request,
                                     str(request.checkpoint_id), request.validation)}

    @app.put(base + "result")
    async def result_bundle(dispatch_id: UUID, request: Request, owner_id: UUID, reservation_id: UUID, launch_id: UUID,
                            attempt_id: UUID, checkpoint_id: UUID, epoch: int = Query(..., ge=1),
                            fencing_token: int = Query(..., ge=1), parent_id: Optional[UUID] = Query(None),
                            caller: Caller = Depends()):
        names = Authority(owner_id=owner_id, epoch=epoch, reservation_id=reservation_id, launch_id=launch_id,
                          attempt_id=attempt_id, fencing_token=fencing_token)
        size = declared_size(request)
        agent_id = await run_in_threadpool(perform, caller, remote_dispatch.check_result, dispatch_id, names)
        root, outside = transfer.stage_root(app.state.checkpoint_store), app.state.outside
        with app.state.transfers.admitted(agent_id, root, size, attempt_id):
            directory = Path(tempfile.mkdtemp(prefix=".result-", dir=root))

            def publish():
                try:
                    transfer.extract_result(archive, directory / "bundle")
                except ValueError:
                    raise HTTPException(422, "Invalid result archive")
                return perform(caller, remote_dispatch.publish_bundle, dispatch_id, names, str(checkpoint_id),
                               str(parent_id) if parent_id else None, directory / "bundle", app.state.checkpoint_store)
            try:
                archive, _ = await receive_archive(request, directory, size, outside)
                return {"result_id": await outside(publish)}
            finally:
                await outside(transfer.remove_work, directory)

    return _guarded(app)


def create_enrollment_app(database_url, authority, *, certificate_seconds=worker_identity.CERTIFICATE_SECONDS,
                          credential_seconds=worker_identity.CREDENTIAL_SECONDS):
    """One route. It signs only for the holder of an unused invitation, and only the identity in that invitation."""
    app = FastAPI(title="TensorRamp worker enrollment", docs_url=None, redoc_url=None, openapi_url=None)
    engine = create_engine(database_url, pool_pre_ping=True, hide_parameters=True, connect_args={"connect_timeout": 3})

    @app.middleware("http")
    async def bounded(request, call_next):
        try:
            length = int(request.headers.get("content-length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY_BYTES:
            return JSONResponse({"detail": "Bounded request body required"}, status_code=413)
        try:
            await asyncio.wait_for(request.body(), REQUEST_SECONDS)
        except (asyncio.TimeoutError, ClientDisconnect):
            return JSONResponse({"detail": "The request did not arrive in time"}, status_code=408, headers={"connection": "close"})
        return await call_next(request)

    @app.post("/enroll")
    def enroll(request: Enrollment):
        try:
            with Session(engine) as session, session.begin():
                issued = worker_identity.enroll(session, request.invitation, request.csr, request.secret_sha256, authority,
                                                certificate_seconds=certificate_seconds,
                                                credential_seconds=credential_seconds)
        except ValueError:
            issued = None
        worker_metrics.enrollments.add("issued" if issued else "refused")
        if issued is None:
            oplog.observed("worker_authentication_failed", reason="invitation_refused")
            raise HTTPException(401, "Enrollment refused")
        worker_metrics.certificates_issued.add("enrollment")
        return {"agent_id": issued[0], "certificate": issued[1]}

    app.router.on_shutdown.append(engine.dispose)
    return _guarded(app)


REQUEST_SECONDS = 10  # for the head of a request, and for the small body of an enrollment
CLOSE_SECONDS = 3


class _CertificateProtocol(H11Protocol):
    """Passes the certificate that TLS verified to the application. Clients cannot set ASGI scope keys.

    Closes a connection that does not finish the head of its request in time. Without that, silent connections could take all places."""
    head_timer, ending = None, False

    def _watch(self):
        waiting = self.conn.their_state is h11.IDLE and not self.transport.is_closing()
        if waiting and self.head_timer is None:
            self.head_timer = self.loop.call_later(REQUEST_SECONDS, self.transport.abort)
        elif not waiting and self.head_timer is not None:
            self.head_timer.cancel()
            self.head_timer = None
        if self.transport.is_closing() and not self.ending:
            self.ending = True  # an orderly end of TLS waits for the other side, which may never answer
            self.loop.call_later(CLOSE_SECONDS, self.transport.abort)

    def data_received(self, data):
        super().data_received(data)
        self._watch()

    def on_response_complete(self):
        super().on_response_complete()
        self._watch()

    def connection_lost(self, exc):
        if self.head_timer is not None:
            self.head_timer.cancel()
        super().connection_lost(exc)

    def connection_made(self, transport):
        super().connection_made(transport)
        self._watch()
        certificate = transport.get_extra_info("ssl_object").getpeercert(binary_form=True)
        application = self.app
        if certificate:
            worker_metrics.connections.add()

        async def identified(scope, receive, send):
            try:
                await application({**scope, PEER_CERTIFICATE: certificate} if certificate else scope, receive, send)
            except BaseException:  # broken off in the middle of an answer; an orderly end would wait for a reader that may have stopped
                self.loop.call_later(CLOSE_SECONDS, self.transport.abort)
                raise
        self.app = identified


def check_exposure(host, private_network):
    address = ipaddress.ip_address(host)
    if not address.is_loopback and not (private_network and address.is_private and not address.is_unspecified
                                        and not address.is_link_local):
        raise ValueError("Exposure beyond this machine is not approved; only loopback addresses are accepted")


class TlsServer(uvicorn.Server):
    def __init__(self, app, context, host, port, *, private_network=False):
        check_exposure(host, private_network)
        context.sni_callback = lambda *_: worker_metrics.handshakes.add()
        config = uvicorn.Config(app, host=host, port=port, http=_CertificateProtocol, ws="none", lifespan="on",
                                proxy_headers=False, server_header=False, access_log=False, log_config=None,
                                limit_concurrency=64, timeout_keep_alive=30, timeout_graceful_shutdown=3)
        config.load()
        config.ssl = context
        super().__init__(config)


def _database_metrics(engine):
    """Current totals that this process does not count itself, read when they are asked for."""
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT 'certificates', CASE WHEN c.revoked_at IS NOT NULL OR c.generation <> i.generation THEN 'revoked'
                WHEN c.not_after <= clock_timestamp() THEN 'expired' ELSE 'valid' END, count(*)
            FROM worker_certificates c JOIN worker_identities i USING (agent_id) GROUP BY 2
            UNION ALL
            SELECT 'agents', CASE WHEN i.revoked_at IS NOT NULL THEN 'revoked' WHEN i.confirmed_at IS NULL THEN 'invited'
                WHEN a.heartbeat_at > clock_timestamp() - interval '10 seconds' THEN 'connected' ELSE 'silent' END, count(*)
            FROM worker_identities i JOIN worker_agents a ON a.id = i.agent_id GROUP BY 2
            UNION ALL
            SELECT 'reservations', r.runtime_state, count(*) FROM resource_reservations r
            JOIN local_cpu_pools p USING (worker_id) WHERE p.agent_id IS NOT NULL AND r.state <> 'released' GROUP BY 2""")).all()
        gpus = connection.execute(text("""
            SELECT o.device_id, o.source, (o.report->>'total_bytes')::bigint AS total,
                CASE WHEN f.fresh THEN (o.report->>'used_bytes')::bigint END AS used,
                CASE WHEN f.fresh THEN (o.report->>'utilization_percent')::numeric / 100 END AS busy,
                extract(epoch FROM clock_timestamp() - o.observed_at)::float AS age,
                CASE WHEN f.fresh THEN o.status ELSE 'stale' END AS status, coalesce(r.vram_bytes, 0) AS reserved,
                CASE WHEN r.runtime_state IN ('reclaiming', 'quarantined') THEN r.runtime_state
                     WHEN r.id IS NOT NULL THEN 'active' END AS held,
                (SELECT extract(epoch FROM clock_timestamp() - max(e.occurred_at))::float FROM scheduling_events e
                 WHERE e.reservation_id = r.id AND e.kind = 'resource_quarantined' AND r.runtime_state = 'quarantined') AS quarantined
            FROM gpu_observations o CROSS JOIN LATERAL (
                SELECT o.observed_at > clock_timestamp() - interval '60 seconds' AS fresh) f
            LEFT JOIN resource_reservations r ON r.device_id = o.device_id AND r.state <> 'released'
            ORDER BY o.device_id LIMIT 64""")).all()
    found = {(name, status): count for name, status, count in rows}
    for name, text_, statuses in (
            ("certificates", "Issued client certificates by status.", ("valid", "expired", "revoked")),
            ("agents", "Remote agents by status. silent: confirmed, but no heartbeat for 10 s.", ("connected", "silent", "invited", "revoked")),
            ("reservations", "Occupied remote reservations by runtime state.",
             ("pending", "created", "running", "reclaiming", "quarantined"))):
        yield f"# HELP {worker_metrics.P}{name} {text_}"
        yield f"# TYPE {worker_metrics.P}{name} gauge"
        for status in statuses:
            yield f'{worker_metrics.P}{name}{{status="{status}"}} {found.get((name, status), 0)}'
    yield from _gpu_metrics(gpus)


def _gpu_metrics(rows):
    """One series per approved device. `source` keeps test fixtures apart from what nvidia-smi reported."""
    def family(name, text_, samples):
        yield f"# HELP {worker_metrics.P}{name} {text_}"
        yield f"# TYPE {worker_metrics.P}{name} gauge"
        for labels, value in samples:
            if value is not None:
                yield f"{worker_metrics.P}{name}{{{labels}}} {value}"
    named = [(f'device="{row.device_id}",source="{row.source}"', row) for row in rows]
    yield from family("gpu_memory_total_bytes", "Memory of an approved GPU.", [(n, r.total) for n, r in named])
    yield from family("gpu_memory_used_bytes", "Memory in use at the last fresh observation. Absent when stale.",
                      [(n, r.used) for n, r in named])
    yield from family("gpu_utilization_ratio", "Share of time a kernel ran, from the driver. Absent when stale or unknown.",
                      [(n, r.busy) for n, r in named])
    yield from family("gpu_observation_age_seconds", "Time since the agent last observed the GPU.",
                      [(n, r.age) for n, r in named])
    yield from family("gpu_status", "1 for the current status of a GPU.",
                      [(f'{n},status="{status}"', int(r.status == status)) for n, r in named
                       for status in ("ready", "in_use", "blocked", "missing", "stale")])
    yield from family("gpu_reserved_bytes", "GPU memory held by a reservation, by how it is held.",
                      [(f'{n},state="{state}"', r.reserved if r.held == state else 0) for n, r in named
                       for state in ("active", "reclaiming", "quarantined")])
    yield from family("gpu_quarantine_seconds", "How long the GPU has been quarantined.",
                      [(n, r.quarantined or 0) for n, r in named])


def metrics_server(engine, port, host="127.0.0.1"):
    """Counters at /metrics, and /healthz and /ready for probes. Plain HTTP: counters only, no identifiers but GPU UUIDs."""
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def do_GET(self):
            if self.path in ("/healthz", "/ready"):
                status = 200
                if self.path == "/ready":
                    try:
                        with engine.connect() as connection:
                            connection.execute(text("SELECT 1"))
                    except SQLAlchemyError:
                        status = 503
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path != "/metrics":
                self.send_error(404)
                return
            try:
                body = worker_metrics.render(_database_metrics(engine)).encode()
            except SQLAlchemyError:
                body = worker_metrics.render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def control_loop(engine, stop, interval, *, store, agents, **options):
    swept = None
    while not stop.wait(interval):
        try:
            if swept is None or time.monotonic() - swept > 60:
                transfer.sweep_staging(engine, store)
                swept = time.monotonic()
            remote_dispatch.control_step(engine, agents=[name for name, current in agents.copy().items() if current], **options)
        except Exception as error:  # the next pass repeats everything; nothing here is remembered between passes
            oplog.observed("control_plane_database_error", error_class=type(error).__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pki", type=Path, required=True, help="private directory with ca.pem, ca.key and server.pem")
    parser.add_argument("--store", type=Path, required=True, help="registered checkpoint store")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--private-network", action="store_true",
                        help="also accept a private (never a public or wildcard) address for --host; needs approval")
    parser.add_argument("--enable-physical-gpu", action="store_true",
                        help="start waiting GPU jobs on approved GPU pools; off by default")
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--enrollment-port", type=int, help="open the enrollment listener")
    parser.add_argument("--metrics-port", type=int)
    parser.add_argument("--metrics-host", default="127.0.0.1", help="another address than loopback needs --private-network")
    parser.add_argument("--lease-seconds", type=int, default=30)
    parser.add_argument("--startup-seconds", type=int, default=30)
    parser.add_argument("--quarantine-seconds", type=int, default=remote_dispatch.QUARANTINE_SECONDS)
    parser.add_argument("--interval-seconds", type=float, default=0.5)
    parser.add_argument("--certificate-seconds", type=int, default=worker_identity.CERTIFICATE_SECONDS)
    parser.add_argument("--credential-seconds", type=int, default=worker_identity.CREDENTIAL_SECONDS)
    options = parser.parse_args(argv)
    check_exposure(options.metrics_host, options.private_network)
    oplog.configure("worker_server")
    url = Settings.from_env().database_url
    authority = pki.Authority.load(options.pki)
    lifetimes = dict(certificate_seconds=options.certificate_seconds, credential_seconds=options.credential_seconds)
    app = create_remote_app(url, options.store.resolve(), authority, lease_seconds=options.lease_seconds, **lifetimes)
    server = TlsServer(app, pki.server_context(options.pki / "ca.pem", options.pki / "server.pem"), options.host, options.port,
                       private_network=options.private_network)
    others = []
    if options.enrollment_port is not None:
        others.append(TlsServer(create_enrollment_app(url, authority, **lifetimes),
                                pki.server_context(None, options.pki / "server.pem", client_certificates=False),
                                options.host, options.enrollment_port, private_network=options.private_network))
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True, connect_args={"connect_timeout": 3})
    stop = threading.Event()
    threads = [threading.Thread(target=control_loop, args=(engine, stop, options.interval_seconds), daemon=True,
                                kwargs=dict(store=options.store.resolve(), agents=app.state.agents, startup_seconds=options.startup_seconds,
                                            quarantine_seconds=options.quarantine_seconds,
                                            enable_gpu=options.enable_physical_gpu))]
    threads += [threading.Thread(target=other.run, daemon=True) for other in others]
    metrics = metrics_server(engine, options.metrics_port, options.metrics_host) if options.metrics_port is not None else None
    if metrics:
        threading.Thread(target=metrics.serve_forever, daemon=True).start()
    for thread in threads:
        thread.start()
    try:
        server.run()
    finally:
        stop.set()
        for other in others:
            other.should_exit = True
        for thread in threads:
            thread.join(timeout=15)
        if metrics:
            metrics.shutdown()
        engine.dispose()


if __name__ == "__main__":
    main()

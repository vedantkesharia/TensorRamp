"""Worker-facing routes, served by two transports.

This module's own server is plain HTTP and accepts loopback clients only. remote_server.py serves the same routes over
mutual TLS and adds the ones a remote agent needs. An agent with a certificate identity is refused on plain HTTP.
"""
import asyncio
import ipaddress
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect
from starlette.responses import FileResponse, JSONResponse

from .config import Settings
from .domain import Manifest
from .models import Job
from .resource_contracts import HardwareInventory
from .worker_auth import verify
from . import oplog, remote_dispatch, worker_dispatch, worker_metrics
from . import worker_checkpoint_transfer as checkpoint_transfer

MAX_BODY_BYTES = 65536
BODY_IDLE_SECONDS = 30
PEER_CERTIFICATE = "tensorramp.peer_certificate"  # ASGI scope key, set by the TLS transport and by nothing else


class Caller:
    """Who sent this request, taken from the transport and the credential, never from a client-supplied identity."""

    def __init__(self, request: Request, authorization: str = Header(default=None)):
        self.certificate = request.scope.get(PEER_CERTIFICATE)
        self._authorization = authorization

    def agent(self, session, *, confirmed=True):
        agent, reason = verify(session, self._authorization, self.certificate, confirmed=confirmed)
        if agent is None:
            worker_metrics.authentication_failures.add(reason)
            oplog.observed("worker_authentication_failed", reason=reason)
            raise HTTPException(401, "Invalid worker credential")  # the reason is for the operator only
        return agent


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_id: UUID


class AcknowledgeRequest(ClaimRequest):
    epoch: int = Field(strict=True, ge=1)
    reservation_id: UUID
    launch_id: UUID


class RenewRequest(ClaimRequest):
    epoch: int = Field(strict=True, ge=1)
    fencing_token: int = Field(strict=True, ge=1)


class BoundedRequests:
    def __init__(self, app, remote=False):
        self.app, self.remote = app, remote

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.remote:
            if not scope.get(PEER_CERTIFICATE):
                await JSONResponse({"detail": "Client certificate required"}, status_code=403)(scope, receive, send)
                return
        else:
            try:
                local = ipaddress.ip_address(scope["client"][0]).is_loopback
            except (ValueError, TypeError, KeyError, IndexError):
                local = False
            if not local:
                await JSONResponse({"detail": "Loopback clients only"}, status_code=403)(scope, receive, send)
                return
        if scope.get("method") in ("PUT", "POST"):
            stream = receive

            async def receive():
                # A sender that stalls must not hold a connection or a temporary file.
                try:
                    return await asyncio.wait_for(stream(), BODY_IDLE_SECONDS)
                except asyncio.TimeoutError:
                    return {"type": "http.disconnect"}

        parts = scope.get("path", "").split("/")
        if (scope.get("method") == "PUT" and len(parts) in (5, 6)
                and parts[1:3] == ["worker", "dispatches"]
                and parts[4] == ("checkpoints" if len(parts) == 6 else "result")):
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > MAX_BODY_BYTES:
                await JSONResponse({"detail": "Request too large"}, status_code=413)(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        async def replay():
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


def declared_size(request):
    length = request.headers.get("content-length")
    if length is None:
        return None
    try:
        length = int(length)
    except ValueError:
        raise HTTPException(400, "Invalid Content-Length")
    if length < 0 or length > checkpoint_transfer.MAX_TRANSFER_BYTES:
        raise HTTPException(413, "Checkpoint transfer exceeds size limit")
    return length


async def receive_archive(request, directory, declared_length):
    """Stream a bounded archive into a private temporary file. The caller deletes it; a partial one is deleted here."""
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/zip":
        raise HTTPException(415, "Checkpoint uploads require application/zip")
    fd, filename = tempfile.mkstemp(prefix=".upload-", suffix=".zip", dir=directory)
    path, size, complete = Path(filename), 0, False
    try:
        with os.fdopen(fd, "wb") as target:
            async for chunk in request.stream():
                size += len(chunk)
                if size > checkpoint_transfer.MAX_TRANSFER_BYTES:
                    raise HTTPException(413, "Checkpoint transfer exceeds size limit")
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        if declared_length is not None and size != declared_length:
            raise HTTPException(400, "Incomplete checkpoint request body")
        complete = True
    except ClientDisconnect:
        raise HTTPException(400, "Incomplete checkpoint request body")
    finally:
        if not complete:
            path.unlink()
    worker_metrics.transfer_bytes.add("upload", amount=size)
    return path, size


def create_worker_app(database_url=None, checkpoint_store=None, *, remote=False, lease_seconds=30):
    @asynccontextmanager
    async def lifespan(app):
        app.state.engine = create_engine(database_url or Settings.from_env().database_url,
                                         pool_pre_ping=True, hide_parameters=True,
                                         connect_args={"connect_timeout": 3})
        yield
        app.state.engine.dispose()

    app = FastAPI(title="TensorRamp worker reporting", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BoundedRequests, remote=remote)
    configured_store = checkpoint_store or os.getenv("TENSORRAMP_WORKER_CHECKPOINT_STORE")
    app.state.checkpoint_store = Path(configured_store) if configured_store else None

    @app.post("/worker/heartbeat")
    def heartbeat(caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            worker = caller.agent(session)
            worker.heartbeat_at = session.scalar(select(func.clock_timestamp()))
            return {"worker_id": worker.id, "heartbeat_at": worker.heartbeat_at}

    @app.put("/worker/inventory")
    def inventory(report: HardwareInventory, caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            worker = caller.agent(session)
            if report.worker_id != worker.id:
                raise HTTPException(403, "Worker identity mismatch")
            payload = report.model_dump(mode="json")
            previous = worker.inventory
            if previous is not None and (report.generation < previous["generation"]
                    or (report.generation == previous["generation"] and payload != previous)):
                raise HTTPException(409, "Stale or conflicting inventory generation")
            if previous != payload:
                worker.inventory = payload
                worker.inventory_at = session.scalar(select(func.clock_timestamp()))
            if remote:
                remote_dispatch.refresh_capacity(session, worker.id, report)
            return {"worker_id": worker.id, "generation": report.generation,
                    "inventory_at": worker.inventory_at}

    @app.get("/worker/dispatches")
    def discover(caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            agent = caller.agent(session)
            return {"dispatches": worker_dispatch.discover(session, agent.id)}

    @app.post("/worker/dispatches/{dispatch_id}/claim")
    def claim(dispatch_id: UUID, request: ClaimRequest, caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            agent = caller.agent(session)
            result = worker_dispatch.claim(session, agent.id, str(dispatch_id), str(request.owner_id))
            if result is None:
                raise HTTPException(404, "Dispatch unavailable")
            return result

    @app.post("/worker/dispatches/{dispatch_id}/acknowledge")
    def acknowledge(dispatch_id: UUID, request: AcknowledgeRequest, caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            agent = caller.agent(session)
            result = worker_dispatch.acknowledge(session, agent.id, str(dispatch_id), str(request.owner_id),
                                                  request.epoch, str(request.reservation_id), str(request.launch_id),
                                                  lease_seconds)
            if result is None:
                raise HTTPException(404, "Dispatch unavailable")
            return result

    @app.post("/worker/dispatches/{dispatch_id}/renew")
    def renew(dispatch_id: UUID, request: RenewRequest, caller: Caller = Depends()):
        with Session(app.state.engine) as session, session.begin():
            agent = caller.agent(session)
            if not worker_dispatch.renew(session, agent.id, str(dispatch_id), str(request.owner_id),
                                         request.epoch, request.fencing_token, lease_seconds):
                raise HTTPException(404, "Dispatch unavailable")
            agent.heartbeat_at = session.scalar(select(func.clock_timestamp()))
            return {"renewed": True}

    def checkpoint_authority(session, caller, dispatch_id, owner_id, epoch,
                             reservation_id, launch_id, attempt_id, fencing_token, require_runtime=True):
        agent = caller.agent(session)
        store = app.state.checkpoint_store
        if store is None:
            raise HTTPException(503, "Worker checkpoint storage is not configured")
        try:
            manifest, _ = checkpoint_transfer.validate_request(
                session, agent, store, dispatch_id=str(dispatch_id),
                owner_id=str(owner_id), epoch=epoch,
                reservation_id=str(reservation_id), launch_id=str(launch_id),
                attempt_id=str(attempt_id), token=fencing_token,
                require_runtime=require_runtime,
            )
        except PermissionError:
            raise HTTPException(404, "Dispatch unavailable")
        except ValueError as error:
            raise HTTPException(409, "Checkpoint authority or store is unavailable") from error
        return agent, store, manifest

    @app.put("/worker/dispatches/{dispatch_id}/checkpoints/{checkpoint_id}")
    async def upload_checkpoint(
        dispatch_id: UUID,
        checkpoint_id: UUID,
        request: Request,
        owner_id: UUID,
        epoch: int = Query(..., ge=1),
        reservation_id: UUID = Query(...),
        launch_id: UUID = Query(...),
        attempt_id: UUID = Query(...),
        fencing_token: int = Query(..., ge=1),
        parent_id: Optional[UUID] = Query(None),
        caller: Caller = Depends(),
    ):
        store = app.state.checkpoint_store
        if store is None:
            raise HTTPException(503, "Worker checkpoint storage is not configured")
        declared_length = declared_size(request)
        with Session(app.state.engine) as session, session.begin():
            agent, store, manifest = checkpoint_authority(
                session, caller, dispatch_id, owner_id, epoch,
                reservation_id, launch_id, attempt_id, fencing_token,
            )

        try:
            transfer_root = checkpoint_transfer.stage_root(store)
        except ValueError:
            raise HTTPException(503, "Checkpoint storage is unavailable")
        if declared_length != 0:
            archive_path, size = await receive_archive(request, transfer_root, declared_length)
            try:
                if size:
                    try:
                        source = checkpoint_transfer.stage_archive(
                            archive_path, store, attempt_id, fencing_token,
                            checkpoint_id, manifest,
                        )
                    except ValueError as error:
                        raise HTTPException(422, str(error)) from error
                else:
                    source = checkpoint_transfer.staged_path(
                        store, attempt_id, fencing_token, checkpoint_id
                    )
            finally:
                if archive_path.exists():
                    archive_path.unlink()
        else:
            source = checkpoint_transfer.staged_path(
                store, attempt_id, fencing_token, checkpoint_id
            )

        try:
            with Session(app.state.engine) as session, session.begin():
                agent, store, _ = checkpoint_authority(
                    session, caller, dispatch_id, owner_id, epoch,
                    reservation_id, launch_id, attempt_id, fencing_token,
                )
                if source.is_dir():
                    checkpoint_id_value, step, parent = checkpoint_transfer.publish_staged(
                        session, agent, store, dispatch_id=str(dispatch_id),
                        owner_id=str(owner_id), epoch=epoch,
                        reservation_id=str(reservation_id), launch_id=str(launch_id),
                        attempt_id=str(attempt_id), token=fencing_token,
                        checkpoint_id=str(checkpoint_id),
                        parent_id=str(parent_id) if parent_id else None,
                        source=source,
                    )
                else:
                    checkpoint = checkpoint_transfer.existing_publication(
                        session, agent, store, dispatch_id=str(dispatch_id),
                        owner_id=str(owner_id), epoch=epoch,
                        reservation_id=str(reservation_id), launch_id=str(launch_id),
                        attempt_id=str(attempt_id), token=fencing_token,
                        checkpoint_id=str(checkpoint_id),
                        parent_id=str(parent_id) if parent_id else None,
                    )
                    checkpoint_id_value, step, parent = checkpoint.id, checkpoint.step, checkpoint.parent_id
        except (PermissionError, HTTPException) as error:
            # Authority ended after the first check. Nobody may finish this upload, so its staged copy must not remain.
            if isinstance(error, PermissionError) or error.status_code in (401, 404):
                checkpoint_transfer.discard_staged(source)
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(404, "Dispatch unavailable")
        except FileNotFoundError:
            raise HTTPException(409, "No complete staged checkpoint is available")
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        checkpoint_transfer.discard_staged(source)
        return {"checkpoint_id": checkpoint_id_value, "step": step, "parent_id": parent}

    @app.get("/worker/dispatches/{dispatch_id}/checkpoints/{checkpoint_id}")
    async def download_checkpoint(
        dispatch_id: UUID,
        checkpoint_id: UUID,
        request: Request,
        owner_id: UUID,
        epoch: int = Query(..., ge=1),
        reservation_id: UUID = Query(...),
        launch_id: UUID = Query(...),
        attempt_id: UUID = Query(...),
        fencing_token: int = Query(..., ge=1),
        caller: Caller = Depends(),
    ):
        if request.headers.get("content-length", "0") != "0" or await request.body():
            raise HTTPException(400, "Checkpoint downloads do not accept a request body")
        store = app.state.checkpoint_store
        if store is None:
            raise HTTPException(503, "Worker checkpoint storage is not configured")
        with Session(app.state.engine) as session, session.begin():
            agent, store, _ = checkpoint_authority(
                session, caller, dispatch_id, owner_id, epoch,
                reservation_id, launch_id, attempt_id, fencing_token, require_runtime=False,
            )
            try:
                checkpoint = checkpoint_transfer.retrieve_latest(
                    session, agent, store, dispatch_id=str(dispatch_id),
                    owner_id=str(owner_id), epoch=epoch,
                    reservation_id=str(reservation_id), launch_id=str(launch_id),
                    attempt_id=str(attempt_id), token=fencing_token,
                    checkpoint_id=str(checkpoint_id),
                )
            except PermissionError:
                raise HTTPException(404, "Checkpoint unavailable")
            except ValueError as error:
                raise HTTPException(409, "Checkpoint integrity or authority conflict") from error
            job = session.get(Job, checkpoint.job_id)
            manifest = Manifest.model_validate(job.specification)
            checkpoint = SimpleNamespace(
                id=checkpoint.id,
                uri=checkpoint.uri,
                step=checkpoint.step,
                artifact_manifest=checkpoint.artifact_manifest,
            )
        try:
            root = checkpoint_transfer.stage_root(store)
        except ValueError:
            raise HTTPException(503, "Checkpoint storage is unavailable")
        directory = Path(tempfile.mkdtemp(prefix=".checkpoint-download-", dir=root))
        archive_path = directory / "checkpoint.zip"
        export_ready = False
        try:
            try:
                archive_sha256 = checkpoint_transfer.export_checkpoint(
                    checkpoint, manifest, archive_path
                )
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            export_ready = True
        finally:
            if not export_ready:
                shutil.rmtree(directory)
        worker_metrics.transfer_bytes.add("download", amount=archive_path.stat().st_size)
        return FileResponse(
            archive_path,
            media_type="application/zip",
            filename=f"checkpoint-{checkpoint.id}.zip",
            headers={
                "Cache-Control": "no-store",
                "X-Checkpoint-SHA256": archive_sha256,
            },
            background=BackgroundTask(shutil.rmtree, directory),
        )

    return app


def main():
    import uvicorn
    oplog.configure("worker_api")
    uvicorn.run(create_worker_app(), host="127.0.0.1", port=8001,
                proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()

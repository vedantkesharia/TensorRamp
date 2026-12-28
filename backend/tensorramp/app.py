import hashlib
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import Literal, Optional
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Response
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from . import inference_registry, oplog
from .config import Settings
from .domain import Manifest
from .models import Job, ExperimentSpecification

log = logging.getLogger('tensorramp')

CLOSED = ("The job API has no login and is closed. Use the console, or set TENSORRAMP_TRUSTED_JOB_API=1 for a process that only trusted "
          "operators of this machine can reach.")

def create_app(database_url=None, *, trusted=None):
    """Without a login, so every route with data stays closed unless the operator of the process opens it."""
    if trusted is None:
        trusted = os.getenv('TENSORRAMP_TRUSTED_JOB_API') == '1'

    def only_trusted():
        if not trusted:
            raise HTTPException(403, CLOSED)

    @asynccontextmanager
    async def lifespan(app):
        oplog.configure('api')
        app.state.engine = create_engine(database_url or Settings.from_env().database_url, pool_pre_ping=True, connect_args={"connect_timeout": 3})
        yield
        app.state.engine.dispose()
    app = FastAPI(title='TensorRamp', lifespan=lifespan)

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    @app.get('/ready')
    def ready():
        try:
            with app.state.engine.connect() as connection:
                connection.execute(text('SELECT 1'))
        except SQLAlchemyError:
            log.warning('database readiness failed')
            raise HTTPException(503, 'Database unavailable')
        return {'status': 'ready'}

    data = APIRouter(dependencies=[Depends(only_trusted)])

    def serialize(job):
        return {'id': job.id, 'idempotency_key': job.idempotency_key, 'state': job.state, 'manifest': job.specification, 'created_at': job.created_at}

    @data.post('/jobs', status_code=201)
    def submit(manifest: Manifest, response: Response, idempotency_key: str = Header(default=None, min_length=1, max_length=128)):
        key = idempotency_key or str(uuid.uuid4())
        specification = manifest.model_dump(mode='json')
        digest = hashlib.sha256(json.dumps(specification, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        with Session(app.state.engine) as session:
            job = Job(id=str(uuid.uuid4()), idempotency_key=key, request_hash=digest, state='queued', specification=specification)
            try:
                session.add(job)
                # Insert the parent first: no ORM relationship links these objects.
                session.flush()
                session.add(ExperimentSpecification(id=str(uuid.uuid4()), job_id=job.id, manifest=specification))
                oplog.stage(session, 'job_submitted', job_id=job.id, outcome='queued')
                session.commit()
            except IntegrityError:
                session.rollback()
                job = session.scalar(select(Job).where(Job.idempotency_key == key))
                if job is None:
                    raise HTTPException(500, 'Unable to persist job')
                if job.request_hash != digest:
                    raise HTTPException(409, 'Idempotency key already used with different input')
                response.status_code = 200
            return serialize(job)

    @data.get('/jobs')
    def list_jobs():
        with Session(app.state.engine) as session:
            return [serialize(j) for j in session.scalars(select(Job).order_by(Job.created_at.desc()).limit(100))]

    @data.get('/jobs/{job_id}')
    def get_job(job_id: str):
        with Session(app.state.engine) as session:
            job = session.get(Job, job_id)
            if not job:
                raise HTTPException(404, 'Job not found')
            return serialize(job)

    @data.get('/jobs/{job_id}/manifest')
    def export_manifest(job_id: str):
        return get_job(job_id)['manifest']

    # Read-only: evidence is registered with the operator's import command, never over HTTP.
    def found(value):
        if value is None:
            raise HTTPException(404, 'Inference benchmark not found')
        return value

    @data.get('/inference/benchmarks')
    def list_inference_benchmarks(completeness: Optional[Literal['complete', 'partial']] = None,
                                  evidence_class: Optional[Literal['manual_gpu']] = None,
                                  limit: int = Query(default=100, ge=1, le=100)):
        with Session(app.state.engine) as session:
            return inference_registry.history(session, completeness=completeness, evidence_class=evidence_class, limit=limit)

    @data.get('/inference/benchmarks/{benchmark_id}')
    def get_inference_benchmark(benchmark_id: str):
        with Session(app.state.engine) as session:
            return found(inference_registry.detail(session, benchmark_id))

    @data.get('/inference/benchmarks/{benchmark_id}/cells')
    def get_inference_cells(benchmark_id: str, server: Optional[Literal['lora', 'base']] = None,
                            target: Optional[Literal['base', 'adapter']] = None,
                            concurrency: Optional[int] = Query(default=None, ge=1, le=1024)):
        with Session(app.state.engine) as session:
            found(inference_registry.detail(session, benchmark_id))
            return inference_registry.cells(session, benchmark_id, server=server, target=target, concurrency=concurrency)

    @data.get('/inference/benchmarks/{benchmark_id}/comparison')
    def compare_inference_targets(benchmark_id: str):
        with Session(app.state.engine) as session:
            try:
                return found(inference_registry.comparison(session, benchmark_id))
            except ValueError as exc:
                raise HTTPException(409, str(exc))

    @data.get('/inference/benchmarks/{benchmark_id}/artifacts')
    def get_inference_artifacts(benchmark_id: str):
        with Session(app.state.engine) as session:
            return found(inference_registry.artifact_references(session, benchmark_id))
    app.include_router(data)
    return app

app = create_app()

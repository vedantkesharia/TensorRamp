import hashlib
import json
import logging
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException, Response
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from .config import Settings
from .domain import Manifest
from .models import Job, ExperimentSpecification

log = logging.getLogger('tensorramp')

def create_app(database_url=None):
    @asynccontextmanager
    async def lifespan(app):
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

    def serialize(job):
        return {'id': job.id, 'idempotency_key': job.idempotency_key, 'state': job.state, 'manifest': job.specification, 'created_at': job.created_at}

    @app.post('/jobs', status_code=201)
    def submit(manifest: Manifest, response: Response, idempotency_key: str = Header(default=None, min_length=1, max_length=128)):
        key = idempotency_key or str(uuid.uuid4())
        data = manifest.model_dump(mode='json')
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        with Session(app.state.engine) as session:
            job = Job(id=str(uuid.uuid4()), idempotency_key=key, request_hash=digest, state='queued', specification=data)
            try:
                session.add(job)
                # Insert the parent first: no ORM relationship links these objects.
                session.flush()
                session.add(ExperimentSpecification(id=str(uuid.uuid4()), job_id=job.id, manifest=data))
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

    @app.get('/jobs')
    def list_jobs():
        with Session(app.state.engine) as session:
            return [serialize(j) for j in session.scalars(select(Job).order_by(Job.created_at.desc()).limit(100))]

    @app.get('/jobs/{job_id}')
    def get_job(job_id: str):
        with Session(app.state.engine) as session:
            job = session.get(Job, job_id)
            if not job:
                raise HTTPException(404, 'Job not found')
            return serialize(job)

    @app.get('/jobs/{job_id}/manifest')
    def export_manifest(job_id: str):
        return get_job(job_id)['manifest']
    return app

app = create_app()

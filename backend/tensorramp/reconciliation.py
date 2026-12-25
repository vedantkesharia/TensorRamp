"""Database-clock reconciliation for local execution leases."""
import math
import logging

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, TimeoutError as SQLTimeoutError
from sqlalchemy.orm import Session

from .leases import reconcile_expired
from .models import Job

logger = logging.getLogger(__name__)


def reconcile_once(engine, *, batch_size=100, job_id=None):
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Invalid reconciliation batch size")
    with Session(engine) as session:
        query = select(Job.id).where(Job.state == "running", Job.lease_expires_at <= func.clock_timestamp())
        if job_id is not None:
            query = query.where(Job.id == job_id)
        job_ids = list(session.scalars(query.order_by(Job.lease_expires_at, Job.id).limit(batch_size)))
    outcomes = {}
    for job_id in job_ids:
        with Session(engine) as session, session.begin():
            state = reconcile_expired(session, job_id)
            if state is not None:
                outcomes[job_id] = state
    return outcomes


def run_reconciler(engine, stop_event, *, interval_seconds=1.0, batch_size=100, job_id=None,
                   max_consecutive_errors=3, on_event=None):
    if (isinstance(interval_seconds, bool) or not isinstance(interval_seconds, (int, float))
            or not math.isfinite(interval_seconds) or not 0 < interval_seconds <= 60):
        raise ValueError("Invalid reconciliation interval")
    if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 10:
        raise ValueError("Invalid reconciliation retry limit")

    def emit(kind, **fields):
        if on_event:
            on_event({"type": kind, **fields})
        elif kind in ("reconciler_error", "reconciler_fatal"):
            logger.error("%s %s", kind, fields)

    emit("reconciler_started", job_id=job_id)
    errors = 0
    try:
        while not stop_event.is_set():
            try:
                outcomes = reconcile_once(engine, batch_size=batch_size, job_id=job_id)
            except (OperationalError, SQLTimeoutError) as error:
                errors += 1
                emit("reconciler_error", error_type=type(error).__name__, consecutive_errors=errors)
                if errors >= max_consecutive_errors:
                    raise
                stop_event.wait(min(60.0, interval_seconds * (2 ** (errors - 1))))
                continue
            except Exception as error:
                emit("reconciler_fatal", error_type=type(error).__name__)
                raise
            errors = 0
            for recovered_job_id, state in outcomes.items():
                emit("attempt_reconciled", job_id=recovered_job_id, state=state)
            stop_event.wait(interval_seconds)
    finally:
        emit("reconciler_stopped", job_id=job_id)

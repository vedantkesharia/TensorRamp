"""Structured JSON operational logs, one object per line.

`stage` ties a record to a database transaction: it is written only after that transaction commits and is dropped if it
rolls back, so `"durability": "committed"` never describes a change that did not happen. `observed` writes immediately
and claims only that this process saw something.

Only the fields listed here can be written, and each value must match its field's format. Anything else is dropped, so a
caller cannot leak a path, a URL or a credential by passing it along. Logging never raises into the caller.
"""
import json
import logging
import math
import os
import re
import sys
from datetime import datetime, timezone

from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session

LOGGER = logging.getLogger("tensorramp.events")
LOGGER.addHandler(logging.NullHandler())
LOGGER.propagate = False
_PENDING = "tensorramp.oplog"
_component = "library"

IDENTIFIERS = ("job_id", "attempt_id", "worker_id", "dispatch_id", "reservation_id", "launch_id", "request_id",
               "requester_job_id", "checkpoint_id", "result_id", "outbox_id", "correlation_id")
NAMES = ("outcome", "reason", "error_class", "result_kind")
INTEGERS = ("fencing_epoch", "dispatch_epoch", "step", "restore_step", "delivery_attempt")
SECONDS = ("duration_seconds", "queue_wait_seconds", "reserved_seconds", "restore_seconds", "publication_seconds")
FIELDS = IDENTIFIERS + NAMES + INTEGERS + SECONDS
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")  # too short for a worker secret or a hash

OUTCOMES = {
    "job_enrolled": "accepted", "resource_admitted": "admitted", "admission_rejected": "rejected",
    "attempt_claimed": "running", "attempt_completed": "succeeded", "attempt_expired": "expired", "attempt_failed": "failed",
    "attempt_cancelled": "cancelled", "resource_released": "released", "reclaim_required": "reclaiming",
    "container_removed": "termination_confirmed", "resource_quarantined": "quarantined",
    "preemption_requested": "requested", "preemption_checkpoint_accepted": "stopping",
    "preemption_termination_confirmed": "termination_confirmed", "preemption_completed": "completed",
    "preemption_aborted": "aborted", "job_reassigned": "accepted", "job_cancelled": "cancelled",
}
WARNINGS = frozenset({"attempt_expired", "attempt_failed", "worker_authentication_failed", "resource_quarantined", "preemption_aborted", "job_failed",
                      "worker_failed", "worker_outdated", "outbox_delivery_failed"})


class _StderrHandler(logging.Handler):
    def emit(self, record):
        try:
            sys.stderr.write(record.getMessage() + "\n")
            sys.stderr.flush()
        except Exception:
            pass  # a full disk or closed stream must not affect the control plane


def configure(component):
    """Write this process's records to standard error. TENSORRAMP_LOG_LEVEL is DEBUG, INFO, WARNING, ERROR or OFF."""
    global _component
    _component = component
    level = os.environ.get("TENSORRAMP_LOG_LEVEL", "INFO").upper()
    LOGGER.setLevel({"OFF": logging.CRITICAL + 1}.get(level, getattr(logging, level, logging.INFO)))
    if not any(isinstance(handler, _StderrHandler) for handler in LOGGER.handlers):
        LOGGER.addHandler(_StderrHandler())


def _clean(name, value):
    if name in IDENTIFIERS:
        return value if isinstance(value, str) and _UUID.fullmatch(value) else None
    if name in NAMES:
        return value if isinstance(value, str) and _NAME.fullmatch(value) else None
    if name in INTEGERS:
        return value if type(value) is int else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(value, 6)


def _record(event, durability, level, fields):
    record = {"severity": logging.getLevelName(level), "component": _component, "event": event,
              "durability": durability}
    fields.setdefault("outcome", OUTCOMES.get(event))
    fields.setdefault("fencing_epoch", fields.get("fencing_token"))
    fields.setdefault("correlation_id", fields.get("job_id") or fields.get("result_id"))
    for name in FIELDS:
        value = _clean(name, fields.get(name))
        if value is not None:
            record[name] = value
    return level, record


def _write(level, record):
    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    LOGGER.log(level, "%s", json.dumps({"timestamp": stamp, **record}, separators=(",", ":"), allow_nan=False))


def _level(event, level):
    return level or (logging.WARNING if event in WARNINGS else logging.INFO)


def stage(session, event, *, level=None, **fields):
    """Write the record if, and only if, the session's current transaction commits."""
    level = _level(event, level)
    if LOGGER.isEnabledFor(level):
        session.info.setdefault(_PENDING, []).append(_record(event, "committed", level, fields))


def observed(event, *, level=None, **fields):
    """Write now. Says nothing about whether the database changed."""
    level = _level(event, level)
    try:
        if LOGGER.isEnabledFor(level):
            _write(*_record(event, "observed", level, fields))
    except Exception:
        pass


@sa_event.listens_for(Session, "after_commit")
def _committed(session):
    if session.in_nested_transaction():
        return  # a released savepoint is not durable yet
    for item in session.info.pop(_PENDING, ()):
        try:
            _write(*item)
        except Exception:
            pass


@sa_event.listens_for(Session, "after_soft_rollback")
def _rolled_back(session, _previous):
    # Also after a savepoint rollback: a missing line is acceptable, a false one is not.
    session.info.pop(_PENDING, None)

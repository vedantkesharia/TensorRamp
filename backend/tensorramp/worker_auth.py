"""Trusted-operator enrollment and credentials; not scheduler authorization."""
import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import defer

from .models import WorkerAgent, WorkerCredential

MAX_TTL_SECONDS = 86400
_TOKEN = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.([A-Za-z0-9_-]{43})$")


def _new_secret():
    return secrets.token_urlsafe(32)


def _hash(secret):
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def _validate_ttl(ttl_seconds):
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("Invalid credential lifetime")


def enroll(session, ttl_seconds):
    """Create a new identity and return its credential only to the operator."""
    _validate_ttl(ttl_seconds)
    worker = WorkerAgent(id=str(uuid4()))
    session.add(worker)
    session.flush()
    return worker.id, rotate(session, worker.id, ttl_seconds)


def rotate(session, worker_id, ttl_seconds):
    """Atomically replace the previous credential; caller must commit before use."""
    _validate_ttl(ttl_seconds)
    worker_id = str(UUID(worker_id))
    worker = session.get(WorkerAgent, worker_id, with_for_update=True, populate_existing=True)
    if worker is None:
        raise ValueError("Worker not enrolled")
    row = session.get(WorkerCredential, worker_id, with_for_update=True, populate_existing=True)
    now = session.scalar(select(func.clock_timestamp()))
    secret = _new_secret()
    if row is None:
        row = WorkerCredential(worker_id=worker_id)
        session.add(row)
    row.secret_hash = _hash(secret)
    row.expires_at = now + timedelta(seconds=ttl_seconds)
    row.revoked_at = None
    session.flush()
    return f"{worker_id}.{secret}"


def revoke(session, worker_id):
    worker_id = str(UUID(worker_id))
    worker = session.get(WorkerAgent, worker_id, with_for_update=True, populate_existing=True)
    if worker is None:
        raise ValueError("Worker not enrolled")
    row = session.get(WorkerCredential, worker_id, with_for_update=True, populate_existing=True, options=[defer(WorkerCredential.secret_hash)])
    if row is None:
        raise ValueError("Credential not found")
    if row.revoked_at is None:
        row.revoked_at = session.scalar(select(func.clock_timestamp()))
    session.flush()


def verify(session, authorization, certificate=None, *, confirmed=True):
    """Return (agent, None) or (None, reason). Locks the identity until the caller's transaction ends.

    certificate is the DER client certificate that the TLS transport verified, or None on the loopback API. An agent
    that has a certificate identity is refused without it, so its credential alone is useless.
    """
    if not isinstance(authorization, str) or len(authorization) > 128 or not authorization.startswith("Bearer "):
        return None, "credential_missing"
    match = _TOKEN.fullmatch(authorization[7:])
    if match is None:
        return None, "credential_invalid"
    worker_id, secret = match.groups()
    worker = session.get(WorkerAgent, worker_id, with_for_update=True, populate_existing=True)
    if worker is None:
        return None, "credential_invalid"
    credential = session.get(WorkerCredential, worker_id, with_for_update=True, populate_existing=True)
    if credential is None or not hmac.compare_digest(credential.secret_hash, _hash(secret)):
        return None, "credential_invalid"
    if credential.revoked_at is not None:
        return None, "credential_revoked"
    if credential.expires_at <= session.scalar(select(func.clock_timestamp())):
        return None, "credential_expired"
    from .worker_identity import problem
    reason = problem(session, worker_id, certificate, confirmed=confirmed)
    return (None, reason) if reason else (worker, None)


def authenticate(session, authorization, certificate=None):
    """Authenticate and lock the identity until the caller's transaction ends."""
    return verify(session, authorization, certificate)[0]

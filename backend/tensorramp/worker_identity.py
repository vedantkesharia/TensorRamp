"""Invitation, certificate and revocation lifecycle of remote worker identities.

The certificate says which machine is connected. The scoped credential says that it may act. Both are checked against
the database on every request, so a revocation also ends connections that are already open.
"""
import hashlib
import hmac
import re
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import defer

from . import pki, worker_auth
from .models import WorkerAgent, WorkerCertificate, WorkerCredential, WorkerIdentity

MAX_INVITATION_SECONDS = 3600
CERTIFICATE_SECONDS = 86400
CREDENTIAL_SECONDS = 86400
_HASH = re.compile(r"[0-9a-f]{64}")


def _now(session):
    return session.scalar(select(func.clock_timestamp()))


def _invitation(ttl_seconds, agent_id):
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_INVITATION_SECONDS:
        raise ValueError("Invalid invitation lifetime")
    secret = worker_auth._new_secret()
    return worker_auth._hash(secret), f"{agent_id}.{secret}"


def invite(session, ttl_seconds=900):
    """Operator only. Returns the agent and a one-time token; only its hash is stored."""
    agent_id = str(uuid4())
    digest, token = _invitation(ttl_seconds, agent_id)
    session.add(WorkerAgent(id=agent_id))
    session.flush()
    session.add(WorkerIdentity(agent_id=agent_id, generation=1, invitation_hash=digest,
                               invitation_expires_at=_now(session) + timedelta(seconds=ttl_seconds)))
    session.flush()
    return agent_id, token


def invite_again(session, agent_id, ttl_seconds=900):
    """Operator only. Starts a new generation; everything issued to the previous one stops working now."""
    agent_id = str(UUID(agent_id))
    digest, token = _invitation(ttl_seconds, agent_id)
    identity = revoke(session, agent_id)
    identity.generation += 1
    identity.invitation_hash = digest
    identity.invitation_expires_at = _now(session) + timedelta(seconds=ttl_seconds)
    identity.invitation_used_at = identity.confirmed_at = identity.revoked_at = None
    session.flush()
    return token


def _locked(session, agent_id):
    # Same order as authentication: agent first, then its dependent rows.
    if session.get(WorkerAgent, agent_id, with_for_update=True, populate_existing=True) is None:
        return None
    # The hash of the invitation is loaded only where it is compared: the console may revoke a worker but not read it.
    return session.get(WorkerIdentity, agent_id, with_for_update=True, populate_existing=True, options=[defer(WorkerIdentity.invitation_hash)])


def _revoke_certificates(session, agent_id, *, keep=()):
    now = _now(session)
    for row in session.scalars(select(WorkerCertificate).where(
            WorkerCertificate.agent_id == agent_id, WorkerCertificate.revoked_at.is_(None),
            WorkerCertificate.fingerprint.not_in(keep)).with_for_update()):
        row.revoked_at = now
    session.flush()


def revoke(session, agent_id):
    """Operator only. Ends the identity, all its certificates and its credential in one transaction."""
    agent_id = str(UUID(agent_id))
    identity = _locked(session, agent_id)
    if identity is None:
        raise ValueError("Unknown remote worker")
    identity.revoked_at = identity.revoked_at or _now(session)
    _revoke_certificates(session, agent_id)
    if session.scalar(select(WorkerCredential.worker_id).where(WorkerCredential.worker_id == agent_id)) is not None:
        worker_auth.revoke(session, agent_id)
    session.flush()
    return identity


def _issue(session, identity, csr, authority, lifetime):
    certificate = authority.issue_worker(csr, identity.agent_id, identity.generation, lifetime)
    row = WorkerCertificate(
        fingerprint=pki.fingerprint(certificate.public_bytes(pki.serialization.Encoding.DER)),
        agent_id=identity.agent_id, generation=identity.generation, serial=format(certificate.serial_number, "x"),
        public_key_sha256=pki.public_key_sha256(certificate.public_key()), certificate=pki.pem(certificate),
        not_after=certificate.not_valid_after_utc)
    session.add(row)
    session.flush()
    return row.certificate


def _set_credential(session, agent_id, secret_hash, ttl_seconds):
    """The worker creates its own secret and sends only the hash, so a lost response cannot lock it out."""
    if not isinstance(secret_hash, str) or not _HASH.fullmatch(secret_hash):
        raise ValueError("Invalid credential hash")
    worker_auth._validate_ttl(ttl_seconds)
    row = session.get(WorkerCredential, agent_id, with_for_update=True, populate_existing=True)
    if row is None:
        row = WorkerCredential(worker_id=agent_id)
        session.add(row)
    row.secret_hash = secret_hash
    row.expires_at = _now(session) + timedelta(seconds=ttl_seconds)
    row.revoked_at = None
    session.flush()


def enroll(session, token, csr, secret_hash, authority, *, certificate_seconds=CERTIFICATE_SECONDS,
           credential_seconds=CREDENTIAL_SECONDS):
    """Exchange an unused invitation for a certificate.

    A repeated request with the same key and secret gets the same certificate, because the first answer may have been
    lost. Any other second use is refused. Returns (agent_id, certificate) or None; the caller must not say why.
    """
    match = worker_auth._TOKEN.fullmatch(token) if isinstance(token, str) and len(token) <= 128 else None
    if match is None:
        return None
    agent_id, secret = match.groups()
    identity = _locked(session, agent_id)
    if (identity is None or identity.revoked_at is not None or identity.confirmed_at is not None
            or identity.invitation_expires_at <= _now(session)
            or not hmac.compare_digest(identity.invitation_hash, worker_auth._hash(secret))):
        return None
    if identity.invitation_used_at is not None:
        key = pki.public_key_sha256(pki.request_key(csr))
        row = session.scalar(select(WorkerCertificate).where(
            WorkerCertificate.agent_id == agent_id, WorkerCertificate.generation == identity.generation,
            WorkerCertificate.public_key_sha256 == key, WorkerCertificate.revoked_at.is_(None)))
        credential = session.get(WorkerCredential, agent_id)
        if row is None or credential is None or credential.secret_hash != secret_hash:
            return None
        return agent_id, row.certificate
    certificate = _issue(session, identity, csr, authority, certificate_seconds)
    _set_credential(session, agent_id, secret_hash, credential_seconds)
    identity.invitation_used_at = _now(session)
    session.flush()
    return agent_id, certificate


def rotate_certificate(session, agent_id, presented, csr, authority, *, certificate_seconds=CERTIFICATE_SECONDS):
    """Issue a successor. The presented certificate keeps working until the successor is confirmed."""
    identity = _locked(session, agent_id)
    key = pki.public_key_sha256(pki.request_key(csr))
    current = pki.fingerprint(presented)
    for row in session.scalars(select(WorkerCertificate).where(
            WorkerCertificate.agent_id == agent_id, WorkerCertificate.public_key_sha256 == key)):
        if row.revoked_at is None and row.fingerprint != current and row.generation == identity.generation:
            return row.certificate  # a repeated request
        raise ValueError("A new certificate requires a new key")
    _revoke_certificates(session, agent_id, keep=(current,))  # at most two are ever valid
    return _issue(session, identity, csr, authority, certificate_seconds)


def rotate_credential(session, agent_id, secret_hash, ttl_seconds=CREDENTIAL_SECONDS):
    _set_credential(session, agent_id, secret_hash, ttl_seconds)


def confirm(session, agent_id, presented):
    """First authenticated use of a certificate: it becomes the only valid one."""
    identity = _locked(session, agent_id)
    identity.confirmed_at = identity.confirmed_at or _now(session)
    _revoke_certificates(session, agent_id, keep=(pki.fingerprint(presented),))


def problem(session, agent_id, presented, *, confirmed=True):
    """Why this certificate does not prove this agent, or None. Called with the agent row locked."""
    identity = session.get(WorkerIdentity, agent_id, with_for_update=True, populate_existing=True)
    if identity is None:
        return None if presented is None else "certificate_unknown"
    if presented is None:
        return "certificate_required"
    if identity.revoked_at is not None:
        return "identity_revoked"
    row = session.get(WorkerCertificate, hashlib.sha256(presented).hexdigest(), populate_existing=True)
    if row is None:
        return "certificate_unknown"
    if row.agent_id != agent_id:
        return "certificate_mismatch"
    if row.revoked_at is not None or row.generation != identity.generation:
        return "certificate_revoked"
    if row.not_after <= _now(session):
        return "certificate_expired"
    if confirmed and identity.confirmed_at is None:
        return "identity_unconfirmed"
    return None

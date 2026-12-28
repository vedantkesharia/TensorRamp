"""Accounts and sessions of the console: people, never workers. Worker certificates and credentials are a separate system.

Two halves with a session in between. `login` proves who somebody is, today with a password. Everything after it knows only the
session, so another proof, such as OpenID Connect, can end in `open_session` without touching the rest.

Functions take an ORM session inside a transaction of the caller. Times are the database's.
"""
import base64
import hashlib
import hmac
import re
import secrets
import threading
from collections import namedtuple
from datetime import timedelta
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .models import (ConsoleAccount, ConsoleAccountTenant, ConsoleAuditEvent, ConsoleLoginLimit, ConsoleSession, TenantQuota)

ROLES = ("viewer", "operator", "administrator")  # each includes the rights of those before it
IDLE = timedelta(minutes=30)
LIFETIME = timedelta(hours=12)
ACTIVE_STEP = timedelta(seconds=30)    # how precisely activity is stored
FREE_FAILURES = 5
FIRST_BLOCK = 30                       # seconds; doubles with every further failure
LONGEST_BLOCK = 900
WINDOW = timedelta(minutes=30)
MIN_PASSWORD, MAX_PASSWORD = 12, 128
USERNAME = re.compile(r"[a-z][a-z0-9._-]{2,63}")
ARGON2 = dict(length=32, iterations=3, lanes=1, memory_cost=64 * 1024)  # 64 MiB; stronger than RFC 9106's minimum for one lane
_hashing = threading.BoundedSemaphore(2)  # each hash takes 64 MiB, so logins cannot exhaust the memory

Identity = namedtuple("Identity", "account_id username role tenants session_id must_change_password")


class Refused(Exception):
    """An answer for the caller. `message` is safe to show."""

    def __init__(self, status, code, message, *, retry_after=None):
        super().__init__(code)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


def now(session):
    return session.scalar(select(func.clock_timestamp()))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


# Passwords ------------------------------------------------------------------------------------------------------------

def hash_password(password):
    with _hashing:
        return Argon2id(salt=secrets.token_bytes(16), **ARGON2).derive_phc_encoded(password.encode())


def verify_password(password, encoded):
    with _hashing:
        try:
            Argon2id.verify_phc_encoded(password.encode(), encoded)
            return True
        except InvalidKey:
            return False


_nobody = None


def _decoy():
    """The hash checked for a name that does not exist, so that the answer takes as long as for one that does."""
    global _nobody
    if _nobody is None:
        _nobody = hash_password(secrets.token_urlsafe(32))
    return _nobody


def check_password_rules(password, username):
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise Refused(422, "weak_password", f"A password needs {MIN_PASSWORD} to {MAX_PASSWORD} characters")
    if username in password.lower() or len(set(password.lower())) < 6 or "password" in password.lower() or "tensorramp" in password.lower():
        raise Refused(422, "weak_password", "This password is too easy to guess")


def temporary_password():
    return base64.b32encode(secrets.token_bytes(15)).decode().lower()  # 120 bits, without characters that look alike


# Audit ----------------------------------------------------------------------------------------------------------------

def audit(session, account_id, action, outcome="done", *, reason=None, target=None, tenant=None, origin="browser"):
    session.add(ConsoleAuditEvent(account_id=account_id, action=action, outcome=outcome, reason=reason, target_id=target,
                                  tenant_id=tenant, origin=origin))


def refuse(engine, account_id, action, reason, *, target=None, tenant=None):
    """Record a refusal in its own transaction, because the one that was refused rolls back."""
    with Session(engine) as session, session.begin():
        audit(session, account_id, action, "refused", reason=reason, target=target, tenant=tenant)


# Sessions -------------------------------------------------------------------------------------------------------------

def open_session(session, account):
    """The value for the cookie. Always new, so a value planted before the login never becomes a session."""
    token, moment = secrets.token_urlsafe(32), now(session)
    row = ConsoleSession(id=str(uuid4()), account_id=account.id, token_hash=digest(token), created_at=moment, last_active_at=moment,
                         expires_at=moment + LIFETIME)
    session.add(row)
    return token, row


def csrf_token(token):
    """Bound to one session. Another site can make the browser send the cookie but cannot read this."""
    return hmac.new(token.encode(), b"tensorramp-console-csrf-v1", hashlib.sha256).hexdigest()


def _valid():
    moment = func.clock_timestamp()
    return (ConsoleSession.ended_at.is_(None), ConsoleSession.expires_at > moment, ConsoleSession.last_active_at > moment - IDLE,
            ConsoleAccount.disabled_at.is_(None))


def identify(session, token, *, lock=False):
    """Who this cookie belongs to now, or None. With `lock`, a role or account cannot change until the caller's commit."""
    if not token or len(token) > 100:
        return None
    # Single columns, because the role for changes may not read password hashes.
    query = (select(ConsoleSession.id, ConsoleAccount.id, ConsoleAccount.username, ConsoleAccount.role, ConsoleAccount.must_change_password)
             .join(ConsoleAccount, ConsoleAccount.id == ConsoleSession.account_id).where(ConsoleSession.token_hash == digest(token), *_valid()))
    found = session.execute(query.with_for_update(read=True) if lock else query).first()
    if found is None:
        return None
    session_id, account_id, username, role, must_change_password = found
    tenants = tuple(session.scalars(select(ConsoleAccountTenant.tenant_id).where(ConsoleAccountTenant.account_id == account_id)
                                    .order_by(ConsoleAccountTenant.tenant_id)))
    return Identity(account_id, username, role, tenants, session_id, must_change_password)


def touch(session, session_id):
    moment = func.clock_timestamp()
    session.execute(update(ConsoleSession).where(ConsoleSession.id == session_id, ConsoleSession.ended_at.is_(None),
                                                 ConsoleSession.last_active_at < moment - ACTIVE_STEP).values(last_active_at=moment)
                    .execution_options(synchronize_session=False))


def end_sessions(session, account_id, reason, *, only=None, keep=None):
    query = update(ConsoleSession).where(ConsoleSession.account_id == account_id, ConsoleSession.ended_at.is_(None))
    if only is not None:
        query = query.where(ConsoleSession.id == only)
    if keep is not None:
        query = query.where(ConsoleSession.id != keep)
    return session.execute(query.values(ended_at=func.clock_timestamp(), end_reason=reason).execution_options(synchronize_session=False)).rowcount


def allows(identity, role):
    return ROLES.index(identity.role) >= ROLES.index(role)


# Login ----------------------------------------------------------------------------------------------------------------

def _count_attempt(engine, username):
    """Count the attempt before the password is checked, so that parallel guesses cannot pass the limit together."""
    key = digest("login:" + username)
    with Session(engine) as session, session.begin():
        moment = now(session)
        session.execute(insert(ConsoleLoginLimit).values(key=key, failures=0, window_started_at=moment).on_conflict_do_nothing())
        row = session.get(ConsoleLoginLimit, key, with_for_update=True, populate_existing=True)
        if row.blocked_until is not None and row.blocked_until > moment:
            return key, int((row.blocked_until - moment).total_seconds()) + 1, False
        if row.window_started_at < moment - WINDOW:
            row.failures = 0
        row.failures += 1
        row.window_started_at = moment
        blocks = row.failures >= FREE_FAILURES
        row.blocked_until = moment + timedelta(seconds=min(LONGEST_BLOCK, FIRST_BLOCK * 2 ** min(row.failures - FREE_FAILURES, 10))) if blocks else None
        return key, 0, blocks


def _verified(engine, username, password, action):
    """The account if name and password are right. The same answer, after the same work, for every other case."""
    username = username.strip().lower()
    key, wait, blocks = _count_attempt(engine, username)
    if wait:
        raise Refused(429, "too_many_attempts", "Too many failed attempts for this name. Try again later.", retry_after=wait)
    with Session(engine) as session:
        account = session.scalar(select(ConsoleAccount).where(ConsoleAccount.username == username)) if USERNAME.fullmatch(username) else None
        found = (account.id, account.password_hash, account.disabled_at is None) if account else None
    right = verify_password(password, found[1] if found else _decoy())
    if not (right and found and found[2]):
        reason = "blocked_after_failures" if blocks else "disabled" if right and found else "wrong_password" if found else "unknown_name"
        refuse(engine, found and found[0], action, reason)
        raise Refused(401, "login_failed", "Name or password is wrong")
    return found, key


def login(engine, username, password, *, replaces=None):
    """The cookie value and the identity. `replaces` is the cookie the browser had; that session ends."""
    if len(password) > MAX_PASSWORD:
        password = "\0"  # refused like any wrong password, without hashing a long text
    (account_id, checked, _), key = _verified(engine, username, password, "login")
    with Session(engine) as session, session.begin():
        account = session.get(ConsoleAccount, account_id, with_for_update=True)
        if account.disabled_at is not None or account.password_hash != checked:
            raise Refused(401, "login_failed", "Name or password is wrong")  # changed while the password was checked
        session.execute(delete(ConsoleLoginLimit).where(ConsoleLoginLimit.key == key))
        if replaces:
            session.execute(update(ConsoleSession).where(ConsoleSession.token_hash == digest(replaces), ConsoleSession.ended_at.is_(None))
                            .values(ended_at=func.clock_timestamp(), end_reason="replaced").execution_options(synchronize_session=False))
        token, _ = open_session(session, account)
        session.flush()
        audit(session, account.id, "login")
        return token, identify(session, token)


# Accounts -------------------------------------------------------------------------------------------------------------

def _account_lock(session):
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('tensorramp.console-accounts', 0))"))


def _tenants(session, tenants):
    wanted = set()
    for tenant in tenants:
        try:
            wanted.add(str(UUID(tenant)))
        except ValueError:
            raise Refused(422, "unknown_tenant", "Unknown tenant") from None
    if wanted - set(session.scalars(select(TenantQuota.id).where(TenantQuota.id.in_(wanted)))):
        raise Refused(422, "unknown_tenant", "Unknown tenant")
    return wanted


def _set_tenants(session, account_id, tenants):
    session.execute(delete(ConsoleAccountTenant).where(ConsoleAccountTenant.account_id == account_id))
    session.add_all(ConsoleAccountTenant(account_id=account_id, tenant_id=tenant) for tenant in sorted(_tenants(session, tenants)))


def administrators(session):
    return session.scalar(select(func.count()).select_from(ConsoleAccount).where(ConsoleAccount.role == "administrator",
                                                                                 ConsoleAccount.disabled_at.is_(None)))


def create_account(session, username, password, role, tenants=(), *, by=None, origin="browser", must_change=True):
    username = username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise Refused(422, "invalid_name", "A name has 3 to 64 characters: small letters, digits, '.', '_' and '-', starting with a letter")
    if role not in ROLES:
        raise Refused(422, "invalid_role", "Unknown role")
    check_password_rules(password, username)
    _account_lock(session)
    if session.scalar(select(ConsoleAccount.id).where(ConsoleAccount.username == username)):
        raise Refused(409, "name_taken", "This name is already used")
    account = ConsoleAccount(id=str(uuid4()), username=username, password_hash=hash_password(password), role=role,
                             must_change_password=must_change, password_changed_at=now(session))
    session.add(account)
    session.flush()
    _set_tenants(session, account.id, tenants)
    audit(session, by, "account_created", target=account.id, origin=origin)
    return account


def _existing(session, account_id):
    _account_lock(session)
    account = session.get(ConsoleAccount, account_id, with_for_update=True, populate_existing=True)
    if account is None:
        raise Refused(404, "not_found", "Account not found")
    return account


def change_account(session, account_id, *, role=None, tenants=None, disabled=None, expected_tenants=None, by=None, origin="browser"):
    account = _existing(session, account_id)
    if tenants is not None and expected_tenants is not None:
        current = set(session.scalars(select(ConsoleAccountTenant.tenant_id).where(ConsoleAccountTenant.account_id == account_id)))
        if current != set(expected_tenants):
            raise Refused(409, "changed_meanwhile", "Somebody changed the tenants of this account. Look at the new state and try again.")
    if account.id == by and (role not in (None, account.role) or disabled):
        raise Refused(409, "own_account", "You cannot take away your own access. Another administrator can.")
    if role is not None and role != account.role:
        if role not in ROLES:
            raise Refused(422, "invalid_role", "Unknown role")
        account.role = role
        audit(session, by, "account_role_changed", target=account.id, reason=role, origin=origin)
    if tenants is not None:
        _set_tenants(session, account.id, tenants)
        audit(session, by, "account_tenants_changed", target=account.id, origin=origin)
    if disabled is not None and disabled != (account.disabled_at is not None):
        account.disabled_at = now(session) if disabled else None
        if disabled:
            end_sessions(session, account.id, "account_disabled")
        audit(session, by, "account_disabled" if disabled else "account_enabled", target=account.id, origin=origin)
    session.flush()
    if not administrators(session):
        raise Refused(409, "last_administrator", "At least one active administrator must remain")
    return account


def reset_password(session, account_id, password, *, by=None, origin="browser"):
    account = _existing(session, account_id)
    if account.id == by:
        raise Refused(409, "own_account", "Change your own password on your account page")
    check_password_rules(password, account.username)
    account.password_hash, account.must_change_password, account.password_changed_at = hash_password(password), True, now(session)
    end_sessions(session, account.id, "password_reset")
    session.execute(delete(ConsoleLoginLimit).where(ConsoleLoginLimit.key == digest("login:" + account.username)))
    audit(session, by, "password_reset", target=account.id, origin=origin)
    return account


def change_password(engine, identity, current, new):
    """Ends every session, including this one, and returns a new one."""
    (_, checked, _), key = _verified(engine, identity.username, current[:MAX_PASSWORD + 1], "password_change")
    check_password_rules(new, identity.username)
    if new == current:
        raise Refused(422, "weak_password", "The new password must differ from the current one")
    encoded = hash_password(new)
    with Session(engine) as session, session.begin():
        account = session.get(ConsoleAccount, identity.account_id, with_for_update=True)
        if account.disabled_at is not None or account.password_hash != checked:
            raise Refused(409, "changed_meanwhile", "The account was changed at the same moment. Sign in again.")
        account.password_hash, account.must_change_password, account.password_changed_at = encoded, False, now(session)
        session.execute(delete(ConsoleLoginLimit).where(ConsoleLoginLimit.key == key))
        end_sessions(session, account.id, "password_changed")
        token, _ = open_session(session, account)
        session.flush()
        audit(session, account.id, "password_changed", target=account.id)
        return token, identify(session, token)

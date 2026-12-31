"""API of the operations console. A separate process from the job API, bound to this machine.

Every route needs a session, except the health check, the login and the question who is signed in. `authorize` runs before every
route and refuses what it does not know. Reading uses its own engine, whose transactions PostgreSQL keeps read-only, and shows an
account only its tenants. Changes go through `console_auth`, `console_commands` and `console_management`, in transactions that check the
account again. Reading, signing in and changing can each have an own database role, see `database_roles`.
"""
import argparse
import hmac
import json
import logging
import os
import re
import time
import threading
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path
from typing import List, Literal, Optional
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from fastapi import Depends, FastAPI, Header, HTTPException, Path as PathParameter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import DBAPIError, DataError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (console_auth as auth, console_commands as commands, console_management as management, console_queries as q, console_readiness,
               console_schemas as s, console_tls, database_roles, inference_registry, oplog)
from .config import Settings
from .models import ConsoleAccount

VERSION = "1"
MAX_PAGE = 100
STATEMENT_MS = 5000
PROBE_SECONDS = 1.5
PROBE_CACHE_SECONDS = 5
MAX_PROBE_BYTES = 2_000_000
CATALOGUE = Path(__file__).with_name("evidence_catalogue.json")
DASHBOARDS = Path(__file__).resolve().parents[2] / "observability/grafana/dashboards"
ENVIRONMENTS = {
    "development": "Development registry on this machine. It holds manual experiments and no continuous workload.",
    "acceptance": "Isolated trial installation on this machine. It is removed after the acceptance run.",
    "demo": "Demonstration platform, apart from daily use. Managed jobs here are real and use the CPU; the Kaggle results were made by hand.",
    "restored": "Restored from a backup, next to the original platform. Its data ends at the time of the backup.",
    "kubernetes": "Control plane in a Kubernetes cluster.",
    "test-fixtures": "Test database. Its jobs, workers and tenants were created by automated tests. Nothing here is a real workload.",
}
SERVICES = {"prometheus": "http://127.0.0.1:9090", "grafana": "http://127.0.0.1:3000", "mlflow": "http://127.0.0.1:5105"}

log = logging.getLogger("tensorramp.console")
UUID = r"^[0-9a-fA-F-]{36}$"
Limit = Query(default=25, ge=1, le=MAX_PAGE)
Cursor = Query(default=None, max_length=300)
JobId = PathParameter(pattern=UUID)
RequestKey = Header(alias="idempotency-key", pattern=r"^[A-Za-z0-9-]{16,64}$")

MAX_BODY = 32 * 1024
CHANGES_PER_MINUTE = 60   # per account
LOGINS_PER_MINUTE = 30    # for the whole console; the limit per name is stored in the database
OPEN = {("GET", "/health"), ("GET", "/metrics"), ("GET", "/v1/session"), ("POST", "/v1/session/login")}
WITH_OLD_PASSWORD = {"/v1/session", "/v1/session/logout", "/v1/session/password"}
# The role a route needs. What is missing here: a GET needs "viewer", every other method needs "administrator".
NEEDS = {("GET", "/v1/accounts"): "administrator", ("GET", "/v1/audit"): "administrator", ("GET", "/v1/submission"): "operator",
         ("GET", "/v1/management"): "administrator", ("GET", "/v1/readiness"): "administrator",
         ("POST", "/v1/session/logout"): "viewer", ("POST", "/v1/session/password"): "viewer", ("POST", "/v1/jobs"): "operator",
         ("POST", "/v1/jobs/preview"): "operator", ("POST", "/v1/jobs/{job_id}/cancel"): "operator", ("POST", "/v1/jobs/{job_id}/retry"): "operator"}
# Its own small set of metrics: name: (type, help, {label: allowed values}). Everything else comes from the exporter.
METRICS = {
    "tensorramp_console_database_up": ("gauge", "Whether this database connection of the console works.", {"connection": ("read", "accounts", "changes")}),
    "tensorramp_console_service_up": ("gauge", "Whether the console reached this local service.", {"service": ("prometheus", "grafana", "mlflow")}),
    "tensorramp_console_responses_total": ("counter", "Answers since the console started, by class.", {"result": ("ok", "signed_out", "refused", "invalid", "limited", "failed")}),
}
_current = ContextVar("tensorramp_console_request")  # {"identity": ..., "token": ...}, filled by authorize


class Boundary:
    """Gives every request its own place for the identity, and refuses large bodies before anything reads them."""

    def __init__(self, app, answers):
        self.app, self.answers = app, answers

    def counted(self, send):
        async def forward(message):
            if message["type"] == "http.response.start":
                status = message["status"]
                self.answers["ok" if status < 400 else "failed" if status >= 500 else {401: "signed_out", 403: "refused", 429: "limited"}.get(status, "invalid")] += 1
            await send(message)
        return forward

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers, send = dict(scope["headers"]), self.counted(send)
        if scope["method"] not in ("GET", "HEAD"):
            length = headers.get(b"content-length", b"")
            if b"transfer-encoding" in headers or not length.isdigit():
                return await failure(411, "length_required", "The request must state its length")(scope, receive, send)
            if int(length) > MAX_BODY:
                return await failure(413, "too_large", "The request is too large")(scope, receive, send)
        mark = _current.set({})
        try:
            await self.app(scope, receive, send)
        finally:
            _current.reset(mark)


class Rate:
    """At most `limit` calls per minute and key. In memory, because there is one console process."""

    def __init__(self, limit):
        self.limit, self.calls, self.lock = limit, defaultdict(deque), threading.Lock()

    def allows(self, key):
        moment = time.monotonic()
        with self.lock:
            calls = self.calls[key]
            while calls and calls[0] < moment - 60:
                calls.popleft()
            if len(calls) >= self.limit:
                return False
            calls.append(moment)
            return True


def failure(status, code, message, headers=None):
    return JSONResponse({"code": code, "message": message}, status_code=status, headers={"cache-control": "no-store", **(headers or {})})


def web_origin(value):
    """The one address the frontend is opened with. Without TLS only this machine; with TLS also a name or a private address."""
    parts = urlsplit(value)
    local = parts.hostname in ("127.0.0.1", "localhost")
    if (parts.scheme not in ("http", "https") or parts.hostname is None or value != f"{parts.scheme}://{parts.netloc}" or "@" in parts.netloc or value != value.lower()
            or parts.scheme == "http" and (not local or parts.port is None)):
        raise ValueError("The console origin must look like http://127.0.0.1:3100 or https://NAME:PORT")
    if not local:
        console_tls.host_name(parts.hostname)
    return parts


def local_url(name):
    """The address of a local service. Another host is refused, so this API can never be pointed at a third party."""
    url = os.getenv(f"TENSORRAMP_CONSOLE_{name.upper()}_URL", SERVICES[name]).rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.username or parts.path or parts.query or parts.hostname is None or not (
            parts.hostname == "localhost" or re.fullmatch(r"[\d.]+", parts.hostname) and ip_address(parts.hostname).is_loopback):
        raise ValueError(f"The {name} address must be a plain loopback URL")
    return url


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = build_opener(ProxyHandler({}), _NoRedirect())


def fetch(url):
    """Status and body of a local service, or None if it does not answer."""
    try:
        with _opener.open(url, timeout=PROBE_SECONDS) as answer:
            return answer.read(MAX_PROBE_BYTES)
    except (URLError, OSError, ValueError):
        return None


def _parsed(body):
    try:
        found = json.loads(body) if body else None
        return found if isinstance(found, dict) else None
    except ValueError:
        return None


def dashboards(base):
    found = []
    for path in sorted(DASHBOARDS.glob("*.json")) if DASHBOARDS.is_dir() else []:
        data = _parsed(path.read_text())
        if data and re.fullmatch(r"[\w-]+", data.get("uid") or ""):
            found.append({"title": data.get("title") or data["uid"], "url": f"{base}/d/{data['uid']}"})
    return sorted(found, key=lambda item: item["title"])


def probe():
    urls = {name: local_url(name) for name in SERVICES}
    services = []

    def add(name, up, detail, url=None):
        services.append({"name": name, "status": "up" if up else "down", "detail": detail, "url": url if up else None})

    healthy = fetch(urls["prometheus"] + "/-/healthy") is not None
    targets = _parsed(fetch(urls["prometheus"] + "/api/v1/targets?state=active")) if healthy else None
    rules = _parsed(fetch(urls["prometheus"] + "/api/v1/rules?type=alert")) if healthy else None
    add("Prometheus", healthy, "Collects metrics and evaluates the alert rules." if healthy else "Not reachable. Metrics and alerts are unavailable.", urls["prometheus"])
    scrape = next((t for t in ((targets or {}).get("data") or {}).get("activeTargets", []) if t.get("labels", {}).get("job") == "tensorramp"), None)
    add("Metrics exporter", bool(scrape and scrape.get("health") == "up"),
        "Prometheus reads it successfully." if scrape and scrape.get("health") == "up" else
        "Unknown, because Prometheus is not reachable." if not healthy else "Prometheus cannot read it. Metrics are missing, not zero.")
    grafana = _parsed(fetch(urls["grafana"] + "/api/health"))
    up = bool(grafana and grafana.get("database") == "ok")
    add("Grafana", up, "Dashboards. Grafana asks for its own login." if up else "Not reachable. Dashboards are unavailable.", urls["grafana"])
    tracking = fetch(urls["mlflow"] + "/health") is not None
    add("MLflow", tracking, "Tracking server for registered results." if tracking else
        "Stopped. It is started only for deliveries; results stay in PostgreSQL and waiting events are kept.", urls["mlflow"])
    listed = [rule for group in ((rules or {}).get("data") or {}).get("groups", []) for rule in group.get("rules", [])]
    alerts = [{"name": rule.get("name", "unknown"), "state": alert.get("state", "unknown"), "severity": rule.get("labels", {}).get("severity"),
               "summary": q.public(alert.get("annotations", {}).get("summary")), "active_at": alert.get("activeAt")}
              for rule in listed for alert in rule.get("alerts", [])]
    return {"checked_at": datetime.now(timezone.utc), "services": services, "alerts_available": rules is not None, "alert_rules": len(listed),
            "alerts": alerts[:100], "dashboards": dashboards(urls["grafana"]) if up else []}


def create_console(database_url=None, *, environment=None, engine=None, origin=None):
    environment = environment or os.getenv("TENSORRAMP_CONSOLE_ENVIRONMENT", "development")
    if environment not in ENVIRONMENTS:
        raise ValueError(f"Unknown environment; use one of {', '.join(ENVIRONMENTS)}")

    web = web_origin(origin or os.getenv("TENSORRAMP_CONSOLE_ORIGIN", "http://127.0.0.1:3100"))
    secure = web.scheme == "https"
    origins = {web.geturl()} if secure else {f"http://{host}:{web.port}" for host in ("127.0.0.1", "localhost")}
    # Cookies ignore ports, so two consoles on one machine need different names. With HTTPS the browser itself accepts a __Host- cookie
    # only from this very host, over TLS and for the whole host, so no neighbour under the same domain can plant one.
    cookie = f"{'__Host-' if secure else ''}tensorramp_session_{web.port or 443}"
    cookie_path = "/" if secure else "/api/console"

    @asynccontextmanager
    async def lifespan(app):
        oplog.configure("console")
        def connect(purpose, name, options):
            url = database_url or os.getenv(f"TENSORRAMP_{purpose}_DATABASE_URL") or Settings.from_env().database_url
            return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_timeout=5,
                                 connect_args={"connect_timeout": 3, "application_name": name, "options": options + " -c timezone=UTC"})
        changes = "-c statement_timeout=10000 -c lock_timeout=5000"
        app.state.writer = connect("CONSOLE_CHANGES", "tensorramp-console-changes", changes)    # jobs, tenants, targets, policies
        app.state.accounts = connect("CONSOLE_AUTH", "tensorramp-console-accounts", changes)    # login, sessions, accounts, refusals
        app.state.engine = engine or connect("CONSOLE_READ", "tensorramp-console", f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_MS}")
        yield
        for item in (app.state.engine, app.state.writer, app.state.accounts):
            item.dispose()

    errors = {code: {"model": s.Error} for code in (400, 401, 403, 404, 409, 422, 429, 503)}
    logins, changes = Rate(LOGINS_PER_MINUTE), Rate(CHANGES_PER_MINUTE)

    def subject(request):
        """The one thing a route is about: a job, account, tenant, target, pool or remote worker."""
        return next((value[:36] for value in request.path_params.values()), None)

    def refuse(request, status, code, message):
        """Refuse a change and keep a record of who tried it."""
        account = _current.get()["identity"].account_id
        auth.refuse(app.state.accounts, account, re.sub(r"/\{\w+\}", "", request.scope["route"].path.removeprefix("/v1/"))[:48],
                    code, target=subject(request))
        raise auth.Refused(status, code, message)

    def authorize(request: Request):
        method, path = request.method, request.scope["route"].path
        here, token = _current.get(), request.cookies.get(cookie)
        here["token"] = token
        reads = method in ("GET", "HEAD")
        if not reads:
            if request.headers.get("origin") not in origins:
                raise auth.Refused(403, "foreign_origin", "The request does not come from the console")
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                raise auth.Refused(415, "json_only", "The request must be JSON")
        if ("GET" if reads else method, path) in OPEN:
            if not reads and not logins.allows("all"):
                raise auth.Refused(429, "too_many_attempts", "Too many logins at the moment. Try again in a minute.", retry_after=60)
            return
        with Session(app.state.accounts) as session:
            identity = auth.identify(session, token)
        if identity is None:
            raise auth.Refused(401, "signed_out", "Sign in to continue")
        here["identity"] = identity
        if request.headers.get("x-user-active") == "1":  # polling alone does not keep a session alive
            with Session(app.state.accounts) as session, session.begin():
                auth.touch(session, identity.session_id)
        if not reads:
            if not changes.allows(identity.account_id):
                raise auth.Refused(429, "too_many_changes", "Too many changes in a short time. Try again in a minute.", retry_after=60)
            if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), auth.csrf_token(token).encode()):
                refuse(request, 403, "csrf", "The request could not be confirmed. Reload the page.")
        if identity.must_change_password and path not in WITH_OLD_PASSWORD:
            raise auth.Refused(403, "password_change_required", "Choose your own password first")
        needed = NEEDS.get(("GET" if reads else method, path), "viewer" if reads else "administrator")
        if not auth.allows(identity, needed):
            if reads:
                raise auth.Refused(403, "not_allowed", f"This needs the role {needed}")
            refuse(request, 403, "not_allowed", f"This needs the role {needed}")

    @contextmanager
    def changing(role, accounts=False):
        """A transaction for one change. The session, role and tenants are read again and cannot change before the commit."""
        with Session(app.state.accounts if accounts else app.state.writer) as session, session.begin():
            if accounts and role == "administrator":
                # Before the own account is locked: two administrators who change each other would wait for one another.
                auth._account_lock(session)
            identity = auth.identify(session, _current.get()["token"], lock=True)
            if identity is None:
                raise auth.Refused(401, "signed_out", "Sign in to continue")
            if not auth.allows(identity, role):
                raise auth.Refused(403, "not_allowed", f"This needs the role {role}")
            yield session, identity

    app = FastAPI(title="TensorRamp console API", version=VERSION, lifespan=lifespan, responses=errors,
                  dependencies=[Depends(authorize)], docs_url=None, redoc_url=None, openapi_url=None,
                  description="Local. Every route needs a session. Reading and changing use separate database connections.")
    # A web page elsewhere could resolve its own name to 127.0.0.1. Requests under a foreign host name are refused.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver", "host.docker.internal"])  # the last is Prometheus
    answers = dict.fromkeys(("ok", "signed_out", "refused", "limited", "invalid", "failed"), 0)
    app.add_middleware(Boundary, answers=answers)
    cache = {"at": 0.0, "value": None}
    lock = threading.Lock()

    @app.exception_handler(auth.Refused)
    async def not_accepted(request: Request, error):
        identity = _current.get().get("identity")
        if error.status in (403, 404) and request.method == "POST" and identity and error.code not in ("csrf", "not_allowed"):
            target = subject(request)
            await run_in_threadpool(auth.refuse, app.state.accounts, identity.account_id, request.scope["route"].path.split("/")[-1][:48], error.code, target=target)
        return failure(error.status, error.code, error.message, {"retry-after": str(error.retry_after)} if error.retry_after else None)

    @app.exception_handler(StarletteHTTPException)
    async def refused(_: Request, error):
        return failure(error.status_code, {400: "bad_request", 404: "not_found", 405: "not_supported", 409: "not_comparable"}.get(error.status_code, "error"),
                       "This route does not support that method" if error.status_code == 405 else str(error.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error):
        return failure(422, "invalid_request", "; ".join(f"{'.'.join(map(str, item['loc'][1:]))}: {item['msg']}" for item in error.errors())[:500])

    @app.exception_handler(DataError)
    async def unusable(_: Request, error):  # for example a null byte, which PostgreSQL cannot store
        return failure(422, "invalid_request", "A value contains characters or numbers that cannot be used")

    @app.exception_handler(SQLAlchemyError)
    async def database(_: Request, error):
        slow = isinstance(error, DBAPIError) and getattr(error.orig, "sqlstate", None) == "57014"
        log.warning("console query failed: %s", type(error).__name__)  # never the message: it can contain the address
        return failure(503, "query_too_slow" if slow else "database_unavailable",
                       "The query took too long and was stopped" if slow else "The registry database is not reachable")

    @contextmanager
    def reading():
        identity = _current.get()["identity"]
        with app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            if identity.role != "administrator":
                q.limit_to(connection, identity.tenants)
            yield connection

    def found(value, what):
        if value is None:
            raise HTTPException(404, f"{what} not found")
        return value

    def paged(load, **options):
        with reading() as connection:
            try:
                return load(connection, **options)
            except q.BadCursor as error:
                raise HTTPException(400, str(error))

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        """For the local Prometheus. Counts and states only; the frontend does not pass this route on."""
        works = {}
        for name, item in (("read", app.state.engine), ("accounts", app.state.accounts), ("changes", app.state.writer)):
            try:
                with item.connect() as connection:
                    works[name] = connection.scalar(select(1))
            except SQLAlchemyError:
                works[name] = 0
        up = {item["name"].lower(): int(item["status"] == "up") for item in services()["services"]}
        lines = []
        for (name, (kind, text, labels)), found in zip(METRICS.items(), (works, up, answers)):
            (label, allowed), = labels.items()
            lines += [f"# HELP {name} {text}", f"# TYPE {name} {kind}", *(f'{name}{{{label}="{value}"}} {found.get(value, 0)}' for value in allowed)]
        return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    # Session
    def state(token, identity):
        with Session(app.state.engine) as session:
            accounts = session.scalar(select(func.count()).select_from(ConsoleAccount))
        return {"environment": environment, "environment_note": ENVIRONMENTS[environment], "setup_required": accounts == 0, "csrf_token": identity and auth.csrf_token(token),
                "idle_minutes": int(auth.IDLE.total_seconds() // 60), "account": identity and {
                    "id": identity.account_id, "username": identity.username, "role": identity.role, "tenants": list(identity.tenants),
                    "must_change_password": identity.must_change_password}}

    def with_cookie(response, token):
        # Never readable by scripts, never sent along by another site.
        response.set_cookie(cookie, token, max_age=int(auth.LIFETIME.total_seconds()), path=cookie_path, httponly=True, samesite="strict", secure=secure)

    @app.get("/v1/session", response_model=s.SessionState)
    def session_state(response: Response):
        response.headers["cache-control"] = "no-store"
        token = _current.get()["token"]
        with Session(app.state.accounts) as session:
            identity = auth.identify(session, token)
        return state(token, identity)

    @app.post("/v1/session/login", response_model=s.SessionState)
    def login(body: s.Login, response: Response):
        token, identity = auth.login(app.state.accounts, body.username, body.password, replaces=_current.get()["token"])
        with_cookie(response, token)
        return state(token, identity)

    @app.post("/v1/session/logout", response_model=s.SessionState)
    def logout(body: s.Logout, response: Response):
        with changing("viewer", accounts=True) as (session, identity):
            pass  # releases the shared locks before the update
        with Session(app.state.accounts) as session, session.begin():
            auth.end_sessions(session, identity.account_id, "signed_out", only=None if body.everywhere else identity.session_id)
            auth.audit(session, identity.account_id, "logout_everywhere" if body.everywhere else "logout")
        response.delete_cookie(cookie, path=cookie_path, httponly=True, samesite="strict", secure=secure)
        return state(None, None)

    @app.post("/v1/session/password", response_model=s.SessionState)
    def password(body: s.PasswordChange, response: Response):
        token, identity = auth.change_password(app.state.accounts, _current.get()["identity"], body.current, body.new)
        with_cookie(response, token)
        return state(token, identity)

    # Accounts and audit
    @app.get("/v1/accounts", response_model=s.Page[s.Account])
    def accounts(limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.account_page, limit=limit, cursor=cursor)

    @app.post("/v1/accounts", response_model=s.IssuedPassword, status_code=201)
    def new_account(body: s.NewAccount):
        issued = auth.temporary_password()
        with changing("administrator", accounts=True) as (session, identity):
            account = auth.create_account(session, body.username, issued, body.role, body.tenants, by=identity.account_id)
            return {"account_id": account.id, "username": account.username, "temporary_password": issued}

    @app.post("/v1/accounts/{account_id}", response_model=s.Changed)
    def change_account(body: s.AccountChange, account_id: str = PathParameter(pattern=UUID)):
        with changing("administrator", accounts=True) as (session, identity):
            auth.change_account(session, account_id, by=identity.account_id, **body.model_dump(exclude_none=True))
            return {"account_id": account_id}

    @app.post("/v1/accounts/{account_id}/reset-password", response_model=s.IssuedPassword)
    def reset_password(body: s.Nothing, account_id: str = PathParameter(pattern=UUID)):
        issued = auth.temporary_password()
        with changing("administrator", accounts=True) as (session, identity):
            account = auth.reset_password(session, account_id, issued, by=identity.account_id)
            return {"account_id": account.id, "username": account.username, "temporary_password": issued}

    @app.get("/v1/audit", response_model=s.Page[s.AuditEvent])
    def audit_events(outcome: Optional[Literal["done", "refused"]] = None, limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.audit_page, limit=limit, cursor=cursor, outcome=outcome)

    # System
    @app.get("/v1/system", response_model=s.System)
    def system():
        with reading() as connection:
            return {"environment": environment, "environment_note": ENVIRONMENTS[environment], "as_of": q.now(connection), "api_version": VERSION,
                    "schema_revision": q.one(connection, "SELECT version_num FROM alembic_version"),
                    "read_only": q.one(connection, "SHOW transaction_read_only") == "on", "registry": q.registry(connection)}

    @app.get("/v1/services", response_model=s.Services)
    def services():
        with lock:  # one probe for all open pages
            if cache["value"] is None or time.monotonic() - cache["at"] > PROBE_CACHE_SECONDS:
                cache.update(value=probe(), at=time.monotonic())
            return cache["value"]

    @app.get("/v1/evidence", response_model=s.EvidenceCatalogue)
    def evidence():
        return json.loads(CATALOGUE.read_text())

    @app.get("/v1/overview", response_model=s.Overview)
    def overview():
        return paged(q.overview)

    # Jobs
    @app.get("/v1/jobs", response_model=s.Page[s.JobSummary])
    def jobs(status: Optional[s.Status] = None, origin: Optional[s.Origin] = None,
             method: Optional[Literal["full", "lora", "qlora"]] = None, q_: Optional[str] = Query(default=None, alias="q", min_length=1, max_length=100),
             tenant_id: Optional[str] = Query(default=None, max_length=36), order: Literal["newest", "oldest"] = "newest",
             limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.jobs, limit=limit, cursor=cursor, status=status, origin=origin, method=method, search=q_, tenant=tenant_id,
                     oldest_first=order == "oldest")

    @app.get("/v1/submission", response_model=s.SubmissionOptions)
    def submission_options():
        with Session(app.state.engine) as session:
            return commands.options(session, _current.get()["identity"])

    @app.post("/v1/jobs/preview", response_model=s.Preview)
    def preview(body: s.JobRequest):
        with changing("operator") as (session, identity):
            ready = commands.prepare(session, identity, body)
            return {**ready, "manifest": q.public(ready["manifest"].model_dump(mode="json"))}

    @app.post("/v1/jobs", response_model=s.Submitted, status_code=201)
    def submit(body: s.JobRequest, response: Response, key: str = RequestKey):
        with changing("operator") as (session, identity):
            answer = commands.submit(session, identity, key, body)
        response.status_code = 201 if answer["created"] else 200
        return answer

    @app.get("/v1/jobs/{job_id}", response_model=s.JobDetail)
    def job(job_id: str = JobId):
        with reading() as connection:
            detail = found(q.job_detail(connection, job_id), "Job")
            detail["waiting"] = console_readiness.waiting(connection, job_id)
            with Session(connection) as session:
                return {**detail, "actions": commands.actions(session, _current.get()["identity"], job_id)}

    @app.post("/v1/jobs/{job_id}/cancel", response_model=s.Cancelled)
    def cancel(body: s.Nothing, job_id: str = JobId):
        with changing("operator") as (session, identity):
            return commands.cancel(session, identity, job_id)

    @app.post("/v1/jobs/{job_id}/retry", response_model=s.Submitted, status_code=201)
    def retry(body: s.Nothing, response: Response, job_id: str = JobId, key: str = RequestKey):
        with changing("operator") as (session, identity):
            answer = commands.retry(session, identity, key, job_id)
        response.status_code = 201 if answer["created"] else 200
        return answer

    # Workers and resources
    @app.get("/v1/workers", response_model=s.Page[s.Worker])
    def workers(classification: Optional[s.Classification] = None, heartbeat: Optional[Literal["fresh", "late", "historical"]] = None,
                limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.worker_page, limit=limit, cursor=cursor, classification=classification, heartbeat=heartbeat)

    @app.get("/v1/capacity", response_model=s.Capacity)
    def capacity():
        return paged(q.capacity)

    @app.get("/v1/reservations", response_model=s.Page[s.Reservation])
    def reservations(active: Optional[bool] = None, classification: Optional[s.Classification] = None,
                     worker_id: Optional[str] = Query(default=None, max_length=36), limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.reservation_page, limit=limit, cursor=cursor, active=active, classification=classification, worker_id=worker_id)

    @app.get("/v1/tenants", response_model=s.Page[s.Tenant])
    def tenants(limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.tenant_page, limit=limit, cursor=cursor)

    # Management, for administrators
    @app.get("/v1/readiness", response_model=s.Readiness)
    def ready():
        observed = services()
        restricted = all(database_roles.limited(item) for item in (app.state.engine, app.state.writer, app.state.accounts))
        with reading() as connection:
            return console_readiness.readiness(connection, observed, restricted, environment)

    @app.get("/v1/management", response_model=s.Management)
    def managed():
        with reading() as connection:
            return {"as_of": q.now(connection), "targets": console_readiness.targets(connection), "agents": console_readiness.agents(connection)}

    @app.post("/v1/tenants", response_model=s.TenantChanged, status_code=201)
    def new_tenant(body: s.NewTenant):
        with changing("administrator") as (session, identity):
            return management.create_tenant(session, identity, body.name, body.limits.model_dump())

    @app.post("/v1/tenants/{tenant_id}", response_model=s.TenantChanged)
    def change_tenant(body: s.TenantChange, tenant_id: str = PathParameter(pattern=UUID)):
        with changing("administrator") as (session, identity):
            return management.change_tenant(session, identity, tenant_id, body.expected_version, body.name, body.limits.model_dump())

    @app.post("/v1/targets/{target_id}", response_model=s.TargetChanged)
    def decide_target(body: s.TargetDecision, target_id: str = PathParameter(pattern=UUID)):
        with changing("administrator") as (session, identity):
            return {"target_id": target_id, "changed": commands.decide_target(session, target_id, body.approved, by=identity.account_id, origin="browser")}

    @app.post("/v1/scheduler/pools/{pool_id}", response_model=s.PolicyChanged)
    def change_policy(body: s.PolicyChange, pool_id: str = PathParameter(pattern=UUID)):
        settings = body.model_dump()
        with changing("administrator") as (session, identity):
            return management.change_policy(session, identity, pool_id, settings.pop("expected_version"), settings)

    @app.post("/v1/agents/{agent_id}/revoke", response_model=s.AgentChanged)
    def revoke_agent(body: s.Nothing, agent_id: str = PathParameter(pattern=UUID)):
        with changing("administrator") as (session, identity):
            return management.revoke_worker(session, identity, agent_id)

    # Scheduler
    @app.get("/v1/scheduler", response_model=s.SchedulerSummary)
    def scheduler():
        return paged(q.scheduler_summary)

    @app.get("/v1/scheduler/pools", response_model=s.Page[s.Pool])
    def pools(limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.pool_page, limit=limit, cursor=cursor)

    @app.get("/v1/scheduler/events", response_model=s.Page[s.Event])
    def events(kind: Optional[str] = Query(default=None, pattern=r"^[a-z_]{1,48}$"), job_id: Optional[str] = Query(default=None, max_length=36),
               limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.event_page, limit=limit, cursor=cursor, kind=kind, job_id=job_id)

    @app.get("/v1/scheduler/dispatches", response_model=s.Page[s.Dispatch])
    def dispatches(state: Optional[Literal["pending", "claimed", "acknowledged", "abandoned"]] = None, limit: int = Limit,
                   cursor: Optional[str] = Cursor):
        return paged(q.dispatch_page, limit=limit, cursor=cursor, state=state)

    @app.get("/v1/scheduler/preemptions", response_model=s.Page[s.Preemption])
    def preemptions(state: Optional[Literal["requested", "stopping", "termination_confirmed", "completed", "cancelled", "failed"]] = None,
                    limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.preemption_page, limit=limit, cursor=cursor, state=state)

    # Checkpoints and recovery
    @app.get("/v1/checkpoints", response_model=s.Page[s.Checkpoint])
    def checkpoints(job_id: Optional[str] = Query(default=None, max_length=36), limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.checkpoint_page, limit=limit, cursor=cursor, job_id=job_id)

    @app.get("/v1/recovery", response_model=s.RecoverySummary)
    def recovery():
        return paged(q.recovery_summary)

    @app.get("/v1/recoveries", response_model=s.Page[s.Recovery])
    def recoveries(physical_only: bool = False, limit: int = Query(default=10, ge=1, le=25), cursor: Optional[str] = Cursor):
        return paged(q.recovery_page, limit=limit, cursor=cursor, physical_only=physical_only)

    # Training experiments
    @app.get("/v1/experiments", response_model=s.Page[s.Experiment])
    def experiments(method: Optional[Literal["full", "lora", "qlora"]] = None, limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.experiment_page, limit=limit, cursor=cursor, method=method)

    @app.get("/v1/experiments/{job_id}", response_model=s.ExperimentDetail)
    def experiment(job_id: str = PathParameter(pattern=UUID)):
        return found(paged(q.experiment_detail, job_id=job_id), "Experiment")

    @app.get("/v1/experiment-pairs", response_model=List[s.ExperimentPair])
    def experiment_pairs():
        return paged(q.experiment_pairs)

    # Inference benchmarks: the functions of the existing registry, each on a connection that sees only what the account may see
    @app.get("/v1/inference/benchmarks", response_model=List[s.BenchmarkSummary])
    def benchmarks(completeness: Optional[Literal["complete", "partial"]] = None, limit: int = Limit):
        with reading() as connection, Session(connection) as session:
            return inference_registry.history(session, completeness=completeness, limit=limit)

    @app.get("/v1/inference/benchmarks/{benchmark_id}", response_model=s.Benchmark)
    def benchmark(benchmark_id: str = PathParameter(pattern=UUID)):
        with reading() as connection, Session(connection) as session:
            row = found(inference_registry.detail(session, benchmark_id), "Benchmark")
            job_id = q.one(connection, "SELECT job_id FROM experiment_results WHERE id = :id", id=row["training_result_id"])
        hardware = row["hardware"]
        return {**row, **{key: q.public(row[key]) for key in ("runtime", "serving", "workload", "problems", "warnings")},
                "gpu": (hardware.get("selected") or {}).get("name"), "gpus_assigned": len(hardware.get("assigned") or []), "training_job_id": job_id}

    @app.get("/v1/inference/benchmarks/{benchmark_id}/cells", response_model=List[s.Cell])
    def cells(benchmark_id: str = PathParameter(pattern=UUID)):
        with reading() as connection, Session(connection) as session:
            found(inference_registry.detail(session, benchmark_id), "Benchmark")
            return [q.public(cell) for cell in inference_registry.cells(session, benchmark_id)]

    @app.get("/v1/inference/benchmarks/{benchmark_id}/comparison", response_model=s.Comparison)
    def comparison(benchmark_id: str = PathParameter(pattern=UUID)):
        with reading() as connection, Session(connection) as session:
            try:
                return found(inference_registry.comparison(session, benchmark_id), "Benchmark")
            except ValueError as error:
                raise HTTPException(409, str(error))

    # Tracking
    @app.get("/v1/tracking", response_model=s.OutboxSummary)
    def tracking():
        with reading() as connection:
            return {"as_of": q.now(connection), "groups": q.outbox_groups(connection)}

    @app.get("/v1/tracking/events", response_model=s.Page[s.OutboxRow])
    def tracking_events(state: Optional[Literal["pending", "leased", "delivered", "dead"]] = None, limit: int = Limit, cursor: Optional[str] = Cursor):
        return paged(q.outbox_page, limit=limit, cursor=cursor, state=state)

    return app


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--environment", choices=sorted(ENVIRONMENTS), default=None)
    parser.add_argument("--origin", help="address of the frontend, default http://127.0.0.1:3100")
    parser.add_argument("--openapi", type=Path, help="write the API description to this file and exit")
    options = parser.parse_args(arguments)
    if options.openapi:
        app = create_console("unused", environment="development")
        options.openapi.write_text(json.dumps(app.openapi(), indent=1, sort_keys=True) + "\n")
        return
    import uvicorn
    uvicorn.run(create_console(environment=options.environment, origin=options.origin), host="127.0.0.1", port=options.port, access_log=False, server_header=False)


if __name__ == "__main__":
    main()

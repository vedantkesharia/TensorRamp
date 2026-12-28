"""Accounts, signed-in clients and an execution target without a real container, for the console tests."""
import secrets
import uuid
from contextlib import contextmanager

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tensorramp import console_auth as auth, console_commands as commands
from tensorramp.admission import configure_tenant
from tensorramp.models import ConsoleAccount, LocalCPUPool, SupervisorGroup
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.resources import report_inventory
from tensorramp.scheduling import configure_pool, reserve_next

GIB = 1024**3
ORIGIN = "http://127.0.0.1:3100"
PASSWORD = "correct horse battery"
FINGERPRINTS = {"cpu-mlp": "a" * 64, "lora-fixture": "b" * 64}


def make_account(engine, role="administrator", tenants=(), username=None, password=PASSWORD, must_change=False):
    with Session(engine) as session, session.begin():
        account = auth.create_account(session, username or "u" + uuid.uuid4().hex[:12], password, role, tenants, origin="command_line", must_change=must_change)
        return account.id, account.username


def open_for(engine, account_id):
    with Session(engine) as session, session.begin():
        return auth.open_session(session, session.get(ConsoleAccount, account_id))[0]


def headers(token, **changes):
    values = {"cookie": f"tensorramp_session_3100={token}", "origin": ORIGIN, "x-csrf-token": auth.csrf_token(token),
              **{name.replace("_", "-"): value for name, value in changes.items()}}
    return {name: value for name, value in values.items() if value is not None}


class Person:
    """One signed-in browser. Shares the server with others."""

    def __init__(self, client, engine, role="administrator", tenants=()):
        self.client, self.engine = client, engine
        self.id, self.username = make_account(engine, role, tenants)
        self.token = open_for(engine, self.id)

    def get(self, path, **changes):
        return self.client.get("/v1/" + path, headers=headers(self.token, **changes))

    def post(self, path, body=None, key=None, **changes):
        return self.client.post("/v1/" + path, json={} if body is None else body, headers=headers(self.token, idempotency_key=key, **changes))


def tenant(engine, **limits):
    values = {"max_jobs": 4, "max_cpu_millicores": 4000, "max_ram_bytes": 4 * GIB, "max_gpus": 0, "max_vram_bytes": 0, **limits}
    with Session(engine) as session, session.begin():
        return configure_tenant(session, str(uuid.uuid4()), **values)


def target(engine, cpu=2000, ram=2 * GIB, concurrency=4, **policy):
    """An approved CPU group as the database sees one. No container is started; tests that need one use the real supervisor."""
    worker, group, image = str(uuid.uuid4()), str(uuid.uuid4()), "sha256:" + "1" * 64
    with Session(engine) as session, session.begin():
        report_inventory(session, HardwareInventory(worker_id=worker, execution_environment="local-docker-cpu", architecture="aarch64", classification="physical",
                                                    health="healthy", cpu_millicores=cpu, ram_bytes=ram, generation=1))
        session.add(LocalCPUPool(worker_id=worker, daemon_id=str(uuid.uuid4()), socket="unix:///none", detected_cpu_millicores=cpu, detected_ram_bytes=ram))
    configure_pool(engine, worker, **{"ordering": "priority", **policy})
    with Session(engine) as session, session.begin():
        session.add(SupervisorGroup(id=group, store="", staging="", logs="", runtime="resource-cpu", image_id=image, concurrency=concurrency,
                                    cpu_worker_id=worker, scheduler_pool_id=worker))
        session.flush()
        commands.approve_target(session, group, "target " + group[:8], probe=lambda _: dict(FINGERPRINTS))
    return worker, group


def request(tenant_id, group_id, **changes):
    return {"workload": "cpu-mlp", "tenant_id": tenant_id, "target_id": group_id, "settings": {"steps": 12}, "checkpoint_every": 4, "cpu_millicores": 1000,
            "ram_bytes": GIB, **changes}


def key():
    return str(uuid.uuid4())


def start(engine, group, worker):
    """Reserve and claim the next job, as the scheduler and a broker do. Returns job and fencing token."""
    from tensorramp.leases import claim
    launch = reserve_next(engine, group)
    with Session(engine) as session, session.begin():
        return launch["job_id"], claim(session, launch["job_id"], worker, 60, launch_id=launch["launch_id"])


@contextmanager
def signed_in(client, engine, retire=False):
    """All plain requests of this client come from an administrator."""
    account, _ = make_account(engine, password=secrets.token_urlsafe(24))
    client.headers.update(headers(open_for(engine, account)))
    try:
        yield client
    finally:
        if retire:  # the shared test registry keeps its history, but no usable account
            with engine.begin() as connection:
                connection.execute(text("UPDATE console_accounts SET disabled_at = now() WHERE id = :id"), {"id": account})


def rows(engine, sql, **values):
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(text(sql), values).mappings()]

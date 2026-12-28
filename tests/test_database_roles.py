"""The restricted database roles, checked by PostgreSQL itself: what each may do works, and everything else is refused."""
import os
import subprocess
import sys
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from console_support import GIB, ORIGIN, PASSWORD, Person, key, make_account, request, rows, start, target, tenant
from observability_support import ROOT, disposable_postgres
from tensorramp import console_auth as auth, database_roles as roles
from tensorramp.console_api import create_console

pytestmark = pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_DATABASE_URL"), reason="needs the local PostgreSQL image")
DENIED = "42501"


@pytest.fixture(scope="module")
def server():
    with disposable_postgres() as found:
        yield found


def test_a_new_server_needs_nothing_else_first(tmp_path, monkeypatch, capsys):
    """Without the monitoring role, which had hidden that a new server lets every role into every database."""
    with disposable_postgres(monitoring=False) as fresh:
        monkeypatch.setenv("TENSORRAMP_DATABASE_URL", fresh.url("tensorramp_test"))
        assert roles.main(["apply", "--directory", str(tmp_path / "roles")]) == 0, capsys.readouterr().err
        assert roles.main(["check"]) == 0


@pytest.fixture(scope="module")
def world(server, tmp_path_factory):
    """One database with all roles, an engine per role and the owner's engine."""
    name, folder = server.database(), tmp_path_factory.mktemp("roles")
    owner = create_engine(server.url(name))
    assert len(roles.apply(owner, folder)) == len(roles.ROLES)
    engines = {purpose: create_engine((folder / f"{purpose}-url").read_text().strip()) for purpose in roles.ROLES}
    yield type("World", (), {"owner": owner, "folder": folder, "database": name, **engines})
    for item in (owner, *engines.values()):
        item.dispose()


def denied(engine, sql, code=DENIED, **values):
    with engine.connect() as connection, pytest.raises(DBAPIError) as caught:
        connection.execute(text(sql), values)
    assert caught.value.orig.sqlstate == code, caught.value.orig.sqlstate


def test_every_table_is_covered_and_postgres_grants_exactly_the_plan(world):
    with world.owner.connect() as connection:
        assert set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars()) - {"alembic_version"} == set(roles.TABLES)
        for purpose in roles.ROLES:
            assert roles.differences(connection, world.database, purpose) == [], purpose


def test_differences_are_found_and_corrected_without_new_passwords(world):
    name, before = roles.role(world.database, "tracking"), (world.folder / "tracking-url").read_text()
    with world.owner.begin() as connection:
        connection.exec_driver_sql(f"GRANT DELETE ON training_jobs TO {name}")
        connection.exec_driver_sql(f"REVOKE SELECT (id) ON managed_results FROM {name}")
    with world.owner.connect() as connection:
        assert roles.differences(connection, world.database, "tracking") == ["too much: DELETE on training_jobs", "missing: SELECT on managed_results"]
    assert roles.apply(world.owner, world.folder) == [] and (world.folder / "tracking-url").read_text() == before
    with world.owner.connect() as connection:
        assert roles.differences(connection, world.database, "tracking") == []


def test_connection_files_are_private_and_the_server_never_saw_a_password(world, server):
    for purpose in roles.ROLES:
        path = world.folder / f"{purpose}-url"
        assert path.stat().st_mode & 0o077 == 0
        password = make_url(path.read_text().strip()).password
        assert password not in subprocess.run(["docker", "logs", server.container], capture_output=True, text=True).stderr
    assert rows(world.owner, "SELECT count(*) AS n FROM pg_authid WHERE rolname LIKE :name AND rolpassword LIKE 'SCRAM-SHA-256$%'",
                name=world.database + "%")[0]["n"] == len(roles.ROLES)


@pytest.mark.parametrize("purpose", list(roles.ROLES))
def test_no_role_can_change_the_schema_or_reach_beyond_its_database(world, server, purpose):
    engine = getattr(world, purpose)
    for sql in ("CREATE TABLE public.mine (id int)", "TRUNCATE training_jobs"):
        denied(engine, sql, "25006" if purpose == "console_read" else DENIED)  # its transactions are read-only as well
    denied(engine, "SELECT rolpassword FROM pg_authid")
    denied(engine, "SELECT pg_read_file('/etc/passwd')")
    denied(engine, "COPY (SELECT 1) TO PROGRAM 'id'")
    other = create_engine(engine.url.set(database="tensorramp_test"))
    with pytest.raises(OperationalError):
        other.connect()
    other.dispose()


def test_reading_cannot_write_even_when_it_turns_the_read_only_setting_off(world):
    with world.console_read.connect() as connection:
        connection.execute(text("SET default_transaction_read_only = off"))
        connection.commit()
        for sql in ("UPDATE training_jobs SET state = 'failed'", "DELETE FROM tenant_quotas", "INSERT INTO console_audit_events (origin, action, outcome) VALUES ('browser','x','done')",
                    "CREATE TABLE public.mine (id int)", "CREATE TEMP TABLE mine (id int)", "SELECT id FROM training_jobs FOR UPDATE"):
            with pytest.raises(DBAPIError) as caught:
                connection.execute(text(sql))
            assert caught.value.orig.sqlstate == DENIED, sql
            connection.rollback()


@pytest.mark.parametrize("purpose, table, column", [(purpose, table, column) for purpose in roles.ROLES for table, columns in roles.SECRET.items()
                                                    for column, allowed in columns.items() if purpose not in allowed])
def test_hashes_are_readable_only_where_they_are_compared(world, purpose, table, column):
    denied(getattr(world, purpose), f"SELECT {column} FROM {table}")


def test_what_one_part_must_not_do_in_the_field_of_another(world):
    for sql in ("SELECT 1 FROM training_jobs", "SELECT 1 FROM resource_reservations", "INSERT INTO tenant_quotas (id) VALUES ('x')"):
        denied(world.console_auth, sql)
    for sql in ("INSERT INTO console_accounts (id) VALUES ('x')", "UPDATE console_accounts SET role = 'administrator'", "UPDATE console_accounts SET password_hash = 'x'",
                "INSERT INTO console_sessions (id) VALUES ('x')", "UPDATE console_sessions SET expires_at = now()", "INSERT INTO console_account_tenants VALUES ('a','b')",
                "DELETE FROM training_jobs", "UPDATE training_jobs SET specification = '{}'", "INSERT INTO managed_results (id) VALUES ('x')",
                "UPDATE submission_targets SET image_id = 'x'", "INSERT INTO worker_certificates (fingerprint) VALUES ('x')"):
        denied(world.console_changes, sql)
    for sql in ("SELECT 1 FROM console_accounts", "SELECT 1 FROM console_audit_events", "UPDATE tenant_quotas SET max_jobs = 99", "INSERT INTO tenant_quotas (id) VALUES ('x')",
                "UPDATE scheduling_pools SET ordering = 'fifo'", "SELECT 1 FROM submission_targets", "INSERT INTO experiment_results (id) VALUES ('x')", "DELETE FROM execution_attempts",
                "INSERT INTO local_cpu_pools (worker_id) VALUES ('x')", "UPDATE local_cpu_pools SET socket = 'x'", "INSERT INTO gpu_devices (id) VALUES ('x')"):
        denied(world.scheduler, sql)
    for sql in ("UPDATE training_jobs SET state = 'failed'", "SELECT 1 FROM worker_credentials", "SELECT 1 FROM console_accounts", "INSERT INTO experiment_results (id) VALUES ('x')"):
        denied(world.tracking, sql)
    for sql in ("SELECT 1 FROM console_accounts", "UPDATE experiment_results SET result_sha256 = 'x'", "INSERT INTO worker_agents (id) VALUES ('x')"):
        denied(world.registry, sql)


def test_audit_records_stay_even_for_the_part_that_writes_them(world):
    for engine in (world.console_auth, world.console_changes):
        denied(engine, "UPDATE console_audit_events SET outcome = 'done'")
        denied(engine, "DELETE FROM console_audit_events")


@pytest.fixture(scope="module")
def console(world):
    names = {"READ": world.console_read, "AUTH": world.console_auth, "CHANGES": world.console_changes}
    before = {name: os.environ.pop(name, None) for name in [f"TENSORRAMP_CONSOLE_{key}_DATABASE_URL" for key in names] + ["TENSORRAMP_DATABASE_URL"]}
    os.environ.update({f"TENSORRAMP_CONSOLE_{key}_DATABASE_URL": engine.url.render_as_string(hide_password=False) for key, engine in names.items()})
    try:
        with TestClient(create_console(origin=ORIGIN), headers={"host": "127.0.0.1"}) as client:
            yield client
    finally:
        for name, value in before.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value


def test_the_whole_console_works_with_three_limited_roles(world, console):
    """Login, accounts, tenants, targets, policies, jobs and every reading route, with no owner account anywhere."""
    _, name = make_account(world.owner, "administrator")
    answer = console.post("/v1/session/login", json={"username": name, "password": PASSWORD}, headers={"origin": ORIGIN})
    assert answer.status_code == 200, answer.text
    person = Person(console, world.owner)
    limits = {"max_jobs": 2, "max_cpu_millicores": 2000, "max_ram_bytes": 2 * GIB}
    made = person.post("tenants", {"name": "Research", "limits": limits})
    assert made.status_code == 201, made.text
    home = made.json()["tenant_id"]
    assert person.post(f"tenants/{home}", {"name": "Research", "expected_version": 1, "limits": {**limits, "max_jobs": 3}}).status_code == 200
    account = person.post("accounts", {"username": "colleague", "role": "operator", "tenants": [home]})
    assert account.status_code == 201, account.text
    assert person.post(f"accounts/{account.json()['account_id']}/reset-password").status_code == 200
    worker, group = target(world.owner)
    assert person.post(f"targets/{group}", {"approved": False}).json()["changed"] and person.post(f"targets/{group}", {"approved": True}).json()["changed"]
    policy = {"expected_version": 1, "ordering": "fair_share", "placement": "best_fit", "aging_seconds": 5, "starvation_seconds": 60, "window_seconds": 600, "preemption_enabled": False}
    assert person.post(f"scheduler/pools/{worker}", policy).json()["version"] == 2
    operator = Person(console, world.owner, "operator", [home])
    first = operator.post("jobs", request(home, group), key())
    assert first.status_code == 201, first.text
    second = operator.post("jobs", request(home, group), key()).json()["job_id"]
    # The scheduler role reserves and claims it, the console role cancels the running job.
    started, _ = start(world.scheduler, group, worker)
    for job in {started, second, first.json()["job_id"]}:
        assert operator.post(f"jobs/{job}/cancel").status_code == 200
    assert operator.post(f"jobs/{second}/retry", {}, key()).status_code == 201
    for path in ("session", "accounts", "audit", "system", "services", "evidence", "overview", "jobs", f"jobs/{second}", "submission", "workers", "capacity", "reservations", "tenants",
                 "readiness", "management", "scheduler", "scheduler/pools", "scheduler/events", "recovery", "checkpoints", "experiments", "tracking"):
        found = person.get(path)
        assert found.status_code in (200, 404) and (found.status_code == 200 or path in ("recovery", "checkpoints", "experiments", "tracking")), (path, found.text)
    steps = {item["key"]: item["state"] for item in person.get("readiness").json()["steps"]}
    assert steps["roles"] == "done" and steps["schema"] == "done"
    assert person.post("session/logout", {"everywhere": True}).status_code == 200


def test_a_console_with_the_owner_account_says_so(world):
    with TestClient(create_console(world.owner.url.render_as_string(hide_password=False), origin=ORIGIN), headers={"host": "127.0.0.1"}) as client:
        steps = {item["key"]: item for item in Person(client, world.owner).get("readiness").json()["steps"]}
    assert steps["roles"]["state"] == "attention" and not steps["roles"]["required"]


def test_the_owner_account_of_a_role_file_is_never_overwritten(world):
    script = [sys.executable, "-m", "tensorramp.database_roles", "check"]
    environment = {**os.environ, "PYTHONPATH": f"{ROOT}/backend:{ROOT}/ml", "TENSORRAMP_DATABASE_URL": world.owner.url.render_as_string(hide_password=False)}
    done = subprocess.run(script, env=environment, capture_output=True, text=True)
    assert done.returncode == 0 and "exactly" in done.stdout and world.owner.url.password not in done.stdout + done.stderr


def test_given_passwords_are_set_and_nothing_is_written(server, tmp_path):
    """In a cluster a mounted secret holds the addresses, and an init container applies them."""
    name = server.database()
    owner, folder = create_engine(server.url(name)), tmp_path / "secret"
    folder.mkdir()
    given = make_url(server.url(name)).set(username=roles.role(name, "scheduler"), password="a" * 48)
    (folder / "scheduler-url").write_text(given.render_as_string(hide_password=False))
    folder.chmod(0o500)
    for _ in range(2):
        assert roles.apply(owner, folder, use_existing=True) == [] and [item.name for item in folder.iterdir()] == ["scheduler-url"]
    engine = create_engine(given)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM training_jobs")) == 0 and connection.scalar(text("SELECT version_num FROM alembic_version"))
    with owner.connect() as connection:
        without = connection.execute(text("SELECT rolname FROM pg_authid WHERE rolpassword IS NULL AND rolname LIKE :name"), {"name": name + "%"}).scalars().all()
    assert set(without) == {roles.role(name, purpose) for purpose in roles.ROLES} - {roles.role(name, "scheduler")}, "a role without a file cannot log in"
    folder.chmod(0o700)
    for wrong in (given.set(username="postgres"), given.set(password="short")):
        (folder / "scheduler-url").write_text(wrong.render_as_string(hide_password=False))
        with pytest.raises(ValueError, match="scheduler"):
            roles.apply(owner, folder, use_existing=True)
    engine.dispose(), owner.dispose()


def test_the_job_api_works_with_the_scheduler_role(world, monkeypatch):
    from tensorramp.app import create_app
    monkeypatch.setenv("TENSORRAMP_TRUSTED_JOB_API", "1")
    job = {"dataset_revision": "synthetic-v1", "model_revision": "m", "seed": 1}
    with TestClient(create_app((world.folder / "scheduler-url").read_text().strip())) as client:
        assert client.get("/ready").status_code == 200 and client.get("/jobs").status_code == 200
        assert client.post("/jobs", json=job, headers={"idempotency-key": str(uuid.uuid4())}).status_code != 503

"""PostgreSQL roles for the parts of the platform, each limited to what it reads and writes.

The owner account of the database creates the roles and runs migrations; no service needs it. Roles belong to one database: their
names start with its name, and they can connect to no other. After a migration `apply` must run again, because it grants exactly the
table below and takes everything else away. The exporter has its own, narrower role: observability/monitoring_role.sql.

    python -m tensorramp.database_roles apply --directory .local/platform/development/credentials
    python -m tensorramp.database_roles check

Prints no credential. `apply` writes one private connection file per role and never replaces an existing one.
"""
import argparse
import os
import re
import secrets
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from .config import Settings
from .models import Base

SCHEMAS = {"tensorramp_console": ("console_read",), "tensorramp_monitoring": ("console_read",)}  # views a role reads as a whole
# Never readable by a role that is not named here. A hash is no password, but it can be attacked offline.
SECRET = {"console_accounts": {"password_hash": ("console_auth",)},
          "console_sessions": {"token_hash": ("console_auth", "console_changes")},  # needed to find the session of a request
          "worker_credentials": {"secret_hash": ("scheduler",)}, "worker_identities": {"invitation_hash": ("scheduler",)}}
CONSOLE = ("console_accounts", "console_account_tenants", "console_sessions", "console_login_limits", "console_audit_events")
SUBMISSION = ("submission_targets", "job_submissions")
EVIDENCE = ("experiment_results", "experiment_comparisons", "experiment_comparison_pairs", "inference_benchmarks", "inference_benchmark_cells")
SNAPSHOTS = ("snapshot_stores", "snapshot_reservations", "snapshot_cleanup_runs", "snapshot_cleanup_events")
TABLES = tuple(sorted(Base.metadata.tables))
OPERATION = tuple(name for name in TABLES if name not in CONSOLE + SUBMISSION + EVIDENCE)


def _with(names, value="*"):
    return {name: value for name in names}


# purpose -> privilege -> table -> "*" or columns. PostgreSQL asks for UPDATE on some column before it lets a role lock a row, so
# a harmless column stands for "may lock".
ROLES = {
    # Every page of the console. PostgreSQL has no write privilege to give away here, whatever the session settings are.
    "console_read": {
        "limit": 20, "read_only": True,
        "SELECT": _with(name for name in TABLES if name != "console_login_limits" and name not in SNAPSHOTS)},
    # Login, sessions and accounts. Sees no job.
    "console_auth": {
        "limit": 15,
        "SELECT": {**_with(("console_accounts", "console_account_tenants", "console_sessions", "console_login_limits")),
                   "console_audit_events": ("id", "occurred_at"), "tenant_quotas": ("id",)},
        "INSERT": _with(CONSOLE), "DELETE": _with(("console_account_tenants", "console_login_limits")),
        "UPDATE": {"console_accounts": ("password_hash", "role", "must_change_password", "password_changed_at", "disabled_at"),
                   "console_sessions": ("last_active_at", "ended_at", "end_reason"), "console_login_limits": "*"}},
    # Jobs, tenants, targets, policies. Reads whose session it serves, but cannot create an account or session or change a password.
    "console_changes": {
        "limit": 15,
        "SELECT": {**_with(name for name in OPERATION if name not in SNAPSHOTS + ("artifacts", "model_versions", "dataset_versions")), **_with(SUBMISSION),
                   "console_accounts": ("id", "username", "role", "must_change_password", "disabled_at"), "console_account_tenants": "*",
                   "console_sessions": "*", "console_audit_events": ("id", "occurred_at")},
        "INSERT": _with(("training_jobs", "experiment_specifications", "supervised_jobs", "scheduling_events", "tenant_quotas",
                         "job_submissions", "console_audit_events")),
        "UPDATE": {**_with(("supervised_jobs", "resource_reservations", "execution_attempts", "dispatches", "preemption_requests", "tenant_quotas")),
                   "training_jobs": ("state", "lease_token", "lease_worker_id", "lease_expires_at", "execution_failures"),
                   "scheduling_pools": ("ordering", "placement", "aging_seconds", "starvation_seconds", "window_seconds", "preemption_enabled", "version"),
                   "submission_targets": ("approved_at", "withdrawn_at"), "worker_agents": ("created_at",), "worker_identities": ("revoked_at",),
                   "worker_certificates": ("revoked_at",), "worker_credentials": ("revoked_at",),
                   "console_accounts": ("created_at",), "console_sessions": ("created_at",)}},
    # Scheduler, supervisor and its workers, worker server. Changes no account, target, quota or registered evidence; deletes nothing.
    "scheduler": {
        "limit": 60,
        "SELECT": _with(OPERATION),
        "INSERT": _with(name for name in OPERATION if name not in ("tenant_quotas", "artifacts", "model_versions", "dataset_versions", "gpu_devices", "local_cpu_pools",
                                                                  "scheduling_pools", "scheduling_pool_members", "snapshot_stores")),
        "UPDATE": {**_with(name for name in OPERATION if name not in (
            "tenant_quotas", "artifacts", "model_versions", "dataset_versions", "gpu_devices", "local_cpu_pools", "scheduling_pools", "scheduling_pool_members",
            "scheduling_events", "experiment_specifications", "snapshot_stores", "snapshot_cleanup_events", "managed_results", "worker_agent_bindings")),
            "tenant_quotas": ("version",), "scheduling_pools": ("version",),
            "local_cpu_pools": ("detected_cpu_millicores", "detected_ram_bytes"), "artifacts": ("id",), "managed_results": ("id",),
            "worker_agent_bindings": ("agent_id",)}},
    # Delivery of finished results to MLflow.
    "tracking": {
        "limit": 5,
        "SELECT": {**_with(EVIDENCE + ("tracking_outbox", "managed_results", "managed_checkpoints", "training_jobs", "experiment_specifications",
                                       "artifacts", "execution_attempts"))},
        "INSERT": _with(("tracking_outbox",)), "UPDATE": _with(("tracking_outbox",))},
    # Import of evidence from runs outside the platform, started by a person.
    "registry": {
        "limit": 3,
        "SELECT": _with(EVIDENCE + ("training_jobs", "experiment_specifications", "artifacts", "tracking_outbox", "model_versions", "dataset_versions",
                                    "supervised_jobs", "managed_results", "snapshot_stores", "managed_checkpoints")),
        "INSERT": _with(EVIDENCE + ("training_jobs", "experiment_specifications", "artifacts", "tracking_outbox")),
        "UPDATE": {"training_jobs": ("execution_failures",), "experiment_comparison_pairs": ("id",), "inference_benchmarks": ("id",), "tracking_outbox": ("id",)}},
}
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


def role(database, purpose):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", database):
        raise ValueError("Unexpected database name")
    return f"{database}_{purpose}"


def granted(purpose):
    """{(privilege, table, column)} this role may use, one entry per column."""
    found = set()
    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        for table, columns in ROLES[purpose].get(privilege, {}).items():
            for column in Base.metadata.tables[table].columns.keys() if columns == "*" or privilege == "DELETE" else columns:
                if privilege != "SELECT" or purpose in SECRET.get(table, {}).get(column, (purpose,)):
                    found.add((privilege, table, column))
    return found


def statements(database, purpose):
    """Everything as one transaction. Existing privileges are taken away first, so a repetition also removes old ones."""
    name, options = role(database, purpose), ROLES[purpose]
    yield (f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{name}') THEN CREATE ROLE {name}; END IF; END $$")
    yield (f"ALTER ROLE {name} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {options['limit']}")
    yield f"ALTER ROLE {name} SET default_transaction_read_only = {'on' if options.get('read_only') else 'off'}"
    yield f"REVOKE CONNECT, TEMPORARY, CREATE ON DATABASE {database} FROM PUBLIC"
    yield f"GRANT CONNECT ON DATABASE {database} TO {name}"
    yield "REVOKE CREATE ON SCHEMA public FROM PUBLIC"
    for schema in ("public", *SCHEMAS):
        yield f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {name}"
        yield f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM {name}"
        yield f"REVOKE ALL ON SCHEMA {schema} FROM {name}"
    for table in TABLES:  # revoking a table privilege keeps privileges on single columns
        columns = ", ".join(Base.metadata.tables[table].columns.keys())
        yield f"REVOKE SELECT ({columns}), INSERT ({columns}), UPDATE ({columns}), REFERENCES ({columns}) ON public.{table} FROM {name}"
    yield f"GRANT USAGE ON SCHEMA public TO {name}"
    rights = {}
    for privilege, table, column in granted(purpose):
        rights.setdefault((table, privilege), []).append(column)
    for (table, privilege), columns in sorted(rights.items()):
        yield f"GRANT {privilege}{'' if privilege == 'DELETE' else ' (' + ', '.join(sorted(columns)) + ')'} ON public.{table} TO {name}"
    if purpose in ("console_read", "scheduler", "tracking"):  # their services wait for the right schema when they start
        yield f"GRANT SELECT ON public.alembic_version TO {name}"
    if "scheduling_events" in options.get("INSERT", {}):
        yield f"GRANT USAGE ON SEQUENCE public.scheduling_events_id_seq TO {name}"
    for schema, readers in SCHEMAS.items():
        if purpose in readers:
            yield f"GRANT USAGE ON SCHEMA {schema} TO {name}"
            yield f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {name}"


def differences(connection, database, purpose):
    """What the role can do in this database beyond or below the table above. Empty means exactly as intended."""
    name = role(database, purpose)
    row = connection.execute(text("""SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls AS strong,
        EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid) AS member FROM pg_roles r WHERE rolname = :name"""), {"name": name}).first()
    if row is None:
        return ["the role does not exist"]
    found = [text_ for flag, text_ in ((row.strong, "the role has server-wide rights"), (row.member, "the role belongs to another role")) if flag]
    actual = {tuple(item) for item in connection.execute(text("""SELECT p.privilege, c.relname, a.attname FROM pg_class c
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE')) p(privilege)
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v') AND has_column_privilege(:name, c.oid, a.attnum, p.privilege)
        UNION ALL SELECT p.privilege, c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        CROSS JOIN (VALUES ('DELETE'), ('TRUNCATE'), ('TRIGGER')) p(privilege)
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v') AND has_table_privilege(:name, c.oid, p.privilege)"""), {"name": name})}
    actual = {item for item in actual if item[1] != "alembic_version" or item[0] != "SELECT"}
    wanted = granted(purpose)
    for label, items in (("too much", actual - wanted), ("missing", wanted - actual)):
        found += sorted({f"{label}: {privilege} on {table}" for privilege, table, _ in items})
    others = connection.execute(text("""SELECT datname FROM pg_database WHERE datallowconn AND datname <> current_database()
        AND has_database_privilege(:name, datname, 'CONNECT') ORDER BY 1"""), {"name": name}).scalars().all()
    found += [f"can connect to the database {other}" for other in others]
    if connection.scalar(text("SELECT has_schema_privilege(:name, 'public', 'CREATE') OR has_database_privilege(:name, current_database(), 'CREATE') "
                              "OR has_database_privilege(:name, current_database(), 'TEMPORARY')"), {"name": name}):
        found.append("can create objects")
    return found


def is_restricted(connection):
    """Whether this connection uses one of the roles above, not the owner's account. Used by the readiness page."""
    return not connection.scalar(text("SELECT rolsuper OR pg_has_role(rolname, (SELECT relowner FROM pg_class WHERE oid = 'public.training_jobs'::regclass), 'MEMBER') "
                                      "FROM pg_roles WHERE rolname = current_user"))


def limited(engine):
    with engine.connect() as connection:
        return is_restricted(connection)


def _password(connection, name, password):
    # Only the verifier is sent, so the password can appear in no server log.
    verifier = connection.connection.driver_connection.pgconn.encrypt_password(password.encode(), name.encode(), b"scram-sha-256").decode()
    connection.exec_driver_sql(f"ALTER ROLE {name} PASSWORD '{verifier}'")


def apply(engine, directory, address=None, use_existing=False):
    """Create or correct all roles. `address` replaces host and port in the files, for services in another network.

    With `use_existing` the files are given, for example by a mounted secret: their passwords are set, nothing is written, and a role without
    a file cannot log in.
    """
    directory = Path(directory)
    if not use_existing:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    views = Path(__file__).resolve().parents[2] / "observability/monitoring_views.sql"
    made = []
    try:
        with engine.begin() as connection:
            database = connection.scalar(text("SELECT current_database()"))
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('tensorramp.database-roles', 0))"))
            # A new server lets every role into every database. The server belongs to TensorRamp; monitoring_role.sql does the same.
            for statement in connection.execute(text("SELECT format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', datname) "
                                                     "FROM pg_database WHERE datallowconn")).scalars().all():
                connection.exec_driver_sql(statement)
            connection.exec_driver_sql(views.read_text())  # the console and the exporter count with the same views
            for purpose in ROLES:
                for statement in statements(database, purpose):
                    connection.exec_driver_sql(statement)
                path, name = directory / f"{purpose}-url", role(database, purpose)
                if path.exists():
                    if use_existing:
                        given = make_url(path.read_text().strip())
                        if given.username != name or len(given.password or "") < 32:
                            raise ValueError(f"{path.name} does not belong to the role {name}, or its password is short")
                        _password(connection, name, given.password)
                    continue
                if use_existing:
                    continue
                password = secrets.token_hex(24)
                url = engine.url.set(username=name, password=password)
                if address:
                    url = url.set(host=address[0], port=address[1])
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                    made.append(path)
                    stream.write(url.render_as_string(hide_password=False) + "\n")
                _password(connection, name, password)
    except BaseException:
        for path in made:  # the roles were rolled back with their passwords
            path.unlink()
        raise
    return made


def remove(engine):
    """Take all roles of this database away. The tables stay; services that use the roles stop working."""
    with engine.begin() as connection:
        database = connection.scalar(text("SELECT current_database()"))
        for purpose in ROLES:
            name = role(database, purpose)
            if connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": name}):
                connection.exec_driver_sql(f"DROP OWNED BY {name}")
                connection.exec_driver_sql(f"DROP ROLE {name}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("apply", help="create or correct the roles")
    create.add_argument("--directory", type=Path, required=True, help="private directory for the connection files")
    create.add_argument("--address", help="HOST:PORT as the services see the database")
    create.add_argument("--use-existing", action="store_true", help="set the passwords of the files that are there, write none")
    commands.add_parser("check", help="compare the roles with the intended rights")
    commands.add_parser("remove", help="drop the roles of this database")
    options = parser.parse_args(argv)
    url = make_url(Settings.from_env().database_url)
    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 3})
    try:
        if options.command == "apply":
            made = apply(engine, options.directory, options.address and tuple((options.address.rsplit(":", 1)[0], int(options.address.rsplit(":", 1)[1]))), options.use_existing)
            print(f"{len(ROLES)} roles are set, {len(made)} connection files written")
        elif options.command == "remove":
            remove(engine)
            print("Removed")
        with engine.connect() as connection:
            if options.command != "remove":
                wrong = {purpose: found for purpose in ROLES if (found := differences(connection, url.database, purpose))}
                for purpose, found in wrong.items():
                    print(f"{purpose}: {'; '.join(found[:12])}", file=sys.stderr)
                if not wrong:
                    print("All roles have exactly the intended rights")
                return 1 if wrong else 0
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())

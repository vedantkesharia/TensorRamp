"""Create or remove a monitoring role in the local PostgreSQL container. Prints no credentials.

Before the first change it records which database privileges PUBLIC holds; --restore-public gives back exactly those.
A persistent role needs the user's approval first. The password goes straight into a private file that Git ignores.

    python scripts/monitoring_role.py create --database tensorramp_dev --role tensorramp_monitor
    python scripts/monitoring_role.py remove --database tensorramp_dev --role tensorramp_monitor --restore-public
"""
import argparse
import json
import os
import re
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def psql(container, database, text, **variables):
    options = [item for name, value in variables.items() for item in ("-v", f"{name}={value}")]
    done = subprocess.run(["docker", "exec", "-i", container, "psql", "-qAt", "-v", "ON_ERROR_STOP=1", *options,
                           "-U", "tensorramp", "-d", database], input=text, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise SystemExit("PostgreSQL refused the change; nothing was committed")
    return done.stdout.strip()


PUBLIC = """SELECT coalesce(json_agg(json_build_array(datname, privilege_type) ORDER BY datname, privilege_type), '[]')
    FROM pg_database, aclexplode(coalesce(datacl, acldefault('d', datdba))) WHERE grantee = 0 AND datallowconn"""


def public_privileges(container):
    """What every role may do with each database: [[database, privilege], ...]."""
    return json.loads(psql(container, "postgres", PUBLIC))


def create(container, database, role, folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path, password = folder / f"{role}-url", secrets.token_hex(24)
    record = folder / f"{container}-public-privileges.json"
    if not record.exists():  # only the state before the very first change is worth restoring
        record.write_text(json.dumps(public_privileges(container), indent=1))
        record.chmod(0o600)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # never replaces an existing credential
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(f"postgresql://{role}:{password}@{container}:5432/{database}\n")
        files = [ROOT / "observability" / name for name in ("monitoring_views.sql", "monitoring_role.sql")]
        psql(container, database, "\n".join(file.read_text() for file in files), role=role)
        psql(container, database, f"SET log_min_error_statement = panic; ALTER ROLE {role} PASSWORD '{password}';")
    except BaseException:
        path.unlink()
        raise
    return path


def remove(container, database, role, folder, restore_public):
    psql(container, database, (ROOT / "observability/monitoring_role_remove.sql").read_text(), role=role)
    (folder / f"{role}-url").unlink(missing_ok=True)
    if not restore_public:
        return
    if psql(container, "postgres", "SELECT 1 FROM pg_roles WHERE rolname LIKE 'tensorramp\\_monitor%' LIMIT 1"):
        raise SystemExit("Removed, but another monitoring role exists, so the database privileges stay restricted")
    record = folder / f"{container}-public-privileges.json"
    wanted = json.loads(record.read_text())
    existing = set(psql(container, "postgres", "SELECT datname FROM pg_database").splitlines())
    psql(container, "postgres", "BEGIN;" + "".join(
        'GRANT {} ON DATABASE "{}" TO PUBLIC;'.format(privilege, name.replace('"', '""'))
        for name, privilege in wanted if name in existing and privilege in ("CONNECT", "TEMPORARY")) + "COMMIT;")
    if [item for item in public_privileges(container) if item in wanted] != [i for i in wanted if i[0] in existing]:
        raise SystemExit("The database privileges differ from the record")
    record.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("create", "remove"))
    parser.add_argument("--database", required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--container", default="tensorramp-postgres")
    parser.add_argument("--restore-public", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"tensorramp_monitor[a-z_]*", args.role):
        parser.error("the role name must start with tensorramp_monitor")
    folder = ROOT / ".local/observability"
    if args.action == "create":
        print("Created. Private connection file:", create(args.container, args.database, args.role, folder).relative_to(ROOT))
    else:
        remove(args.container, args.database, args.role, folder, args.restore_public)
        print("Removed.")


if __name__ == "__main__":
    main()

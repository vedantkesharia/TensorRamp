"""Shared by the observability tests, drills and measurements. Not a Prometheus implementation."""
import operator
import os
import re
import secrets
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINE = re.compile(r'([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})? (\S+)')
LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parse(text):
    """{(name, frozenset of label pairs): value}; refuses anything outside the text format the exporter uses."""
    values, declared, current = {}, {}, None
    assert text.endswith("\n")
    for line in text.splitlines():
        if line.startswith("# HELP "):
            current = line.split(" ")[2]
            assert current not in declared, f"duplicate family {current}"
            declared[current] = None
        elif line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            assert name == current and declared[name] is None
            declared[name] = kind
        else:
            name, labels, value = LINE.fullmatch(line).groups()
            base = re.sub("_(sum|count)$", "", name) if declared[current] == "summary" else name
            assert base == current, f"{name} is outside its family"
            pairs = LABEL.findall(labels or "")
            assert ",".join(f'{k}="{v}"' for k, v in pairs) == (labels or "")
            key = (name, frozenset(pairs))
            assert key not in values, f"duplicate series {key}"
            values[key] = float(value)
    return values, declared


def value(values, name, /, **labels):
    """Sum over the series that carry these labels; None if there are none."""
    wanted = {(key.rstrip("_"), item) for key, item in labels.items()}
    found = [number for (series, pairs), number in values.items() if series == name and wanted <= pairs]
    return sum(found) if found else None


SIMPLE = re.compile(r'(?:sum(?: by \([a-z, ]+\))? \()?(time\(\) - )?(\w+)(?:\{([^}]*)\})?\)? (>|==) ([\d.]+)')


def condition(expression, values, now=None):
    """Whether a simple alert expression would match one snapshot. This ignores `for:` and is not an evaluation by
    Prometheus. Returns None for expressions that need history."""
    match = SIMPLE.fullmatch(expression)
    if match is None:
        return None
    age, name, matchers, sign, limit = match.groups()
    tests = re.findall(r'(\w+)(=~|=)"([^"]*)"', matchers or "")
    found = [number for (series, pairs), number in values.items() if series == name and all(
        re.fullmatch(want, dict(pairs).get(label, "")) if how == "=~" else dict(pairs).get(label) == want
        for label, how, want in tests)]
    if not found:
        return False
    compare = {">": operator.gt, "==": operator.eq}[sign]
    if expression.startswith("sum"):
        found = [sum(found)]
    return any(compare(now - number if age else number, float(limit)) for number in found)


@contextmanager
def disposable_postgres(monitoring=True):
    """A migrated PostgreSQL 17 in memory from the local image, with the monitoring role. Removed afterwards."""
    name, password = "tensorramp-observability-" + uuid.uuid4().hex[:12], secrets.token_hex(16)
    environment = {**os.environ, "POSTGRES_USER": "tensorramp", "POSTGRES_DB": "tensorramp_test",
                   "POSTGRES_PASSWORD": password}
    subprocess.run(["docker", "run", "-d", "--rm", "--pull=never", "--name", name, "--tmpfs", "/var/lib/postgresql/data",
                    "-p", "127.0.0.1::5432", "-e", "POSTGRES_USER", "-e", "POSTGRES_DB", "-e", "POSTGRES_PASSWORD",
                    "postgres:17"], env=environment, check=True, capture_output=True, timeout=60)
    try:
        port = subprocess.run(["docker", "port", name, "5432/tcp"], check=True, capture_output=True, text=True,
                              timeout=10).stdout.strip().rsplit(":", 1)[1]
        for _ in range(120):
            if not subprocess.run(["docker", "exec", name, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "tensorramp"],
                                  capture_output=True, timeout=10).returncode:
                break
            time.sleep(0.25)
        server = Postgres(name, port, password)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True, capture_output=True,
                       timeout=120, env={**os.environ, "TENSORRAMP_DATABASE_URL": server.url("tensorramp_test"),
                                         "PYTHONPATH": "backend:ml"})
        if monitoring:
            server.sql("\\set role tensorramp_monitor\n" + "".join(
                (ROOT / "observability" / name).read_text() for name in ("monitoring_views.sql", "monitoring_role.sql")))
            server.sql(f"ALTER ROLE tensorramp_monitor PASSWORD '{password}'")
        yield server
    finally:
        subprocess.run(["docker", "unpause", name], capture_output=True, timeout=10)
        subprocess.run(["docker", "stop", "-t", "1", name], capture_output=True, timeout=30)


class Postgres:
    def __init__(self, container, port, password):
        self.container, self.port, self.password = container, port, password

    def url(self, database, role="tensorramp"):
        return f"postgresql+psycopg://{role}:{self.password}@127.0.0.1:{self.port}/{database}"

    def sql(self, text, database="tensorramp_test"):
        done = subprocess.run(["docker", "exec", "-i", self.container, "psql", "-qAt", "-v", "ON_ERROR_STOP=1", "-U",
                               "tensorramp", "-d", database], input=text, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def database(self):
        """A new migrated database, including the role's column grants."""
        name = "t" + uuid.uuid4().hex[:12]
        self.sql(f"CREATE DATABASE {name} TEMPLATE tensorramp_test", "postgres")
        return name


@contextmanager
def exporter_process(url, *arguments, port=0):
    process = subprocess.Popen(
        [sys.executable, "-m", "tensorramp.exporter", "--port", str(port), *arguments], cwd=ROOT, text=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": "backend", "PYTHONDONTWRITEBYTECODE": "1",
             "TENSORRAMP_EXPORTER_DATABASE_URL": url})
    try:
        line = process.stderr.readline()
        assert "listening on 127.0.0.1:" in line, line
        yield process, int(line.rsplit(":", 1)[1])
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)
        process.stderr.close()

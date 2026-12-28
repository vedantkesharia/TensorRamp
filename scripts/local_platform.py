"""Set up, start, check and stop the TensorRamp platform on this machine. Everything listens on 127.0.0.1 only.

setup                 database password, database, migrations (after a backup), restricted roles, private directories; safe to repeat
create-administrator  the first account of the console; asks for its password
worker                offer processor cores and memory of this machine, start the CPU worker, and list it for approval in the console
start                 all services in the right order, each checked before the next
status                what runs, what does not, and what to do about it
stop                  all services in the reverse order; jobs, checkpoints and settings stay
backup                a private copy of the database

It downloads nothing, creates no default password, never replaces a password or setting, never deletes a volume and starts no GPU job.
Guide: docs/LOCAL_DEVELOPMENT.md
"""
import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml"), str(ROOT / "scripts")]
CONTAINER, OWNER = "tensorramp-postgres", "tensorramp"
WORKER_IMAGE = "tensorramp-cpu-worker:managed-llm-fixture-v3"
GIB = 1024**3
# development is the platform for daily use. acceptance is a second, isolated one for scripts/acceptance.py; it brings its own monitoring.
ENVIRONMENTS = {
    "development": {"database": "tensorramp_dev", "api": 8010, "web": 3100, "mlflow": 5105, "prometheus": 9090, "grafana": 3000, "tracking": ".local/mlflow", "compose": True},
    "acceptance": {"database": "tensorramp_acceptance", "api": 8020, "web": 3120, "mlflow": 5120, "prometheus": 9120, "grafana": 3000,
                   "tracking": ".local/platform/acceptance/mlflow", "compose": False}}


class Problem(Exception):
    """Something the person has to decide or repair. Shown without a traceback."""


def run(*command, check=True, timeout=300, **options):
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=timeout, cwd=options.pop("cwd", ROOT), **options)
    if check and done.returncode:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise Problem(f"{Path(str(command[0])).name} failed: {lines[-1][:300] if lines else 'no message'}")
    return done


def answers(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=2):
            return True
    except (OSError, ValueError):
        return False


def private(path, text):
    """Write a new private file. An existing one is never replaced."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(text)


class Platform:
    def __init__(self, name):
        self.name, self.config = name, ENVIRONMENTS[name]
        self.home = ROOT / ".local/platform" / name
        self.tracking = ROOT / self.config["tracking"]
        self.values = {}

    # Settings and database --------------------------------------------------------------------------------------------

    def folder(self, name):
        path = self.home / name
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path

    def environment_file(self):
        found = {}
        path = ROOT / ".env"
        for line in path.read_text().splitlines() if path.exists() else ():
            key, _, value = line.partition("=")
            if value and not key.lstrip().startswith("#"):
                found[key.strip()] = value.strip().strip("'\"")
        return found

    def owner_url(self):
        """The account that owns the tables. Only setup, migrations and the approval of capacity use it; no service gets it."""
        from sqlalchemy.engine import make_url
        value = self.environment_file().get("TENSORRAMP_DATABASE_URL")
        if not value:
            raise Problem("The database is not set up. Run: sh scripts/tensorramp.sh setup")
        return make_url(value).set(database=self.config["database"]).render_as_string(hide_password=False)

    def role_url(self, purpose):
        path = self.home / "credentials" / f"{purpose}-url"
        if not path.exists():
            raise Problem("The restricted database roles are missing. Run: sh scripts/tensorramp.sh setup")
        return path.read_text().strip()

    def environment(self, **extra):
        """A service gets only what it needs, not the environment of the terminal and not the owner's password."""
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ["HOME"], "LANG": "en_US.UTF-8", "TMPDIR": str(self.folder("tmp")),
                "PYTHONPATH": f"{ROOT}/backend:{ROOT}/ml", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", **{key: str(value) for key, value in extra.items()}}

    def psql(self, sql, database="postgres"):
        return run("docker", "exec", "-i", CONTAINER, "psql", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", OWNER, "-d", database, input=sql).stdout.strip()

    def owner(self, *command, **options):
        return run(sys.executable, "-m", *command, env=self.environment(TENSORRAMP_DATABASE_URL=self.owner_url()), **options)

    def revision(self):
        """(revision of the database, revision of this code). The first is None for an empty database."""
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "migrations"))
        exists = self.psql("SELECT to_regclass('public.alembic_version') IS NOT NULL", self.config["database"]) == "t"
        return self.psql("SELECT version_num FROM alembic_version", self.config["database"]) if exists else None, ScriptDirectory.from_config(config).get_current_head()

    def start_database(self):
        if run("docker", "info", "--format", "{{.ID}}", check=False, timeout=30).returncode:
            raise Problem("Docker does not answer. Start Docker Desktop, then try again.")
        run("docker", "compose", "-f", "compose.yaml", "up", "-d", "--pull", "never", "--wait", "--wait-timeout", "90", "postgres")

    def backup(self, label=""):
        target = ROOT / ".local/backups"
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = target / f"{self.config['database']}{label}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.dump"
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            done = subprocess.run(["docker", "exec", CONTAINER, "pg_dump", "-U", OWNER, "-Fc", self.config["database"]], stdout=stream, stderr=subprocess.PIPE, timeout=600)
        if done.returncode:
            path.unlink()  # incomplete, and written just now by this call
            raise Problem("The backup failed; nothing was changed")
        return path

    # Processes --------------------------------------------------------------------------------------------------------

    @staticmethod
    def born(pid):
        """When a process started. Together with the number it cannot be confused with a later process."""
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()

    def running(self, name):
        path = self.home / "run" / f"{name}.json"
        try:
            known = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return known["pid"] if known["born"] and self.born(known["pid"]) == known["born"] else None

    def launch(self, name, command, environment, *, check, port=None, cwd=ROOT, seconds=60):
        if self.running(name):
            return "already running"
        if port:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    raise Problem(f"Port {port} is used by another program, so {name} cannot start. This command only stops what it started.")
        log = self.folder("logs") / f"{name}.log"
        if log.exists() and log.stat().st_size > 5_000_000:
            log.replace(log.with_suffix(".log.1"))
        with log.open("a") as output:
            process = subprocess.Popen([str(part) for part in command], cwd=cwd, env=environment, stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)
        (self.folder("run") / f"{name}.json").write_text(json.dumps({"pid": process.pid, "born": self.born(process.pid)}))
        for _ in range(seconds * 5):
            if process.poll() is not None:
                raise Problem(f"{name} stopped at once. Its messages are in {log.relative_to(ROOT)}")
            if check():
                return "started"
            time.sleep(0.2)
        self.end(name)
        raise Problem(f"{name} did not become ready within {seconds} seconds. Its messages are in {log.relative_to(ROOT)}")

    @staticmethod
    def group_lives(pid):
        """Whether anything of the process group of a service is left. MLflow leaves its web server behind when it ends."""
        try:
            os.waitpid(-pid, os.WNOHANG)  # a child of this very process would stay as a zombie otherwise
        except ChildProcessError:
            pass
        try:
            os.killpg(pid, 0)
        except (ProcessLookupError, PermissionError):  # macOS answers "not permitted" for a group of zombies
            return False
        return True

    def end(self, name, seconds=30):
        path, pid = self.home / "run" / f"{name}.json", self.running(name)
        if pid is None:
            try:
                pid = json.loads(path.read_text())["pid"]
            except (OSError, ValueError):
                return "not running"
            # The number of a dead leader is not given out again while its group lives, so the rest is certainly ours.
            if self.born(pid) or not self.group_lives(pid):
                path.unlink()
                return "not running"
        else:
            os.kill(pid, signal.SIGTERM)  # the leader first, so that it can end its children in order
        for _ in range(seconds * 10):
            if not self.born(pid):
                if not self.group_lives(pid):
                    path.unlink(missing_ok=True)
                    return "stopped"
                try:
                    os.killpg(pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
            else:
                self.group_lives(pid)
            time.sleep(0.1)
        raise Problem(f"{name} (process {pid}) does not stop. It was not killed; look at its log first.")

    # Services in starting order ---------------------------------------------------------------------------------------

    def url(self, name, path=""):
        return f"http://127.0.0.1:{self.config[name]}{path}"

    def worker_settings(self):
        path = self.home / "worker.json"
        return json.loads(path.read_text()) if path.exists() else None

    def start_mlflow(self):
        home = ROOT / ".local/mlflow-venv"
        if not (home / "bin/python").exists():
            return "not installed, results wait in the database"
        self.tracking.mkdir(parents=True, exist_ok=True)
        environment = self.environment(PATH=f"{home}/bin:/usr/bin:/bin", PYTHONPATH="", MLFLOW_DISABLE_TELEMETRY="true")
        return self.launch("mlflow", [home / "bin/python", "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", self.config["mlflow"], "--workers", 1, "--backend-store-uri",
                                      f"sqlite:///{self.tracking}/mlflow.db", "--default-artifact-root", self.tracking / "artifacts", "--no-serve-artifacts"],
                           environment, check=lambda: answers(self.url("mlflow", "/health")), port=self.config["mlflow"], cwd=self.tracking, seconds=90)

    def start_publisher(self):
        return self.launch("publisher", [sys.executable, "-m", "tensorramp.tracking_cli", "watch"],
                           self.environment(TENSORRAMP_DATABASE_URL=self.role_url("tracking"), TENSORRAMP_MLFLOW_TRACKING_URI=self.url("mlflow")), check=lambda: True)

    def start_api(self):
        roles = {f"TENSORRAMP_CONSOLE_{name}_DATABASE_URL": self.role_url(f"console_{name.lower()}") for name in ("READ", "AUTH", "CHANGES")}
        return self.launch("console-api", [sys.executable, "-m", "tensorramp.console_api", "--port", self.config["api"], "--environment", self.name, "--origin", self.url("web")],
                           self.environment(**roles, **{f"TENSORRAMP_CONSOLE_{name.upper()}_URL": self.url(name) for name in ("mlflow", "prometheus", "grafana")}),
                           check=lambda: answers(self.url("api", "/health")), port=self.config["api"])

    def start_web(self):
        node = shutil.which("node")
        if not node or not (ROOT / "frontend/.next/BUILD_ID").exists():
            raise Problem("The frontend is not built. Run: sh scripts/tensorramp.sh setup")
        return self.launch("frontend", [node, "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", self.config["web"]],
                           self.environment(TENSORRAMP_CONSOLE_API=self.url("api"), NEXT_TELEMETRY_DISABLED=1),
                           check=lambda: answers(self.url("web", "/api/console/v1/session")), port=self.config["web"], cwd=ROOT / "frontend")

    def start_worker(self):
        """The scheduler of the pool and the supervisor of its containers are one service."""
        settings = self.worker_settings()
        if settings is None:
            return "not set up"
        return self.launch("worker", [
            sys.executable, "-m", "tensorramp.supervisor", "watch", "--group-id", settings["group_id"], "--store", self.folder("store"), "--staging-root", self.folder("staging"),
            "--log-root", self.folder("worker-logs"), "--runtime", "resource-cpu", "--image-id", settings["image_id"], "--cpu-worker-id", settings["worker_id"],
            "--scheduler-pool-id", settings["worker_id"], "--concurrency", settings["concurrency"], *settings.get("options", [])],
            self.environment(TENSORRAMP_DATABASE_URL=self.role_url("scheduler")), check=lambda: self.polls(settings["group_id"]))

    def polls(self, group, busy=False):
        """Whether the scheduler asks for work. A full worker does not ask, so `busy` also accepts a job that runs there."""
        running = ("OR EXISTS (SELECT 1 FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE s.group_id = g.id AND j.state = 'running' AND j.lease_expires_at > now())"
                   if busy else "")
        return self.psql(f"SELECT coalesce(g.scheduler_poll_until > now(), false) {running} FROM supervisor_groups g WHERE g.id = '{uuid.UUID(group)}'", self.config["database"]) == "t"

    def compose(self, *arguments, **options):
        return run("docker", "compose", "-f", "compose.observability.yaml", *arguments, **options)

    def start_monitoring(self):
        if not self.config["compose"]:
            return "not part of this environment"
        if not (ROOT / ".local/observability/tensorramp_monitor-url").exists():
            return "not set up"
        self.compose("up", "-d", "--no-build", "--pull", "never")
        # Prometheus reads its files only when it starts, and Compose does not notice a change in them.
        changed = max(path.stat().st_mtime for path in (ROOT / "observability/prometheus").glob("*.yml"))
        started = run("docker", "inspect", "tensorramp-observability-prometheus-1", "--format", "{{.State.StartedAt}}").stdout.strip()
        if datetime.strptime(started[:19] + "+0000", "%Y-%m-%dT%H:%M:%S%z").timestamp() < changed:
            self.compose("restart", "prometheus")
        for _ in range(120):
            if answers(self.url("prometheus", "/-/ready")) and answers(self.url("grafana", "/api/health")):
                return "running"
            time.sleep(0.5)
        raise Problem("Prometheus or Grafana did not become ready within a minute")

    def monitoring(self):
        return {name: answers(self.url(name, path)) for name, path in (("prometheus", "/-/ready"), ("grafana", "/api/health"))}


def say(name, text):
    print(f"  {name:<14}{text}", flush=True)


def setup(platform, options):
    """Every step looks first and changes only what is missing."""
    print(f"Setting up the platform ({platform.name})")
    environment = ROOT / ".env"
    if not environment.exists():
        if run("docker", "volume", "inspect", "tensorramp-postgres-data", check=False).returncode == 0:
            raise Problem("There is a database volume but no .env with its password. Restore .env. A new password would lock you out of your data.")
        password = secrets.token_hex(24)
        address = f"postgresql+psycopg://{OWNER}:{password}@127.0.0.1:55439"
        private(environment, f"TENSORRAMP_POSTGRES_PASSWORD={password}\nTENSORRAMP_POSTGRES_PORT=55439\nTENSORRAMP_DATABASE_URL={address}/tensorramp_dev\n"
                             f"TENSORRAMP_TEST_DATABASE_URL={address}/tensorramp_test\n")
        say(".env", "created with a new random password")
    elif environment.stat().st_mode & 0o077:
        environment.chmod(0o600)
        say(".env", "made private")
    if run("docker", "info", "--format", "{{.ID}}", check=False, timeout=30).returncode:
        raise Problem("Docker does not answer. Start Docker Desktop, then try again.")
    needed = [line.split("image:")[1].strip() for name in ("compose.yaml", "compose.observability.yaml") for line in (ROOT / name).read_text().splitlines()
              if line.strip().startswith("image:") and "tensorramp-" not in line] if platform.config["compose"] else []
    missing = [name for name in needed if run("docker", "image", "inspect", name, check=False).returncode]
    if missing:
        raise Problem("Images are missing, and this command downloads nothing. Run first: " + "; ".join(f"docker pull {name}" for name in missing))
    platform.start_database()
    database = platform.config["database"]
    if platform.psql(f"SELECT 1 FROM pg_database WHERE datname = '{database}'") != "1":
        platform.psql(f"CREATE DATABASE {database} OWNER {OWNER}")
        say("database", f"{database} created")
    current, head = platform.revision()
    if current != head:
        if current is not None:
            say("backup", str(platform.backup(f"-before-{head}").relative_to(ROOT)))
        platform.owner("alembic", "upgrade", "head")
        say("migrations", f"{current or 'empty'} to {head}")
    else:
        say("migrations", f"{head}, nothing to do")
    if platform.config["compose"]:  # first, because it records the rights of a new server before anything takes them away
        say("monitoring", setup_monitoring(platform, database))
    say("roles", platform.owner("tensorramp.database_roles", "apply", "--directory", platform.folder("credentials")).stdout.strip().splitlines()[0])
    for name in ("store", "staging", "worker-logs", "logs", "run", "tmp"):
        platform.folder(name)
    platform.owner("tensorramp.remote_admin", "register-store", "--store", platform.home / "store")
    say("checkpoints", str((platform.home / "store").relative_to(ROOT)))
    if not (ROOT / "frontend/node_modules/next").exists():
        raise Problem("The packages of the frontend are missing. They are a download: cd frontend && npm ci --ignore-scripts")
    if options.build or not (ROOT / "frontend/.next/BUILD_ID").exists():
        if platform.running("frontend"):
            raise Problem("The frontend runs. Stop it before building it again.")
        run("npm", "run", "-s", "build", cwd=ROOT / "frontend", env={**platform.environment(NEXT_TELEMETRY_DISABLED=1)}, timeout=600)
        say("frontend", "built")
    print(f"\nReady. Next: sh scripts/tensorramp.sh{'' if platform.name == 'development' else ' --environment ' + platform.name} start")


def setup_monitoring(platform, database):
    import monitoring_role
    folder = ROOT / ".local/observability"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path, done = folder / "tensorramp_monitor-url", []
    if not path.exists():
        monitoring_role.create(CONTAINER, database, "tensorramp_monitor", folder)
        done.append("role created")
    else:  # new columns of a new version; the password stays
        platform.psql("\\set role tensorramp_monitor\n" + (ROOT / "observability/monitoring_views.sql").read_text() + (ROOT / "observability/monitoring_role.sql").read_text(), database)
    if not (folder / "grafana-admin-password").exists():
        private(folder / "grafana-admin-password", secrets.token_hex(16))
        done.append("Grafana password created")
    image, files = "tensorramp-exporter:local", ("backend/tensorramp/exporter.py", "docker/exporter/requirements.lock")
    built = run("docker", "run", "--rm", "--pull=never", "--network=none", image, "sha256sum", "/opt/tensorramp/tensorramp/exporter.py", "/tmp/requirements.lock", check=False).stdout.split()[::2]
    source = [hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files]
    if built[1:] != source[1:]:  # no image yet, or other packages: this needs the network, so a person decides
        return "the exporter image is missing or has other packages; build it once (about 5 MB): docker compose -f compose.observability.yaml build exporter"
    if built != source:  # same packages, newer code: a layer on the existing image, without network
        run("docker", "build", "--network=none", "--pull=false", "-q", "-f", "-", "-t", image, ".", timeout=300,
            input=f"FROM {image}\nCOPY backend/tensorramp/__init__.py backend/tensorramp/exporter.py /opt/tensorramp/tensorramp/\n")
        done.append("exporter image updated")
    return ", ".join(done) or "ready"


def start(platform, options):
    print(f"Starting the platform ({platform.name})")
    platform.start_database()
    say("database", "running")
    current, head = platform.revision()
    if current != head:
        raise Problem(f"The database has revision {current}, this version needs {head}. Run setup first; it makes a backup.")
    steps = [("monitoring", platform.start_monitoring), ("mlflow", platform.start_mlflow), ("publisher", platform.start_publisher), ("console-api", platform.start_api),
             ("frontend", platform.start_web), ("worker", platform.start_worker)]
    skipped = {name for name, left_out in (("monitoring", options.without_monitoring), ("worker", options.without_worker)) if left_out}
    for name, action in steps:
        say(name, "left out" if name in skipped else action())
    if platform.worker_settings() is None:
        say("", "Offer capacity of this machine with: sh scripts/tensorramp.sh worker --name \"Local CPU\" --cpu 2 --memory-gib 2")
    print(f"\nConsole: {platform.url('web')}/console")


def stop(platform, options):
    print(f"Stopping the platform ({platform.name})")
    try:
        active = platform.psql("SELECT count(*) FROM training_jobs j JOIN supervised_jobs s ON s.job_id = j.id WHERE j.state = 'running' AND j.lease_expires_at > now()", platform.config["database"])
        if active != "0":
            say("", f"{active} running jobs will continue from their last checkpoint after the next start.")
    except Problem:
        pass  # the database is stopped already
    for name in ("frontend", "console-api", "worker", "publisher", "mlflow"):
        say(name, platform.end(name))
    if platform.config["compose"] and not options.keep_database:
        platform.compose("stop")
        say("monitoring", "stopped")
        run("docker", "compose", "-f", "compose.yaml", "stop", "-t", "60", "postgres")
        say("database", "stopped")
    print("\nNothing was deleted. Jobs, checkpoints, accounts and metrics are there after the next start.")


def status(platform, options):
    """Exit code 0 only if every service that is set up runs."""
    found = {}
    database = run("docker", "inspect", "-f", "{{.State.Health.Status}}", CONTAINER, check=False, timeout=30).stdout.strip() == "healthy"
    found["database"] = (database, "" if database else "not running")
    if database:
        try:
            current, head = platform.revision()
            found["schema"] = (current == head, current if current == head else f"{current}, needs {head}: run setup")
            wrong = platform.owner("tensorramp.database_roles", "check", check=False)
            found["roles"] = (wrong.returncode == 0, "restricted" if wrong.returncode == 0 else "not as intended: run setup")
        except Problem as problem:
            found["schema"] = (False, str(problem))
    if platform.config["compose"]:
        for name, up in platform.monitoring().items():
            found[name] = (up, platform.url(name) if up else "no answer")
    for name, address in (("mlflow", platform.url("mlflow", "/health")), ("console-api", platform.url("api", "/health")), ("frontend", platform.url("web", "/login"))):
        up = bool(platform.running(name)) and answers(address)
        found[name] = (up, address.rsplit("/", 1)[0] if up else "not running" if not platform.running(name) else "runs but does not answer")
    found["publisher"] = (bool(platform.running("publisher")), "" if platform.running("publisher") else "not running, results wait")
    settings = platform.worker_settings()
    if settings is None:
        found["worker"] = (None, "not set up")
    else:
        up = bool(platform.running("worker")) and database and platform.polls(settings["group_id"], busy=True)
        found["worker"] = (up, f"\"{settings['name']}\", {settings['cpu_millicores'] / 1000:g} cores, {settings['ram_bytes'] / GIB:g} GiB" if up else "not running")
    if options.json:
        print(json.dumps({name: {"running": up, "detail": text} for name, (up, text) in found.items()}, indent=1))
    else:
        for name, (up, text) in found.items():
            say(name, f"{'yes' if up else '-' if up is None else 'NO':<5}{text}")
    return 0 if all(up is not False for up, _ in found.values()) else 1


def worker(platform, options):
    """Offering capacity is a decision of the person at this machine. Whether jobs may use it is decided in the console afterwards."""
    if not (0.25 <= options.cpu <= 256 and 1 <= options.memory_gib <= 4096 and 1 <= options.concurrency <= 16):
        raise Problem("Offer at least 0.25 cores and 1 GiB, and allow 1 to 16 jobs at once")
    platform.start_database()
    image = run("docker", "image", "inspect", "-f", "{{.Id}}", options.image, check=False).stdout.strip()
    if not image:
        raise Problem(f"The worker image {options.image} is missing. It is built with scripts/build_llm_cpu_worker.py; see docs/LOCAL_DEVELOPMENT.md")
    known, wanted = platform.worker_settings(), {"image_id": image, "concurrency": options.concurrency}
    group = str(uuid.uuid4())
    if known and all(known[key] == value for key, value in wanted.items()):
        group = known["group_id"]
    elif known:
        waiting = platform.psql(f"SELECT count(*) FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE s.group_id = '{uuid.UUID(known['group_id'])}' "
                                "AND j.state IN ('queued', 'running')", platform.config["database"])
        if waiting != "0":
            raise Problem(f"{waiting} open jobs belong to the worker with the old image or concurrency. Let them finish or cancel them first.")
        say("note", "Another image or concurrency makes a new target. Withdraw the old one in the console.")
    platform.end("worker")
    cpu, ram = round(options.cpu * 1000), round(options.memory_gib * GIB)
    answer = platform.owner("tensorramp.supervisor", "enroll-cpu-pool", "--cpu-millicores", cpu, "--ram-bytes", ram)
    machine = json.loads(answer.stdout.strip().splitlines()[-1])["worker_id"]
    if platform.psql(f"SELECT 1 FROM scheduling_pools WHERE worker_id = '{uuid.UUID(machine)}'", platform.config["database"]) != "1":
        platform.owner("tensorramp.supervisor", "configure-scheduler", "--worker-id", machine, "--ordering", "priority")
    settings = {"group_id": group, "worker_id": machine, "name": options.name, "cpu_millicores": cpu, "ram_bytes": ram, **wanted, **({"options": options.option} if options.option else {})}
    temporary = platform.home / "worker.json.new"
    temporary.write_text(json.dumps(settings, indent=1) + "\n")
    temporary.replace(platform.home / "worker.json")
    say("capacity", f"{options.cpu:g} cores and {options.memory_gib:g} GiB of this machine")
    say("worker", platform.start_worker())
    say("check", platform.owner("tensorramp.console_admin", "check-target", "--group-id", group, "--name", options.name, timeout=180).stdout.strip())
    print(f"\nAn administrator now approves \"{options.name}\" at {platform.url('web')}/console/management?view=targets")


def administrator(platform, options):
    platform.start_database()
    command = [sys.executable, "-m", "tensorramp.console_admin", options.command, "--username", options.username, *(["--password-stdin"] if options.password_stdin else [])]
    return subprocess.run(command, cwd=ROOT, env=platform.environment(TENSORRAMP_DATABASE_URL=platform.role_url("console_auth"))).returncode


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sh scripts/tensorramp.sh", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--environment", choices=sorted(ENVIRONMENTS), default="development")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup").add_argument("--build", action="store_true", help="build the frontend again")
    begin = commands.add_parser("start")
    begin.add_argument("--without-monitoring", action="store_true")
    begin.add_argument("--without-worker", action="store_true")
    commands.add_parser("stop").add_argument("--keep-database", action="store_true", help="leave the database and the monitoring running")
    commands.add_parser("status").add_argument("--json", action="store_true")
    commands.add_parser("backup")
    for name in ("create-administrator", "reset-password"):
        person = commands.add_parser(name)
        person.add_argument("--username", required=True)
        person.add_argument("--password-stdin", action="store_true")
    offer = commands.add_parser("worker")
    offer.add_argument("--name", required=True, help="how the target is called in the console")
    offer.add_argument("--cpu", type=float, required=True, help="processor cores for jobs")
    offer.add_argument("--memory-gib", type=float, required=True)
    offer.add_argument("--concurrency", type=int, default=2, help="jobs at the same time")
    offer.add_argument("--image", default=WORKER_IMAGE)
    offer.add_argument("--option", action="append", help=argparse.SUPPRESS)  # further options of the supervisor, for tests
    options = parser.parse_args(argv)
    os.umask(0o077)
    platform = Platform(options.environment)
    try:
        if options.command == "backup":
            platform.start_database()
            print(platform.backup().relative_to(ROOT))
            return 0
        action = {"setup": setup, "start": start, "stop": stop, "status": status, "worker": worker}.get(options.command, administrator)
        return action(platform, options) or 0
    except Problem as problem:
        print(f"\n{problem}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

"""Set up, start, check and stop the TensorRamp platform on this machine. Everything listens on 127.0.0.1 only.

setup                 database password, database, migrations (after a backup), restricted roles, private directories; safe to repeat
create-administrator  the first account of the console; asks for its password
worker                offer processor cores and memory of this machine, start the CPU worker, and list it for approval in the console
start                 all services in the right order, each checked before the next
status                what runs, what does not, and what to do about it
stop                  all services in the reverse order; jobs, checkpoints and settings stay
https                 open the console over HTTPS, with a certificate of an authority of its own
remote-workers        let other machines work for this platform: authority, certificate and the server they connect to, always mutual TLS
invite                a one-time invitation for one remote worker
approve-worker        what a remote worker may offer, and list it for approval in the console
alerts                what the local alert receiver was told
mail                  send alerts to people through your mail server, test it, or switch it off
backup                a complete private copy: database, checkpoints, evidence, MLflow, settings
check-backup          compare every file of a backup with its manifest
restore               a backup into an empty environment; it replaces nothing
restore-secrets       decrypt the passwords and keys of a backup into a new private folder

It downloads nothing, creates no default password, never replaces a password or setting, never deletes a volume and starts no GPU job.
Guide: docs/LOCAL_DEVELOPMENT.md
"""
import argparse
import getpass
import hashlib
import json
import os
import secrets
import shlex
import shutil
import signal
import socket
import ssl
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
# The first exists only on the development Mac. scripts/build_cpu_lora_worker.py builds the second one anywhere.
WORKER_IMAGE = "tensorramp-cpu-worker:" + ("managed-llm-fixture-v3" if sys.platform == "darwin" else "lora-py312")
NO_DOCKER = "Docker does not answer. Start it (" + ("open Docker Desktop" if sys.platform == "darwin" else "sudo systemctl start docker") + "), then try again."
GIB = 1024**3
# development is the platform for daily use. acceptance is a second, isolated one for scripts/acceptance.py; it brings its own monitoring.
ENVIRONMENTS = {
    "development": {"database": "tensorramp_dev", "api": 8010, "web": 3100, "mlflow": 5105, "prometheus": 9090, "grafana": 3000, "alerts": 9095, "workers": 9443, "enrollment": 9444, "worker_metrics": 9465, "tracking": ".local/mlflow", "compose": True},
    "acceptance": {"database": "tensorramp_acceptance", "api": 8020, "web": 3120, "mlflow": 5120, "prometheus": 9120, "grafana": 3000, "alerts": 9125, "workers": 9543, "enrollment": 9544, "worker_metrics": 9565,
                   "tracking": ".local/platform/acceptance/mlflow", "compose": False},
    # the empty place into which a backup is restored to look at it, or to take over
    "restored": {"database": "tensorramp_restored", "api": 8030, "web": 3130, "mlflow": 5130, "prometheus": 9130, "grafana": 3000, "alerts": 9135, "workers": 9643, "enrollment": 9644, "worker_metrics": 9665,
                 "tracking": ".local/platform/restored/mlflow", "compose": False},
    # for demonstrations and recordings: a copy of the registered experiments, then its own accounts, worker and jobs (scripts/demo.py)
    "demo": {"database": "tensorramp_demo", "api": 8050, "web": 3150, "mlflow": 5150, "prometheus": 9150, "grafana": 3050, "alerts": 9155, "workers": 9743, "enrollment": 9744, "worker_metrics": 9765,
             "tracking": ".local/platform/demo/mlflow", "compose": False}}


class Problem(Exception):
    """Something the person has to decide or repair. Shown without a traceback."""


def run(*command, check=True, timeout=300, **options):
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=timeout, cwd=options.pop("cwd", ROOT), **options)
    if check and done.returncode:
        lines = [line for line in (done.stderr or done.stdout).strip().splitlines() if line.strip() and not line.startswith("(Background on this error")]
        raise Problem(f"{Path(str(command[0])).name} failed: {lines[-1][:300] if lines else 'no message'}")
    return done


def answers(url, host=None):
    try:
        request = urllib.request.Request(url, headers={"Host": host} if host else {})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2):
            return True
    except (OSError, ValueError):
        return False


def private(path, text):
    """Write a new private file. An existing one is never replaced."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(text)


SERVICES = ("https", "frontend", "console-api", "worker", "worker-server", "publisher", "mlflow", "alerts")  # in the order in which they end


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
            raise Problem(NO_DOCKER)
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

    def https(self):
        """{"name", "port", "address", "private_network", "own"} if the console is used over HTTPS."""
        path = self.home / "https.json"
        return json.loads(path.read_text()) if path.exists() else None

    def web_host(self):
        settings = self.https()
        return settings["name"] + ("" if settings["port"] == 443 else f":{settings['port']}") if settings else None

    def origin(self):
        return f"https://{self.web_host()}" if self.https() else self.url("web")

    def web_answers(self, path="/api/console/v1/session"):
        """Behind HTTPS the frontend answers only to the public name, so that nobody can use it without the edge."""
        return answers(self.url("web", path), self.web_host())

    def edge_answers(self):
        """Whether our own edge answers there: it must show exactly the certificate it was given."""
        settings = self.https()
        content = (self.home / "tls/server.pem").read_text()
        start, end = content.index("-----BEGIN CERTIFICATE"), content.index("-----END CERTIFICATE-----") + len("-----END CERTIFICATE-----")
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # replaced by the comparison below, which is stricter
            with socket.create_connection((settings["address"], settings["port"]), timeout=2) as plain, context.wrap_socket(plain, server_hostname=settings["name"]) as stream:
                if stream.getpeercert(binary_form=True) != ssl.PEM_cert_to_DER_cert(content[start:end]):
                    return False
                stream.sendall(f"GET /api/console/v1/session HTTP/1.1\r\nHost: {self.web_host()}\r\nConnection: close\r\n\r\n".encode())
                return stream.recv(12).startswith(b"HTTP/1.1 200")
        except OSError:
            return False

    def worker_settings(self):
        path = self.home / "worker.json"
        return json.loads(path.read_text()) if path.exists() else None

    def mlflow_password(self):
        path = self.home / "mlflow-password"
        if not path.exists():
            private(path, secrets.token_urlsafe(32))
        return path

    def start_mlflow(self):
        home = ROOT / ".local/mlflow-venv"
        if not (home / "bin/python").exists():
            return "not installed, results wait in the database"
        self.tracking.mkdir(parents=True, exist_ok=True)
        environment = self.environment(PATH=f"{home}/bin:/usr/bin:/bin", PYTHONPATH="", MLFLOW_DISABLE_TELEMETRY="true", TENSORRAMP_MLFLOW_PASSWORD_FILE=str(self.mlflow_password()))
        return self.launch("mlflow", [home / "bin/python", "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", self.config["mlflow"], "--workers", 1, "--gunicorn-opts", "-c " + shlex.quote(str(ROOT / "backend/tensorramp/mlflow_guard.py")), "--backend-store-uri",
                                      f"sqlite:///{self.tracking}/mlflow.db", "--default-artifact-root", self.tracking / "artifacts", "--no-serve-artifacts"],
                           environment, check=lambda: answers(self.url("mlflow", "/health")), port=self.config["mlflow"], cwd=self.tracking, seconds=90)

    def start_publisher(self):
        return self.launch("publisher", [sys.executable, "-m", "tensorramp.tracking_cli", "watch"],
                           self.environment(TENSORRAMP_DATABASE_URL=self.role_url("tracking"), TENSORRAMP_MLFLOW_TRACKING_URI=self.url("mlflow"), TENSORRAMP_MLFLOW_PASSWORD_FILE=str(self.mlflow_password())), check=lambda: True)

    def start_api(self):
        roles = {f"TENSORRAMP_CONSOLE_{name}_DATABASE_URL": self.role_url(f"console_{name.lower()}") for name in ("READ", "AUTH", "CHANGES")}
        return self.launch("console-api", [sys.executable, "-m", "tensorramp.console_api", "--port", self.config["api"], "--environment", self.name, "--origin", self.origin()],
                           self.environment(**roles, **{f"TENSORRAMP_CONSOLE_{name.upper()}_URL": self.url(name) for name in ("mlflow", "prometheus", "grafana")}),
                           check=lambda: answers(self.url("api", "/health")), port=self.config["api"])

    def start_web(self):
        node = shutil.which("node")
        if not node or not (ROOT / "frontend/.next/BUILD_ID").exists():
            raise Problem("The frontend is not built. Run: sh scripts/tensorramp.sh setup")
        return self.launch("frontend", [node, "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", self.config["web"]],
                           self.environment(TENSORRAMP_CONSOLE_API=self.url("api"), NEXT_TELEMETRY_DISABLED=1, **({"TENSORRAMP_PUBLIC_ORIGIN": self.origin()} if self.https() else {})),
                           check=self.web_answers, port=self.config["web"], cwd=ROOT / "frontend")

    def start_edge(self):
        settings = self.https()
        if settings is None:
            return "not set up, the console uses http on this machine"
        if not settings["own"]:
            from tensorramp import console_tls
            console_tls.ensure(self.home / "tls", settings["name"])  # renews in time
        return self.launch("https", [shutil.which("node"), "server/edge.ts", "--name", settings["name"], "--port", settings["port"], "--address", settings["address"], "--upstream", self.url("web"),
                                     "--identity", self.home / "tls/server.pem", *(["--private-network"] if settings["private_network"] else [])],
                           self.environment(), check=self.edge_answers, cwd=ROOT / "frontend", seconds=20)

    def start_alerts(self):
        return self.launch("alerts", [sys.executable, "-m", "tensorramp.alert_receiver", "serve", "--port", self.config["alerts"], "--prometheus", self.url("prometheus"),
                                      "--directory", self.folder("alerts"), *(["--mail", self.home / "mail/mail.json"] if (self.home / "mail/mail.json").exists() else [])], self.environment(), check=lambda: answers(self.url("alerts", "/-/ready")), port=self.config["alerts"], seconds=20)

    def remote(self):
        """{"name", "address", "private_network", "enrollment"} if other machines may work for this platform."""
        path = self.home / "remote-workers.json"
        return json.loads(path.read_text()) if path.exists() else None

    def worker_server_certificate(self, settings):
        """Creates the authority once and renews the certificate of the server in time. The authority is never replaced."""
        from cryptography import x509
        from tensorramp import pki
        folder = self.folder("pki")
        if not (folder / "ca.key").exists():
            pki.Authority.create(folder)
        path = folder / "server.pem"
        names = sorted({settings["name"], settings["address"]})
        if path.exists():
            found = x509.load_pem_x509_certificate(path.read_bytes())
            held = found.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if (found.not_valid_after_utc - datetime.now(timezone.utc)).days >= 14 and names == sorted(str(name.value) for name in held):
                return found
        pki.write_private(path, pki.Authority.load(folder).issue_server(names, 60))
        return x509.load_pem_x509_certificate(path.read_bytes())

    def start_worker_server(self):
        """The scheduler and checkpoint store for workers on other machines. Every connection needs a certificate of our authority."""
        settings, targets = self.remote(), ROOT / "observability/prometheus/targets/worker-server-platform.json"
        if self.config["compose"]:  # Prometheus reads this file again by itself
            wanted = json.dumps([{"targets": [f"host.docker.internal:{self.config['worker_metrics']}"], "labels": {"environment": self.name}}] if settings else []) + "\n"
            if settings or targets.exists():
                targets.write_text(wanted)
                targets.chmod(0o644)
        if settings is None:
            return "not set up"
        self.worker_server_certificate(settings)
        port, address = self.config["worker_metrics"], settings["address"]
        return self.launch("worker-server", [
            sys.executable, "-m", "tensorramp.remote_server", "--pki", self.home / "pki", "--store", self.home / "store", "--host", address, "--port", self.config["workers"],
            "--metrics-port", port, *(["--private-network"] if settings["private_network"] else []), *(["--enrollment-port", self.config["enrollment"]] if settings["enrollment"] else [])],
            self.environment(TENSORRAMP_DATABASE_URL=self.role_url("scheduler")), check=lambda: answers(f"http://127.0.0.1:{port}/ready"), port=port)

    def start_worker(self):
        """The scheduler of the pool and the supervisor of its containers are one service."""
        settings = self.worker_settings()
        if settings is None:
            return "not set up"
        if not self.running("worker"):
            self.check_sharing()
        return self.launch("worker", [
            sys.executable, "-m", "tensorramp.supervisor", "watch", "--group-id", settings["group_id"], "--store", self.folder("store"), "--staging-root", self.folder("staging"),
            "--log-root", self.folder("worker-logs"), "--runtime", "resource-cpu", "--image-id", settings["image_id"], "--cpu-worker-id", settings["worker_id"],
            "--scheduler-pool-id", settings["worker_id"], "--concurrency", settings["concurrency"], *settings.get("options", [])],
            self.environment(TENSORRAMP_DATABASE_URL=self.role_url("scheduler")), check=lambda: self.polls(settings["group_id"]))

    def check_sharing(self):
        """Docker Desktop may go on seeing an old folder after a new one got its name, for example after a restore. Every job would then
        end as expired without a visible reason. A look from a container refreshes the view; this looks and compares."""
        image = run("docker", "inspect", "-f", "{{.Image}}", CONTAINER).stdout.strip()
        marker = self.folder("staging") / f"probe-{uuid.uuid4().hex}"
        marker.mkdir(mode=0o700)

        def sees(folder, path):
            return run("docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--user", f"{os.getuid()}:{os.getgid()}", "--entrypoint", "sh",
                       "--mount", f"type=bind,src={folder},dst=/look,readonly", image, "-c", 'ls /look >/dev/null; test -d "/look/$0"', path, check=False, timeout=60).returncode == 0
        try:
            for _ in range(5):
                if sees(marker, "."):  # the very kind of mount a job needs
                    return
                sees(self.home, f"staging/{marker.name}")
                time.sleep(1)
        finally:
            marker.rmdir()
        raise Problem("Docker does not see new folders of this platform, so no job could start. Restart Docker, then try again.")

    def polls(self, group, busy=False):
        """Whether the scheduler asks for work. A full worker does not ask, so `busy` also accepts a job that runs there."""
        running = ("OR EXISTS (SELECT 1 FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id WHERE s.group_id = g.id AND j.state = 'running' AND j.lease_expires_at > now())"
                   if busy else "")
        return self.psql(f"SELECT coalesce(g.scheduler_poll_until > now(), false) {running} FROM supervisor_groups g WHERE g.id = '{uuid.UUID(group)}'", self.config["database"]) == "t"

    def compose(self, *arguments, **options):
        files = ["-f", "compose.observability.yaml"]
        if sys.platform == "linux":  # Docker Engine without the network and file sharing of Docker Desktop
            files += ["-f", "compose.observability.linux.yaml"]
            options.setdefault("env", {**os.environ, "TENSORRAMP_UID": str(os.getuid()), "TENSORRAMP_GID": str(os.getgid())})
        return run("docker", "compose", *files, *arguments, **options)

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


def refuse_unfinished(platform):
    import platform_recovery
    if platform_recovery.unfinished(platform.home, platform.owner_url()):
        raise Problem("A restore into this platform did not finish. Repeat the restore command; nothing is started before it is complete.")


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
        raise Problem(NO_DOCKER)
    needed = [line.split("image:")[1].strip() for name in ("compose.yaml", "compose.observability.yaml") for line in (ROOT / name).read_text().splitlines()
              if line.strip().startswith("image:") and "tensorramp-" not in line] if platform.config["compose"] else []
    missing = [name for name in needed if run("docker", "image", "inspect", name, check=False).returncode]
    if missing:
        raise Problem("Images are missing, and this command downloads nothing. Run first: " + "; ".join(f"docker pull {name}" for name in missing))
    platform.start_database()
    refuse_unfinished(platform)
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
    refuse_unfinished(platform)
    say("database", "running")
    current, head = platform.revision()
    if current != head:
        raise Problem(f"The database has revision {current}, this version needs {head}. Run setup first; it makes a backup.")
    steps = [("alerts", platform.start_alerts), ("monitoring", platform.start_monitoring), ("mlflow", platform.start_mlflow), ("publisher", platform.start_publisher), ("console-api", platform.start_api),
             ("frontend", platform.start_web), ("https", platform.start_edge), ("worker-server", platform.start_worker_server), ("worker", platform.start_worker)]
    skipped = {name for name, left_out in (("monitoring", options.without_monitoring), ("alerts", options.without_monitoring), ("worker", options.without_worker), ("worker-server", options.without_worker)) if left_out}
    for name, action in steps:
        say(name, "left out" if name in skipped else action())
    if platform.worker_settings() is None and platform.remote() is None:
        say("", "Offer capacity of this machine with: sh scripts/tensorramp.sh worker --name \"Local CPU\" --cpu 2 --memory-gib 2")
    print(f"\nConsole: {platform.origin()}/console")


def stop(platform, options):
    print(f"Stopping the platform ({platform.name})")
    try:
        active = platform.psql("SELECT count(*) FROM training_jobs j JOIN supervised_jobs s ON s.job_id = j.id WHERE j.state = 'running' AND j.lease_expires_at > now()", platform.config["database"])
        if active != "0":
            say("", f"{active} running jobs will continue from their last checkpoint after the next start.")
    except Problem:
        pass  # the database is stopped already
    for name in SERVICES:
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
    for name, address in (("mlflow", platform.url("mlflow", "/health")), ("console-api", platform.url("api", "/health")), ("frontend", platform.url("web", "/login")),
                          ("alerts", platform.url("alerts", "/-/ready"))):
        up = bool(platform.running(name)) and answers(address, platform.web_host() if name == "frontend" else None)
        found[name] = (up, "/".join(address.split("/")[:3]) if up else "not running" if not platform.running(name) else "runs but does not answer")
    if platform.https():
        up = bool(platform.running("https")) and platform.edge_answers()
        found["https"] = (up, platform.origin() if up else "not running")
    found["publisher"] = (bool(platform.running("publisher")), "" if platform.running("publisher") else "not running, results wait")
    remote = platform.remote()
    if remote:
        up = bool(platform.running("worker-server")) and answers(f"http://127.0.0.1:{platform.config['worker_metrics']}/ready")
        found["worker-server"] = (up, f"{remote['address']}:{platform.config['workers']}" + (", enrollment is open" if remote["enrollment"] else "") if up else "not running")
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
    print(f"\nAn administrator now approves \"{options.name}\" at {platform.origin()}/console/management?view=targets")


def https(platform, options):
    """The console over HTTPS. It changes what this platform serves, never what this machine or a browser trusts."""
    path = platform.home / "https.json"
    running = [name for name in ("https", "frontend", "console-api") if platform.running(name)]
    if options.off:
        settings = None
    else:
        from tensorramp import console_tls, pki
        from tensorramp.remote_server import check_exposure
        try:
            check_exposure(options.address, options.private_network)
            console_tls.host_name(options.name)
            if not 1 <= options.port <= 65535:
                raise ValueError("The port must be between 1 and 65535")
            if options.certificate:
                content = console_tls.own(options.certificate.read_bytes(), options.name)
                platform.folder("tls")
                pki.write_private(platform.home / "tls/server.pem", content)
                found, done = console_tls.certificate(content), "yours"
            else:
                found, done = console_tls.ensure(platform.home / "tls", options.name)
        except (ValueError, OSError) as error:
            raise Problem(str(error))
        settings = {"name": options.name, "port": options.port, "address": options.address, "private_network": options.private_network, "own": bool(options.certificate)}
        say("certificate", f"{done}, for {options.name}, until {found.not_valid_after_utc:%Y-%m-%d}")
    for name in running:
        platform.end(name)
    if settings:
        temporary = platform.home / "https.json.new"
        temporary.write_text(json.dumps(settings, indent=1) + "\n")
        temporary.replace(path)
    else:
        path.unlink(missing_ok=True)
    if running:
        for name, action in (("console-api", platform.start_api), ("frontend", platform.start_web), ("https", platform.start_edge)):
            say(name, action())
    print(f"\nConsole: {platform.origin()}/console. Everybody has to sign in again, because the cookie belongs to the address.")
    if settings and not options.certificate:
        print(f"A browser warns until it trusts {(platform.home / 'tls/ca.pem').relative_to(ROOT)}. Whether to trust it is your decision; it can only vouch for {options.name}.")


def remote_workers(platform, options):
    """Whether other machines may connect, and whether new ones may join. Nothing that already joined changes."""
    from tensorramp import console_tls
    from tensorramp.remote_server import check_exposure
    path, before = platform.home / "remote-workers.json", platform.remote()
    if options.off:
        settings = None
    elif options.close_enrollment:
        if before is None:
            raise Problem("Remote workers are not set up")
        settings = {**before, "enrollment": False}
    else:
        try:
            check_exposure(options.address, options.private_network)
            console_tls.host_name(options.name)
        except ValueError as error:
            raise Problem(str(error))
        settings = {"name": options.name, "address": options.address, "private_network": options.private_network, "enrollment": True}
    platform.role_url("scheduler")
    platform.end("worker-server")
    if settings:
        found = platform.worker_server_certificate(settings)
        say("certificate", f"for {settings['name']}, until {found.not_valid_after_utc:%Y-%m-%d}, renewed by start")
        temporary = platform.home / "remote-workers.json.new"
        temporary.write_text(json.dumps(settings, indent=1) + "\n")
        temporary.replace(path)
    else:
        path.unlink(missing_ok=True)
    say("worker-server", platform.start_worker_server())
    if settings and settings["enrollment"]:
        print(f"\nWorkers connect to https://{settings['name']}:{platform.config['workers']} and join at https://{settings['name']}:{platform.config['enrollment']}.\n"
              "Next: invite. After the last worker has joined: remote-workers --close-enrollment")


def invite(platform, options):
    if platform.remote() is None:
        raise Problem("Set up remote workers first")
    target = options.output.resolve()
    again = ["invite-again", "--agent-id", options.agent_id] if options.agent_id else ["invite"]
    print(platform.owner("tensorramp.remote_admin", *again, "--pki", platform.home / "pki", "--output", target).stdout.strip())
    say("invitation", f"{target}, valid for 15 minutes and one worker. Move it over a channel you trust, then delete it")


def approve_worker(platform, options):
    """The image must also be on this machine: it is tried here once to learn which workloads it can run."""
    if not (0.25 <= options.cpu <= 256 and 1 <= options.memory_gib <= 4096):
        raise Problem("Approve at least 0.25 cores and 1 GiB")
    found = run("docker", "image", "inspect", "-f", '{{.Id}} {{index .Config.Labels "org.tensorramp.preemption"}}', options.image, check=False).stdout.split()
    if not found:
        raise Problem(f"The worker image {options.image} is not on this machine, so it cannot be checked")
    added = platform.owner("tensorramp.remote_admin", "add-pool", "--agent-id", options.agent_id, "--cpu-millicores", round(options.cpu * 1000), "--ram-bytes", round(options.memory_gib * GIB),
                           "--image-id", found[0], "--store", platform.home / "store", *(["--priority"] if "checkpoint-boundary-v1" in found else [])).stdout.split()
    group = added[added.index("group") + 1]
    say("capacity", f"{options.cpu:g} cores and {options.memory_gib:g} GiB of worker {options.agent_id}")
    say("image", found[0])
    say("target", group)
    say("check", platform.owner("tensorramp.console_admin", "check-target", "--group-id", group, "--name", options.name, timeout=180).stdout.strip())
    print(f"\nAn administrator now approves \"{options.name}\" at {platform.origin()}/console/management?view=targets")


def mail(platform, options):
    """Alerts by e-mail. Only this command and the alert receiver ever contact the mail server."""
    from tensorramp import alert_mail, alert_receiver
    folder = platform.home / "mail"
    path = folder / "mail.json"
    if options.test:
        if not path.exists():
            raise Problem("No mail server is set up")
        return alert_receiver.main(["test-mail", "--mail", str(path)])
    if options.off:
        for name in ("mail.json", "mail-password"):
            (folder / name).unlink(missing_ok=True)
    else:
        if not options.host or not options.sender or not options.to:
            raise Problem("Name at least --host, --from and --to")
        values = {"host": options.host, "port": options.port or {"starttls": 587, "tls": 465, "none": 25}[options.security], "security": options.security, "sender": options.sender,
                  "recipients": options.to, "environment": platform.name}
        if options.ca_file:
            values["ca_file"] = str(options.ca_file.resolve())
        password = None
        if options.username:
            values["username"] = options.username
            password = sys.stdin.readline().rstrip("\n") if options.password_stdin else getpass.getpass("Password for the mail server: ")
            if not password:
                raise Problem("The password is empty")
        try:
            alert_mail.Settings(values, password)
        except ValueError as error:
            raise Problem(str(error))
        platform.folder("mail")
        for name, content in (("mail-password", password), ("mail.json", json.dumps(values, indent=1) + "\n")):
            temporary = folder / f"{name}.new"
            temporary.unlink(missing_ok=True)
            if content is None:
                (folder / name).unlink(missing_ok=True)
            else:
                private(temporary, content)
                temporary.replace(folder / name)
    if platform.running("alerts"):
        platform.end("alerts")
        say("alerts", platform.start_alerts())
    print("\nAlerts stay on this machine." if options.off else f"\nNow send one message: sh scripts/tensorramp.sh{'' if platform.name == 'development' else ' --environment ' + platform.name} mail --test")


def mlflow_version():
    done = run(ROOT / ".local/mlflow-venv/bin/python", "-c", "from importlib.metadata import version; print(version('mlflow'))", check=False) if (ROOT / ".local/mlflow-venv/bin/python").exists() else None
    return done.stdout.strip() if done and done.returncode == 0 else None


def passphrase(options, again):
    if options.passphrase_stdin:
        return sys.stdin.readline().rstrip("\n")
    value = getpass.getpass("Passphrase for the secrets (at least 12 characters): ")
    if again and getpass.getpass("Again: ") != value:
        raise Problem("The two passphrases differ")
    return value


BACKUP_KEY = ROOT / ".local/backup-key"  # never inside a backup: who can change a backup must not be able to prove it


def backup_key(options=None):
    path = getattr(options, "key", None) or BACKUP_KEY
    if path is BACKUP_KEY and options is None and not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        private(path, secrets.token_hex(32) + "\n")
    return path.read_text().strip().encode() if path.exists() else None


def backup(platform, options):
    import platform_recovery as recovery
    platform.start_database()
    if options.database_only:
        print(platform.backup().relative_to(ROOT))
        return
    target = options.output.resolve() if options.output else ROOT / ".local/backups" / f"platform-{platform.name}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    files = {".env": ROOT / ".env", **{f"{folder}/{path.name}": path for folder in ("credentials", "tls", "pki", "mail") for path in sorted((platform.home / folder).glob("*"))}}
    if platform.config["compose"]:
        files.update({f"observability/{path.name}": path for path in (ROOT / ".local/observability").glob("*") if path.name in ("tensorramp_monitor-url", "grafana-admin-password")})
    for folder in options.secret_folder or ():
        if not folder.is_dir():
            raise Problem(f"{folder} is not a folder")
        files.update({f"{folder.name}/{path.name}": path for path in sorted(folder.iterdir())})
    word = None if options.without_secrets else passphrase(options, True)
    manifest = recovery.back_up(url=platform.owner_url(), container=CONTAINER, owner=OWNER, target=target, root=ROOT, tracking=platform.tracking, environment=platform.name,
                                settings=[platform.home / name for name in ("worker.json", "https.json", "remote-workers.json")], secret_files=sorted(files.items()), passphrase=word,
                                evidence=not options.without_evidence, mlflow_version=mlflow_version(), key=backup_key())
    say("backup", str(target.relative_to(ROOT) if ROOT in target.parents else target))
    say("content", f"{sum(rows for rows, _ in manifest['database']['tables'].values())} rows, {len(manifest['files'])} files, {sum(size for size, _ in manifest['files'].values()) / 1e6:.1f} MB, {manifest['seconds']} s")
    if manifest["left_out"]:
        say("left out", f"{len(manifest['left_out'])} registered evidence files")
    say("secrets", "encrypted with your passphrase; without it nobody can read them" if word else "NOT included: " + ", ".join(manifest["secrets"]["names"]))
    say("manifest", recovery.digest(target / "manifest.json"))
    print("\nKeep the last line in another place: it proves later that the backup was not changed.")


def check_backup(platform, options):
    import platform_recovery as recovery
    recovery.prove(options.backup.resolve(), expected=options.manifest, key=backup_key(options), unproven=options.accept_unproven)
    manifest = recovery.check(options.backup.resolve(), options.manifest)
    say("backup", f"of {manifest['environment']}, {manifest['created_at']}, revision {manifest['database']['revision']}")
    say("files", f"{len(manifest['files'])} are complete and unchanged")


def restore(platform, options):
    """Always an empty environment. Without --take-over the original may go on; the restored platform then runs no jobs."""
    import platform_recovery as recovery
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    source = options.backup.resolve()
    recovery.prove(source, expected=options.manifest, key=backup_key(options), unproven=options.accept_unproven)
    manifest = recovery.check(source, options.manifest)
    platform.start_database()
    original = manifest["environment"]
    if options.take_over and original in ENVIRONMENTS and original != platform.name and Platform(original).running("worker"):
        raise Problem(f"The worker of {original} still runs. Two platforms must never manage the same jobs. Stop it first.")
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    scripts = ScriptDirectory.from_config(config)
    found = recovery.restore(source, url=platform.owner_url(), container=CONTAINER, owner=OWNER, home=platform.home, tracking=platform.tracking, head=scripts.get_current_head(),
                             known_revisions={script.revision for script in scripts.walk_revisions()}, mlflow_version=mlflow_version(), keep_workers=options.keep_remote_workers, expected=options.manifest,
                             key=backup_key(options), unproven=options.accept_unproven)
    say("backup", f"of {found['from_environment']}, {found['backup_of']}")
    say("database", f"{platform.config['database']}, every table as in the backup")
    if found["migrate"]:
        platform.owner("alembic", "upgrade", "head")
        say("migrations", f"{manifest['database']['revision']} to {scripts.get_current_head()}")
    say("roles", platform.owner("tensorramp.database_roles", "apply", "--directory", platform.folder("credentials")).stdout.strip().splitlines()[0])
    for name in ("store", "staging", "worker-logs", "logs", "run", "tmp"):
        platform.folder(name)
    platform.owner("tensorramp.remote_admin", "register-store", "--store", platform.home / "store")
    compared, problems = recovery.verify(platform.owner_url())
    say("files", f"{compared} registered files compared, {len(problems)} differ or are missing" + (f" ({found['left_out']} were left out of the backup)" if found["left_out"] else ""))
    say("sign-in", f"{found['sessions_ended']} sessions ended. Accounts have the passwords, roles and locks of {found['backup_of']}; repeat later changes")
    if not options.keep_remote_workers:
        say("workers", f"{found['worker_identities_revoked']} remote workers need a new invitation")
    saved = source / "settings/worker.json"
    if options.take_over and saved.exists():
        settings = json.loads(saved.read_text())
        here = run("docker", "info", "--format", "{{.ID}}").stdout.strip()
        if found["daemons"] and here not in found["daemons"]:
            say("worker", "this is another machine: offer its capacity with the command worker. Jobs that were running on the old one stay held, because their end cannot be proven")
        else:
            busy = [name for name in found["held_containers"] if run("docker", "inspect", "-f", "{{.State.Running}}", name, check=False).stdout.strip() == "true"]
            if busy:
                raise Problem(f"{len(busy)} containers of the original platform still run. The data is restored, but without a worker. Stop the original for good, then use the command worker.")
            private(platform.home / "worker.json", json.dumps(settings, indent=1) + "\n")
            say("worker", f"\"{settings['name']}\" continues here, with {len(found['held_containers'])} interrupted executions to clear up")
    elif saved.exists():
        say("worker", "not taken over; this platform is for looking at the data. The original keeps its jobs")
    say("seconds", ", ".join(f"{name} {value}" for name, value in found["seconds"].items()))
    if problems and not found["left_out"]:
        raise Problem("Restored, but these registered files are not as recorded: " + ", ".join(problems[:10]))
    print(f"\nNext: sh scripts/tensorramp.sh{'' if platform.name == 'development' else ' --environment ' + platform.name} start")


def restore_secrets(platform, options):
    import platform_recovery as recovery
    recovery.prove(options.backup.resolve(), expected=options.manifest, key=backup_key(options), unproven=options.accept_unproven)
    recovery.check(options.backup.resolve(), options.manifest)
    if options.to.exists():
        raise Problem("The folder exists already")
    names = recovery.restore_secrets(options.backup.resolve(), passphrase(options, False), options.to.resolve())
    say("secrets", f"{len(names)} files in {options.to}: {', '.join(names)}")


def alerts(platform, options):
    from tensorramp import alert_receiver
    alert_receiver.show(platform.home / "alerts")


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
    secure = commands.add_parser("https")
    secure.add_argument("--name", default="localhost", help="the name or private address people type into the browser")
    secure.add_argument("--port", type=int, default=3443)
    secure.add_argument("--address", default="127.0.0.1", help="where it listens; another machine reaches it only with a private address and --private-network")
    secure.add_argument("--private-network", action="store_true")
    secure.add_argument("--certificate", type=Path, help="your own certificate, chain and key in one PEM file")
    secure.add_argument("--off", action="store_true", help="back to http on this machine")
    others = commands.add_parser("remote-workers")
    others.add_argument("--name", default="localhost", help="the name or private address under which workers find this machine")
    others.add_argument("--address", default="127.0.0.1", help="where the server listens; another machine reaches it only with a private address and --private-network")
    others.add_argument("--private-network", action="store_true")
    others.add_argument("--close-enrollment", action="store_true", help="no further worker can join; those that joined go on")
    others.add_argument("--off", action="store_true")
    join = commands.add_parser("invite")
    join.add_argument("--output", type=Path, required=True, help="a new private folder")
    join.add_argument("--agent-id", help="invite a known worker again; this ends its present identity")
    trust = commands.add_parser("approve-worker")
    trust.add_argument("--agent-id", required=True)
    trust.add_argument("--name", required=True, help="how the target is called in the console")
    trust.add_argument("--cpu", type=float, required=True)
    trust.add_argument("--memory-gib", type=float, required=True)
    trust.add_argument("--image", default=WORKER_IMAGE)
    commands.add_parser("alerts")
    post = commands.add_parser("mail")
    post.add_argument("--host")
    post.add_argument("--port", type=int, help="default: 587 for starttls, 465 for tls")
    post.add_argument("--security", choices=("starttls", "tls", "none"), default="starttls", help="none only for a server on this machine")
    post.add_argument("--from", dest="sender")
    post.add_argument("--to", action="append")
    post.add_argument("--username", help="asks for the password, which is stored in a private file")
    post.add_argument("--password-stdin", action="store_true")
    post.add_argument("--ca-file", type=Path, help="the authority of a mail server of your own")
    post.add_argument("--test", action="store_true", help="send one message now")
    post.add_argument("--off", action="store_true")
    save = commands.add_parser("backup")
    save.add_argument("--output", type=Path, help="a new folder, for example on another disk")
    save.add_argument("--database-only", action="store_true")
    save.add_argument("--without-evidence", action="store_true", help="leave out the registered result files")
    save.add_argument("--without-secrets", action="store_true", help="leave out passwords and keys")
    save.add_argument("--secret-folder", type=Path, action="append", help="a further folder with keys, for example the authority of remote workers")
    back = commands.add_parser("restore")
    back.add_argument("--take-over", action="store_true", help="continue the jobs of the original, which must never run again")
    back.add_argument("--keep-remote-workers", action="store_true", help="only if no worker was revoked since the backup")
    unlock = commands.add_parser("restore-secrets")
    unlock.add_argument("--to", type=Path, required=True)
    for command in (back, unlock, commands.add_parser("check-backup")):
        command.add_argument("backup", type=Path)
        command.add_argument("--manifest", help="the SHA-256 that was printed with the backup")
        command.add_argument("--key", type=Path, help="the backup key of the platform that made it, if that was another machine")
        command.add_argument("--accept-unproven", action="store_true", help="a backup from before backups were signed; only if you know where it was")
    for command in (save, unlock):
        command.add_argument("--passphrase-stdin", action="store_true")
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
        action = {"setup": setup, "start": start, "stop": stop, "status": status, "worker": worker, "https": https, "alerts": alerts, "remote-workers": remote_workers, "invite": invite, "approve-worker": approve_worker, "mail": mail, "backup": backup,
                  "check-backup": check_backup, "restore": restore, "restore-secrets": restore_secrets}.get(options.command, administrator)
        return action(platform, options) or 0
    except Exception as problem:
        if not isinstance(problem, Problem) and type(problem).__name__ != "RecoveryError":
            raise
        print(f"\n{problem}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

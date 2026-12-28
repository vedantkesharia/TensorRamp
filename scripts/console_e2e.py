"""Browser tests of the console against real services on this machine.

Two consoles run next to each other: one on a temporary copy of the development registry, and one on the local test database with a
real CPU supervisor (real containers, leases, checkpoints) and a real MLflow server with its own empty store. Accounts get random
passwords and are disabled at the end. Nothing is written to the development registry, its MLflow store or the monitoring stack.

    python scripts/console_e2e.py                       build the frontend and run all browser tests
    python scripts/console_e2e.py -- --grep "lifecycle"  the rest goes to Playwright
    python scripts/console_e2e.py --shell "command"      run a command instead, for example to take screenshots
"""
import argparse
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("backend", "ml", "tests")]
GIB = 1024**3
TARGET = "Local CPU containers"


def wait_for(url, seconds=60):
    for _ in range(seconds * 4):
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except OSError:
            time.sleep(0.25)
    raise SystemExit(f"{url} did not start")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--shell", help="run this instead of Playwright")
    parser.add_argument("--timings", help="write the times of the finished jobs of this run to this file")
    parser.add_argument("--image", default=os.getenv("TENSORRAMP_TEST_LLM_WORKER_IMAGE_ID"), help="image ID of the CPU worker that has both workloads")
    parser.add_argument("rest", nargs="*")
    options = parser.parse_args()
    development, testing = os.environ["TENSORRAMP_DATABASE_URL"], os.environ["TENSORRAMP_TEST_DATABASE_URL"]
    if not options.image:
        parser.error("--image or TENSORRAMP_TEST_LLM_WORKER_IMAGE_ID is needed")

    from sqlalchemy import create_engine, delete, select, text
    from sqlalchemy.orm import Session
    from observability_support import disposable_postgres
    from tensorramp import console_auth as auth, console_commands as commands, physical_cpu, resources
    from tensorramp.admission import configure_tenant
    from tensorramp.models import ConsoleAccount, ResourceReservation, SchedulingPool, SupervisorGroup
    from tensorramp.scheduling import configure_pool
    from tensorramp.tracking import drain_outbox

    environment = {**os.environ, "PYTHONPATH": f"{ROOT}/backend:{ROOT}/ml", "PYTHONDONTWRITEBYTECODE": "1", "NEXT_TELEMETRY_DISABLED": "1",
                   "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"}
    if not options.skip_build:
        subprocess.run(["npm", "run", "-s", "build"], cwd=ROOT / "frontend", env=environment, check=True, stdout=subprocess.DEVNULL)
    started, stopping, code = [], threading.Event(), 1
    (ROOT / ".local/console-e2e").mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=ROOT / ".local/console-e2e"))  # the supervisor accepts only the workspace

    def run(name, command, cwd=ROOT, **extra):
        with (folder / f"{name}.log").open("w") as log:
            process = subprocess.Popen([str(part) for part in command], cwd=cwd, env={**environment, **extra}, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        started.append(process)
        return process

    def console(name, url, web, label):
        api = free_port()
        run(f"api-{name}", [sys.executable, "-m", "tensorramp.console_api", "--port", api, "--environment", label, "--origin", f"http://127.0.0.1:{web}"],
            TENSORRAMP_DATABASE_URL=url, TENSORRAMP_CONSOLE_MLFLOW_URL=tracking_url)
        run(f"web-{name}", ["node", "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", web], cwd=ROOT / "frontend",
            TENSORRAMP_CONSOLE_API=f"http://127.0.0.1:{api}", TENSORRAMP_DATABASE_URL="", TENSORRAMP_TEST_DATABASE_URL="")
        wait_for(f"http://127.0.0.1:{web}/api/console/v1/session")

    engine = create_engine(testing)
    group, accounts, worker = str(uuid.uuid4()), {}, None
    tenants = [str(uuid.uuid4()), str(uuid.uuid4())]

    def account(session, name, role, granted=()):
        password = secrets.token_urlsafe(18)
        row = auth.create_account(session, f"e2e-{name}-{uuid.uuid4().hex[:6]}", password, role, granted, origin="command_line", must_change=False)
        return row.id, {"username": row.username, "password": password}

    def deliver():
        """What the tracking service does, but only for the jobs of this run."""
        while not stopping.wait(1):
            try:
                with engine.connect() as connection:
                    events = connection.execute(text("""SELECT o.id FROM tracking_outbox o JOIN supervised_jobs s ON s.job_id = o.job_id
                        WHERE s.tenant_id = ANY(:tenants) AND o.state = 'pending' LIMIT 25"""), {"tenants": tenants}).scalars().all()
                if events:
                    drain_outbox(engine, tracking_url, backfill=False, event_ids=events)
            except Exception as error:  # the next round tries again
                print("tracking:", type(error).__name__, file=sys.stderr)

    with disposable_postgres(monitoring=False) as copy:
        try:
            tracking_url = f"http://127.0.0.1:{free_port()}"
            run("mlflow", [ROOT / ".local/mlflow-venv/bin/python", "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", tracking_url.rsplit(":", 1)[1],
                           "--workers", "1", "--backend-store-uri", f"sqlite:///{folder}/mlflow.db", "--artifacts-destination", folder / "artifacts"], cwd=folder,
                PATH=f"{ROOT}/.local/mlflow-venv/bin:/usr/bin:/bin", MLFLOW_DISABLE_TELEMETRY="true", PYTHONPATH="")
            # A consistent copy; reading takes no lock that stops anybody.
            copy.sql("CREATE DATABASE development", "postgres")
            dump = subprocess.run(["docker", "exec", "tensorramp-postgres", "sh", "-c", 'pg_dump --no-owner --no-privileges -U "$POSTGRES_USER" ' + development.rsplit("/", 1)[1]],
                                  capture_output=True, text=True, check=True, timeout=120).stdout
            copy.sql(dump, "development")
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True, capture_output=True,
                           env={**environment, "TENSORRAMP_DATABASE_URL": copy.url("development")})
            copied = create_engine(copy.url("development"))
            with Session(copied) as session, session.begin():
                _, accounts["development"] = account(session, "reader", "administrator")
            copied.dispose()

            machine = physical_cpu.enroll_pool(engine, 2000, 2 * GIB)
            with Session(engine) as session:
                if session.get(SchedulingPool, machine) is not None:
                    raise SystemExit("The test database already has a scheduling policy for this machine. Another run may be active.")
            configure_pool(engine, machine, ordering="priority")
            worker = machine  # from here on the policy belongs to this run, and only then is it removed at the end
            for name in ("store", "staging", "logs"):
                (folder / name).mkdir()
            supervisor = run("supervisor", [sys.executable, "-m", "tensorramp.supervisor", "service", "--group-id", group, "--store", folder / "store", "--staging-root",
                               folder / "staging", "--log-root", folder / "logs", "--runtime", "resource-cpu", "--image-id", options.image, "--cpu-worker-id", worker,
                               "--scheduler-pool-id", worker, "--concurrency", 2, "--lease-seconds", 6, "--heartbeat-seconds", 0.2, "--interval-seconds", 0.2,
                               "--checkpoint-pause-seconds", 1.5], TENSORRAMP_DATABASE_URL=testing)  # the pause leaves time to look and to interrupt
            created = []
            for _ in range(120):
                with Session(engine) as session:
                    if session.get(SupervisorGroup, group):
                        break
                if supervisor.poll() is not None:
                    raise SystemExit("The supervisor stopped: " + (folder / "supervisor.log").read_text().strip().splitlines()[-1])
                time.sleep(0.25)
            with Session(engine) as session, session.begin():
                for item in tenants:
                    configure_tenant(session, item, max_jobs=2, max_cpu_millicores=2000, max_ram_bytes=2 * GIB, max_gpus=0, max_vram_bytes=0)
                commands.approve_target(session, group, TARGET)
                for name, role, granted in (("administrator", "administrator", ()), ("operator", "operator", tenants[:1]), ("viewer", "viewer", tenants[:1]),
                                            ("stranger", "operator", tenants[1:]), ("leaver", "operator", tenants[:1])):
                    row, accounts[name] = account(session, name, role, granted)
                    created.append(row)
            web = {"CONSOLE_URL": free_port(), "FIXTURES_URL": free_port()}
            console("development", copy.url("development"), web["CONSOLE_URL"], "development")
            console("testing", testing, web["FIXTURES_URL"], "test-fixtures")
            wait_for(tracking_url + "/health")
            threading.Thread(target=deliver, daemon=True).start()
            passed = {**environment, **{key: f"http://127.0.0.1:{port}" for key, port in web.items()}, "CONSOLE_E2E": json.dumps(
                {"accounts": accounts, "target": TARGET, "tenant": tenants[0], "mlflow": tracking_url})}
            for name in ("TENSORRAMP_DATABASE_URL", "TENSORRAMP_TEST_DATABASE_URL"):
                passed.pop(name)
            command = ["sh", "-c", options.shell] if options.shell else ["npx", "--no-install", "playwright", "test", *options.rest]
            code = subprocess.run(command, cwd=ROOT / "frontend", env=passed).returncode
            if options.timings:
                with engine.connect() as connection:
                    found = connection.execute(text("""SELECT j.id, s.workload, j.state, j.created_at AS submitted,
                        (SELECT min(e.occurred_at) FROM scheduling_events e WHERE e.job_id = j.id AND e.kind = 'resource_admitted') AS admitted,
                        (SELECT min(e.occurred_at) FROM scheduling_events e WHERE e.job_id = j.id AND e.kind = 'attempt_claimed') AS claimed,
                        (SELECT min(e.occurred_at) FROM scheduling_events e WHERE e.job_id = j.id AND e.kind = 'worker_ready') AS ready,
                        (SELECT array_agg(c.created_at ORDER BY c.created_at) FROM managed_checkpoints c WHERE c.job_id = j.id) AS checkpoints,
                        (SELECT max(a.ended_at) FROM execution_attempts a WHERE a.job_id = j.id) AS ended,
                        (SELECT max(r.released_at) FROM resource_reservations r WHERE r.job_id = j.id) AS released,
                        (SELECT max(o.delivered_at) FROM tracking_outbox o WHERE o.job_id = j.id) AS delivered,
                        (SELECT count(*) FROM execution_attempts a WHERE a.job_id = j.id) AS attempts
                        FROM training_jobs j JOIN job_submissions s ON s.job_id = j.id JOIN supervised_jobs v ON v.job_id = j.id
                        WHERE v.tenant_id = ANY(:tenants) ORDER BY j.created_at"""), {"tenants": tenants}).mappings().all()
                since = lambda row, value: None if value is None else round((value - row["submitted"]).total_seconds(), 2)  # noqa: E731
                Path(options.timings).write_text(json.dumps([{"job": row["id"], "workload": row["workload"], "state": row["state"], "attempts": row["attempts"],
                    "seconds_since_submission": {**{key: since(row, row[key]) for key in ("admitted", "claimed", "ready", "ended", "released", "delivered")},
                                                 "checkpoints": [since(row, value) for value in row["checkpoints"] or []]}} for row in found], indent=1))
        finally:
            code = clean(engine, started, stopping, tenants, group, worker, code, folder, dict(
                resources=resources, physical_cpu=physical_cpu, commands=commands, Session=Session, select=select, delete=delete, text=text, ResourceReservation=ResourceReservation,
                SchedulingPool=SchedulingPool, SupervisorGroup=SupervisorGroup, ConsoleAccount=ConsoleAccount, accounts=accounts))
    engine.dispose()
    return code


def clean(engine, started, stopping, tenants, group, worker, code, folder, used):
    """Ends the jobs of this run, proves that their containers are gone, and removes only what this run configured."""
    Session, select, text, Reservation = used["Session"], used["select"], used["text"], used["ResourceReservation"]
    own = "SELECT job_id FROM supervised_jobs WHERE tenant_id = ANY(:tenants)"
    with Session(engine) as session, session.begin():
        for job, launch in session.execute(text(f"SELECT s.job_id, s.launch_id FROM supervised_jobs s JOIN training_jobs j ON j.id = s.job_id "
                                                f"WHERE s.job_id IN ({own}) AND j.state IN ('queued', 'running')"), {"tenants": tenants}).all():
            used["commands"].cancel(session, _Operator(used, session), job)
    held = select(Reservation).where(Reservation.job_id.in_(text(own).bindparams(tenants=tenants)), Reservation.state != "released")
    for _ in range(120):
        with Session(engine) as session:
            left = session.scalars(held).all()
        if not left:
            break
        time.sleep(0.5)
    stopping.set()
    for process in reversed(started):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)  # a process group this script created
    for process in started:
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
    with Session(engine) as session, session.begin():
        names = [item["username"] for name, item in used["accounts"].items() if name != "development"]
        session.execute(text("UPDATE console_accounts SET disabled_at = clock_timestamp() WHERE username = ANY(:names) AND disabled_at IS NULL"), {"names": names})
        session.execute(text("UPDATE console_sessions SET ended_at = clock_timestamp(), end_reason = 'signed_out' WHERE ended_at IS NULL AND account_id IN "
                             "(SELECT id FROM console_accounts WHERE username = ANY(:names))"), {"names": names})
        if session.execute(text("SELECT 1 FROM submission_targets WHERE group_id = :id"), {"id": group}).first():
            used["commands"].withdraw_target(session, group)
        row = session.get(used["SupervisorGroup"], group)
        if worker is not None and not left:
            if row is not None:
                row.scheduler_pool_id = None
                session.flush()
            session.delete(session.get(used["SchedulingPool"], worker))
    if left:
        print(f"{len(left)} reservations of this run are not released; their policy was kept. Logs: {folder}", file=sys.stderr)
        return code or 1
    if code:
        print(f"Logs of the services: {folder}", file=sys.stderr)
    return code


def _Operator(used, session):
    """The administrator account of this run, for the audit trail of the final cancellations."""
    from tensorramp.console_auth import Identity
    row = session.scalar(used["select"](used["ConsoleAccount"]).where(used["ConsoleAccount"].username == used["accounts"]["administrator"]["username"]))
    return Identity(row.id, row.username, row.role, (), None, False)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    sys.exit(main())

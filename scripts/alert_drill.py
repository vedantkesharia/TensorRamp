"""Alerts from the fault to the notification and back, with a real Prometheus, exporter, console API, database and alert receiver.

Everything is disposable and separate: a database in memory, a Prometheus container without a volume, a private folder. The rules are the
real ones with shorter waiting times (see `accelerated`), because half an hour of waiting proves nothing more.

    "real"         the fault itself happens: a stopped exporter, a frozen database, wrong passwords, a scheduler that refuses a job
    "constructed"  rows of the disposable database are changed so that they look like the fault
GPU alerts are not part of this; tests/test_alert_rules.py checks their rules with invented numbers. No physical GPU was ever involved.

    python scripts/alert_drill.py
"""
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("backend", "ml", "tests")]
from sqlalchemy import create_engine, text  # noqa: E402

import console_support as console  # noqa: E402
from tensorramp import database_roles, tracking  # noqa: E402
from observability_support import disposable_postgres  # noqa: E402

REPORT = ROOT / ".local/platform/alert-report.json"
IMAGE = next(line.split("image:")[1].strip() for line in (ROOT / "compose.observability.yaml").read_text().splitlines() if "image: prom/prometheus" in line)


def accelerated(rules):
    """The same expressions with seconds instead of minutes. Returns the text; everything else stays as it is."""
    rules = re.sub(r"for: \d+[sm]", "for: 4s", rules)
    rules = re.sub(r"\[\d+m\]", "[24s]", rules)
    return rules.replace("last_success_timestamp_seconds > 120", "last_success_timestamp_seconds > 8")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def main():
    folder = Path(tempfile.mkdtemp(prefix="alert-drill-", dir=ROOT / ".local"))
    ports = {name: free_port() for name in ("prometheus", "exporter", "console", "receiver", "worker")}
    name, processes, facts = "tensorramp-alert-drill-" + uuid.uuid4().hex[:8], {}, {}
    journal = folder / "alerts/journal.jsonl"

    def run(what, *command, **extra):
        log = (folder / f"{what}.log").open("a")
        processes[what] = subprocess.Popen([sys.executable, *map(str, command)], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                           env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "PYTHONPATH": f"{ROOT}/backend:{ROOT}/ml", "PYTHONDONTWRITEBYTECODE": "1", **extra})

    def end(what):
        process = processes.pop(what)
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=20)

    def entries(alert):
        lines = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
        return [line for line in lines if (line.get("labels") or {}).get("alertname") == "TensorRamp" + alert]

    def wait(what, condition, seconds=60):
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            if condition():
                return round(time.monotonic() - began, 1)
            time.sleep(0.3)
        raise SystemExit(f"Waited {seconds} s in vain: {what}\n{journal.read_text()[-2000:] if journal.exists() else ''}")

    def expect(alert, *states, seconds=60):
        """The last notifications of this alert, in this order."""
        return wait(f"{alert} {states}", lambda: [line["event"] for line in entries(alert)][-len(states):] == list(states), seconds)

    def ask(path, **query):
        with urllib.request.urlopen(f"http://127.0.0.1:{ports['prometheus']}{path}" + ("?" + urllib.parse.urlencode(query) if query else ""), timeout=5) as answer:
            return json.load(answer)["data"]

    def note(alert, kind, how):
        facts[alert] = {"cause": kind, "how": how, "notifications": [line["event"] for line in entries(alert)]}

    began, passed = time.monotonic(), False
    with disposable_postgres() as server:
        database = server.database()
        url, engine = server.url(database), create_engine(server.url(database))
        try:
            def exporter():
                run("exporter", "-m", "tensorramp.exporter", "--port", ports["exporter"], TENSORRAMP_EXPORTER_DATABASE_URL=server.url(database, "tensorramp_monitor"))

            def console_api():
                run("console", "-m", "tensorramp.console_api", "--port", ports["console"], **{
                    f"TENSORRAMP_CONSOLE_{part.upper()}_DATABASE_URL": (folder / f"roles/console_{part}-url").read_text().strip() for part in ("read", "auth", "changes")})

            def receiver():
                run("receiver", "-m", "tensorramp.alert_receiver", "serve", "--port", ports["receiver"], "--prometheus", f"http://127.0.0.1:{ports['prometheus']}", "--directory", folder / "alerts",
                    "--interval-seconds", 1, "--settle-seconds", 8)
            config = (ROOT / "observability/prometheus/prometheus.yml").read_text()
            for old, new in (("exporter:9464", f"host.docker.internal:{ports['exporter']}"), ("host.docker.internal:8010", f"host.docker.internal:{ports['console']}"),
                             ("host.docker.internal:9095", f"host.docker.internal:{ports['receiver']}"), ("_interval: 15s", "_interval: 2s"), ("scrape_timeout: 12s", "scrape_timeout: 2s")):
                assert old in config, old
                config = config.replace(old, new)
            files = folder / "prometheus"
            (files / "targets").mkdir(parents=True)
            (files / "prometheus.yml").write_text(config.replace("[/etc/prometheus/targets/worker-server.json]", "[/etc/prometheus/targets/worker-server.json]\n        refresh_interval: 2s"))
            (files / "rules.yml").write_text(accelerated((ROOT / "observability/prometheus/rules.yml").read_text()))
            targets = files / "targets/worker-server.json"
            targets.write_text("[]")
            for path in (folder, files, files / "targets", *files.rglob("*.*")):
                path.chmod(0o755)
            database_roles.apply(engine, folder / "roles")
            server.sql(f"GRANT CONNECT ON DATABASE {database} TO tensorramp_monitor")  # setup makes this role for its own database
            exporter(), console_api(), receiver()
            subprocess.run(["docker", "run", "-d", "--rm", "--pull=never", "--name", name, "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--tmpfs", "/prometheus:mode=1777",
                            "--add-host=host.docker.internal:host-gateway", "-p", f"127.0.0.1:{ports['prometheus']}:9090", "-v", f"{files}:/etc/prometheus:ro", IMAGE,
                            "--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus", "--rules.alert.resend-delay=3s"], check=True, capture_output=True)

            def healthy():
                try:
                    return ask("/api/v1/query", query='sum(up{job=~"tensorramp|console"})')["result"][0]["value"][1] == "2"
                except (OSError, LookupError):
                    return False
            wait("Prometheus and its sources", healthy)
            time.sleep(6)  # two scrapes, so that counters have a value to rise from

            # Many faults at once, each on its own rows --------------------------------------------------------------------
            worker, group = console.target(engine)
            small = console.tenant(engine, max_jobs=1)
            port, person = ports["console"], None

            def request(method, path, body=None, headers=None):
                query = urllib.request.Request(f"http://127.0.0.1:{port}/v1/{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                               headers={"Content-Type": "application/json", "Origin": console.ORIGIN, **(headers or {})})
                try:
                    with urllib.request.urlopen(query, timeout=10) as answer:
                        return answer.status, json.load(answer)
                except urllib.error.HTTPError as error:
                    return error.code, json.load(error)
            account, _ = console.make_account(engine, "operator", [small])
            person = console.headers(console.open_for(engine, account))
            first, second = (request("POST", "jobs", console.request(small, group), {**person, "idempotency-key": console.key()})[1]["job_id"] for _ in range(2))
            console.start(engine, group, worker)  # one runs; the scheduler refuses the other because of the quota
            assert console.reserve_next(engine, group) is None
            reader, _ = console.make_account(engine, "viewer", [small])
            viewer = console.headers(console.open_for(engine, reader))
            for number in range(24):
                assert request("POST", "session/login", {"username": f"nobody{number}", "password": secrets.token_urlsafe(9)})[0] in (401, 429)
                assert request("POST", f"jobs/{first}/cancel", {}, viewer)[0] == 403

            def change(statement, **values):
                with engine.begin() as connection:
                    connection.execute(text("SET LOCAL session_replication_role = replica"))
                    connection.execute(text(statement), values)
            change("UPDATE workers SET heartbeat_at = now() - interval '10 minutes'")
            change("UPDATE training_jobs SET lease_expires_at = now() + interval '1 hour' WHERE id = :id", id=first)
            for alert, kind, how in (("QuotaBlocksJobs", "real", "a tenant with one place submitted two jobs"), ("NoScheduler", "real", "a job waits and no scheduler runs"),
                                     ("LoginFailures", "real", "24 logins with wrong passwords at the API"), ("AccessRefused", "real", "24 changes by an account that may only read"),
                                     ("HeartbeatMissing", "constructed", "the last heartbeat of a running job is ten minutes old")):
                expect(alert, "firing")
                note(alert, kind, how)
            change("UPDATE training_jobs SET lease_expires_at = now() - interval '10 seconds' WHERE id = :id", id=first)
            for alert in ("LeaseNotRecovered", "ExpiredLeaseHoldsReservation"):
                expect(alert, "firing")
                note(alert, "constructed", "the lease of a running job has ended and no reconciler runs")
            change("UPDATE resource_reservations SET runtime_state = 'quarantined' WHERE job_id = :id", id=first)
            expect("PhysicalCapacityStuck", "firing")
            note("PhysicalCapacityStuck", "constructed", "the end of a container could not be proven")
            change("UPDATE execution_attempts SET state = 'failed', ended_at = now(), failure_reason = 'workload' WHERE job_id = :id", id=first)
            expect("JobsFailed", "firing")
            note("JobsFailed", "constructed", "an execution ended with an error")

            # The exporter dies while an alert fires: the alert must not count as over ----------------------------------------
            end("exporter")
            expect("ExporterDown", "firing")
            expect("PhysicalCapacityStuck", "firing", "unknown")
            exporter()
            expect("ExporterDown", "firing", "resolved")
            expect("PhysicalCapacityStuck", "firing", "unknown", "firing")
            note("ExporterDown", "real", "the exporter was stopped and started again")

            # Repair: everything that was constructed ends, and the notification says so ----------------------------------------
            change("UPDATE resource_reservations SET state = 'released', runtime_state = 'terminated', released_at = now(), release_reason = 'terminated' WHERE job_id = :id", id=first)
            change("UPDATE training_jobs SET state = 'cancelled', lease_expires_at = NULL, lease_token = lease_token, lease_worker_id = NULL")
            for alert in ("PhysicalCapacityStuck", "LeaseNotRecovered", "ExpiredLeaseHoldsReservation", "QuotaBlocksJobs", "NoScheduler", "HeartbeatMissing", "LoginFailures", "AccessRefused", "JobsFailed"):
                expect(alert, "resolved")
                facts[alert]["notifications"] = [line["event"] for line in entries(alert)]

            # The database freezes --------------------------------------------------------------------------------------------
            subprocess.run(["docker", "pause", server.container], check=True, capture_output=True)
            expect("CollectionFailing", "firing")
            subprocess.run(["docker", "unpause", server.container], check=True, capture_output=True)
            expect("CollectionFailing", "firing", "resolved")
            note("CollectionFailing", "real", "the database server was frozen for some seconds")
            if entries("SnapshotStale"):
                expect("SnapshotStale", "resolved")
                note("SnapshotStale", "real", "the same frozen database; limit shortened from 120 to 8 seconds")

            # MLflow cannot be reached and the backlog grows -----------------------------------------------------------------------
            def events(count, attempts=0, age=0):
                with engine.begin() as connection:
                    for _ in range(count):
                        connection.execute(text("""INSERT INTO tracking_outbox (id, event_key, job_id, result_kind, result_id, payload, payload_sha256, attempts, created_at)
                            VALUES (:id, :id, :job, 'manual', :id, '{}', :hash, :attempts, now() - make_interval(hours => :age))"""),
                                           {"id": str(uuid.uuid4()), "job": first, "hash": "0" * 64, "attempts": attempts, "age": age})
            events(1, attempts=11)  # the last of its twelve tries
            tracking.drain_outbox(engine, f"http://127.0.0.1:{ports['worker']}", backfill=False)
            expect("OutboxDead", "firing")
            for _ in range(40):
                events(1, age=2)
                if [line["event"] for line in entries("OutboxGrowing")][-1:] == ["firing"]:
                    break
                time.sleep(1)
            expect("OutboxGrowing", "firing")
            expect("OutboxOld", "firing")
            change("UPDATE tracking_outbox SET state = 'delivered', delivered_at = now(), remote_run_id = 'x', available_at = now()")
            for alert, kind, how in (("OutboxDead", "real", "no MLflow at the address, at the twelfth and last try"), ("OutboxGrowing", "constructed", "one undelivered event more every second"),
                                     ("OutboxOld", "constructed", "events of two hours ago are not delivered")):
                expect(alert, "firing", "resolved")
                note(alert, kind, how)

            # One of the three database accounts of the console is locked ------------------------------------------------------------
            account = database_roles.role(database, "console_auth")
            server.sql(f"ALTER ROLE {account} NOLOGIN; SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{account}'")
            expect("ConsoleDatabase", "firing")
            server.sql(f"ALTER ROLE {account} LOGIN")
            expect("ConsoleDatabase", "firing", "resolved")
            note("ConsoleDatabase", "real", "one database account of the console was locked for some seconds")

            # The console and a worker server stop answering --------------------------------------------------------------------
            end("console")
            targets.write_text(json.dumps([{"targets": [f"host.docker.internal:{ports['worker']}"], "labels": {"environment": "development"}}]))
            expect("ConsoleDown", "firing")
            expect("WorkerServerDown", "firing")
            console_api()
            expect("ConsoleDown", "firing", "resolved")
            targets.write_text("[]")  # nobody asks any more, so nobody knows
            expect("WorkerServerDown", "firing", "unknown")
            note("ConsoleDown", "real", "the console API was stopped and started again")
            note("WorkerServerDown", "real", "a listed worker server does not run; then it was taken off the list, so its end stays unknown")

            # The receiver is away: Prometheus notices, and nothing is lost -----------------------------------------------------
            end("receiver")
            change("UPDATE resource_reservations SET state = 'claimed', runtime_state = 'quarantined', released_at = NULL, release_reason = NULL WHERE job_id = :id", id=first)
            wait("AlertDelivery in Prometheus", lambda: any(item["labels"]["alertname"] == "TensorRampAlertDelivery" and item["state"] == "firing" for item in ask("/api/v1/alerts")["alerts"]))
            receiver()
            expect("PhysicalCapacityStuck", "firing", "unknown", "firing", "resolved", "firing")
            expect("AlertDelivery", "resolved", seconds=90)
            note("AlertDelivery", "real", "the receiver was stopped; the alert was visible in Prometheus and delivered after its return")

            # Prometheus itself dies ------------------------------------------------------------------------------------------
            subprocess.run(["docker", "stop", "-t", "2", name], check=True, capture_output=True)
            expect("PhysicalCapacityStuck", "firing", "unknown")
            events = [json.loads(line)["event"] for line in journal.read_text().splitlines()]
            assert events[-2:] == ["monitoring_lost", "unknown"] or "monitoring_lost" in events, events
            note("PhysicalCapacityStuck", "constructed", "quarantine; unknown while the exporter was away and after Prometheus died")
            passed = True
        finally:
            subprocess.run(["docker", "unpause", server.container], capture_output=True)
            for what in list(processes):
                end(what)
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            engine.dispose()
            REPORT.write_text(json.dumps({"passed": passed, "seconds": round(time.monotonic() - began, 1), "alerts": facts}, indent=1))
    if passed:
        import shutil
        shutil.rmtree(folder)
    print(json.dumps({"passed": passed, "seconds": round(time.monotonic() - began, 1), "alerts": facts}, indent=1))


if __name__ == "__main__":
    main()

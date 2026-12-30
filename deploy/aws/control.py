"""Checks and measurements on the control plane of the AWS experiment. Prints JSON without credentials or addresses.

verify    everything that must hold before a GPU machine is created
tenant    one tenant with room for one GPU job at a time
state     jobs, attempts, reservations and outbox
timeline  one job's measured durations, from this machine's database clock
compare   a recovered job against an uninterrupted one
observe   what Prometheus, Grafana and MLflow hold right now
"""
import argparse
import base64
import http.client
import json
import os
import platform
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
PROMETHEUS, GRAFANA, API, MLFLOW = (f"http://127.0.0.1:{port}" for port in (9090, 3000, 8000, 5105))
LOOPBACK_PORTS = {3000, 5105, 8000, 9090, 9095, 9464, 9465, 55439}


def fetch(url, body=None, password=None, user="admin"):
    headers = {"Content-Type": "application/json"}
    if password:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    request = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        data = response.read()
    return json.loads(data) if data[:1] in (b"{", b"[") else data.decode()


def refused(address, port, context, method="GET", path="/worker/reclamations", body=None):
    """How the server answers without a valid client: 'closed' or an HTTP status."""
    connection = http.client.HTTPSConnection(address, port, timeout=5, context=context)
    try:
        connection.request(method, path, body, {"Content-Type": "application/json"} if body else {})
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return "closed"
    finally:
        connection.close()


def listening(text):
    """{port: [address, ...]} from `ss -Hltn`."""
    found = {}
    for line in text.splitlines():
        address, _, port = line.split()[3].rpartition(":")
        found.setdefault(int(port), []).append(address.strip("[]").split("%")[0])
    return found


def exposed(ports, address):
    """Sockets that another machine could reach, apart from the two worker ports on the private address."""
    return sorted((port, where) for port, places in ports.items() for where in places
                  if not where.startswith("127.") and where != "::1" and (port, where) not in {(9443, address), (9444, address)})


def verify(address, private):
    from tensorramp import pki
    checks = {}

    def check(name, action):
        try:
            value = action()
            checks[name] = {"passed": bool(value), "value": value}
        except Exception as error:
            checks[name] = {"passed": False, "value": type(error).__name__}

    alembic = [str(Path(sys.executable).parent / "alembic")]
    check("python", lambda: sys.version_info[:2] == (3, 12) and f"{platform.python_version()}, {ssl.OPENSSL_VERSION}")
    check("tls_1_3_available", lambda: ssl.HAS_TLSv1_3)
    check("migration", lambda: "0035 (head)" in subprocess.run([*alembic, "current"], capture_output=True, text=True).stdout and "0035")
    check("no_schema_drift", lambda: subprocess.run([*alembic, "check"], capture_output=True).returncode == 0)
    check("database_is_new", lambda: fetch(API + "/jobs") == [])
    check("api_ready", lambda: fetch(API + "/ready"))
    ca = private / "pki/ca.pem"
    check("server_certificate_verified", lambda: tls_version(address, 9443, pki.client_context(ca)))
    check("no_client_certificate", lambda: refused(address, 9443, pki.client_context(ca)) in ("closed", 401))
    check("unknown_authority_refused_by_client", lambda: untrusted(address))
    check("false_invitation", lambda: refused(address, 9444, pki.client_context(ca), "POST", "/enroll", json.dumps(
        {"invitation": f"{uuid4()}.{'x' * 43}", "csr": pki.signing_request(pki.new_key()), "secret_sha256": "0" * 64})) == 401)
    check("ca_key_private", lambda: (private / "pki/ca.key").stat().st_mode & 0o077 == 0)
    targets = lambda: {t["labels"]["job"]: t["health"] for t in fetch(PROMETHEUS + "/api/v1/targets")["data"]["activeTargets"]}
    check("prometheus_targets", lambda: set(targets().items()) == {(n, "up") for n in ("tensorramp", "worker-server", "prometheus")} and targets())
    check("alert_rules", lambda: sum(len(g["rules"]) for g in fetch(PROMETHEUS + "/api/v1/rules")["data"]["groups"]))
    password = (private / "secrets/grafana-password").read_text()
    check("grafana_datasource", lambda: fetch(GRAFANA + "/api/datasources/uid/tensorramp-prometheus/health", password=password)["status"] == "OK")
    check("grafana_dashboards", lambda: len(fetch(GRAFANA + "/api/search?type=dash-db", password=password)) == 6)
    check("grafana_needs_login", lambda: anonymous_refused(GRAFANA + "/api/search"))
    check("mlflow_ready", lambda: fetch(MLFLOW + "/version").strip() == "2.22.5")
    sockets = listening(subprocess.run(["ss", "-Hltn"], capture_output=True, text=True, check=True).stdout)
    check("private_services_on_loopback", lambda: LOOPBACK_PORTS <= set(sockets) and not exposed(sockets, address))
    checks["exposed_sockets"] = {"passed": not exposed(sockets, address), "value": [port for port, _ in exposed(sockets, address)]}
    return {"passed": all(item["passed"] for item in checks.values()), "checks": checks}


def verified(address, private, seconds=90):
    """Repeats the checks while services are still starting. Monitoring needs one full round of measurements, about 15 seconds."""
    until = time.monotonic() + seconds
    while not (found := verify(address, private))["passed"] and time.monotonic() < until:
        time.sleep(3)
    return found


def tls_version(address, port, context):
    with socket.create_connection((address, port), 5) as raw, context.wrap_socket(raw, server_hostname=address) as stream:
        return stream.version()


def untrusted(address):
    try:
        tls_version(address, 9443, ssl.create_default_context())
    except ssl.SSLCertVerificationError:
        return True
    return False


def anonymous_refused(url):
    try:
        fetch(url)
    except urllib.error.HTTPError as error:
        return error.code == 401
    return False


def database():
    from sqlalchemy import create_engine
    return create_engine(os.environ["TENSORRAMP_DATABASE_URL"])


def rows(connection, query, **values):
    from sqlalchemy import text
    return [dict(row._mapping) for row in connection.execute(text(query), values)]


def tenant():
    from sqlalchemy.orm import Session
    from tensorramp.admission import configure_tenant
    gib = 1024**3
    engine = database()
    with Session(engine) as session, session.begin():
        return {"tenant_id": configure_tenant(session, str(uuid4()), max_jobs=2, max_cpu_millicores=4000, max_ram_bytes=16 * gib,
                                              max_gpus=1, max_vram_bytes=16 * gib, budget_microusd=5_000_000)}


STATE = {
    "jobs": "SELECT j.id, j.state, j.lease_token, j.execution_failures, s.last_admission_reason FROM training_jobs j "
            "LEFT JOIN supervised_jobs s ON s.job_id = j.id ORDER BY j.created_at",
    "attempts": "SELECT job_id, id, fencing_token, state, failure_reason, ended_at FROM execution_attempts ORDER BY job_id, fencing_token",
    "reservations": "SELECT job_id, id, state, runtime_state, fencing_token, reserved_at, released_at FROM resource_reservations ORDER BY reserved_at",
    "checkpoints": "SELECT job_id, max(step) AS step, count(*) AS count FROM managed_checkpoints GROUP BY job_id",
    "outbox": "SELECT state, count(*) AS count FROM tracking_outbox GROUP BY state",
    "gpu": "SELECT status, reason, source, now() - observed_at < interval '60 seconds' AS fresh FROM gpu_observations"}


def state():
    with database().connect() as connection:
        return {name: rows(connection, query) for name, query in STATE.items()}


def authority(job_id):
    """Identifiers of a job's first attempt. They are not secret: without the worker's own two credentials they do nothing."""
    with database().connect() as connection:
        found = rows(connection, "SELECT id AS dispatch_id, owner_id, epoch, reservation_id, launch_id, attempt_id, fencing_token "
                                 "FROM dispatches WHERE job_id = :job ORDER BY fencing_token LIMIT 1", job=job_id)
    return found[0]


def durations(job, dispatches, reservations, releases, events, result):
    """Pure arithmetic on recorded times, in seconds."""
    def between(start, end):
        return None if start is None or end is None else round((end - start).total_seconds(), 3)

    value = {"submission_to_result": between(job["created_at"], result and result["created_at"]), "attempts": []}
    for dispatch in dispatches:
        reservation = next(r for r in reservations if r["id"] == dispatch["reservation_id"])
        release = next((r for r in releases if r["reservation_id"] == reservation["id"]), None)
        ready = next((e for e in events if e["kind"] == "worker_ready" and e["reservation_id"] == reservation["id"]), None)
        value["attempts"].append({
            "fencing_token": dispatch["fencing_token"],
            "reserved_to_acknowledged": between(reservation["reserved_at"], dispatch["acknowledged_at"]),
            "dispatch_to_acknowledged": between(dispatch["created_at"], dispatch["acknowledged_at"]),
            "reserved_to_ready": between(reservation["reserved_at"], ready and ready["occurred_at"]),
            "workload_end_to_device_confirmed": release and between(release["workload_ended_at"], release["device_confirmed_at"]),
            "held": between(reservation["reserved_at"], reservation["released_at"])})
    value["event_kinds"] = [[e["kind"], between(job["created_at"], e["occurred_at"])] for e in events]
    return value


def timeline(job_id):
    with database().connect() as connection:
        every = lambda query: rows(connection, query, job=job_id)
        return durations(
            every("SELECT created_at FROM training_jobs WHERE id = :job")[0],
            every("SELECT reservation_id, fencing_token, created_at, acknowledged_at FROM dispatches WHERE job_id = :job ORDER BY created_at"),
            every("SELECT id, reserved_at, released_at FROM resource_reservations WHERE job_id = :job ORDER BY reserved_at"),
            every("SELECT g.* FROM gpu_releases g JOIN resource_reservations r ON r.id = g.reservation_id WHERE r.job_id = :job"),
            every("SELECT kind, occurred_at, reservation_id FROM scheduling_events WHERE job_id = :job ORDER BY occurred_at, id"),
            next(iter(every("SELECT created_at FROM managed_results WHERE job_id = :job")), None))


def compare(reference, recovered):
    """Differences between two finished jobs with the same manifest. Reports equality only where it was observed."""
    with database().connect() as connection:
        both = [rows(connection, "SELECT result_metadata AS m FROM managed_results WHERE job_id = :job", job=job)[0]["m"] for job in (reference, recovered)]
        checkpoints = [{r["step"]: {f["path"]: f["sha256"] for f in r["artifact_manifest"]} for r in rows(
            connection, "SELECT step, artifact_manifest FROM managed_checkpoints WHERE job_id = :job", job=job)} for job in (reference, recovered)]
        attempts = rows(connection, "SELECT attempt_id, fencing_token, min(step) AS first, max(step) AS last FROM managed_checkpoints "
                                    "WHERE job_id = :job GROUP BY 1, 2 ORDER BY 2", job=recovered)
    return differences(both, checkpoints, attempts)


def _untimed(value):
    """Without the measured durations, which always differ."""
    if isinstance(value, dict):
        return {key: _untimed(item) for key, item in value.items() if not key.endswith("_seconds")}
    return [_untimed(item) for item in value] if isinstance(value, list) else value


def differences(both, checkpoints, attempts):
    results = [item["result"] for item in both]
    losses = [[step["loss"] for step in result["history"]] for result in results]
    adapter = "adapter_model.safetensors"
    shared = sorted(set(checkpoints[0]) & set(checkpoints[1]))
    return {
        "same_manifest": both[0]["manifest_sha256"] == both[1]["manifest_sha256"],
        "same_hardware": results[0]["hardware"] == results[1]["hardware"],
        "final_steps": [result["final_step"] for result in results], "updates_recorded": [len(item) for item in losses],
        "resumed_from_step": results[1]["starting_step"], "attempts": attempts,
        "same_data_order": [s["ids"] for s in results[0]["history"]] == [s["ids"] for s in results[1]["history"]],
        "largest_loss_difference": max((abs(a - b) for a, b in zip(*losses)), default=None),
        "same_evaluation": _untimed(results[0]["evaluation"]) == _untimed(results[1]["evaluation"]),
        "adapter_identical_by_step": {step: checkpoints[0][step].get(adapter) == checkpoints[1][step].get(adapter) for step in shared}}


QUERIES = ("up", "ALERTS", '{__name__=~"tensorramp_worker_server_gpu_.*"}', '{__name__=~"tensorramp_worker_server_.*_total"}',
           '{__name__=~"tensorramp_worker_server_.*_(sum|count)"}', '{__name__=~"tensorramp_.*outbox.*"}')


def observe(private):
    from urllib.parse import quote
    password = (private / "secrets/grafana-password").read_text()
    through_grafana = GRAFANA + "/api/datasources/proxy/uid/tensorramp-prometheus/api/v1/query?query="
    value = {query: fetch(PROMETHEUS + "/api/v1/query?query=" + quote(query))["data"]["result"] for query in QUERIES}
    experiments = fetch(MLFLOW + "/api/2.0/mlflow/experiments/search", {"max_results": 100}).get("experiments", [])
    runs = fetch(MLFLOW + "/api/2.0/mlflow/runs/search", {"experiment_ids": [e["experiment_id"] for e in experiments], "max_results": 100}).get("runs", [])
    return {"prometheus": value, "up_through_grafana": fetch(through_grafana + "up", password=password)["data"]["result"], "mlflow_runs": runs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("verify", "tenant", "state", "authority", "timeline", "compare", "observe"))
    parser.add_argument("--address")
    parser.add_argument("--private", type=Path, default=Path("/srv/tensorramp"))
    parser.add_argument("--job")
    parser.add_argument("--other")
    o = parser.parse_args(argv)
    value = {"verify": lambda: verified(o.address, o.private), "tenant": tenant, "state": state, "authority": lambda: authority(o.job),
             "timeline": lambda: timeline(o.job), "compare": lambda: compare(o.job, o.other), "observe": lambda: observe(o.private)}[o.command]()
    print(json.dumps(value, default=str, indent=1))
    return 0 if value.get("passed", True) else 1


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
    sys.exit(main())

"""The whole first day with TensorRamp on a new, empty platform: setup, accounts, quota, worker, real jobs, faults, restart.

It uses the commands of docs/LOCAL_DEVELOPMENT.md in the environment "acceptance": its own database, roles, ports, MLflow store and
folders. Development data is not touched. The jobs are real CPU training in real containers. No GPU, no network, nothing simulated.

    python scripts/acceptance.py                 run everything, then remove what it created
    python scripts/acceptance.py --https         the same journey over HTTPS, and what only applies there
    python scripts/acceptance.py --keep          leave the platform for a look; the next run with --discard removes it
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "backend"), str(ROOT / "ml")]
import local_platform  # noqa: E402
import monitoring_role  # noqa: E402

PLATFORM = local_platform.Platform("acceptance")
DATABASE, ROLE, PROMETHEUS, EXPORTER_PORT = "tensorramp_acceptance", "tensorramp_monitor_acceptance", "tensorramp-acceptance-prometheus", 9474
HTTPS_NAME = "console.tensorramp.internal"
REPORT = ROOT / ".local/platform/acceptance-report.json"


def command(*arguments, environment="acceptance", **options):
    done = subprocess.run(["sh", "scripts/tensorramp.sh", "--environment", environment, *arguments], cwd=ROOT, text=True, timeout=300, **options)
    if done.returncode:
        raise SystemExit(f"{arguments[0]} failed")


def exists(platform=PLATFORM):
    return platform.psql(f"SELECT 1 FROM pg_database WHERE datname = '{platform.config['database']}'") == "1"


def monitoring(platform=PLATFORM, role=ROLE, container=PROMETHEUS, exporter_port=EXPORTER_PORT):
    """An exporter with a restricted role and a Prometheus without a volume, both only for this run."""
    folder = platform.home / "monitoring"
    monitoring_role.create(local_platform.CONTAINER, platform.config["database"], role, folder)
    address = (folder / f"{role}-url").read_text().strip().replace(f"@{local_platform.CONTAINER}:5432", "@127.0.0.1:55439")
    platform.launch("exporter", [sys.executable, "-m", "tensorramp.exporter", "--port", exporter_port], platform.environment(TENSORRAMP_EXPORTER_DATABASE_URL=address),
                    check=lambda: local_platform.answers(f"http://127.0.0.1:{exporter_port}/metrics"), port=exporter_port)
    config = (ROOT / "observability/prometheus/prometheus.yml").read_text()
    for old, new in (("exporter:9464", f"host.docker.internal:{exporter_port}"), ("host.docker.internal:8010", f"host.docker.internal:{platform.config['api']}"),
                     ("host.docker.internal:9095", f"host.docker.internal:{platform.config['alerts']}"), ("environment: development", f"environment: {platform.name}"), ("_interval: 15s", "_interval: 5s"), ("scrape_timeout: 12s", "scrape_timeout: 5s")):
        assert old in config, old
        config = config.replace(old, new)
    linux = sys.platform == "linux"  # there Prometheus uses the network of the host, as in compose.observability.linux.yaml
    if linux:
        config = config.replace("host.docker.internal:", "127.0.0.1:").replace("localhost:9090", f"localhost:{platform.config['prometheus']}")
    (folder / "targets").mkdir(mode=0o755)
    (folder / "targets/worker-server.json").write_text(json.dumps([{"targets": [f"{'127.0.0.1' if linux else 'host.docker.internal'}:{platform.config['worker_metrics']}"],
                                                                    "labels": {"environment": platform.name}}] if platform.remote() else []))
    (folder / "targets").chmod(0o755)
    (folder / "targets/worker-server.json").chmod(0o644)
    (folder / "prometheus.yml").write_text(config)
    (folder / "prometheus.yml").chmod(0o644)
    folder.chmod(0o711)
    compose = (ROOT / "compose.observability.yaml").read_text()
    image = next(line.split("image:")[1].strip() for line in compose.splitlines() if "image: prom/prometheus" in line)
    local_platform.run("docker", "run", "-d", "--rm", "--pull=never", "--name", container, "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--tmpfs", "/prometheus:mode=1777",
                       *(["--network=host"] if linux else ["-p", f"127.0.0.1:{platform.config['prometheus']}:9090"]), "-v", f"{folder}/targets:/etc/prometheus/targets:ro", "-v", f"{folder}/prometheus.yml:/etc/prometheus/prometheus.yml:ro",
                       "-v", f"{ROOT}/observability/prometheus/rules.yml:/etc/prometheus/rules.yml:ro", image,
                       *(["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus", f"--web.listen-address=127.0.0.1:{platform.config['prometheus']}"] if linux else []))


def discard(platform=PLATFORM, role=ROLE, containers=(PROMETHEUS,)):
    """Removes the database, roles, container and folder of this environment. All of them exist only for a trial."""
    assert platform.name in ("acceptance", "restored", "demo")
    monitored = platform.name != "restored"
    database = platform.config["database"]
    for name in ("agent", *local_platform.SERVICES, "exporter"):
        platform.end(name)
    if monitored:
        subprocess.run(["docker", "stop", *containers], capture_output=True)
    if exists(platform):
        left = platform.psql("SELECT coalesce(string_agg(container_id, ' '), '') FROM resource_reservations WHERE state <> 'released' AND container_id IS NOT NULL", database).split()
        for container in left:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        platform.owner("tensorramp.database_roles", "remove")
        if monitored and platform.psql(f"SELECT 1 FROM pg_roles WHERE rolname = '{role}'") == "1":
            monitoring_role.remove(local_platform.CONTAINER, database, role, platform.home / "monitoring", False)
        platform.psql(f"DROP DATABASE {database}")
    if platform.home.exists():
        shutil.rmtree(platform.home)


def pinned(https):
    """The browser of the test accepts exactly this one key and finds the name on this machine. Nothing on the Mac is told to trust it."""
    if not https:
        return {}
    from cryptography.hazmat.primitives import serialization
    from tensorramp import console_tls
    key = console_tls.certificate((PLATFORM.home / "tls/server.pem").read_bytes()).public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return {"spki": base64.b64encode(hashlib.sha256(key).digest()).decode(), "name": HTTPS_NAME}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--https", action="store_true")
    parser.add_argument("--discard", action="store_true", help="first remove what an earlier run left")
    options = parser.parse_args()
    PLATFORM.start_database()
    if options.discard:
        discard()
    if exists() or PLATFORM.home.exists():
        raise SystemExit("An acceptance environment exists already. Look at it, then use --discard to remove it.")
    began, password, code = time.monotonic(), secrets.token_urlsafe(24), 1
    times = {}
    try:
        secure = [("https", lambda: command("https", "--name", HTTPS_NAME, "--port", "3444"))] if options.https else []
        for name, action in (("setup", lambda: command("setup")), *secure, ("start", lambda: command("start")),
                             ("administrator", lambda: command("create-administrator", "--username", "first-admin", "--password-stdin", input=password + "\n")), ("monitoring", monitoring)):
            at = time.monotonic()
            action()
            times[name] = round(time.monotonic() - at, 1)
        environment = {**PLATFORM.environment(), "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1", "ACCEPTANCE": json.dumps({
            "web": PLATFORM.origin(), "direct": {name: PLATFORM.url(name) for name in ("web", "api")}, **pinned(options.https), "mlflow": PLATFORM.url("mlflow"), "prometheus": PLATFORM.url("prometheus"), "report": str(REPORT), "administrator": {"username": "first-admin", "password": password}})}
        environment.pop("PYTHONPATH")
        at = time.monotonic()
        code = subprocess.run(["npx", "--no-install", "playwright", "test", "--config", "playwright.acceptance.config.ts", *([] if options.https else ["journey"])], cwd=ROOT / "frontend", env=environment).returncode
        times["journey"] = round(time.monotonic() - at, 1)
        command("status")
        REPORT.write_text(json.dumps({**json.loads(REPORT.read_text()), "passed": code == 0, "seconds": times}, indent=1))
    finally:
        if not options.keep:
            discard()
    print(f"\n{'Passed' if code == 0 else 'FAILED'} in {time.monotonic() - began:.0f} s. Report: {REPORT.relative_to(ROOT)}")
    return code


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())

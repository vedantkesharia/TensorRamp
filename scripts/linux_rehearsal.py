"""Installs the control plane in Linux containers, in the order of docs/LINUX_INSTALLATION.md, with the current source code.

This is a rehearsal, not an installation on a Linux computer. Real: Linux, Python 3.11, empty PostgreSQL, all migrations, restricted roles, the
console API, the alert receiver, Prometheus on the network of the host with compose.observability.linux.yaml, certificates and their check
by OpenSSL 3. Not covered: systemd, a package manager, the frontend and its HTTPS edge (there is no Linux image with Node.js here), workers.
The network of the host is the one of the virtual machine of Docker Desktop. Needs no download.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAMP = uuid.uuid4().hex[:8]
IMAGE, POSTGRES = "tensorramp-control:local", "postgres:17"
PORTS = {"database": 55739, "console": 8040, "alerts": 9145, "prometheus": 9140, "exporter": 9464}
REPORT = ROOT / ".local/platform/linux-report.json"


def docker(*arguments, check=True, **options):
    done = subprocess.run(["docker", *map(str, arguments)], capture_output=True, text=True, timeout=options.pop("timeout", 120), **options)
    if check and done.returncode:
        raise SystemExit(f"docker {arguments[0]} failed: {(done.stderr or done.stdout)[-800:]}")
    return done


def main():
    folder = Path(tempfile.mkdtemp(prefix="linux-rehearsal-", dir=ROOT / ".local"))
    names, facts, password = [], {}, secrets.token_hex(16)
    url = f"postgresql+psycopg://tensorramp:{password}@127.0.0.1:{PORTS['database']}/tensorramp_dev"
    mounts = [part for name in ("backend", "ml", "migrations", "observability", "scripts") for part in ("-v", f"{ROOT / name}:/src/{name}:ro")] + ["-v", f"{ROOT}/alembic.ini:/src/alembic.ini:ro", "-v", f"{folder}:/data"]
    base = ["--pull=never", "--network=host", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}", "--tmpfs", "/tmp", *mounts, "-w", "/src",
            "-e", "PYTHONPATH=/src/backend:/src/ml:/src/scripts", "-e", "PYTHONDONTWRITEBYTECODE=1"]

    def once(*command, environment=(), **options):
        return docker("run", "--rm", "-i", *base, *(part for item in environment for part in ("-e", item)), IMAGE, *command, **options).stdout.strip()

    def service(name, *command, image=IMAGE, options=None):
        full = f"tensorramp-linux-{STAMP}-{name}"
        names.append(full)
        docker("run", "-d", "--name", full, *(base if options is None else options), image, *command)
        return full

    def python(code, *arguments, **options):
        return once("python", "-c", code, *arguments, **options)

    def wait(what, condition, seconds=60):
        for _ in range(seconds * 2):
            if condition():
                return
            time.sleep(0.5)
        raise SystemExit(f"Waited {seconds} s in vain: {what}")
    fetch = "import sys, urllib.request as u; print(u.urlopen(sys.argv[1], timeout=4).read().decode())"

    def query(expression):
        from urllib.parse import quote
        done = docker("exec", names[0], "true", check=False)
        text = python(fetch, f"http://127.0.0.1:{PORTS['prometheus']}/api/v1/query?query={quote(expression)}", check=False)
        return json.loads(text)["data"]["result"] if done.returncode == 0 and text else []
    began, passed = time.monotonic(), False
    try:
        facts["system"] = python("import platform, ssl; print(platform.system(), platform.machine(), 'Python', platform.python_version(), ssl.OPENSSL_VERSION)")
        # 1. An empty database that listens on this machine only
        database = service("postgres", "-c", "listen_addresses=127.0.0.1", "-c", f"port={PORTS['database']}", image=POSTGRES, options=[
            "--pull=never", "--network=host", "--tmpfs", "/var/lib/postgresql/data", "-e", "POSTGRES_USER=tensorramp", "-e", "POSTGRES_DB=tensorramp_dev", "-e", f"POSTGRES_PASSWORD={password}"])
        wait("PostgreSQL", lambda: docker("exec", database, "pg_isready", "-q", "-h", "127.0.0.1", "-p", PORTS["database"], check=False).returncode == 0)
        time.sleep(1)
        # 2. Migrations and restricted roles, both twice: repeating them must change nothing
        for _ in range(2):
            once("python", "-m", "alembic", "upgrade", "head", environment=[f"TENSORRAMP_DATABASE_URL={url}"])
            facts["roles"] = once("python", "-m", "tensorramp.database_roles", "apply", "--directory", "/data/credentials", environment=[f"TENSORRAMP_DATABASE_URL={url}"])
        once("python", "-m", "tensorramp.database_roles", "check", environment=[f"TENSORRAMP_DATABASE_URL={url}"])
        # 3. The first account, then the console API with its three accounts and the receiver
        role = lambda name: (folder / f"credentials/{name}-url").read_text().strip()  # noqa: E731
        person = secrets.token_urlsafe(18)
        once("python", "-m", "tensorramp.console_admin", "create-administrator", "--username", "first-admin", "--password-stdin", environment=[f"TENSORRAMP_DATABASE_URL={role('console_auth')}"], input=person + "\n")
        environment = [part for name in ("READ", "AUTH", "CHANGES") for part in ("-e", f"TENSORRAMP_CONSOLE_{name}_DATABASE_URL={role('console_' + name.lower())}")]
        console = service("console", "python", "-m", "tensorramp.console_api", "--port", PORTS["console"], "--origin", "https://console.internal:3443", options=[*base, *environment])
        service("alerts", "python", "-m", "tensorramp.alert_receiver", "serve", "--port", PORTS["alerts"], "--prometheus", f"http://127.0.0.1:{PORTS['prometheus']}", "--directory", "/data/alerts", "--interval-seconds", "1")
        wait("the console API", lambda: docker("run", "--rm", *base, IMAGE, "python", "-c", fetch, f"http://127.0.0.1:{PORTS['console']}/health", check=False).returncode == 0)
        login = ("import json, sys, urllib.request as u; r = u.urlopen(u.Request(sys.argv[1] + '/v1/session/login', json.dumps({'username': 'first-admin', 'password': sys.stdin.readline().strip()}).encode(), "
                 "{'Content-Type': 'application/json', 'Origin': 'https://console.internal:3443'}), timeout=9); c = r.headers['set-cookie']; print(c.split('=')[0], 'Secure' in c, 'HttpOnly' in c)")
        facts["login"] = python(login, f"http://127.0.0.1:{PORTS['console']}", input=person + "\n")
        assert facts["login"] == "__Host-tensorramp_session_3443 True True", facts["login"]
        # 4. Certificates, checked by the OpenSSL of this Linux, including the limit to one name
        facts["certificates"] = python("""
import socket, ssl, sys, threading
from tensorramp import console_tls, pki
console_tls.ensure('/data/tls', 'console.internal'); console_tls.ensure('/data/tls-address', '10.0.0.5')
pki.write_private('/data/forged.pem', pki.Authority.load('/data/tls').issue_server(['bank.example'], days=5))
def ask(pem, ca, name):
    s = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); s.load_cert_chain(pem); a, b = socket.socketpair()
    def answer():
        try: s.wrap_socket(a, server_side=True).close()
        except OSError: a.close()
    threading.Thread(target=answer, daemon=True).start()
    try:
        with ssl.create_default_context(cafile=ca).wrap_socket(b, server_hostname=name) as c: return c.version()
    except ssl.SSLCertVerificationError as e: return 'refused'
print(ask('/data/tls/server.pem', '/data/tls/ca.pem', 'console.internal'), ask('/data/tls-address/server.pem', '/data/tls-address/ca.pem', '10.0.0.5'), ask('/data/forged.pem', '/data/tls/ca.pem', 'bank.example'))""")
        assert facts["certificates"] == "TLSv1.3 TLSv1.3 refused", facts["certificates"]
        # 5. Prometheus as the Linux overlay describes it
        rendered = json.loads(subprocess.run(["docker", "compose", "-f", "compose.observability.yaml", "-f", "compose.observability.linux.yaml", "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True,
                                             check=True, env={**os.environ, "TENSORRAMP_UID": str(os.getuid()), "TENSORRAMP_GID": str(os.getgid()), "TENSORRAMP_PROMETHEUS_PORT": str(PORTS["prometheus"])}).stdout)["services"]
        prometheus = rendered["prometheus"]
        assert prometheus["network_mode"] == rendered["grafana"]["network_mode"] == "host" and "ports" not in prometheus and "ports" not in rendered["grafana"]
        (folder / "prometheus.yml").write_text((ROOT / "observability/prometheus/prometheus.yml").read_text().replace(":8010", f":{PORTS['console']}").replace(":9095", f":{PORTS['alerts']}")
                                               .replace("localhost:9090", f"localhost:{PORTS['prometheus']}").replace("_interval: 15s", "_interval: 2s").replace("scrape_timeout: 12s", "scrape_timeout: 2s"))
        (folder / "rules.yml").write_text((ROOT / "observability/prometheus/rules.yml").read_text().replace("for: 5m", "for: 2s"))
        hosts = [part for host in prometheus["extra_hosts"] for part in ("--add-host", host.replace("=", ":"))]
        options = ["--pull=never", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--tmpfs", "/prometheus:mode=1777", "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{folder}:/etc/prometheus:ro"]
        service("prometheus", *prometheus["command"], image=prometheus["image"], options=[*options, "--network=host", *hosts])
        up = lambda: [item["value"][1] for item in query('up{job="console"}')]  # noqa: E731
        wait("Prometheus reads the console API", lambda: up() == ["1"])
        facts["prometheus_reads_the_console_on_loopback"] = True
        # 6. An alert reaches the receiver, its end as well
        docker("stop", "-t", "5", console)
        journal = folder / "alerts/journal.jsonl"
        seen = lambda: [json.loads(line)["event"] for line in journal.read_text().splitlines() if "ConsoleDown" in line] if journal.exists() else []  # noqa: E731
        wait("the alert", lambda: seen() == ["firing"])
        docker("start", console)
        wait("its end", lambda: seen() == ["firing", "resolved"], 90)
        facts["alert"] = seen()
        # 7. Nothing of it can be reached from another network
        address = docker("run", "--rm", "--pull=never", "--entrypoint", "sh", POSTGRES, "-c", "awk '$2 == \"00000000\" {print $3}' /proc/net/route").stdout.strip()
        gateway = ".".join(str(int(address[place:place + 2], 16)) for place in (6, 4, 2, 0))
        probe = "import socket, sys\nfor p in sys.argv[2:]:\n s = socket.socket(); s.settimeout(2); print(p, s.connect_ex((sys.argv[1], int(p))) == 0)"
        outside = docker("run", "--rm", "--pull=never", IMAGE, "python", "-c", probe, gateway, *(PORTS[name] for name in ("database", "console", "alerts", "prometheus"))).stdout.split()
        assert outside[1::2] == ["False"] * 4, outside
        facts["reachable_from_another_network"] = False
        passed = True
    finally:
        if not passed:
            for name in names:
                print(name, docker("logs", "--tail", "8", name, check=False).stderr[-900:], file=sys.stderr)
        for name in names:
            docker("rm", "-f", "-v", name, check=False)
        shutil.rmtree(folder)
        REPORT.write_text(json.dumps({"passed": passed, "seconds": round(time.monotonic() - began, 1), **facts}, indent=1))
    print(REPORT.read_text())


if __name__ == "__main__":
    os.umask(0o022)  # the containers read some of these files as other users
    main()

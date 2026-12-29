"""An isolated platform for demonstrations and recordings. Guide and storyboard: docs/DEMO_RUNBOOK.md

    prepare      copies the registered experiments of development (read only) into the environment "demo", then starts it with monitoring
    invite       opens enrollment, joins one worker over mutual TLS, starts its agent and approves its capacity (the approval of the target
                 stays for the browser)
    kill-agent   kills the agent of the running job and starts a new one after three seconds
    kill-container   kills the training container of the running job
    check        everything that must be true before a recording starts
    remove       deletes this environment and nothing else

Real: every service, account, worker, container and job. The worker runs on this computer. The Kaggle results in the copy were made by hand.
"""
import argparse
import getpass
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import uuid

import acceptance
import local_platform
from acceptance import ROOT, exists
from deployment_acceptance import agent
from recovery_drill import sql, wait

DEMO, SOURCE = local_platform.Platform("demo"), local_platform.Platform("development")
MONITOR = {"role": "tensorramp_monitor_demo", "container": "tensorramp-demo-prometheus", "exporter_port": 9484}
GRAFANA, NETWORK, USER = "tensorramp-demo-grafana", "tensorramp-demo", "presenter"
PLACE = DEMO.home / "worker-machine"


def command(*arguments, environment="demo", **options):
    acceptance.command(*map(str, arguments), environment=environment, **options)


def grafana():
    """The same dashboards as in daily use, reading the Prometheus of the demo. The password is in a private file and never printed."""
    folder = DEMO.home / "monitoring"
    local_platform.private(folder / "grafana-password", secrets.token_urlsafe(12))
    compose = (ROOT / "compose.observability.yaml").read_text()
    image = re.search(r"image: (grafana/grafana\S+)", compose).group(1)
    provisioning = folder / "provisioning"
    shutil.copytree(ROOT / "observability/grafana/provisioning", provisioning)
    source = next((provisioning / "datasources").glob("*.yml"))
    source.write_text(source.read_text().replace("http://prometheus:9090", f"http://{MONITOR['container']}:9090"))
    for path in (provisioning, *provisioning.rglob("*")):
        path.chmod(0o755 if path.is_dir() else 0o644)
    # Both containers meet in a network of their own; the port is published on this machine only.
    local_platform.run("docker", "network", "create", NETWORK)
    local_platform.run("docker", "network", "connect", NETWORK, MONITOR["container"])
    environment = dict(re.findall(r"^      (GF_(?!SECURITY_ADMIN_PASSWORD)\w+): \"?([^\"\n]+)\"?$", compose, re.M))
    local_platform.run("docker", "run", "-d", "--rm", "--pull=never", "--name", GRAFANA, "--network", NETWORK, "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=512m",
                       "-p", f"127.0.0.1:{DEMO.config['grafana']}:3000", *(part for name, value in environment.items() for part in ("-e", f"{name}={value}")),
                       "-e", "GF_SECURITY_ADMIN_PASSWORD__FILE=/run/grafana-password", "-v", f"{folder}/grafana-password:/run/grafana-password:ro",
                       "-v", f"{provisioning}:/etc/grafana/provisioning:ro", "-v", f"{ROOT}/observability/grafana/dashboards:/var/lib/grafana/dashboards:ro", image)
    wait("Grafana", lambda: local_platform.answers(DEMO.url("grafana", "/api/health")), 60)


def prepare(password):
    SOURCE.start_database()
    if exists(DEMO) or DEMO.home.exists():
        raise SystemExit("A demo exists already. Remove it first: scripts/demo.py remove")
    folder = ROOT / ".local/backups" / f"demo-{uuid.uuid4().hex[:8]}"
    try:
        command("backup", "--output", folder, "--without-secrets", environment="development")
        command("restore", folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    command("remote-workers", "--name", "localhost")
    acceptance.monitoring(DEMO, **MONITOR)
    grafana()
    command("start")
    command("create-administrator", "--username", USER, "--password-stdin", input=password + "\n")
    print(f"\nOpen {DEMO.url('web')} and sign in as {USER}. Grafana: user admin, password in the private file .local/platform/demo/monitoring/grafana-password")


def start_agent():
    server = f"https://localhost:{DEMO.config['workers']}"
    image = local_platform.run("docker", "image", "inspect", "-f", "{{.Id}}", local_platform.WORKER_IMAGE).stdout.strip()
    DEMO.launch("agent", agent("run", "--identity", PLACE / "identity", "--server", server, "--staging", PLACE / "staging", "--image-id", image, "--checkpoint-pause-seconds", 2),
                DEMO.environment(), check=lambda: sql(DEMO, "SELECT coalesce(max(heartbeat_at) > now() - interval '3 seconds', false) FROM worker_agents") == "t")


def invite():
    PLACE.mkdir(mode=0o700)
    done = subprocess.run(["sh", "scripts/tensorramp.sh", "--environment", "demo", "invite", "--output", str(PLACE / "invitation")], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-300:]
    print("Invitation created: valid for 15 minutes and one worker")
    joined = subprocess.run(agent("enroll", "--invitation", PLACE / "invitation", "--identity", PLACE / "identity", "--server", f"https://localhost:{DEMO.config['enrollment']}"),
                            cwd=ROOT, env=DEMO.environment(), capture_output=True, text=True, timeout=60)
    assert joined.returncode == 0, joined.stderr[-300:]
    worker = joined.stdout.split()[1]
    shutil.rmtree(PLACE / "invitation")
    print(f"Worker {worker[:8]} joined over mutual TLS. Its key never left it. Invitation destroyed")
    for arguments, line in ((("remote-workers", "--close-enrollment"), "Enrollment closed: nobody else can join"),):
        subprocess.run(["sh", "scripts/tensorramp.sh", "--environment", "demo", *arguments], cwd=ROOT, check=True, capture_output=True)
        print(line)
    start_agent()
    subprocess.run(["sh", "scripts/tensorramp.sh", "--environment", "demo", "approve-worker", "--agent-id", worker, "--name", "Remote CPU worker", "--cpu", "1", "--memory-gib", "2"], cwd=ROOT, check=True, capture_output=True)
    print("Agent runs. Capacity offered: 1 core, 2 GiB. An administrator must now approve it in the console")


def running_container():
    found = sql(DEMO, "SELECT container_id, job_id FROM resource_reservations WHERE runtime_state = 'running' AND state <> 'released' LIMIT 1").split("|")
    if len(found) < 2:
        raise SystemExit("No job is running")
    step = sql(DEMO, f"SELECT coalesce(max(step), 0) FROM managed_checkpoints WHERE job_id = '{uuid.UUID(found[1])}'")
    if step == "0":
        raise SystemExit("The job has no checkpoint yet. Wait a few seconds, or it would begin again from the start")
    return found[0], step


def kill_container():
    container, step = running_container()
    subprocess.run(["docker", "kill", container], check=True, capture_output=True)
    print(f"Training container {container[:12]} killed. Last accepted checkpoint: step {step}")


def kill_agent():
    _, step = running_container()
    os.killpg(DEMO.running("agent"), signal.SIGKILL)
    print(f"Worker agent killed. Last accepted checkpoint: step {step}")
    wait("its end", lambda: DEMO.running("agent") is None, 10)
    time.sleep(3)
    start_agent()
    print("A new agent runs. It first removes what the old one left")


def check():
    states = {name: local_platform.answers(DEMO.url(name, path)) for name, path in (("web", "/"), ("mlflow", "/health"), ("prometheus", "/-/ready"), ("grafana", "/api/health"))}
    states["agent"] = DEMO.running("agent") is not None
    states["no job is running"] = sql(DEMO, "SELECT count(*) FROM resource_reservations WHERE state <> 'released'") == "0"
    states["experiments are there"] = int(sql(DEMO, "SELECT count(*) FROM inference_benchmarks")) > 0
    print(json.dumps(states, indent=1))
    return 0 if all(states.values()) else 1


def remove():
    acceptance.discard(DEMO, MONITOR["role"], (GRAFANA, MONITOR["container"]))
    subprocess.run(["docker", "network", "rm", NETWORK], capture_output=True)
    print("The demo environment is gone. Development was not touched")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", choices=("prepare", "invite", "kill-agent", "kill-container", "check", "remove"))
    parser.add_argument("--password-stdin", action="store_true")
    options = parser.parse_args()
    if options.stage == "prepare":
        return prepare(sys.stdin.readline().rstrip("\n") if options.password_stdin else getpass.getpass(f"New password for {USER} (at least 12 characters): "))
    return {"invite": invite, "kill-agent": kill_agent, "kill-container": kill_container, "check": check, "remove": remove}[options.stage]()


if __name__ == "__main__":
    os.umask(0o077)
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
    sys.exit(main())

"""The acceptance of a deployment from an empty environment to a restored backup, with the commands of the installation guide and no browser.

setup, migrations, HTTPS, administrator, tenant and quota, remote CPU worker over mutual TLS, LoRA training, checkpoint, killed worker,
recovery, result, MLflow, metrics, alert mail to a receiver on this machine, backup, restore into a second environment, comparison.

Everything is real except: the worker runs on the same machine, the mail server is scripts/smtp_receiver.py, and the browser is an HTTPS
client that trusts exactly the authority of this console. No GPU, no network, no cloud. It works on macOS and is written for Linux too.

    python scripts/deployment_acceptance.py [--keep] [--discard]
"""
import argparse
import http.client
import json
import os
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid

import acceptance
import local_platform
import platform_recovery
import recovery_drill
import smtp_receiver
from acceptance import HTTPS_NAME, PLATFORM as ORIGINAL, ROOT, command, discard, exists
from recovery_drill import GIB, RESTORED, runs, sql, wait

REPORT = ROOT / ".local/platform/deployment-acceptance.json"
STEPS, EVERY = 12, 2


class SecurePerson(recovery_drill.Person):
    """The console over HTTPS. The name is found without DNS; the certificate must be valid for it."""

    def __init__(self, platform, name, password):
        super().__init__(platform, name, password)
        self.settings, self.host, self.origin = platform.https(), platform.web_host(), platform.origin()
        self.context = ssl.create_default_context(cafile=str(platform.home / "tls/ca.pem"))

    def ask(self, method, path, body=None, **headers):
        connection = http.client.HTTPSConnection(self.settings["name"], self.settings["port"], timeout=30)
        plain = socket.create_connection((self.settings["address"], self.settings["port"]), timeout=30)
        connection.sock = self.context.wrap_socket(plain, server_hostname=self.settings["name"])
        connection.request(method, "/api/console/v1/" + path, None if body is None else json.dumps(body),
                           {"Host": self.host, "Origin": self.origin, "Cookie": self.cookie, "X-CSRF-Token": self.token, **({"Content-Type": "application/json"} if body is not None else {}), **headers})
        answer = connection.getresponse()
        content = json.loads(answer.read() or b"null")
        if answer.getheader("Set-Cookie"):
            assert all(word in answer.getheader("Set-Cookie").lower() for word in ("__host-", "secure", "httponly", "samesite=strict")), "the cookie must be bound to HTTPS and this host"
            self.cookie = answer.getheader("Set-Cookie").split(";")[0]
        connection.close()
        return answer.status, content


def measured(query):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ORIGINAL.url("prometheus", "/api/v1/query?" + urllib.parse.urlencode({"query": query})), timeout=5) as answer:
        found = json.loads(answer.read())["data"]["result"]
    return float(found[0]["value"][1]) if found else None


def learned(result, steps=STEPS):
    """What training produced, without times and names: the loss of every step, every answer, and the bytes of the final adapter."""
    def plain(value):
        if isinstance(value, dict):
            return {key: plain(item) for key, item in value.items() if not key.endswith("seconds")}
        return [plain(item) for item in value] if isinstance(value, list) else value
    return {"losses": [step["loss"] for step in result["history"]], "evaluation": plain(result["evaluation"]),
            "adapter": [item["sha256"] for item in result["artifacts"] if item["path"] == f"checkpoints/step-{steps:06d}/adapter_model.safetensors"]}


def agent(*arguments):
    """What a person types on the worker machine. It gets no database address."""
    return [sys.executable, "-m", "tensorramp.worker_agent", *map(str, arguments)]


def chain(facts, folder, word, post):
    times = facts["seconds_per_step"] = {}
    last = [time.monotonic()]

    def done(name):
        times[name], last[0] = round(time.monotonic() - last[0], 1), time.monotonic()
        print(f"--- {name}: {times[name]} s", flush=True)

    command("setup")
    facts["revision"] = ORIGINAL.revision()[0]
    command("https", "--name", HTTPS_NAME, "--port", "3444")
    command("mail", "--host", "127.0.0.1", "--port", str(post.port), "--security", "none", "--from", "platform@tensorramp.example", "--to", "operator@tensorramp.example")
    command("remote-workers", "--name", "localhost")
    acceptance.monitoring()
    command("start")
    command("mail", "--test")
    assert "TEST" in post.messages[0][2]["Subject"]
    password = secrets.token_urlsafe(24)
    command("create-administrator", "--username", "first-admin", "--password-stdin", input=password + "\n")
    admin = SecurePerson(ORIGINAL, "first-admin", password)
    assert admin.sign_in() == 200
    done("install, HTTPS, administrator")

    # A worker joins over mutual TLS. Everything it knows comes from the invitation.
    place = ORIGINAL.home / "worker-machine"
    place.mkdir(mode=0o700)
    command("invite", "--output", str(place / "invitation"))
    enrollment, server = (f"https://localhost:{ORIGINAL.config[name]}" for name in ("enrollment", "workers"))
    plain = {**ORIGINAL.environment()}
    joined = subprocess.run(agent("enroll", "--invitation", place / "invitation", "--identity", place / "identity", "--server", enrollment), cwd=ROOT, env=plain, capture_output=True, text=True, timeout=60)
    assert joined.returncode == 0, joined.stderr[-500:]
    worker = joined.stdout.split()[1]
    again = subprocess.run(agent("enroll", "--invitation", place / "invitation", "--identity", place / "thief", "--server", enrollment), cwd=ROOT, env=plain, capture_output=True, text=True, timeout=60)
    assert again.returncode != 0, "an invitation must work for one worker only"
    shutil.rmtree(place / "invitation")
    command("remote-workers", "--close-enrollment")
    image = local_platform.run("docker", "image", "inspect", "-f", "{{.Id}}", local_platform.WORKER_IMAGE).stdout.strip()
    (place / "staging").mkdir(mode=0o700)

    def start_agent():
        ORIGINAL.launch("agent", agent("run", "--identity", place / "identity", "--server", server, "--staging", place / "staging", "--image-id", image, "--checkpoint-pause-seconds", 1),
                        plain, check=lambda: sql(ORIGINAL, f"SELECT heartbeat_at > now() - interval '3 seconds' FROM worker_agents WHERE id = '{uuid.UUID(worker)}'") == "t")
    start_agent()
    command("approve-worker", "--agent-id", worker, "--name", "Remote CPU", "--cpu", "2", "--memory-gib", "2")
    target = sql(ORIGINAL, "SELECT group_id FROM submission_targets")
    facts["worker"] = {"joined_over_mutual_tls": True, "invitation_worked_once": True, "architecture": local_platform.run("docker", "info", "--format", "{{.Architecture}}").stdout.strip()}
    done("remote worker")

    # Tenant, quota, operator, two equal LoRA jobs: one undisturbed, one whose worker is killed
    tenant = admin.must("POST", "tenants", {"name": "Research", "limits": {"max_jobs": 2, "max_cpu_millicores": 2000, "max_ram_bytes": 4 * GIB}})["tenant_id"]
    admin.must("POST", f"targets/{target}", {"approved": True})
    first = admin.must("POST", "accounts", {"username": "operator", "role": "operator", "tenants": [tenant]})["temporary_password"]
    operator = SecurePerson(ORIGINAL, "operator", first)
    assert operator.sign_in() == 200
    operator.password = secrets.token_urlsafe(18)
    operator.must("POST", "session/password", {"current": first, "new": operator.password})
    assert operator.sign_in() == 200
    offered = next(item for item in operator.must("GET", "submission")["workloads"] if item["id"] == "lora-fixture")["settings"]
    settings = {name: int(item["default"]) if item["default"] == int(item["default"]) else item["default"] for name, item in offered.items()}
    body = {"workload": "lora-fixture", "tenant_id": tenant, "target_id": target, "settings": {**settings, "steps": STEPS}, "seed": 7, "checkpoint_every": EVERY,
            "cpu_millicores": 1000, "ram_bytes": GIB, "priority": 0, "max_attempts": 3}
    refused, _ = operator.ask("POST", "jobs", {**body, "cpu_millicores": 4000}, **{"Idempotency-Key": str(uuid.uuid4())})
    assert refused in (409, 422), "more than the quota must be refused"
    submit = lambda: operator.must("POST", "jobs", body, **{"Idempotency-Key": str(uuid.uuid4())})["job_id"]  # noqa: E731
    state = lambda platform, job: sql(platform, f"SELECT state FROM training_jobs WHERE id = '{uuid.UUID(job)}'")  # noqa: E731
    wait("the target to be ready", lambda: operator.must("GET", "submission")["targets"][0]["ready"], 60)
    undisturbed = submit()
    wait("the undisturbed job", lambda: state(ORIGINAL, undisturbed) == "succeeded", 180)
    done("LoRA job")
    interrupted = submit()
    step = lambda: int(sql(ORIGINAL, f"SELECT coalesce(max(step), 0) FROM managed_checkpoints WHERE job_id = '{interrupted}'"))  # noqa: E731
    wait("two checkpoints", lambda: step() >= 2 * EVERY, 180)
    os.killpg(ORIGINAL.running("agent"), signal.SIGKILL)
    lost = step()
    container = sql(ORIGINAL, f"SELECT container_id FROM resource_reservations WHERE job_id = '{interrupted}' AND state <> 'released'")
    wait("the end of the killed agent", lambda: ORIGINAL.running("agent") is None, 10)
    start_agent()
    wait("the interrupted job", lambda: state(ORIGINAL, interrupted) == "succeeded", 240)
    attempts = json.loads(sql(ORIGINAL, f"SELECT json_agg(state ORDER BY fencing_token) FROM execution_attempts WHERE job_id = '{interrupted}'"))
    results = {job: learned(result) for job, result in json.loads(sql(ORIGINAL, "SELECT json_object_agg(job_id, result_metadata->'result') FROM managed_results")).items()}
    resumed = int(sql(ORIGINAL, f"SELECT min(c.step) FROM managed_checkpoints c JOIN execution_attempts a ON a.id = c.attempt_id WHERE c.job_id = '{interrupted}' AND a.state = 'succeeded'"))
    assert len(attempts) == 2 and attempts[-1] == "succeeded" and resumed == lost + EVERY, (attempts, resumed, lost)
    assert len(results[undisturbed]["losses"]) == STEPS and results[undisturbed]["adapter"] and results[undisturbed] == results[interrupted], "the interrupted job must reach exactly the result of the undisturbed one"
    assert subprocess.run(["docker", "inspect", container], capture_output=True).returncode, "the container of the killed worker must be gone"
    facts["job"] = {"workload": "lora-fixture", "steps": STEPS, "worker_killed_at_step": lost, "first_new_checkpoint": resumed, "attempts": attempts, "same_losses_evaluation_and_adapter_weights_as_undisturbed_job": True}
    done("interruption and recovery")

    # What others see: MLflow, Prometheus, and a person with a mailbox
    wait("two runs in MLflow", lambda: sql(ORIGINAL, "SELECT count(*) FROM tracking_outbox WHERE state = 'delivered'") == "2")
    for query in ('min(up{job=~"tensorramp|console|worker-server"})', "min(tensorramp_exporter_collection_success)", 'min(tensorramp_console_database_up)'):
        wait(query, lambda: measured(query) == 1, 60)
    assert measured('count(up{job=~"tensorramp|console|worker-server"})') == 3
    original_runs = runs(ORIGINAL)
    assert original_runs["runs"] == 2
    subprocess.run(["docker", "stop", "-t", "2", acceptance.PROMETHEUS], check=True, capture_output=True)
    facts["seen"] = {"mlflow_runs": 2, "scraped_services": 3}
    done("MLflow, metrics")

    # Backup and a second, separate platform. The original goes on, so the copy runs no jobs.
    command("backup", "--output", str(folder), "--passphrase-stdin", input=word + "\n")
    manifest = platform_recovery.check(folder)
    command("restore", str(folder), environment="restored")
    command("start", environment="restored")
    compared, problems = platform_recovery.verify(RESTORED.owner_url())
    assert not problems and compared == 4 * int(sql(RESTORED, "SELECT count(*) FROM managed_checkpoints")) > 0, (compared, problems)  # a LoRA checkpoint has four files
    assert runs(RESTORED) == original_runs
    same = "SELECT md5(string_agg(t::text, '' ORDER BY t::text)) FROM {} t"
    for table in ("training_jobs", "managed_results", "execution_attempts", "tenant_quotas", "resource_reservations"):
        assert sql(ORIGINAL, same.format(table)) == sql(RESTORED, same.format(table)), table
    other = recovery_drill.Person(RESTORED, operator.name, operator.password)
    assert other.sign_in() == 200 and {job["id"] for job in other.must("GET", "jobs")["items"]} == {undisturbed, interrupted}
    assert sql(RESTORED, "SELECT count(*) FROM worker_identities WHERE revoked_at IS NULL") == "0", "a copied identity must not work twice"
    facts["restore"] = {"tables": len(manifest["database"]["tables"]), "files": len(manifest["files"]), "checkpoint_files_compared": compared, "remote_identities_revoked_in_copy": True}
    command("status", environment="restored")
    done("backup and restore")
    # Prometheus was stopped before the backup. At most one mail a minute, so this can take a little.
    wait("the mail about lost monitoring", lambda: any("MONITORING LOST" in message["Subject"] for _, _, message, _ in post.messages), 100)
    facts["seen"]["mails"] = [str(message["Subject"]) for _, _, message, _ in post.messages]
    done("mail")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--discard", action="store_true", help="first remove what an earlier trial left")
    options = parser.parse_args()
    ORIGINAL.start_database()
    if options.discard:
        discard(RESTORED)
        discard(ORIGINAL)
    if any(exists(platform) or platform.home.exists() for platform in (ORIGINAL, RESTORED)):
        raise SystemExit("A trial environment exists already. Look at it, then remove it with --discard")
    facts, began, folder, passed = {"system": sys.platform}, time.monotonic(), ROOT / ".local/backups" / f"deployment-{uuid.uuid4().hex[:8]}", False
    post = smtp_receiver.Receiver()
    try:
        chain(facts, folder, secrets.token_urlsafe(24), post)
        passed = True
    finally:
        facts.update(passed=passed, seconds=round(time.monotonic() - began, 1))
        REPORT.write_text(json.dumps(facts, indent=1))
        post.close()
        if not options.keep:
            shutil.rmtree(folder, ignore_errors=True)
            discard(RESTORED)
            discard(ORIGINAL)
    print(json.dumps(facts, indent=1))


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())

"""Acceptance of a control plane and a worker on two machines. Plan and commands: docs/AWS_DISTRIBUTED_PLAN.md

On the control machine, as the user of the platform, in this order:
    open ADDRESS        HTTPS console and worker server on a private address, administrator, tenant, operator
    invite FOLDER       invitation for the one worker
    close               no further worker may join
    approve             after the agent runs: its capacity is approved
    baseline            two equal LoRA jobs submitted at once on capacity for one: they must run one after the other
    fault NAME          one more such job, while deploy/aws/distributed.sh breaks something on the worker machine:
                        agent, container, short (10 s without network), long (180 s: lease, quarantine, alert, release)
    seen                MLflow, Prometheus, alerts
    backup FOLDER       encrypted secrets, and what the copy must contain
On the other machine, after `setup`:
    restored FOLDER     restore, compare tables and files, start, sign in

    local               everything above on this computer in throwaway environments. The worker is a process and the network is a small
                        relay that stops passing bytes, so this SIMULATES the second machine. It never touches development.
"""
import argparse
import contextlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import acceptance
import local_platform
import platform_recovery
from acceptance import ROOT, discard, exists
from deployment_acceptance import SecurePerson, agent, learned
from recovery_drill import GIB, Person, runs, sql, wait

NAME = "console.tensorramp.internal"  # nobody has to resolve it: the clients connect to the address and check the certificate for this name
STEPS, EVERY = 40, 2
FAULTS = {"agent": 2, "container": 2, "short": 1, "long": 2}  # how many attempts the job needs
CUT = {"short": 10, "long": 180}  # seconds; long: 30 s lease, 60 s until quarantine, 2 minutes until the alert
SAME = "SELECT md5(string_agg(t::text, '' ORDER BY t::text)) FROM {} t"
COMPARED = ("training_jobs", "managed_results", "execution_attempts", "tenant_quotas", "resource_reservations", "gpu_releases")
OVERLAP = """SELECT count(*) FROM resource_reservations a JOIN resource_reservations b ON a.worker_id = b.worker_id AND a.id < b.id
             AND a.reserved_at < coalesce(b.released_at, 'infinity') AND b.reserved_at < coalesce(a.released_at, 'infinity')"""


class Trial:
    def __init__(self, platform):
        self.platform = platform
        self.path = self.platform.home / "distributed.json"  # private: holds throwaway passwords
        self.notes = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self):
        temporary = self.path.with_suffix(".new")
        temporary.unlink(missing_ok=True)
        local_platform.private(temporary, json.dumps(self.notes))
        temporary.replace(self.path)

    def command(self, *arguments, **options):
        acceptance.command(*map(str, arguments), environment=self.platform.name, **options)

    def sql(self, text):
        return sql(self.platform, text)

    def person(self, name):
        found = SecurePerson(self.platform, name, self.notes["passwords"][name])
        assert found.sign_in() == 200, "the account must work over HTTPS"
        return found

    # Stages -----------------------------------------------------------------------------------------------------------

    def open(self, address, worker_name="localhost"):
        assert not exists(self.platform) or self.sql("SELECT (SELECT count(*) FROM console_accounts) + (SELECT count(*) FROM training_jobs)") == "0", "this platform is in use"
        private = [] if address == "127.0.0.1" else ["--private-network"]
        self.command("https", "--name", NAME, "--address", address, "--port", 3443 if private else 3444, *private)
        self.command("remote-workers", "--name", address if private else worker_name, "--address", address, *private)
        self.command("start")
        passwords = self.notes["passwords"] = {"first-admin": secrets.token_urlsafe(24)}
        self.command("create-administrator", "--username", "first-admin", "--password-stdin", input=passwords["first-admin"] + "\n")
        admin = self.person("first-admin")
        self.notes["tenant"] = admin.must("POST", "tenants", {"name": "Research", "limits": {"max_jobs": 2, "max_cpu_millicores": 2000, "max_ram_bytes": 4 * GIB}})["tenant_id"]
        first = admin.must("POST", "accounts", {"username": "operator", "role": "operator", "tenants": [self.notes["tenant"]]})["temporary_password"]
        operator = SecurePerson(self.platform, "operator", first)
        assert operator.sign_in() == 200
        passwords["operator"] = secrets.token_urlsafe(18)
        operator.must("POST", "session/password", {"current": first, "new": passwords["operator"]})
        self.save()
        return {"console_over_https": True, "accounts": 2}

    def invite(self, folder):
        self.command("invite", "--output", folder)

    def close(self):
        self.command("remote-workers", "--close-enrollment")

    def approve(self):
        worker = self.sql("SELECT id FROM worker_agents")
        wait("the agent", lambda: self.sql(f"SELECT heartbeat_at > now() - interval '3 seconds' FROM worker_agents WHERE id = '{uuid.UUID(worker)}'") == "t", 60)
        self.command("approve-worker", "--agent-id", worker, "--name", "Remote CPU", "--cpu", 1, "--memory-gib", 2)  # room for one job
        target = self.notes["target"] = self.sql("SELECT group_id FROM submission_targets")
        self.person("first-admin").must("POST", f"targets/{target}", {"approved": True})
        operator = self.person("operator")
        wait("the target to be ready", lambda: operator.must("GET", "submission")["targets"][0]["ready"], 60)
        offered = next(item for item in operator.must("GET", "submission")["workloads"] if item["id"] == "lora-fixture")["settings"]
        self.notes["settings"] = {name: int(item["default"]) if item["default"] == int(item["default"]) else item["default"] for name, item in offered.items()}
        self.save()
        return {"worker_approved": True, "jobs_at_once": 1}

    def submit(self, person, **changes):
        body = {"workload": "lora-fixture", "tenant_id": self.notes["tenant"], "target_id": self.notes["target"], "settings": {**self.notes["settings"], "steps": STEPS}, "seed": 7,
                "checkpoint_every": EVERY, "cpu_millicores": 1000, "ram_bytes": GIB, "priority": 0, "max_attempts": 3, **changes}
        return person.ask("POST", "jobs", body, **{"Idempotency-Key": str(uuid.uuid4())})

    def state(self, job):
        return self.sql(f"SELECT state FROM training_jobs WHERE id = '{uuid.UUID(job)}'")

    def result(self, job):
        return learned(json.loads(self.sql(f"SELECT result_metadata->'result' FROM managed_results WHERE job_id = '{uuid.UUID(job)}'")), STEPS)

    def baseline(self):
        operator = self.person("operator")
        refused, _ = self.submit(operator, cpu_millicores=4000)
        assert refused in (409, 422), "more than the quota must be refused"
        jobs = [self.submit(operator)[1]["job_id"] for _ in range(2)]
        wait("both jobs", lambda: all(self.state(job) in ("succeeded", "failed") for job in jobs), 400)
        assert [self.state(job) for job in jobs] == ["succeeded"] * 2 and self.sql(OVERLAP) == "0", "one place must never be used twice at once"
        first, second = map(self.result, jobs)
        assert first == second and len(first["losses"]) == STEPS and first["adapter"], "equal jobs must give equal results"
        self.notes["undisturbed"] = jobs[0]
        self.save()
        return {"over_quota_refused": refused, "ran_one_after_the_other": True, "equal_results": True}

    def fault(self, name):
        """Submits the job, watches what the control plane sees, and judges the end. The fault itself happens on the other machine."""
        job = self.submit(self.person("operator"))[1]["job_id"]
        silence, states, began = 0.0, [], time.monotonic()
        while self.state(job) not in ("succeeded", "failed"):
            assert time.monotonic() - began < 600, "the job did not end"
            age, state = self.sql(f"SELECT extract(epoch FROM now() - (SELECT heartbeat_at FROM worker_agents)), (SELECT runtime_state FROM resource_reservations WHERE job_id = '{job}' AND state <> 'released')").split("|")
            silence = max(silence, float(age))
            if state and state not in states:
                states.append(state)
            time.sleep(0.5)
        attempts = json.loads(self.sql(f"SELECT json_agg(json_build_array(state, failure_reason) ORDER BY fencing_token) FROM execution_attempts WHERE job_id = '{job}'"))
        steps = json.loads(self.sql(f"SELECT json_agg(s ORDER BY t) FROM (SELECT a.fencing_token t, json_build_array(min(c.step), max(c.step)) s FROM managed_checkpoints c JOIN execution_attempts a ON a.id = c.attempt_id WHERE c.job_id = '{job}' GROUP BY 1) x"))
        same = self.state(job) == "succeeded" and self.result(job) == self.result(self.notes["undisturbed"])
        facts = {"fault": name, "attempts": attempts, "checkpoint_steps_by_attempt": steps, "longest_silence_seconds": round(silence, 1), "reservation_states_seen": states,
                 "same_result_as_undisturbed_job": same, "seconds": round(time.monotonic() - began, 1)}
        checks = {"attempts": len(attempts) == FAULTS[name] and attempts[-1][0] == "succeeded", "result": same, "one place": self.sql(OVERLAP) == "0",
                  "released": self.sql("SELECT count(*) FROM resource_reservations WHERE state <> 'released'") == "0"}
        if FAULTS[name] == 2:
            checks["continued from the last accepted checkpoint"] = len(steps) == 2 and steps[1][0] == steps[0][1] + EVERY
        if name in CUT:
            checks["the connection was really cut"] = silence >= CUT[name] - 3
        if name == "long":
            checks.update({"lease expired": attempts[0][0] == "expired", "quarantined": "quarantined" in states})
            self.notes["ended"] = json.loads(self.sql("SELECT row_to_json(d) FROM (SELECT id AS dispatch_id, owner_id, epoch, reservation_id, launch_id, attempt_id, fencing_token "
                                                      f"FROM dispatches WHERE job_id = '{job}' ORDER BY fencing_token LIMIT 1) d"))
            self.save()
            facts["authority_of_ended_attempt"] = self.notes["ended"]  # not secret: useless without the worker's own two credentials
        facts["failed_checks"] = [text for text, passed in checks.items() if not passed]
        return facts

    def measured(self, query):
        url = self.platform.url("prometheus", "/api/v1/query?" + urllib.parse.urlencode({"query": query}))
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5) as answer:
            return json.loads(answer.read())["data"]["result"]

    def seen(self):
        wait("MLflow", lambda: self.sql("SELECT count(*) FROM tracking_outbox WHERE state <> 'delivered'") == "0", 90)
        results = int(self.sql("SELECT count(*) FROM managed_results"))
        assert runs(self.platform)["runs"] == results
        wait("the worker server in Prometheus", lambda: [row["value"][1] for row in self.measured('up{job="worker-server"}')] == ["1"], 60)
        connected = self.measured('tensorramp_worker_server_agents{status="connected"}')
        fired = self.measured('max_over_time(ALERTS{alertname="TensorRampRemoteAgentSilent",alertstate="firing"}[30m])')
        assert [row["value"][1] for row in connected] == ["1"] and fired, "the silent worker must have raised the alert"
        facts = {"mlflow_runs": results, "connected_agents": 1, "alert_fired_while_silent": fired[0]["metric"]["alertname"]}
        journal = self.platform.home / "alerts/journal.jsonl"
        def ended():
            lines = [line for line in map(json.loads, journal.read_text().splitlines()) if line.get("labels", {}).get("alertname") == "TensorRampRemoteAgentSilent"]
            return [line["at"] for line in lines] if [line["event"] for line in lines[-2:]] == ["firing", "resolved"] else None
        wait("the end of the alert in the journal", ended, 300)
        assert not self.measured('ALERTS{alertname="TensorRampRemoteAgentSilent",alertstate="firing"}')
        facts["alert_began_and_ended"] = ended()[-2:]
        password = ROOT / ".local/observability/grafana-admin-password"
        if self.platform.config["compose"]:
            import base64
            request = urllib.request.Request(self.platform.url("grafana", "/api/datasources/proxy/uid/tensorramp-prometheus/api/v1/query?query=" + urllib.parse.quote('tensorramp_worker_server_agents{status="connected"}')),
                                             headers={"Authorization": "Basic " + base64.b64encode(b"admin:" + password.read_text().strip().encode()).decode()})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as answer:
                facts["agents_through_grafana"] = int(json.loads(answer.read())["data"]["result"][0]["value"][1])
        return facts

    def backup(self, folder):
        folder.mkdir(mode=0o700)
        word = secrets.token_urlsafe(24)
        self.command("backup", "--output", folder / "backup", "--passphrase-stdin", input=word + "\n")
        local_platform.private(folder / "expected.json", json.dumps({
            "manifest": platform_recovery.digest(folder / "backup/manifest.json"), "operator": self.notes["passwords"]["operator"], "jobs": int(self.sql("SELECT count(*) FROM training_jobs")),
            "checkpoints": int(self.sql("SELECT count(*) FROM managed_checkpoints")), "tables": {name: self.sql(SAME.format(name)) for name in COMPARED}, "mlflow": runs(self.platform)}))
        return {"bytes": sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())}


def restored(folder):
    platform, expected = local_platform.Platform("restored"), json.loads((folder / "expected.json").read_text())
    acceptance.command("restore", str(folder / "backup"), "--manifest", expected["manifest"], environment="restored")
    acceptance.command("start", environment="restored")
    compared, problems = platform_recovery.verify(platform.owner_url())
    assert not problems and compared == 4 * expected["checkpoints"] > 0, (compared, problems)  # a LoRA checkpoint has four files
    for name, value in expected["tables"].items():
        assert sql(platform, SAME.format(name)) == value, name
    assert runs(platform) == expected["mlflow"]
    person = Person(platform, "operator", expected["operator"])
    assert person.sign_in() == 200 and len(person.must("GET", "jobs")["items"]) == expected["jobs"]
    assert sql(platform, "SELECT count(*) FROM worker_identities WHERE revoked_at IS NULL") == "0", "a copied identity must not work twice"
    return {"checkpoint_files_compared": compared, "tables_equal": len(expected["tables"]), "mlflow_equal": True, "sign_in": True}


# --- the second machine, simulated ------------------------------------------------------------------------------------

class Relay:
    """Passes bytes between the agent and the worker server. While it is cut, everything waits, as if packets were dropped."""

    def __init__(self, port):
        self.port, self.open = port, threading.Event()
        self.open.set()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"https://localhost:{self.listener.getsockname()[1]}"
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            near, _ = self.listener.accept()
            with contextlib.suppress(OSError):
                far = socket.create_connection(("127.0.0.1", self.port))
                for pair in ((near, far), (far, near)):
                    threading.Thread(target=self.pass_on, args=pair, daemon=True).start()

    def pass_on(self, source, target):
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                self.open.wait()
                target.sendall(data)
        self.open.wait()
        for end in (source, target):
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)


def local(trial):
    platform, report = trial.platform, {}
    place = platform.home / "worker-machine"

    def show(name, facts):
        report[name] = facts
        print(name, json.dumps(facts), flush=True)
    acceptance.command("setup")
    acceptance.command("remote-workers", "--name", "localhost")
    acceptance.monitoring()
    show("open", trial.open("127.0.0.1"))
    place.mkdir(mode=0o700)
    trial.invite(place / "invitation")
    environment = {**platform.environment()}
    subprocess.run(agent("enroll", "--invitation", place / "invitation", "--identity", place / "identity", "--server", f"https://localhost:{platform.config['enrollment']}"), cwd=ROOT, env=environment, check=True, stdout=subprocess.DEVNULL, timeout=60)
    relay = Relay(platform.config["workers"])
    image = local_platform.run("docker", "image", "inspect", "-f", "{{.Id}}", local_platform.WORKER_IMAGE).stdout.strip()

    def start_agent():
        platform.launch("agent", agent("run", "--identity", place / "identity", "--server", relay.url, "--staging", place / "staging", "--image-id", image, "--checkpoint-pause-seconds", 1), environment, check=lambda: True)
    start_agent()
    trial.close()
    show("approve", trial.approve())
    show("baseline", trial.baseline())

    def broken(name):
        def container():
            """The running one, once it has three checkpoints. A folder of the job before may still be there for a moment."""
            for name in subprocess.run(["docker", "ps", "-q", "--filter", "name=tensorramp-cpu-"], capture_output=True, text=True).stdout.split():
                source = subprocess.run(["docker", "inspect", "-f", "{{range .Mounts}}{{.Source}}{{end}}", name], capture_output=True, text=True).stdout.strip()
                if source.startswith(str(place)) and list(Path(source).rglob(f"step-{3 * EVERY:06d}")):
                    return name
        found = wait("three checkpoints on the worker", container, 120)
        if name == "agent":
            os.killpg(platform.running("agent"), signal.SIGKILL)
            wait("the end of the agent", lambda: platform.running("agent") is None, 10)
            start_agent()
        elif name == "container":
            subprocess.run(["docker", "kill", found], check=True, capture_output=True)
        else:
            relay.open.clear()
            time.sleep(CUT[name])
            relay.open.set()
    for name in FAULTS:
        breaker = threading.Thread(target=broken, args=(name,))
        breaker.start()
        show(name, trial.fault(name))
        breaker.join()
        assert not report[name]["failed_checks"], report[name]["failed_checks"]
    probe = subprocess.run([sys.executable, "deploy/aws/probe.py", "stale", "--identity", str(place / "identity"), "--server", relay.url, "--authority", json.dumps(trial.notes["ended"])], cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60)
    show("stale", json.loads(probe.stdout))
    until = time.monotonic() + 15
    while (left := [path.name for path in (place / "staging").iterdir()]) and time.monotonic() < until:
        time.sleep(0.5)
    assert not left, ("files of ended jobs are left on the worker", left)
    assert probe.returncode == 0
    show("seen", trial.seen())
    show("backup", trial.backup(place / "handover"))
    show("restored", restored(place / "handover"))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", choices=("open", "invite", "close", "approve", "baseline", "fault", "seen", "backup", "restored", "local"))
    parser.add_argument("value", nargs="?")
    options = parser.parse_args(argv)
    if options.stage == "restored":
        facts = restored(Path(options.value).resolve())
    elif options.stage == "local":
        trial = Trial(acceptance.PLATFORM)
        trial.platform.start_database()
        others = [trial.platform, local_platform.Platform("restored")]
        if any(exists(platform) or platform.home.exists() for platform in others):
            raise SystemExit("A trial environment exists already. Look at it, then remove it with deployment_acceptance.py --discard")
        began, facts = time.monotonic(), {"passed": False}
        try:
            facts = {**local(trial), "second_machine": "simulated on this computer", "passed": True}
        finally:
            facts["seconds"] = round(time.monotonic() - began, 1)
            (ROOT / ".local/platform/distributed-local.json").write_text(json.dumps(facts, indent=1))
            for platform in reversed(others):
                discard(platform)
    else:
        trial = Trial(local_platform.Platform("development"))
        if options.stage != "open" and not trial.notes:
            raise SystemExit("This platform was not opened by this script")
        needs = {"open": str, "fault": str, "invite": Path, "backup": Path}.get(options.stage)
        facts = getattr(trial, options.stage)(*([needs(options.value)] if needs else []))
    print(json.dumps(facts))
    return 1 if facts and facts.get("failed_checks") else 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
    sys.exit(main())

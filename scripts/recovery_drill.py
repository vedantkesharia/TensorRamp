"""Loses a whole platform in the middle of a training job and brings it back from a backup. Everything is real except the loss itself:
real CPU jobs in containers, real checkpoints, real MLflow, real accounts. The loss is a killed worker and stopped services.

It uses the environments "acceptance" (the original) and "restored" (the replacement) and removes both at the end. Development data is
not touched. No GPU, no network.

    python scripts/recovery_drill.py [--keep] [--discard]
"""
import argparse
import http.client
import json
import os
import secrets
import signal
import subprocess
import sys
import time
import uuid

import acceptance
import local_platform
import platform_recovery
from acceptance import PLATFORM as ORIGINAL, ROOT, command, discard, exists

RESTORED = local_platform.Platform("restored")
REPORT = ROOT / ".local/platform/recovery-report.json"
GIB = 1024**3
STEPS = 60


class Person:
    """The console as a browser uses it: through the frontend, with cookie, origin and token."""

    def __init__(self, platform, name, password):
        self.port, self.origin, self.name, self.password, self.cookie, self.token = platform.config["web"], platform.url("web"), name, password, "", ""

    def ask(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        connection.request(method, "/api/console/v1/" + path, None if body is None else json.dumps(body),
                           {"Origin": self.origin, "Cookie": self.cookie, "X-CSRF-Token": self.token, **({"Content-Type": "application/json"} if body is not None else {}), **headers})
        answer = connection.getresponse()
        content = json.loads(answer.read() or b"null")
        if answer.getheader("Set-Cookie"):
            self.cookie = answer.getheader("Set-Cookie").split(";")[0]
        connection.close()
        return answer.status, content

    def sign_in(self):
        status, _ = self.ask("POST", "session/login", {"username": self.name, "password": self.password})
        if status == 200:
            self.token = self.ask("GET", "session")[1]["csrf_token"]
        return status

    def must(self, *arguments, **headers):
        status, content = self.ask(*arguments, **headers)
        assert status < 300, (arguments[:2], status, content)
        return content


def wait(what, condition, seconds=120):
    for _ in range(seconds * 4):
        if found := condition():
            return found
        time.sleep(0.25)
    raise SystemExit(f"Waited {seconds} s in vain: {what}")


def sql(platform, text):
    return platform.psql(text, platform.config["database"])


def runs(platform):
    import sqlite3
    with sqlite3.connect(f"file:{platform.tracking}/mlflow.db?mode=ro", uri=True) as found:
        return {name: found.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("runs", "metrics", "params", "tags")}


def account(admin, name, role, tenants):
    first = admin.must("POST", "accounts", {"username": name, "role": role, "tenants": tenants})["temporary_password"]
    person = Person(ORIGINAL, name, first)
    assert person.sign_in() == 200
    person.password = secrets.token_urlsafe(18)
    person.must("POST", "session/password", {"current": first, "new": person.password})
    assert person.sign_in() == 200
    return person


def drill(facts, folder, word):
    # The original platform with two tenants, three people and a worker
    command("setup")
    command("start")
    password = secrets.token_urlsafe(24)
    command("create-administrator", "--username", "first-admin", "--password-stdin", input=password + "\n")
    admin = Person(ORIGINAL, "first-admin", password)
    assert admin.sign_in() == 200
    limits = {"max_jobs": 2, "max_cpu_millicores": 2000, "max_ram_bytes": 4 * GIB}
    ours, theirs = (admin.must("POST", "tenants", {"name": name, "limits": limits})["tenant_id"] for name in ("Research", "Other"))
    operator, stranger, leaver = account(admin, "operator", "operator", [ours]), account(admin, "stranger", "viewer", [theirs]), account(admin, "leaver", "operator", [ours])
    command("worker", "--name", "Local CPU", "--cpu", "2", "--memory-gib", "2", "--option=--checkpoint-pause-seconds", "--option", "1")
    target = json.loads((ORIGINAL.home / "worker.json").read_text())["group_id"]
    admin.must("POST", f"targets/{target}", {"approved": True})
    offered = next(item for item in operator.must("GET", "submission")["workloads"] if item["id"] == "cpu-mlp")["settings"]
    body = {"workload": "cpu-mlp", "tenant_id": ours, "target_id": target, "settings": {**{name: int(item["default"]) if item["default"] == int(item["default"]) else item["default"] for name, item in offered.items()}, "steps": STEPS}, "seed": 7, "checkpoint_every": 5,
            "cpu_millicores": 1000, "ram_bytes": GIB, "priority": 0, "max_attempts": 3}
    state = lambda platform, job: sql(platform, f"SELECT state FROM training_jobs WHERE id = '{uuid.UUID(job)}'")  # noqa: E731
    submit = lambda: operator.must("POST", "jobs", body, **{"Idempotency-Key": str(uuid.uuid4())})["job_id"]  # noqa: E731
    undisturbed = submit()
    wait("the undisturbed job", lambda: state(ORIGINAL, undisturbed) == "succeeded")
    wait("its delivery to MLflow", lambda: sql(ORIGINAL, "SELECT count(*) FROM tracking_outbox WHERE state = 'delivered'") == "1")
    interrupted = submit()
    step = lambda platform: int(sql(platform, f"SELECT coalesce(max(step), 0) FROM managed_checkpoints WHERE job_id = '{interrupted}'"))  # noqa: E731
    wait("two checkpoints", lambda: step(ORIGINAL) >= 10)

    # A backup while the job runs
    began = time.monotonic()
    command("backup", "--output", str(folder), "--passphrase-stdin", input=word + "\n")
    manifest = platform_recovery.check(folder)
    facts["backup"] = {"seconds": round(time.monotonic() - began, 2), "bytes": sum(size for size, _ in manifest["files"].values()), "files": len(manifest["files"]),
                       "rows": sum(rows for rows, _ in manifest["database"]["tables"].values())}
    assert state(ORIGINAL, interrupted) == "running", "the job must still have been running during the backup"

    # Life goes on after the backup: these changes are lost with the platform
    identity = sql(ORIGINAL, "SELECT id FROM console_accounts WHERE username = 'leaver'")
    admin.must("POST", f"accounts/{identity}", {"disabled": True})
    wait("a later checkpoint", lambda: step(ORIGINAL) >= 20)
    refused = subprocess.run(["sh", "scripts/tensorramp.sh", "--environment", "restored", "restore", str(folder), "--take-over"], cwd=ROOT, capture_output=True, text=True)
    assert refused.returncode == 1 and "Two platforms must never manage the same jobs" in refused.stderr and not exists(RESTORED), refused.stderr
    facts["take_over_refused_while_the_original_runs"] = True

    # The loss: no orderly end for the worker, then everything else stops
    os.killpg(ORIGINAL.running("worker"), signal.SIGKILL)
    container = sql(ORIGINAL, "SELECT container_id FROM resource_reservations WHERE state <> 'released' AND container_id IS NOT NULL")
    subprocess.run(["docker", "kill", container], capture_output=True)
    facts["lost_at_step"] = step(ORIGINAL)
    command("stop", "--keep-database")

    # The replacement
    began = time.monotonic()
    command("restore", str(folder), "--take-over", environment="restored")
    restored = time.monotonic()
    old_step, old_runs = step(RESTORED), runs(RESTORED)
    assert sql(RESTORED, "SELECT count(*) FROM training_jobs") == "2" and state(RESTORED, undisturbed) == "succeeded" and state(RESTORED, interrupted) == "running"
    command("start", environment="restored")
    started = time.monotonic()
    wait("the interrupted job on the replacement", lambda: state(RESTORED, interrupted) == "succeeded")
    facts["restore"] = {"command_seconds": round(restored - began, 2), "start_seconds": round(started - restored, 2), "job_finished_seconds_after_start": round(time.monotonic() - started, 2),
                        "seconds_from_restore_to_finished_job": round(time.monotonic() - began, 2)}
    attempts = json.loads(sql(RESTORED, f"SELECT json_agg(json_build_object('state', state, 'token', fencing_token) ORDER BY fencing_token) FROM execution_attempts WHERE job_id = '{interrupted}'"))
    first = int(sql(RESTORED, f"SELECT min(c.step) FROM managed_checkpoints c JOIN execution_attempts a ON a.id = c.attempt_id WHERE c.job_id = '{interrupted}' AND a.fencing_token = {attempts[-1]['token']}"))
    assert len(attempts) == 2 and attempts[0]["state"] == "expired" and attempts[1]["state"] == "succeeded" and first == old_step + 5, (attempts, first, old_step)
    results = json.loads(sql(RESTORED, "SELECT json_object_agg(job_id, result_metadata->'validation') FROM managed_results"))
    assert results[undisturbed] == results[interrupted], "the interrupted job must reach exactly the result of the undisturbed one"
    facts["job"] = {"steps": STEPS, "continued_from_step": old_step, "attempts": attempts, "same_result_as_undisturbed_job": True}
    compared, problems = platform_recovery.verify(RESTORED.owner_url())
    assert not problems and compared, problems
    facts["checkpoint_files_verified"] = compared

    # MLflow: the finished job is known already, the interrupted one arrives once, and sending everything again adds nothing
    wait("delivery", lambda: sql(RESTORED, "SELECT count(*) FROM tracking_outbox WHERE state = 'delivered'") == "2")
    after = runs(RESTORED)
    assert (old_runs["runs"], after["runs"]) == (1, 2)
    sql(RESTORED, "BEGIN; SET LOCAL session_replication_role = replica; UPDATE tracking_outbox SET state = 'pending', delivered_at = NULL, attempts = 0; COMMIT;")
    wait("the second delivery", lambda: sql(RESTORED, "SELECT count(*) FROM tracking_outbox WHERE state = 'delivered'") == "2")
    assert runs(RESTORED) == after
    facts["mlflow"] = {"runs_in_backup": 1, "runs_after": 2, "unchanged_by_second_delivery": True}

    # People: no old session, the passwords of the backup, the same limits between tenants
    def again(person):
        other = Person(RESTORED, person.name, person.password)
        other.cookie = person.cookie.replace(str(ORIGINAL.config["web"]), str(RESTORED.config["web"]))
        assert other.ask("GET", "jobs")[0] == 401, "a session from before the loss must be dead"
        other.cookie = ""
        assert other.sign_in() == 200
        return other
    operator, stranger, admin = again(operator), again(stranger), again(admin)
    assert {job["id"] for job in operator.must("GET", "jobs")["items"]} == {undisturbed, interrupted}
    assert stranger.must("GET", "jobs")["items"] == [] and stranger.ask("GET", f"jobs/{interrupted}")[0] == 404
    assert stranger.ask("POST", f"jobs/{interrupted}/cancel", {})[0] in (403, 404) and operator.ask("GET", "accounts")[0] == 403
    assert again(leaver).name == "leaver"  # was locked after the backup, so it is open again: the command says to repeat such changes
    facts["people"] = {"old_sessions_refused": True, "tenants_separate": True, "account_locked_after_backup_is_open_again": True}
    unlocked = ORIGINAL.home / "unlocked"
    command("restore-secrets", str(folder), "--to", str(unlocked), "--passphrase-stdin", input=word + "\n")
    assert (unlocked / ".env").read_bytes() == (ROOT / ".env").read_bytes() and unlocked.stat().st_mode & 0o777 == 0o700
    assert subprocess.run(["grep", "-rqF", local_platform.Platform("development").environment_file()["TENSORRAMP_POSTGRES_PASSWORD"], str(folder)]).returncode == 1, "the backup must not contain a readable password"
    command("status", environment="restored")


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
    facts, began, folder, passed = {}, time.monotonic(), ROOT / ".local/backups" / f"drill-{uuid.uuid4().hex[:8]}", False
    try:
        drill(facts, folder, secrets.token_urlsafe(24))
        passed = True
    finally:
        facts.update(passed=passed, seconds=round(time.monotonic() - began, 1))
        REPORT.write_text(json.dumps(facts, indent=1))
        if not options.keep:
            acceptance.shutil.rmtree(folder, ignore_errors=True)
            discard(RESTORED)
            discard(ORIGINAL)
    print(json.dumps(facts, indent=1))


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())

"""Does the platform survive a restart of its machine in the middle of a job? For a fresh Linux machine where systemd starts the platform.

    python scripts/restart_drill.py before    account, tenant, local worker, one undisturbed job and one that is running now
    (restart the machine at once: the job takes less than a minute)
    python scripts/restart_drill.py after     same data, the job continued from its checkpoint and reached the same result

It uses the environment `development`, because that is what the service starts, and therefore refuses to run where accounts or jobs exist."""
import argparse
import json
import os
import secrets
import subprocess
import time
import uuid

import local_platform
from deployment_acceptance import learned
from local_platform import ROOT, Platform
from recovery_drill import GIB, Person, runs, sql, wait

PLATFORM = Platform("development")
NOTES = ROOT / ".local/platform/restart-drill.json"  # private: holds the throwaway password
STEPS, EVERY = 100, 2
TABLES = ("console_accounts", "tenant_quotas", "managed_results", "console_audit_events")


def command(*arguments, **more):
    done = subprocess.run(["sh", "scripts/tensorramp.sh", *arguments], cwd=ROOT, capture_output=True, text=True, **more)
    assert done.returncode == 0, (arguments[0], done.stdout[-600:], done.stderr[-600:])


def state(job):
    return sql(PLATFORM, f"SELECT state FROM training_jobs WHERE id = '{uuid.UUID(job)}'")


def step(job):
    return int(sql(PLATFORM, f"SELECT coalesce(max(step), 0) FROM managed_checkpoints WHERE job_id = '{uuid.UUID(job)}'"))


def results():
    return {job: learned(result, STEPS) for job, result in json.loads(sql(PLATFORM, "SELECT json_object_agg(job_id, result_metadata->'result') FROM managed_results")).items()}


def job_body(notes):
    return {"workload": "lora-fixture", "tenant_id": notes["tenant"], "target_id": notes["target"], "settings": {**notes["settings"], "steps": STEPS}, "seed": 7, "checkpoint_every": EVERY,
            "cpu_millicores": 1000, "ram_bytes": GIB, "priority": 0, "max_attempts": 3}


def begin(notes):
    """Starts a job and returns when it has two checkpoints and still runs."""
    admin = Person(PLATFORM, "first-admin", notes["password"])
    assert admin.sign_in() == 200, "the account must still work"
    notes["job"] = admin.must("POST", "jobs", job_body(notes), **{"Idempotency-Key": str(uuid.uuid4())})["job_id"]
    wait("two checkpoints", lambda: step(notes["job"]) >= 2 * EVERY, 180)
    assert state(notes["job"]) == "running"


def before():
    if not NOTES.exists():
        assert sql(PLATFORM, "SELECT (SELECT count(*) FROM console_accounts) + (SELECT count(*) FROM training_jobs)") == "0", "this platform is in use"
        notes = {"password": secrets.token_urlsafe(24)}
        command("create-administrator", "--username", "first-admin", "--password-stdin", input=notes["password"] + "\n")
        command("worker", "--name", "Local CPU", "--cpu", "1", "--memory-gib", "2")
        admin = Person(PLATFORM, "first-admin", notes["password"])
        assert admin.sign_in() == 200
        notes["tenant"] = admin.must("POST", "tenants", {"name": "Research", "limits": {"max_jobs": 2, "max_cpu_millicores": 1000, "max_ram_bytes": 2 * GIB}})["tenant_id"]
        notes["target"] = sql(PLATFORM, "SELECT group_id FROM submission_targets")
        admin.must("POST", f"targets/{notes['target']}", {"approved": True})
        offered = next(item for item in admin.must("GET", "submission")["workloads"] if item["id"] == "lora-fixture")["settings"]
        notes["settings"] = {name: int(item["default"]) if item["default"] == int(item["default"]) else item["default"] for name, item in offered.items()}
        wait("the target to be ready", lambda: admin.must("GET", "submission")["targets"][0]["ready"], 90)
        notes["undisturbed"] = admin.must("POST", "jobs", job_body(notes), **{"Idempotency-Key": str(uuid.uuid4())})["job_id"]
        wait("the undisturbed job", lambda: state(notes["undisturbed"]) == "succeeded", 300)
    else:
        notes = json.loads(NOTES.read_text())
    wait("MLflow", lambda: sql(PLATFORM, "SELECT count(*) FROM tracking_outbox WHERE state <> 'delivered'") == "0", 60)
    notes["runs"] = runs(PLATFORM)["runs"]
    begin(notes)
    notes["rows"] = {table: int(sql(PLATFORM, f"SELECT count(*) FROM {table}")) for table in TABLES}
    notes["step"] = step(notes["job"])
    notes["boot"] = open("/proc/sys/kernel/random/boot_id").read()
    NOTES.unlink(missing_ok=True)
    with open(os.open(NOTES, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(notes, file)
        file.flush()
        os.fsync(file.fileno())
    print(json.dumps({"job_running_at_step": notes["step"], "rows": notes["rows"], "mlflow_runs": notes["runs"]}))


def after():
    notes, began = json.loads(NOTES.read_text()), time.monotonic()
    assert open("/proc/sys/kernel/random/boot_id").read() != notes["boot"], "the machine was not restarted"
    wait("the job", lambda: state(notes["job"]) in ("succeeded", "failed"), 300)
    waited = round(time.monotonic() - began, 1)
    attempts = json.loads(sql(PLATFORM, f"SELECT json_agg(state ORDER BY fencing_token) FROM execution_attempts WHERE job_id = '{notes['job']}'"))
    resumed = int(sql(PLATFORM, f"SELECT min(c.step) FROM managed_checkpoints c JOIN execution_attempts a ON a.id = c.attempt_id WHERE c.job_id = '{notes['job']}' AND a.state = 'succeeded'"))
    assert state(notes["job"]) == "succeeded" and len(attempts) == 2 and resumed > notes["step"], (attempts, resumed, notes["step"])
    found = results()
    assert found[notes["job"]] == found[notes["undisturbed"]] and len(found[notes["job"]]["losses"]) == STEPS and found[notes["job"]]["adapter"], "the interrupted job must reach the result of the undisturbed one"
    for table, count in notes["rows"].items():
        assert int(sql(PLATFORM, f"SELECT count(*) FROM {table}")) >= count, table
    assert sql(PLATFORM, "SELECT count(*) FROM resource_reservations WHERE state <> 'released'") == "0", "capacity must come back"
    wait("MLflow", lambda: runs(PLATFORM)["runs"] == notes["runs"] + 1, 90)
    command("status")
    print(json.dumps({"passed": True, "attempts": attempts, "account_works": Person(PLATFORM, "first-admin", notes["password"]).sign_in() == 200, "last_step_before": notes["step"], "first_new_checkpoint": resumed, "seconds_waited_for_the_job": waited, "same_result_as_undisturbed_job": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", choices=("before", "after"))
    {"before": before, "after": after}[parser.parse_args().stage]()

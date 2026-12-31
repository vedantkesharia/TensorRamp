"""Verify the local Kubernetes deployment: real pods, CPU only, no GPU and no simulated GPU. Writes JSON evidence.

    python scripts/kubernetes_drills.py bounds      policies, permissions and pod settings, checked from inside
    python scripts/kubernetes_drills.py recovery    reference job, killed pod, recovery on the other node, comparison
    python scripts/kubernetes_drills.py restarts    agent killed, control plane and database restarted, upgrade
    python scripts/kubernetes_drills.py preemption  cooperative pause, urgent job, resume
    python scripts/kubernetes_drills.py lost-node   frozen node: quarantine, forced deletion proves nothing, release
    python scripts/kubernetes_drills.py reinstall   release removed and installed again with its data
    python scripts/kubernetes_drills.py timings     eight short jobs
    python scripts/kubernetes_drills.py console     a person in Chrome, over HTTPS: quota, approval, job, lost pod, recovery
    python scripts/kubernetes_drills.py alerts      an alert begins and ends; both arrive by e-mail at a test server in the cluster
    python scripts/kubernetes_drills.py disaster    backup, loss of database and checkpoints, new installation, restore
    python scripts/kubernetes_drills.py client      the way through the console by a program over HTTPS, where no browser is
    python scripts/kubernetes_drills.py partition   k3s: lost-node with a real network cut between two machines
    python scripts/kubernetes_drills.py reset       k3s: the second machine loses power (deploy/aws/kubernetes.sh reset on that machine)
    python scripts/kubernetes_drills.py backup-alerts   missing, old and failed backup. FIRST, before any backup exists
    python scripts/kubernetes_drills.py identities  one agent tries to change and remove the pod of another
    python scripts/kubernetes_drills.py image       the name of the training image means another image on a node
    python scripts/kubernetes_drills.py startup     a node that starts nothing: lease kept, then lease lost
    python scripts/kubernetes_drills.py given-up    the agent is killed in the first moments of a pod, five times
    python scripts/kubernetes_drills.py last-checkpoint  pod lost between the last checkpoint and the result
    python scripts/kubernetes_drills.py transfer    a slow, large and broken upload beside the work of another worker
    python scripts/kubernetes_drills.py upgrade     FIRST, on a cluster installed from an older commit: its charts in TENSORRAMP_CHARTS, its control and
                                                    MLflow image as tensorramp-…:local. The new ones wait as tensorramp-…:release
    python scripts/kubernetes_drills.py outside     Prometheus, Grafana, MLflow, API and audit of what is left

Run `kubernetes_local.py install` and `worker` for "one" (node control) and "two" (node second) first.
"""
import base64
import contextlib
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from uuid import uuid4

import kubernetes_local as local
from kubernetes_local import CONTROL, MONITORING, NODES, PRIVATE, ROOT, WORKERS, forward, kubectl, server

sys.path[:0] = [str(ROOT / part) for part in ("backend", "ml", "deploy/aws")]
import control  # noqa: E402  measurements shared with the AWS experiment

EVIDENCE = local.LOCAL / "evidence"
TRAINING_LABEL = "app.kubernetes.io/component=training"


class Site:
    """The deployment as an operator sees it: the database, the API and kubectl."""

    @classmethod
    def bare(cls):
        """Before any agent is there."""
        return cls(workers=False)

    def __init__(self, workers=True):
        from sqlalchemy import create_engine
        self.stack = contextlib.ExitStack()
        self.connect()
        self.engine_for = lambda: create_engine(self.url, pool_pre_ping=True)
        self.engine = self.engine_for()
        self.workers = {name: row for name, row in self._workers()} if workers else {}
        self.began = self.one("SELECT now() AS t")["t"]

    def connect(self):
        password = (PRIVATE / "database-password").read_text()
        self.database = self.stack.enter_context(forward(CONTROL, "pod/postgres-0", 5432))
        self.api = f"http://127.0.0.1:{self.stack.enter_context(forward(CONTROL, 'deploy/api', 8000))}"
        self.url = f"postgresql+psycopg://tensorramp:{password}@127.0.0.1:{self.database}/tensorramp"

    def reconnect(self):
        self.engine.dispose()
        self.stack.close()
        self.connect()
        self.engine = self.engine_for()

    def _workers(self):
        for name in ("one", "two"):
            agent = kubectl("-n", WORKERS, "exec", f"agent-{name}-0", "-c", "agent", "--", "sh", "-c",
                            "cut -d. -f1 /identity/worker/credential").stdout.strip()
            row, = self.rows("SELECT p.worker_id, g.id AS group_id FROM local_cpu_pools p JOIN supervisor_groups g ON g.cpu_worker_id = p.worker_id "
                             "WHERE p.agent_id = :a", a=agent)
            yield name, {"agent_id": agent, **row}

    def rows(self, query, **values):
        with self.engine.connect() as connection:
            return control.rows(connection, query, **values)

    def one(self, query, **values):
        found = self.rows(query, **values)
        return found[0] if found else None

    def submit(self, manifest, worker, *, retry_seconds=0, priority=0, max_attempts=4):
        from sqlalchemy.orm import Session
        from tensorramp.local_supervision import enroll
        from tensorramp.models import Job
        job = control.fetch(self.api + "/jobs", manifest)["id"]
        with Session(self.engine) as session, session.begin():
            session.get(Job, job).max_attempts = max_attempts
            enroll(session, job, self.workers[worker]["group_id"], retry_base_seconds=retry_seconds, base_priority=priority,
                   cpu_request=None if manifest.get("resources") else {"cpu_millicores": 1000, "ram_bytes": 1024**3})
        return job

    def wait(self, condition, what, timeout=60):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            value = condition()
            if value:
                return value
            if self.rows("SELECT 1 FROM training_jobs WHERE state = 'failed' AND created_at > :began", began=self.began):
                raise SystemExit(f"A job failed for good while waiting for: {what}\n" + json.dumps(self.rows("SELECT a.* FROM execution_attempts a JOIN training_jobs j ON j.id = a.job_id WHERE j.created_at > :b", b=self.began), default=str))
            time.sleep(0.1)
        active = self.rows("SELECT job_id, state, runtime_state, reserved_at FROM resource_reservations WHERE state IN ('reserved', 'claimed')")
        raise SystemExit(f"Timed out: {what}\n{json.dumps(active, default=str)}\n{pods()}")

    def job(self, job):
        return self.one("SELECT state, lease_token, execution_failures FROM training_jobs WHERE id = :j", j=job)

    def attempts(self, job):
        return self.rows("SELECT fencing_token, state, failure_reason, worker_id FROM execution_attempts WHERE job_id = :j ORDER BY fencing_token", j=job)

    def reservations(self, job):
        return self.rows("SELECT id, state, runtime_state, launch_id, container_id, fencing_token FROM resource_reservations WHERE job_id = :j ORDER BY reserved_at", j=job)

    def running(self, job):
        return next((r for r in self.reservations(job) if r["runtime_state"] == "running"), None)

    def checkpoint(self, job, step):
        return self.one("SELECT id, step, fencing_token FROM managed_checkpoints WHERE job_id = :j AND step >= :s ORDER BY step LIMIT 1", j=job, s=step)

    def finished(self, job, timeout=90):
        self.wait(lambda: self.job(job)["state"] == "succeeded", "completion", timeout)
        self.wait(lambda: all(r["state"] == "released" for r in self.reservations(job)), "release")

    def timeline(self, job):
        with self.engine.connect() as connection:
            every = lambda query: control.rows(connection, query, job=job)
            return control.durations(
                every("SELECT created_at FROM training_jobs WHERE id = :job")[0],
                every("SELECT reservation_id, fencing_token, created_at, acknowledged_at FROM dispatches WHERE job_id = :job ORDER BY created_at"),
                every("SELECT id, reserved_at, released_at FROM resource_reservations WHERE job_id = :job ORDER BY reserved_at"), [],
                every("SELECT kind, occurred_at, reservation_id FROM scheduling_events WHERE job_id = :job ORDER BY occurred_at, id"),
                self.one("SELECT created_at FROM managed_results WHERE job_id = :j", j=job))


def pods(selector=TRAINING_LABEL):
    return kubectl("-n", WORKERS, "get", "pods", "-l", selector, "-o", "wide").stdout


def pod_of(launch_id):
    done = kubectl("-n", WORKERS, "get", "pod", "tensorramp-" + launch_id, "-o", "json", check=False)
    return json.loads(done.stdout) if done.returncode == 0 else None


def in_image(code):
    """A manifest, made by the training image itself so that its versions match."""
    return json.loads(local.run("docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                                "--memory=1g", "--tmpfs", "/tmp", local.TRAINING, "python", "-c", code).stdout)


def llm_manifest():
    sys.path.insert(0, str(ROOT / "tests"))
    source = (ROOT / "tests/test_managed_llm_dispatch.py").read_text()
    code = "".join(re.findall(r'^        "(.*)"$', source[source.index("def _resource_manifest"):source.index("def _uninterrupted_reference")], re.M))
    return in_image(code)


def cpu_manifest(steps, every=4):
    return in_image("from tensorramp_ml.training import make_manifest;from tensorramp_ml.spec import TrainingConfig,CheckpointConfig;"
                    f"print(make_manifest(TrainingConfig(steps={steps}),checkpoint=CheckpointConfig(every_steps={every})).model_dump_json())")


def expect(checks, name, passed, value=None):
    checks[name] = {"passed": bool(passed), "value": value}
    print("ok  " if passed else "FAIL", name, "" if value is None else json.dumps(value, default=str)[:300], flush=True)


def pause(name, node, seconds):
    """Hold workloads of one agent after each checkpoint, so that a drill can act in between. Restarts the agent."""
    local.start_worker(name, node, "--set", f"checkpointPauseSeconds={seconds}")
    local.ready(WORKERS, "statefulset/agent-" + name, timeout=60)


def bounds(checks):
    """Ask the cluster to break its own rules."""
    agent = f"system:serviceaccount:{WORKERS}:agent-one"

    def may(verb, resource, namespace=WORKERS):
        kind, _, part = resource.partition("/")
        return kubectl("auth", "can-i", verb, kind, *(["--subresource=" + part] if part else []), "-n", namespace, "--as", agent, check=False).stdout.strip() == "yes"
    expect(checks, "agent_may", all(may(v, "pods") for v in ("create", "get", "patch", "delete")))
    refused = [("list", "pods"), ("create", "pods/exec"), ("get", "pods/log"), ("create", "pods/attach"), ("create", "pods/ephemeralcontainers"),
               ("get", "secrets"), ("create", "jobs.batch"), ("get", "nodes"), ("create", "serviceaccounts/token")]
    expect(checks, "agent_may_not", not any(may(*r) for r in refused) and not may("create", "pods", CONTROL) and not may("get", "secrets", CONTROL), refused)

    from tensorramp.kubernetes_runtime import training_pod
    import copy
    good = training_pod("probe-" + uuid4().hex[:8], "0", "docker.io/library/" + local.TRAINING, NODES["control"], "staging-agent-one-0", "agent/none",
                        100, 64 * 1024**2, uid=65532, gid=65532)
    good["metadata"]["namespace"] = WORKERS

    def submit(change):
        pod = copy.deepcopy(good)
        change(pod, pod["spec"], pod["spec"]["containers"][0])
        done = kubectl("create", "--dry-run=server", "--as", agent, "-f", "-", input=json.dumps(pod), check=False)
        return "accepted" if done.returncode == 0 else done.stderr.strip()[-160:]
    changes = {
        "unchanged": lambda p, s, c: None,
        "other_image": lambda p, s, c: c.update(image="docker.io/library/postgres:17"),
        "api_token": lambda p, s, c: s.update(automountServiceAccountToken=True),
        "agent_account": lambda p, s, c: s.update(serviceAccountName="agent-one"),
        "secret_volume": lambda p, s, c: s["volumes"].append({"name": "x", "secret": {"secretName": "x"}}),
        "whole_volume": lambda p, s, c: c["volumeMounts"][0].pop("subPath"),
        "identity_volume": lambda p, s, c: s["volumes"][0]["persistentVolumeClaim"].update(claimName="identity-agent-one-0"),
        "volume_of_another_agent": lambda p, s, c: s["volumes"][0]["persistentVolumeClaim"].update(claimName="staging-agent-two-0"),
        "label_of_a_service": lambda p, s, c: p["metadata"]["labels"].update({"app.kubernetes.io/component": "agent"}),
        "host_path": lambda p, s, c: s["volumes"].append({"name": "x", "hostPath": {"path": "/"}}),
        "privileged": lambda p, s, c: c["securityContext"].update(privileged=True, allowPrivilegeEscalation=True),
        "root": lambda p, s, c: s["securityContext"].update(runAsUser=0, runAsNonRoot=False),
        "not_gated": lambda p, s, c: s.pop("schedulingGates"),
        "no_finalizer": lambda p, s, c: p["metadata"].pop("finalizers"),
        "restarting": lambda p, s, c: s.update(restartPolicy="Always"),
        "gpu": lambda p, s, c: c["resources"]["limits"].update({"nvidia.com/gpu": "1"}),
        "more_than_quota": lambda p, s, c: [a.update(cpu="6") for a in c["resources"].values()]}
    answers = {name: submit(change) for name, change in changes.items()}
    foreign = kubectl("-n", WORKERS, "delete", "pod", "agent-two-0", "--dry-run=server", "--as", agent, check=False)
    expect(checks, "pod_of_another_agent", foreign.returncode != 0 and "belongs to another agent" in foreign.stderr, foreign.stderr.strip()[-160:])
    expect(checks, "admission", answers.pop("unchanged") == "accepted" and "accepted" not in answers.values(), answers)

    limits = {n: json.loads(kubectl("get", "--raw", f"/api/v1/nodes/{n}/proxy/configz").stdout)["kubeletconfig"].get("podPidsLimit") for n in NODES.values()}
    expect(checks, "process_limit_per_pod", all(0 < v <= 512 for v in limits.values()), limits)

    # The network, from pods that carry the labels of each kind. Addresses, not names: DNS is closed for training pods too.
    address = lambda ns, name: kubectl("-n", ns, "get", "service", name, "-o", "jsonpath={.spec.clusterIP}").stdout
    places = {"worker-server": (address(CONTROL, "worker-server"), 9443), "metrics": (address(CONTROL, "worker-server"), 9465),
              "postgres": (address(CONTROL, "postgres"), 5432), "grafana": (address(MONITORING, "grafana"), 3000),
              "kubernetes": (address("default", "kubernetes"), 443), "dns": (address("kube-system", "kube-dns"), 53)}
    code = ("import socket,json,sys\nr={}\nfor n,(h,p) in json.loads(sys.argv[1]).items():\n try: socket.create_connection((h,p),2).close(); r[n]='open'\n"
            " except OSError: r[n]='closed'\nprint(json.dumps(r))")
    names = {kind: f"probe-{kind}-{uuid4().hex[:6]}" for kind in ("training", "agent")}
    for kind, name in names.items():
        spec = {"restartPolicy": "Never", "automountServiceAccountToken": False, "nodeSelector": {"kubernetes.io/hostname": NODES["control"]},
                "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "seccompProfile": {"type": "RuntimeDefault"}},
                "containers": [{"name": "c", "image": "tensorramp-control:local", "imagePullPolicy": "Never", "command": ["sh", "-c", "sleep 2; exec python -c \"$0\" \"$1\"", code, json.dumps(places)],
                                "resources": {"limits": {"cpu": "200m", "memory": "64Mi"}},
                                "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}
        kubectl("create", "-f", "-", input=json.dumps({"apiVersion": "v1", "kind": "Pod", "metadata": {
            "name": name, "namespace": WORKERS, "labels": {"app.kubernetes.io/component": kind, "tensorramp.org/probe": "true"}}, "spec": spec}))
    for kind, name in names.items():
        kubectl("-n", WORKERS, "wait", "--for=jsonpath={.status.phase}=Succeeded", "pod/" + name, "--timeout=60s")
        seen = json.loads(kubectl("-n", WORKERS, "logs", name).stdout)
        opened = sorted(n for n, state in seen.items() if state == "open")
        expect(checks, f"network_{kind}", opened == ([] if kind == "training" else ["dns", "kubernetes", "worker-server"]), seen)
        kubectl("-n", WORKERS, "delete", "pod", name, "--wait=false")
    mounts = json.loads(kubectl("-n", CONTROL, "get", "deployments,statefulsets", "-o", "json").stdout)["items"]
    holders = [i["metadata"]["name"] for i in mounts if "tensorramp-ca-key" in json.dumps(i["spec"]["template"])]
    expect(checks, "authority_key_holders", holders == ["worker-server"], holders)


def recovery(checks):
    site = Site()
    manifest = llm_manifest()
    reference = site.submit(manifest, "two")
    site.finished(reference)
    expect(checks, "reference", [a["state"] for a in site.attempts(reference)] == ["succeeded"], site.timeline(reference))
    pause("one", NODES["control"], 2.5)
    # The delay lets the operator move the job before the first worker gets it again.
    job = site.submit(manifest, "one", retry_seconds=20)
    accepted = site.wait(lambda: site.checkpoint(job, 2), "checkpoint of step 2")
    row = site.running(job)
    pod = pod_of(row["launch_id"])
    spec = pod["spec"]
    expect(checks, "pod_as_ordered", spec["nodeName"] == NODES["control"] and spec["containers"][0]["resources"]["limits"] == {"cpu": "1", "memory": str(1024**3)}
           and pod["status"]["qosClass"] == "Guaranteed" and pod["status"]["containerStatuses"][0]["imageID"].endswith(local.image_id()),
           {"node": spec["nodeName"], "qos": pod["status"]["qosClass"], "image": pod["status"]["containerStatuses"][0]["imageID"]})
    killed = datetime.now(timezone.utc)
    kubectl("-n", WORKERS, "delete", "pod", pod["metadata"]["name"], "--wait=false")
    site.wait(lambda: site.reservations(job)[0]["state"] == "released", "release after the deletion", 30)
    released = site.one("SELECT released_at FROM resource_reservations WHERE job_id = :j", j=job)["released_at"]
    group = site.workers["two"]["group_id"]
    server("python", "-m", "tensorramp.remote_admin", "reassign", "--job-id", job, "--group-id", group)
    site.finished(job)
    result = site.one("SELECT created_at FROM managed_results WHERE job_id = :j", j=job)
    attempts = site.attempts(job)
    expect(checks, "recovered_on_other_node", [(a["fencing_token"], a["state"]) for a in attempts] == [(1, "failed"), (2, "succeeded")]
           and [a["worker_id"] for a in attempts] == [site.workers["one"]["worker_id"], site.workers["two"]["worker_id"]],
           {"accepted_checkpoint_step": accepted["step"], "deleted_to_released": round((released - killed).total_seconds(), 2),
            "deleted_to_result": round((result["created_at"] - killed).total_seconds(), 2), **site.timeline(job)})
    os.environ["TENSORRAMP_DATABASE_URL"] = site.url
    same = control.compare(reference, job)
    expect(checks, "equal_to_uninterrupted", same["same_manifest"] and same["same_data_order"] and same["largest_loss_difference"] == 0
           and same["same_evaluation"] and all(same["adapter_identical_by_step"].values()) and same["resumed_from_step"] == 2, same)
    left = lambda: kubectl("-n", WORKERS, "get", "pods", "-l", TRAINING_LABEL, "-o", "name").stdout + "".join(
        kubectl("-n", WORKERS, "exec", f"agent-{n}-0", "-c", "agent", "--", "ls", "/staging/agent").stdout for n in ("one", "two"))
    site.wait(lambda: left() == "", "removal of pods and staging directories", 10)
    expect(checks, "nothing_left", True)


def upgrade(checks):
    """Charts and control plane are replaced while an old agent, which sends the last checkpoint alone, holds a LoRA job before that checkpoint."""
    site, manifest = Site(), llm_manifest()
    last = manifest["training_config"]["steps"]
    speaks = lambda *where: int(kubectl("-n", *where, "--", "python", "-c", "import tensorramp.worker_client as w; print(getattr(w, 'AGENT_PROTOCOL', 1))").stdout)
    agent = lambda name: speaks(WORKERS, "exec", f"agent-{name}-0", "-c", "agent")
    control_plane = lambda: speaks(CONTROL, "exec", "deploy/worker-server", "-c", "worker-server")
    expect(checks, "begins_with_the_old_code", [agent("one"), agent("two"), control_plane()] == [1, 1, 1])
    reference = site.submit(manifest, "two")
    site.finished(reference)
    pause("one", NODES["control"], 40)
    for name in ("control", "mlflow"):
        local.run("docker", "tag", f"tensorramp-{name}:release", f"tensorramp-{name}:local")
        local.images([f"tensorramp-{name}:local"])  # running pods keep their old image
    job = site.submit(manifest, "one")
    before = site.wait(lambda: site.checkpoint(job, 1), "a checkpoint before the last")
    local.CHARTS = ROOT / "deploy/kubernetes"
    local.upgrade()
    kubectl("-n", CONTROL, "rollout", "restart", "deployment/worker-server", "deployment/api", "deployment/console", "deployment/mlflow")
    kubectl("-n", MONITORING, "rollout", "restart", "deployment/alerts")
    local.ready(CONTROL, "deployment/worker-server", "deployment/api", "deployment/console", "deployment/mlflow")
    local.ready(MONITORING, "deployment/alerts")
    site.reconnect()
    expect(checks, "only_the_control_plane_is_new", [agent("one"), control_plane()] == [1, 2] and site.job(job)["state"] == "running", site.job(job))
    site.wait(lambda: site.attempts(job)[0]["state"] != "running", "the end of the old agent's attempt", 150)
    time.sleep(12)
    held = {"state": site.job(job)["state"], "published": site.one("SELECT max(step) AS s FROM managed_checkpoints WHERE job_id = :j", j=job)["s"], "launches": len(site.reservations(job)), "capacity": site.reservations(job)[0]["state"], "attempt": site.attempts(job)[0]}
    log = kubectl("-n", CONTROL, "logs", "deploy/worker-server", "-c", "worker-server").stdout
    expect(checks, "not_stranded_and_nothing_new_for_the_old_agent", held["state"] == "queued" and before["step"] <= held["published"] < last and held["launches"] == 1 and "worker_outdated" in log, held)
    for name in ("one", "two"):
        pause(name, NODES["control" if name == "one" else "second"], 0)
    expect(checks, "agents_updated", [agent("one"), agent("two")] == [2, 2])
    site.finished(job, 150)
    attempts = site.attempts(job)
    expect(checks, "finished_by_the_updated_agent", [a["state"] for a in attempts][1:] == ["succeeded"] and site.one("SELECT count(*) AS n FROM managed_results WHERE job_id = :j", j=job)["n"] == 1, attempts)
    os.environ["TENSORRAMP_DATABASE_URL"] = site.url
    same = control.compare(reference, job)
    expect(checks, "equal_to_uninterrupted", same["same_manifest"] and same["largest_loss_difference"] == 0 and same["same_evaluation"] and all(same["adapter_identical_by_step"].values()), same)
    another = site.submit(cpu_manifest(4), "two")
    site.finished(another)
    expect(checks, "the_other_agent_works_too", site.job(another)["state"] == "succeeded")


def restarts(checks):
    site = Site()
    pause("one", NODES["control"], 2.0)
    manifest = cpu_manifest(24)
    # 1. The agent gets no chance to clean up. The training pod outlives it; the successor proves its end.
    job = site.submit(manifest, "one")
    site.wait(lambda: site.checkpoint(job, 4), "first checkpoint")
    launch = site.running(job)["launch_id"]
    kubectl("-n", WORKERS, "delete", "pod", "agent-one-0", "--grace-period=0", "--force", "--wait=false")
    survived = pod_of(launch) is not None
    site.wait(lambda: site.reservations(job)[0]["state"] == "released", "reclamation by the next agent", 60)
    site.wait(lambda: pod_of(launch) is None, "removal of the old pod", 10)
    expect(checks, "agent_killed", survived and site.attempts(job)[0]["failure_reason"] in ("agent_restarted", "lease_expired"),
           site.attempts(job)[0])
    # 2. Worker server and database restart during the second attempt, each for less than a lease.
    site.wait(lambda: len(site.attempts(job)) == 2 and site.running(job), "second attempt")
    times = {}
    for name, namespace, target in (("worker_server", CONTROL, "deployment/worker-server"), ("database", CONTROL, "statefulset/postgres")):
        began = time.monotonic()
        kubectl("-n", namespace, "rollout", "restart", target)
        local.ready(namespace, target, timeout=90)
        times[name] = round(time.monotonic() - began, 1)
    site.reconnect()
    site.finished(job, 120)
    attempts = site.attempts(job)
    expect(checks, "control_plane_restarted", [a["state"] for a in attempts] == ["failed", "succeeded"], {"restart_seconds": times, "attempts": attempts})
    expect(checks, "one_result", site.one("SELECT count(*) AS n FROM managed_results WHERE job_id = :j", j=job)["n"] == 1)
    # 3. A normal stop ends the attempt, proves the end of the pod and reports both before the agent exits.
    another = site.submit(manifest, "one")
    launch = site.wait(lambda: site.running(another), "third workload")["launch_id"]
    kubectl("-n", WORKERS, "delete", "pod", "agent-one-0", "--timeout=60s")
    expect(checks, "graceful_stop", site.attempts(another)[0]["failure_reason"] == "agent_stopping" and site.reservations(another)[0]["state"] == "released"
           and pod_of(launch) is None, site.attempts(another)[0])
    pause("one", NODES["control"], 0)
    site.finished(another, 120)
    # 4. The same chart again changes nothing that runs.
    ids = lambda: kubectl("get", "pods", "-A", "-l", "app.kubernetes.io/managed-by=Helm", "-o", "jsonpath={.items[*].metadata.uid}").stdout
    before = ids()
    local.upgrade("--wait", "--timeout", "60s")
    expect(checks, "repeated_install_changes_nothing", before and before == ids())


def identities(checks):
    """Agent one, with its own account, against a running pod of agent two. Real requests, not dry runs."""
    site = Site()
    accounts = {n: kubectl("-n", WORKERS, "get", "pod", f"agent-{n}-0", "-o", "jsonpath={.spec.serviceAccountName}").stdout for n in ("one", "two")}
    expect(checks, "own_accounts", accounts == {"one": "agent-one", "two": "agent-two"}, accounts)
    certificates = {n: kubectl("-n", WORKERS, "exec", f"agent-{n}-0", "-c", "agent", "--", "sha256sum", "/identity/worker/identity.pem").stdout.split()[0] for n in ("one", "two")}
    expect(checks, "own_certificates_and_agents", len(set(certificates.values())) == 2 and len({w["agent_id"] for w in site.workers.values()}) == 2)
    pause("two", NODES["second"], 6)
    job = site.submit(cpu_manifest(12), "two")
    site.wait(lambda: site.checkpoint(job, 4), "a running pod of agent two")
    pod = pod_of(site.running(job)["launch_id"])
    name, claim = pod["metadata"]["name"], [v["persistentVolumeClaim"]["claimName"] for v in pod["spec"]["volumes"] if "persistentVolumeClaim" in v]
    expect(checks, "volume_of_its_agent_only", claim == ["staging-agent-two-0"] and all(m.get("subPath") for m in pod["spec"]["containers"][0]["volumeMounts"] if m["name"] == "work"), claim)
    # The real token of agent one, used from its own pod.
    code = ("import json,sys;from tensorramp.kubernetes_runtime import Cluster,ClusterError;c=Cluster();n,u=sys.argv[1:]\n"
            "def t(f):\n try: f(); return 'done'\n except ClusterError as e: return e.status\n"
            "print(json.dumps({'delete':t(lambda:c.delete(n,u)),'remove_finalizer':t(lambda:c.patch(n,u,{'op':'remove','path':'/metadata/finalizers/0'})),"
            "'label':t(lambda:c.patch(n,u,{'op':'replace','path':'/metadata/labels/app.kubernetes.io~1component','value':'agent'})),"
            "'agent_pod':t(lambda:c.request('DELETE',c._pods('agent-two-0')))}))")
    answers = json.loads(kubectl("-n", WORKERS, "exec", "agent-one-0", "-c", "agent", "--", "python", "-c", code, name, pod["metadata"]["uid"]).stdout)
    still = pod_of(name.removeprefix("tensorramp-"))
    expect(checks, "refused_by_the_cluster", all(status in (403, 422) for status in answers.values()) and still["metadata"]["uid"] == pod["metadata"]["uid"]
           and "deletionTimestamp" not in still["metadata"] and still["metadata"]["finalizers"] == pod["metadata"]["finalizers"], answers)
    own = json.loads(kubectl("-n", WORKERS, "exec", "agent-two-0", "-c", "agent", "--", "python", "-c", code.replace("'delete':t(lambda:c.delete(n,u)),'remove_finalizer':t(lambda:c.patch(n,u,{'op':'remove','path':'/metadata/finalizers/0'})),", ""),
                             name, pod["metadata"]["uid"]).stdout)
    expect(checks, "even_the_owner_keeps_the_label", own["label"] in (403, 422) and own["agent_pod"] in (403, 422), own)
    old = kubectl("-n", WORKERS, "delete", "pod", name, "--dry-run=server", "--as", f"system:serviceaccount:{WORKERS}:tensorramp-agent", check=False)
    expect(checks, "no_shared_account", old.returncode != 0, old.stderr.strip()[-160:])
    site.finished(job, 120)
    expect(checks, "undisturbed", [a["state"] for a in site.attempts(job)] == ["succeeded"], site.attempts(job))
    pause("two", NODES["second"], 0)


def image(checks):
    """On the second node the approved name is given to another image: first behind the back of a running agent, then before it starts."""
    site = Site()
    repository = "docker.io/library/" + local.TRAINING.rpartition(":")[0]
    tag = lambda source: local.run("docker", "exec", NODES["second"], "ctr", "-n", "k8s.io", "images", "tag", "--force", source, "docker.io/library/" + local.TRAINING)
    pods_made = lambda job: site.one("SELECT count(container_id) AS n FROM resource_reservations WHERE job_id = :j", j=job)["n"]
    trained = lambda job: site.one("SELECT count(*) AS n FROM scheduling_events WHERE job_id = :j AND kind = 'worker_ready'", j=job)["n"]
    try:
        tag("docker.io/library/tensorramp-control:local")
        time.sleep(3)  # until the kubelet's view of the name has changed
        job = site.submit(cpu_manifest(4), "two", retry_seconds=25)
        site.wait(lambda: site.attempts(job) and site.attempts(job)[0]["state"] == "failed", "the refusal", 60)
        site.wait(lambda: site.reservations(job)[0]["state"] == "released", "proof of the end", 30)
        expect(checks, "moved_after_the_agent_started", pods_made(job) == 1 and trained(job) == 0, site.attempts(job)[0])
        kubectl("-n", WORKERS, "delete", "pod", "agent-two-0", "--timeout=60s")
        # The agent compares the name with the approved ID when it starts, and then takes no work at all.
        log = lambda: kubectl("-n", WORKERS, "logs", "agent-two-0", "-c", "agent", "--previous", check=False).stdout + kubectl("-n", WORKERS, "logs", "agent-two-0", "-c", "agent", check=False).stdout
        site.wait(lambda: "means another image" in log(), "the refusal to start", 60)
        time.sleep(30)  # the job is due again after 25 s
        shown = kubectl("-n", WORKERS, "get", "pod", "agent-two-0", "-o", "jsonpath={.status.initContainerStatuses[0].imageID}").stdout
        expect(checks, "moved_before_the_agent_started", not shown.endswith(local.image_id()) and pods_made(job) == 1 and trained(job) == 0 and len(pods().splitlines()) == 0,
               {"name_means": shown, "attempts": site.attempts(job)})
    finally:
        tag(f"{repository}@{local.image_id()}")
        kubectl("-n", WORKERS, "delete", "pod", "agent-two-0", "--timeout=60s")
        local.ready(WORKERS, "statefulset/agent-two", timeout=60)
    site.finished(job, 150)
    expect(checks, "runs_with_the_approved_image", site.attempts(job)[-1]["state"] == "succeeded" and trained(job) == 1, site.attempts(job))


def given_up(checks):
    """The agent is stopped in the first moments of a pod, when its container does not exist yet. Each time the capacity must come back."""
    site, manifest, seen = Site(), cpu_manifest(4), []
    for _ in range(5):
        job = site.submit(manifest, "one", retry_seconds=1)
        launch = site.wait(lambda: next((r["launch_id"] for r in site.reservations(job) if r["container_id"]), None), "the pod")
        kubectl("-n", WORKERS, "delete", "pod", "agent-one-0", "--grace-period=0", "--force", "--wait=false")
        early = not any((c.get("state") or {}).get("running") for c in (pod_of(launch) or {}).get("status", {}).get("containerStatuses", []))
        local.ready(WORKERS, "statefulset/agent-one", timeout=60)
        site.finished(job, 120)
        seen.append({"before_its_container_ran": early, "attempts": [a["state"] for a in site.attempts(job)]})
    expect(checks, "capacity_came_back_every_time", all(s["attempts"][-1] == "succeeded" for s in seen) and any(s["before_its_container_ran"] for s in seen), seen)


def startup(checks):
    """The kubelet of the second node stands still, so an ordered pod does not start. Shorter lease than the default."""
    kubelet = lambda verb: local.run("docker", "exec", NODES["second"], "systemctl", verb, "kubelet")
    local.upgrade("--set", "workerServer.leaseSeconds=10,workerServer.quarantineSeconds=60")
    local.ready(CONTROL, "deployment/worker-server", timeout=60)
    site = Site()
    ordered = lambda job: next((r for r in site.reservations(job) if r["state"] == "claimed" and r["container_id"]), None)
    scheduled = lambda launch: (pod_of(launch) or {"spec": {}})["spec"].get("nodeName") and "schedulingGates" not in pod_of(launch)["spec"]
    try:
        site.wait(lambda: site.one("SELECT count(*) AS n FROM resource_reservations WHERE state IN ('reserved', 'claimed')")["n"] == 0 and not pods(), "the end of earlier work", 60)
        # 1. The control plane answers: the lease is renewed for longer than one lease lasts, and the same attempt then runs.
        kubelet("stop")
        job = site.submit(cpu_manifest(4), "two")
        launch = site.wait(lambda: ordered(job), "the pod")["launch_id"]
        site.wait(lambda: scheduled(launch), "the node")
        time.sleep(18)
        during = site.attempts(job)
        kubelet("start")
        site.finished(job, 120)
        expect(checks, "lease_kept_while_the_pod_starts", [a["state"] for a in during] == ["running"] and [a["state"] for a in site.attempts(job)] == ["succeeded"], {"held_seconds": 18, "lease_seconds": 10})
        # 2. The control plane is gone as well: the agent itself must give the pod up when its lease ends.
        site.wait(lambda: kubectl("get", "node", NODES["second"], "-o", "jsonpath={.status.conditions[?(@.type=='Ready')].status}").stdout == "True", "the node")
        kubelet("stop")
        job = site.submit(cpu_manifest(4), "two")
        launch = site.wait(lambda: ordered(job), "the pod")["launch_id"]
        site.wait(lambda: scheduled(launch), "the node")
        gone = time.monotonic()
        kubectl("-n", CONTROL, "scale", "--replicas=0", "deployment/worker-server")
        time.sleep(16)  # longer than the lease, with the node still standing
        status = pod_of(launch)["status"]
        expect(checks, "not_started_when_the_lease_ended", not any(c.get("state", {}).get("running") for c in status.get("containerStatuses", [])) and not pod_of(launch)["metadata"].get("deletionTimestamp"),
               {"seconds_without_control_plane": round(time.monotonic() - gone, 1), "lease_seconds": 10})
        kubelet("start")
        kubectl("-n", CONTROL, "scale", "--replicas=1", "deployment/worker-server")
        local.ready(CONTROL, "deployment/worker-server", timeout=90)
        site.finished(job, 150)
        attempts = site.attempts(job)
        begun = site.rows("SELECT DISTINCT fencing_token FROM scheduling_events e JOIN resource_reservations r ON r.id = e.reservation_id WHERE e.job_id = :j AND e.kind = 'worker_ready'", j=job)
        expect(checks, "capacity_released_with_proof", site.reservations(job)[0]["state"] == "released" and pod_of(launch) is None, site.reservations(job)[0])
        expect(checks, "first_attempt_never_trained", attempts[0]["state"] != "succeeded" and attempts[-1]["state"] == "succeeded" and [b["fencing_token"] for b in begun] == [attempts[-1]["fencing_token"]], attempts)
    finally:
        kubelet("start")
        kubectl("-n", CONTROL, "scale", "--replicas=1", "deployment/worker-server")
        local.upgrade()
        local.ready(CONTROL, "deployment/worker-server", timeout=90)


def last_checkpoint(checks):
    """The pod is lost while the agent holds the last checkpoint: before the correction such a job could never finish."""
    site, manifest = Site(), llm_manifest()
    last = manifest["training_config"]["steps"]
    reference = site.submit(manifest, "two")
    site.finished(reference)
    pause("one", NODES["control"], 6)
    job = site.submit(manifest, "one")
    site.wait(lambda: site.checkpoint(job, 2), "the checkpoint before the last")
    launch = site.running(job)["launch_id"]
    find = lambda: kubectl("-n", WORKERS, "exec", "agent-one-0", "-c", "agent", "--", "find", "/staging/agent", "-type", "d", "-name", f"step-{last:06d}").stdout
    site.wait(find, "the last checkpoint on the worker", 30)
    time.sleep(1)
    held = {"published": site.one("SELECT max(step) AS s FROM managed_checkpoints WHERE job_id = :j", j=job)["s"], "state": site.job(job)["state"]}
    kubectl("-n", WORKERS, "delete", "pod", "tensorramp-" + launch, "--wait=false")
    expect(checks, "last_checkpoint_not_valid_alone", held == {"published": 2, "state": "running"}, held)
    pause("one", NODES["control"], 0)
    site.finished(job, 150)
    attempts = site.attempts(job)
    expect(checks, "finished_by_a_later_attempt", attempts[0]["state"] == "failed" and attempts[-1]["state"] == "succeeded", {"attempts": attempts, **site.timeline(job)})
    together = site.one("SELECT (SELECT count(*) FROM managed_results WHERE job_id = :j) AS results, r.checkpoint_id = c.id AS names_the_last, c.xmin::text = r.xmin::text AS same_transaction, c.fencing_token "
                        "FROM managed_results r JOIN managed_checkpoints c ON c.job_id = r.job_id WHERE r.job_id = :j AND c.step = :s", j=job, s=last)
    expect(checks, "one_transaction_one_result", together["results"] == 1 and together["names_the_last"] and together["same_transaction"] and together["fencing_token"] == attempts[-1]["fencing_token"], together)
    os.environ["TENSORRAMP_DATABASE_URL"] = site.url
    same = control.compare(reference, job)
    expect(checks, "equal_to_uninterrupted", same["same_manifest"] and same["largest_loss_difference"] == 0 and same["same_evaluation"] and all(same["adapter_identical_by_step"].values()), same)


UPLOAD = """
import json, ssl, sys, time, http.client
from urllib.parse import urlencode
from uuid import uuid4
from tensorramp.worker_client import Identity, server_address
query, dispatch, url, size, seconds = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4]), float(sys.argv[5])
one = Identity("/identity/worker")
def open_():
    c = http.client.HTTPSConnection(*server_address(url), timeout=30, context=one.context)
    c.putrequest("PUT", f"/worker/dispatches/{dispatch}/checkpoints/{uuid4()}?" + urlencode(query))
    for n, v in (("Authorization", one.authorization), ("Content-Type", "application/zip"), ("Content-Length", str(size))): c.putheader(n, v)
    c.endheaders()
    return c
c, block, sent, began = open_(), bytes(1024**2), 0, time.monotonic()
while time.monotonic() - began < seconds and sent < size * 0.8:
    c.send(block); sent += len(block); time.sleep(0.02)
c.sock.close()
print(json.dumps({"sent": sent, "seconds": round(time.monotonic() - began, 1)}))
"""


# Two uploads that never end hold both places of the worker. Then it asks for its checkpoint, until they are gone.
DOWNLOAD = UPLOAD[:UPLOAD.index("c, block, sent")].replace("import json,", "import hashlib, json,") + """
def get():
    began = time.monotonic()
    c = http.client.HTTPSConnection(*server_address(url), timeout=30, context=one.context)
    c.request("GET", f"/worker/dispatches/{dispatch}/checkpoints/{checkpoint}?" + urlencode(query), headers={"Authorization": one.authorization})
    r = c.getresponse(); body = r.read(); c.close()
    return r.status, round(time.monotonic() - began, 3), len(body), r.getheader("X-Checkpoint-SHA256") == hashlib.sha256(body).hexdigest()
checkpoint = sys.argv[6]
before = get()
held = [open_(), open_()]
for c in held: c.send(b"x")
time.sleep(1)
refused = [get() for _ in range(20)]
for c in held: c.sock.close()
until = time.monotonic() + 10
while (after := get())[0] == 503 and time.monotonic() < until: time.sleep(0.2)
print(json.dumps({"before": before, "refused": sorted({r[0] for r in refused}), "slowest_refusal": max(r[1] for r in refused), "after": after}))
"""


def transfer(checks):
    """Agent one holds its places and asks for more, then sends 400 MiB and breaks off, all with its real identity. Agent two works meanwhile."""
    site = Site()
    pause("one", NODES["control"], 15)
    pause("two", NODES["second"], 1)
    other = site.submit(cpu_manifest(100), "two")
    site.wait(lambda: site.checkpoint(other, 4), "work of agent two")
    mine = site.submit(cpu_manifest(12), "one")
    checkpoint = site.wait(lambda: site.checkpoint(mine, 4), "a checkpoint of agent one")["id"]
    d = site.one("SELECT d.id AS dispatch, d.owner_id, d.epoch, d.reservation_id, r.launch_id, a.id AS attempt_id, a.fencing_token FROM dispatches d JOIN resource_reservations r ON r.id = d.reservation_id "
                 "JOIN execution_attempts a ON a.job_id = d.job_id AND a.fencing_token = d.fencing_token WHERE d.job_id = :j", j=mine)
    command = lambda code, *arguments: ["kubectl", "--context", local.CONTEXT, "-n", WORKERS, "exec", "agent-one-0", "-c", "agent", "--", "python", "-c", code,
                                        json.dumps({k: str(v) for k, v in d.items() if k != "dispatch"}), str(d["dispatch"]), f"https://worker-server.{CONTROL}.svc:9443", *arguments]
    rest = lambda: site.one("SELECT extract(epoch FROM lease_expires_at - clock_timestamp())::float AS left FROM training_jobs WHERE id = :j AND state = 'running'", j=other)
    process, left = subprocess.Popen(command(DOWNLOAD, str(1024**2), "0", checkpoint), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=local.ENV), []
    while process.poll() is None:
        left.append((rest() or {"left": 0})["left"])
    out, err = process.communicate()
    found = json.loads(out) if process.returncode == 0 else {"error": err[-400:]}
    expect(checks, "download_without_a_place_refused", found.get("refused") == [503] and found["slowest_refusal"] < 2 and all(found[n][0] == 200 and found[n][2] > 0 and found[n][3] for n in ("before", "after")), found)
    expect(checks, "other_worker_renews_during_downloads", left and min(left) > 15, {"samples": len(left), "smallest_rest_of_30_s_lease": round(min(left), 1)})
    began = time.monotonic()
    process = subprocess.Popen(command(UPLOAD, str(400 * 1024**2), "9"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=local.ENV)
    left, seen, steps = [], 0, {site.one("SELECT max(step) AS s FROM managed_checkpoints WHERE job_id = :j", j=other)["s"]}
    staged = lambda: int(server("sh", "-c", "du -sk /data/store/.worker-staging | cut -f1").stdout)
    while process.poll() is None:
        row = rest()
        if row:
            left.append(row["left"])
        seen = max(seen, staged())
        steps.add(site.one("SELECT max(step) AS s FROM managed_checkpoints WHERE job_id = :j", j=other)["s"])
    out, err = process.communicate()
    sent = json.loads(out) if process.returncode == 0 else {"error": err[-300:]}
    expect(checks, "really_sent_and_broken_off", sent.get("sent", 0) > 100 * 1024**2 and seen > 50 * 1024, {**sent, "largest_staging_kib": seen})
    expect(checks, "other_worker_renews_and_publishes", left and min(left) > 15 and len(steps) > 1, {"samples": len(left), "smallest_rest_of_30_s_lease": round(min(left), 1), "checkpoints_meanwhile": sorted(steps), "seconds": round(time.monotonic() - began, 1)})
    pause("two", NODES["second"], 0)
    site.finished(other, 120)
    pause("one", NODES["control"], 0)
    site.finished(mine, 150)
    site.wait(lambda: server("sh", "-c", "ls -A /data/store/.worker-staging").stdout == "", "an empty staging folder", 15)
    expect(checks, "nothing_left_in_staging", True)
    expect(checks, "both_jobs_succeeded", [site.job(j)["state"] for j in (mine, other)] == ["succeeded"] * 2, {"one": site.attempts(mine), "two": site.attempts(other)})


def backup_alerts(checks):
    """Needs a release without any backup. The rule for a missing backup waits 26 hours; here a copy of it waits 15 seconds."""
    site = Site.bare()
    if site.one("SELECT count(*) AS n FROM console_audit_events WHERE action LIKE 'platform_back%'")["n"]:
        raise SystemExit("This drill must come before the first backup")
    rules = json.loads(kubectl("-n", MONITORING, "get", "configmap", "prometheus", "-o", "json").stdout)
    short = rules["data"]["rules.yml"]
    assert short.count("for: 1560m") == 1

    def load(text):
        kubectl("-n", MONITORING, "patch", "configmap", "prometheus", "--type=merge", "-p", json.dumps({"data": {"rules.yml": text}}))
        kubectl("-n", MONITORING, "rollout", "restart", "deployment/prometheus")
        local.ready(MONITORING, "deployment/prometheus", timeout=90)

    def state(name):
        with forward(MONITORING, "deploy/prometheus", 9090) as port:
            groups = control.fetch(f"http://127.0.0.1:{port}/api/v1/rules?type=alert")["data"]["groups"]
        rule, = [r for g in groups for r in g["rules"] if r["name"] == name]  # the series ALERTS keeps an old state for 5 minutes after a restart
        return None if rule["state"] == "inactive" else rule["state"]

    def until(name, wanted):
        began = time.monotonic()
        while state(name) != wanted:
            if time.monotonic() - began > 150:
                raise SystemExit(f"{name} is {state(name)}, not {wanted}")
            time.sleep(2)
        return round(time.monotonic() - began)
    journal = lambda name: [line["event"] for line in map(json.loads, kubectl("-n", MONITORING, "exec", "deploy/alerts", "--", "cat", "/data/alerts/journal.jsonl", check=False).stdout.splitlines())
                            if line.get("labels", {}).get("alertname") == name]
    missing, stale, failed = "TensorRampBackupMissing", "TensorRampBackupStale", "TensorRampBackupFailed"
    load(short)  # an earlier, broken-off run may have left the running Prometheus with another copy
    pending = until(missing, "pending")
    expect(checks, "missing_real_rule_counts", True, {"state": "pending", "after_seconds": pending})
    try:
        load(short.replace("for: 1560m", "for: 15s"))
        expect(checks, "missing_fires", True, {"after_seconds": until(missing, "firing"), "note": "copy of the rule with 15 s instead of 26 h"})
        with site.engine.begin() as connection:
            from sqlalchemy import text
            connection.execute(text("INSERT INTO console_audit_events (origin, action, outcome, reason) VALUES ('command_line', 'platform_backed_up', 'done', 'backup ' || to_char((now() - interval '30 hours') AT TIME ZONE 'UTC', 'YYYYMMDD\"T\"HH24MISS\"Z\"'))"))
        expect(checks, "stale_fires", True, {"after_seconds": until(stale, "firing"), "note": "record of a backup 30 h ago, constructed in this disposable database"})
        until(missing, None)
        job = json.loads(kubectl("-n", CONTROL, "create", "job", "broken-backup", "--from=cronjob/backup", "--dry-run=client", "-o", "json").stdout)
        job["spec"]["backoffLimit"] = 0
        spec = job["spec"]["template"]["spec"]
        for volume in spec["volumes"]:  # a real run of the real script that finds no key
            if "secret" in volume:
                volume.pop("secret")
                volume["emptyDir"] = {}
        kubectl("create", "-f", "-", input=json.dumps(job))
        try:
            local.finished("broken-backup")
            ended = "succeeded"
        except SystemExit:
            ended = "failed"
        expect(checks, "failed_fires", ended == "failed", {"job": ended, "after_seconds": until(failed, "firing")})
        good = local.backup("first-backup")
        ends = {name: until(name, None) for name in (failed, stale)}
        expect(checks, "a_good_backup_ends_both", True, {"backup": good, "seconds": ends})
        limit = time.monotonic() + 90
        while time.monotonic() < limit and any(journal(name)[-1:] != ["resolved"] for name in (stale, failed)):
            time.sleep(2)
        delivered = {name: journal(name) for name in (missing, stale, failed)}
        expect(checks, "delivered_to_the_receiver", "firing" in delivered[missing] and all(d[0] == "firing" and d[-1] == "resolved" for d in (delivered[stale], delivered[failed])), delivered)
    finally:
        load(short)
        kubectl("-n", CONTROL, "delete", "job", "broken-backup", "first-backup", "--ignore-not-found")


def preemption(checks):
    site = Site()
    pause("two", NODES["second"], 1.5)
    victim = site.submit(cpu_manifest(40), "two")
    site.wait(lambda: site.checkpoint(victim, 4), "victim checkpoint")
    urgent = site.submit(cpu_manifest(4), "two", priority=80)
    site.finished(urgent)
    first = site.attempts(victim)[0]
    request = site.one("SELECT state, requested_at, termination_confirmed_at FROM preemption_requests WHERE victim_job_id = :j", j=victim)
    expect(checks, "paused_at_checkpoint", first["state"] == "preempted" and request["state"] == "completed" and site.job(victim)["execution_failures"] == 0,
           {"request_to_confirmed": round((request["termination_confirmed_at"] - request["requested_at"]).total_seconds(), 2)})
    site.finished(victim, 120)
    ready = site.rows("SELECT details FROM scheduling_events WHERE job_id = :j AND kind = 'worker_ready' ORDER BY id", j=victim)
    expect(checks, "resumed", ready[-1]["details"]["restore_step"] >= 4 and site.attempts(victim)[-1]["state"] == "succeeded",
           {"restore_step": ready[-1]["details"]["restore_step"], **site.timeline(victim)})
    pause("two", NODES["second"], 0)


def traffic(change):
    """k3s: drops everything from and to the second machine, on this one."""
    address = kubectl("get", "node", NODES["second"], "-o", "jsonpath={.status.addresses[?(@.type=='InternalIP')].address}").stdout
    for chain, side in (("INPUT", "-s"), ("OUTPUT", "-d"), ("FORWARD", "-s"), ("FORWARD", "-d")):
        local.run("iptables", "-w", change, chain, side, address, "-j", "DROP", check=change == "-I")


def cut():
    traffic("-I") if local.K3S else local.run("docker", "pause", NODES["second"])


def mend():
    traffic("-D") if local.K3S else local.run("docker", "unpause", NODES["second"])


def reset(checks):
    """The machine is reset by somebody else, about 10 s after the training pod started. Nobody helps afterwards."""
    site = Site()
    manifest = llm_manifest()
    reference = site.submit(manifest, "one")
    site.finished(reference)
    boot = lambda: kubectl("get", "node", NODES["second"], "-o", "jsonpath={.status.nodeInfo.bootID}").stdout
    before = boot()
    # The job has checkpoints at steps 2 and 3 (its last). Long enough for the reset to fall between them.
    pause("two", NODES["second"], 15.0)
    job = site.submit(manifest, "two")
    site.wait(lambda: site.checkpoint(job, 1), "first checkpoint")
    site.wait(lambda: site.attempts(job)[0]["state"] in ("failed", "expired"), "end of the first attempt", 240)
    site.finished(job, 300)
    attempts = site.attempts(job)
    expect(checks, "machine_really_restarted", boot() != before)
    expect(checks, "recovered_by_itself", [a["state"] for a in attempts][1:] == ["succeeded"] and attempts[0]["state"] != "succeeded", site.timeline(job))
    os.environ["TENSORRAMP_DATABASE_URL"] = site.url
    same = control.compare(reference, job)
    expect(checks, "equal_to_uninterrupted", same["same_manifest"] and same["largest_loss_difference"] == 0 and all(same["adapter_identical_by_step"].values()) and same["resumed_from_step"] >= 1, same)
    pause("two", NODES["second"], 0)


class Client:
    """The console over HTTPS as a program uses it. The certificate must be valid for the name; not a browser."""

    def __init__(self, port):
        self.port, self.cookie, self.token = port, "", ""
        self.context = ssl.create_default_context(cafile=str(PRIVATE / "console/ca.pem"))

    def ask(self, method, path, body=None, **headers):
        connection = http.client.HTTPSConnection(local.CONSOLE, 3443, timeout=30)
        connection.sock = self.context.wrap_socket(socket.create_connection(("127.0.0.1", self.port), timeout=30), server_hostname=local.CONSOLE)
        host = f"{local.CONSOLE}:3443"
        connection.request(method, "/api/console/v1/" + path, None if body is None else json.dumps(body),
                           {"Host": host, "Origin": "https://" + host, "Cookie": self.cookie, "X-CSRF-Token": self.token, "Content-Type": "application/json", **headers})
        answer = connection.getresponse()
        content, cookie = json.loads(answer.read() or b"null"), answer.getheader("Set-Cookie")
        if cookie:
            assert all(word in cookie.lower() for word in ("__host-", "secure", "httponly", "samesite=strict"))
            self.cookie = cookie.split(";")[0]
        connection.close()
        return answer.status, content

    def must(self, *arguments, **headers):
        status, content = self.ask(*arguments, **headers)
        assert status < 300, (arguments[:2], status, content)
        return content


def client(checks):
    site = Site()
    with forward(CONTROL, "deploy/console", 3443) as port:
        person = Client(port)
        expect(checks, "refused_without_login", person.ask("GET", "jobs")[0] == 401)
        person.must("POST", "session/login", {"username": "administrator", "password": (PRIVATE / "console-password").read_text()})
        person.token = person.must("GET", "session")["csrf_token"]
        tenant = person.must("POST", "tenants", {"name": "Research by program", "limits": {"max_jobs": 1, "max_cpu_millicores": 1000, "max_ram_bytes": 1024**3}})["tenant_id"]
        target = site.workers["two"]["group_id"]
        person.must("POST", f"targets/{target}", {"approved": True})
        offered = lambda: person.must("GET", "submission")
        site.wait(lambda: any(t["ready"] for t in offered()["targets"]), "the target")
        fields = next(w for w in offered()["workloads"] if w["id"] == "lora-fixture")["settings"]
        settings = {name: int(f["default"]) if f["default"] == int(f["default"]) else f["default"] for name, f in fields.items()}
        body = {"workload": "lora-fixture", "tenant_id": tenant, "target_id": target, "settings": {**settings, "steps": 10}, "seed": 7, "checkpoint_every": 2,
                "cpu_millicores": 1000, "ram_bytes": 1024**3, "priority": 0, "max_attempts": 3}
        status, _ = person.ask("POST", "jobs", {**body, "cpu_millicores": 4000}, **{"Idempotency-Key": str(uuid4())})
        expect(checks, "above_the_quota_refused", status == 422, status)
        job = person.must("POST", "jobs", body, **{"Idempotency-Key": str(uuid4())})["job_id"]
        site.finished(job, 120)
        expect(checks, "job_through_the_console", site.job(job)["state"] == "succeeded", site.timeline(job))


def lost_node(checks):
    """Freezing the node's container stops kubelet, agent and workload at once, like a machine behind a broken network."""
    # Shorter limits than the defaults (30 s and 120 s), so that the drill ends soon. The rules are the same.
    local.upgrade("--set", "workerServer.leaseSeconds=10,workerServer.quarantineSeconds=8")
    local.ready(CONTROL, "deployment/worker-server", timeout=60)
    site = Site()
    pause("two", NODES["second"], 2.0)
    job = site.submit(cpu_manifest(16), "two")
    site.wait(lambda: site.checkpoint(job, 4), "first checkpoint")
    launch = site.running(job)["launch_id"]
    cut()
    frozen = time.monotonic()
    try:
        site.wait(lambda: site.attempts(job)[0]["state"] == "expired", "end of authority", 60)
        ended = round(time.monotonic() - frozen, 1)
        # Deleted by force: exactly what must not count as proof.
        kubectl("-n", WORKERS, "delete", "pod", "tensorramp-" + launch, "--grace-period=0", "--force", "--wait=false")
        kept = pod_of(launch)
        time.sleep(3)
        row = site.reservations(job)[0]
        expect(checks, "force_delete_proves_nothing", kept and kept["metadata"].get("finalizers") and row["state"] == "claimed" and len(site.attempts(job)) == 1,
               {"authority_ended_after": ended, "reservation": row["runtime_state"]})
        site.wait(lambda: site.reservations(job)[0]["runtime_state"] == "quarantined", "quarantine", 60)
        expect(checks, "capacity_quarantined", site.reservations(job)[0]["state"] == "claimed", {"after": round(time.monotonic() - frozen, 1)})
    finally:
        mend()
    back = time.monotonic()
    site.wait(lambda: site.reservations(job)[0]["state"] == "released", "proof after the node's return", 90)
    expect(checks, "released_with_proof", pod_of(launch) is None, {"return_to_released": round(time.monotonic() - back, 1)})
    site.finished(job, 120)
    expect(checks, "finished_after_loss", [a["state"] for a in site.attempts(job)] == ["expired", "succeeded"], site.timeline(job))
    local.upgrade()
    local.ready(CONTROL, "deployment/worker-server", timeout=60)
    pause("two", NODES["second"], 0)


def outside(checks):
    from urllib.parse import quote
    site = Site()
    with contextlib.ExitStack() as stack:
        port = lambda ns, target, number: f"http://127.0.0.1:{stack.enter_context(forward(ns, target, number))}"
        prometheus, grafana = port(MONITORING, "deploy/prometheus", 9090), port(MONITORING, "deploy/grafana", 3000)
        mlflow = port(CONTROL, "deploy/mlflow", 5105)
        login = {"user": "tensorramp", "password": (local.PRIVATE / "mlflow-password").read_text().strip()}

        def answer(path, **headers):
            try:
                with urllib.request.urlopen(urllib.request.Request(mlflow + path, headers=headers), timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code
        search, right = "/api/2.0/mlflow/experiments/search?max_results=1", "Basic " + base64.b64encode(f"tensorramp:{login['password']}".encode()).decode()
        seen = {"none": answer(search), "wrong": answer(search, Authorization="Basic " + base64.b64encode(b"tensorramp:wrong").decode()), "page": answer("/"),
                "right": answer(search, Authorization=right), "foreign_name": answer(search, Authorization=right, Host="evil.example"), "health": answer("/health"),
                "files": answer("/get-artifact?run_uuid=x&path=y", Authorization=right)}
        expect(checks, "mlflow_needs_the_password", seen == {"none": 401, "wrong": 401, "page": 401, "right": 200, "foreign_name": 403, "health": 200, "files": 403}, seen)
        read = lambda: {t["labels"]["job"]: t["health"] for t in control.fetch(prometheus + "/api/v1/targets")["data"]["activeTargets"]}
        site.wait(lambda: "unknown" not in read().values(), "the first reading of every target", 45)
        targets = read()
        expect(checks, "prometheus_targets", targets == {n: "up" for n in ("tensorramp", "worker-server", "prometheus")}, targets)
        expect(checks, "rules", sum(len(g["rules"]) for g in control.fetch(prometheus + "/api/v1/rules")["data"]["groups"])
               == len(re.findall(r"(?m)^ +- (?:alert|record):", (ROOT / "observability/prometheus/rules.yml").read_text())))
        query = lambda text: control.fetch(prometheus + "/api/v1/query?query=" + quote(text))["data"]["result"]
        expect(checks, "alerts", True, [a["metric"] for a in query("ALERTS")])
        password = (PRIVATE / "grafana-password").read_text()
        expect(checks, "grafana_source", control.fetch(grafana + "/api/datasources/uid/tensorramp-prometheus/health", password=password)["status"] == "OK")
        expect(checks, "grafana_dashboards", len(control.fetch(grafana + "/api/search?type=dash-db", password=password)) == 6)
        expect(checks, "grafana_needs_login", control.anonymous_refused(grafana + "/api/search"))
        results = site.one("SELECT count(*) AS n FROM managed_results")["n"]
        site.wait(lambda: site.one("SELECT count(*) AS n FROM tracking_outbox WHERE state <> 'delivered'")["n"] == 0, "delivery to MLflow", 150)  # a publisher that was removed in the middle keeps its claim for 120 s
        experiments = [e["experiment_id"] for e in control.fetch(mlflow + "/api/2.0/mlflow/experiments/search", {"max_results": 100}, **login)["experiments"]]
        runs = control.fetch(mlflow + "/api/2.0/mlflow/runs/search", {"experiment_ids": experiments, "max_results": 1000}, **login).get("runs", [])
        finished = [r for r in runs if r["info"]["status"] == "FINISHED"]
        expect(checks, "mlflow_holds_every_result", results > 0 and len(finished) == results, {"results": results, "finished_runs": len(finished)})
    left = site.one("SELECT count(*) FILTER (WHERE state IN ('reserved','claimed')) AS active, count(*) AS total FROM resource_reservations")
    expect(checks, "no_capacity_left_behind", left["active"] == 0, left)
    expect(checks, "never_two_at_once", site.rows(
        "SELECT a.id FROM resource_reservations a JOIN resource_reservations b ON a.worker_id = b.worker_id AND a.id < b.id "
        "AND a.reserved_at < coalesce(b.released_at, now()) AND b.reserved_at < coalesce(a.released_at, now())") == [])
    logs = "".join(kubectl("-n", ns, "logs", "-l", "app.kubernetes.io/part-of=tensorramp", "--all-containers", "--tail=-1", "--prefix").stdout for ns in (CONTROL, WORKERS, MONITORING))
    hidden = [(PRIVATE / n).read_text().strip() for n in ("database-password", "grafana-password", "console-password", "mlflow-password", "backup-key")] + [p.read_text().split(":")[2].split("@")[0] for p in PRIVATE.glob("*-url") if p.name != "tensorramp_monitor-url"] + [
        (PRIVATE / "tensorramp_monitor-url").read_text().split(":")[2].split("@")[0]]
    expect(checks, "no_secret_in_logs", len(logs) > 1000 and "PRIVATE KEY" not in logs and not any(s in logs for s in hidden), {"characters": len(logs)})
    expect(checks, "versions", True, {"kubernetes": json.loads(kubectl("version", "-o", "json").stdout)["serverVersion"]["gitVersion"],
                                      "resources": kubectl("get", "resourcequota", "-n", WORKERS, "-o", "jsonpath={.items[0].status.hard}").stdout})


def reinstall(checks):
    """Remove the whole release and install it again: volumes, secrets and agents stay."""
    site = Site()
    counts = lambda: site.one("SELECT (SELECT count(*) FROM training_jobs) AS jobs, (SELECT count(*) FROM managed_results) AS results, "
                              "(SELECT count(*) FROM managed_checkpoints) AS checkpoints, (SELECT count(*) FROM tracking_outbox WHERE state = 'delivered') AS delivered")
    claims = lambda: kubectl("get", "pvc", "-A", "-o", "jsonpath={range .items[*]}{.metadata.name}={.metadata.uid} {end}").stdout
    # A result on its way to MLflow would look like a difference.
    site.wait(lambda: site.one("SELECT count(*) AS n FROM tracking_outbox WHERE state <> 'delivered'")["n"] == 0, "delivery to MLflow", 150)
    before, volumes = counts(), claims()
    site.engine.dispose()
    site.stack.close()
    local.helm("uninstall", "tensorramp", "-n", CONTROL, "--wait", "--timeout", "90s")
    kept = claims() == volumes
    began = time.monotonic()
    local.install()
    seconds = round(time.monotonic() - began, 1)
    site.connect()
    site.engine = site.engine_for()
    expect(checks, "state_survived", kept and counts() == before, {**before, "install_seconds": seconds})
    job = site.submit(cpu_manifest(4), "one")
    site.finished(job)
    expect(checks, "agents_reconnected_without_enrollment", site.job(job)["state"] == "succeeded")


def console(checks):
    """The name is only known to this one browser, which accepts exactly the key of this cluster. Nothing on the Mac is told to trust it."""
    from cryptography.hazmat.primitives import serialization
    from tensorramp import console_tls
    pause("one", NODES["control"], 1.5)
    key = console_tls.certificate((PRIVATE / "console/server.pem").read_bytes()).public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    report = EVIDENCE / "console-browser.json"
    report.unlink(missing_ok=True)
    with forward(CONTROL, "deploy/console", 3443, own=3443):
        environment = {**local.ENV, "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1", "ACCEPTANCE": json.dumps({
            "web": f"https://{local.CONSOLE}:3443", "name": local.CONSOLE, "spki": base64.b64encode(hashlib.sha256(key).digest()).decode(), "report": str(report),
            "kubectl": ["--context", local.CONTEXT], "administrator": {"username": "administrator", "password": (PRIVATE / "console-password").read_text()}})}
        done = subprocess.run(["npx", "--no-install", "playwright", "test", "--config", "playwright.cluster.config.ts"], cwd=ROOT / "frontend", env=environment, capture_output=True, text=True, timeout=200)
    found = json.loads(report.read_text()) if done.returncode == 0 else {}
    expect(checks, "browser_over_https", done.returncode == 0, found or done.stdout[-1500:])
    if found:
        site = Site()
        attempts = site.attempts(found["job"])
        expect(checks, "recovered", [a["state"] for a in attempts] == ["failed", "succeeded"], attempts)
        expect(checks, "every_service_is_restricted", site.rows("SELECT DISTINCT usename FROM pg_stat_activity WHERE datname = 'tensorramp' AND client_addr IS NOT NULL AND client_addr <> '127.0.0.1' AND usename = 'tensorramp'") == [],
               [r["usename"] for r in site.rows("SELECT DISTINCT usename FROM pg_stat_activity WHERE datname = 'tensorramp' ORDER BY 1")])
    pause("one", NODES["control"], 0)


MAIL = """
import json, sys, time
sys.path.insert(0, "/mail")
import smtp_receiver
server, shown = smtp_receiver.Receiver(2525, identity="/mail/server.pem", login=("alerts", open("/mail/mail-password").read()), address="0.0.0.0"), 0
print("ready", flush=True)
while True:
    for sender, recipients, message, encrypted in server.messages[shown:]:
        shown += 1
        print(json.dumps({"subject": message["Subject"], "encrypted": encrypted, "text": message.get_content()[:600]}), flush=True)
    time.sleep(0.2)
"""


def alerts(checks):
    """Takes the exporter away and gives it back. The mail server is a test pod that delivers nothing to anybody."""
    from tensorramp import pki
    folder = PRIVATE / "mail"
    if not folder.exists():
        pki.Authority.create(folder)
        pki.write_private(folder / "server.pem", pki.Authority.load(folder).issue_server(["test-mail"], 7))
    password, name = secrets.token_urlsafe(24), "test-mail"
    labels = {"app.kubernetes.io/component": name}
    kubectl("-n", MONITORING, "delete", "secret", "tensorramp-mail", name, "--ignore-not-found")
    kubectl("-n", MONITORING, "delete", "pod", name, "--ignore-not-found")
    local.secret(MONITORING, name, **{"server.pem": (folder / "server.pem").read_bytes(), "mail-password": password, "smtp_receiver.py": (ROOT / "scripts/smtp_receiver.py").read_text(), "run.py": MAIL})
    local.secret(MONITORING, "tensorramp-mail", **{"mail-password": password, "ca.pem": (folder / "ca.pem").read_bytes(), "mail.json": json.dumps({
        "host": name, "port": 2525, "security": "starttls", "username": "alerts", "ca_file": "/mail/ca.pem", "sender": "platform@example.invalid", "recipients": ["operator@example.invalid"], "environment": "kubernetes-local"})})
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": MONITORING, "labels": labels}, "spec": {
        "automountServiceAccountToken": False, "nodeSelector": {"kubernetes.io/hostname": NODES["control"]},
        "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "fsGroup": 65532, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [{"name": "c", "image": "tensorramp-control:local", "imagePullPolicy": "Never", "command": ["python", "/mail/run.py"], "resources": {"requests": {"cpu": "20m", "memory": "96Mi"}, "limits": {"cpu": "200m", "memory": "96Mi"}},
                        "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}, "volumeMounts": [{"name": "mail", "mountPath": "/mail", "readOnly": True}]}],
        "volumes": [{"name": "mail", "secret": {"secretName": name, "defaultMode": 0o440}}]}}
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": MONITORING}, "spec": {"selector": labels, "ports": [{"port": 2525}]}}
    policy = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": name, "namespace": MONITORING}, "spec": {
        "podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress"], "ingress": [{"from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/component": "alerts"}}}], "ports": [{"port": 2525}]}]}}
    try:
        for item in (policy, service, pod):
            kubectl("apply", "-f", "-", input=json.dumps(item))
        kubectl("-n", MONITORING, "wait", "--for=condition=Ready", "pod/" + name, "--timeout=60s")
        address = kubectl("-n", MONITORING, "get", "pod", name, "-o", "jsonpath={.status.podIP}").stdout
        local.upgrade("--set", f"alerts.mail.enabled=true,alerts.mail.port=2525,alerts.mail.serverCidrs={{{address}/32}}")
        local.ready(MONITORING, "deployment/alerts", timeout=90)
        mails = lambda: [json.loads(line) for line in kubectl("-n", MONITORING, "logs", name).stdout.splitlines() if line.startswith("{")]
        journal = lambda: [json.loads(line) for line in kubectl("-n", MONITORING, "exec", "deploy/alerts", "--", "cat", "/data/alerts/journal.jsonl", check=False).stdout.splitlines()]
        events = lambda: [(line["event"], line["at"]) for line in journal() if line.get("labels", {}).get("alertname") == "TensorRampExporterDown"]

        def until(condition, what, seconds):
            end = time.monotonic() + seconds
            while not condition():
                if time.monotonic() > end:
                    raise SystemExit(f"Timed out: {what}. Journal: {events()}, mails: {mails()}")
                time.sleep(1)
        before, away = len(events()), datetime.now(timezone.utc)
        kubectl("-n", MONITORING, "scale", "deployment/exporter", "--replicas=0")
        until(lambda: any(e == "firing" for e, _ in events()[before:]) and any("ExporterDown" in m["text"] for m in mails()), "the beginning of the alert by mail", 200)
        kubectl("-n", MONITORING, "scale", "deployment/exporter", "--replicas=1")
        back = datetime.now(timezone.utc)
        until(lambda: events()[-1][0] == "resolved" and sum("ExporterDown" in m["text"] for m in mails()) >= 2, "the end of the alert by mail", 300)
        found, received = events()[before:], mails()
        seconds = lambda at, since: round((datetime.fromisoformat(at) - since).total_seconds())
        expect(checks, "began_and_ended", [e for e, _ in found][0] == "firing" and found[-1][0] == "resolved", {"events": found, "gone_to_firing": seconds(found[0][1], away), "back_to_resolved": seconds(found[-1][1], back)})
        expect(checks, "both_by_encrypted_mail", all(m["encrypted"] for m in received), [m["subject"] for m in received])
        expect(checks, "password_in_no_log", password not in kubectl("-n", MONITORING, "logs", "deploy/alerts").stdout)
    finally:
        kubectl("-n", MONITORING, "scale", "deployment/exporter", "--replicas=1")
        for kind in ("pod", "service", "networkpolicy", "secret"):
            kubectl("-n", MONITORING, "delete", kind, name, "--ignore-not-found")
        local.upgrade()
        local.ready(MONITORING, "deployment/alerts", "deployment/exporter", timeout=90)
        kubectl("-n", MONITORING, "delete", "secret", "tensorramp-mail", "--ignore-not-found")


SAME = ("training_jobs", "artifacts", "experiment_results", "experiment_comparisons", "experiment_comparison_pairs", "managed_results", "managed_checkpoints", "execution_attempts", "resource_reservations", "tenant_quotas", "tracking_outbox", "console_accounts", "submission_targets")


def files_on_store(on_volume):
    """Whether the store holds a file while every service is stopped, read on the node."""
    volume = kubectl("get", "pv", kubectl("-n", CONTROL, "get", "pvc", "checkpoints", "-o", "jsonpath={.spec.volumeName}").stdout, "-o", "jsonpath={.spec.hostPath.path}{.spec.local.path}").stdout
    return on_volume(f"find '{volume}/store' -type f").stdout.strip()


def disaster(checks):
    """Database and checkpoints are lost with their volumes. Only the backup volume, the secrets and MLflow remain."""
    site = Site()
    state = lambda: {**{t: site.one(f"SELECT md5(string_agg(t::text, '' ORDER BY t::text)) AS m FROM {t} t")["m"] for t in SAME},
                     "jobs": site.one("SELECT count(*) AS n FROM training_jobs")["n"], "checkpoints": site.one("SELECT count(*) AS n FROM managed_checkpoints")["n"]}
    hashes = lambda: hashlib.sha256(server("sh", "-c", "cd /data/store && find . -type f | sort | xargs sha256sum").stdout.encode()).hexdigest()
    files = lambda: int(server("sh", "-c", "find /data/store -type f | wc -l").stdout)
    # A delivery to MLflow between backup and comparison would look like a difference.
    site.wait(lambda: site.one("SELECT count(*) AS n FROM tracking_outbox WHERE state <> 'delivered'")["n"] == 0, "delivery to MLflow", 40)
    # A registered file that is no checkpoint.
    server("sh", "-c", "umask 077; printf report >/data/store/report.json")
    with site.engine.begin() as connection:
        from sqlalchemy import text as sql
        connection.execute(sql("INSERT INTO artifacts (id, job_id, uri, sha256) SELECT :id, id, 'file:///data/store/report.json', :hash FROM training_jobs ORDER BY created_at LIMIT 1"),
                           {"id": str(uuid4()), "hash": hashlib.sha256(b"report").hexdigest()})
    # A registered LoRA and QLoRA comparison: its archives have a hash in the two comparison tables and nowhere else.
    sys.path.insert(0, str(ROOT / "tests"))
    import comparison_support as pair
    comparisons = {name: base64.b64encode(pair.archive(name)).decode() for name in pair.NAMES}
    spoiled = {name: base64.b64encode(pair.spoiled(pair.archive(name))).decode() for name in pair.NAMES}
    put = lambda name, content: server("sh", "-c", f"umask 077; echo {content} | base64 -d >/data/store/{name}")
    for name, content in comparisons.items():
        put(name, content)
    pair.add_pair(site.engine, {name: f"file:///data/store/{name}" for name in pair.NAMES})
    volume = kubectl("get", "pv", kubectl("-n", CONTROL, "get", "pvc", "backups", "-o", "jsonpath={.spec.volumeName}").stdout, "-o", "jsonpath={.spec.hostPath.path}{.spec.local.path}").stdout
    on_volume = lambda script: local.run("docker", "exec", NODES["control"], "sh", "-ec", f"cd '{volume}'; {script}")
    # A source that lacks one file: no backup, a recorded failure, an alert, and no older backup removed.
    local.backup("backup-" + secrets.token_hex(3))
    older = on_volume("ls -1").stdout

    def refused_backup():
        broken = "backup-" + secrets.token_hex(3)
        spec = json.loads(kubectl("-n", CONTROL, "create", "job", broken, "--from=cronjob/backup", "--dry-run=client", "-o", "json").stdout)
        spec["spec"]["backoffLimit"] = 0
        try:
            kubectl("create", "-f", "-", input=json.dumps(spec))
            return "accepted: " + local.finished(broken)
        except SystemExit as error:
            return str(error)
    last = lambda: site.one("SELECT action FROM console_audit_events WHERE action LIKE 'platform_back%' ORDER BY id DESC LIMIT 1")["action"]
    answers = {}
    for name in pair.NAMES:  # in place: same name, same size
        put(name, spoiled[name])
        answers[name] = (refused_backup()[-200:], last())
        put(name, comparisons[name])
    expect(checks, "spoiled_comparison_archive_gives_no_backup", all("NO BACKUP" in said and f"first: store/{name}" in said and recorded == "platform_backup_failed" for name, (said, recorded) in answers.items())
           and on_volume("ls -1").stdout == older, answers)
    server("mv", "/data/store/report.json", "/data/report.away")
    said = refused_backup()
    firing = lambda: control.fetch(f"http://127.0.0.1:{port}/api/v1/query?query=ALERTS%7Balertname%3D%22TensorRampBackupFailed%22%2Calertstate%3D%22firing%22%7D")["data"]["result"]
    with forward(MONITORING, "deploy/prometheus", 9090) as port:
        site.wait(firing, "the alert of the failed backup", 150)
    server("mv", "/data/report.away", "/data/store/report.json")
    recorded = last()
    expect(checks, "incomplete_source_gives_no_backup", "NO BACKUP" in said and "report.json" in said and on_volume("ls -1").stdout == older and recorded == "platform_backup_failed", {"said": said[-200:], "recorded": recorded, "kept": older.split()})
    job = "backup-" + secrets.token_hex(3)
    text = local.backup(job)
    name = re.search(r"backup (\S+) ", text).group(1)
    before = {**state(), "files": files(), "sha256_of_all_files": hashes()}
    expect(checks, "backup_by_the_nightly_job", before["jobs"] > 0 and before["files"] > 0, text)
    site.engine.dispose()
    site.stack.close()
    for worker in ("one", "two"):  # their identities end with the restore anyway
        local.helm("uninstall", worker, "-n", WORKERS, "--wait", "--timeout", "90s")
        kubectl("-n", WORKERS, "delete", "pvc", "-l", "app.kubernetes.io/instance=" + worker, "--ignore-not-found")
        kubectl("-n", WORKERS, "delete", "pvc", f"identity-agent-{worker}-0", f"staging-agent-{worker}-0", "--ignore-not-found")
    kubectl("-n", CONTROL, "delete", "job", job)
    local.helm("uninstall", "tensorramp", "-n", CONTROL, "--wait", "--timeout", "120s")
    kubectl("-n", CONTROL, "delete", "pvc", "postgres", "checkpoints", "--timeout=60s")
    lost = time.monotonic()
    local.install()
    installed = time.monotonic()
    site = Site.bare()
    expect(checks, "really_empty", site.one("SELECT count(*) AS n FROM training_jobs")["n"] == 0 and files() == 0)
    replicas = lambda: {n: kubectl("-n", ns, "get", "deployment", n, "-o", "jsonpath={.spec.replicas}").stdout for ns, names in local.SERVICES for n in names}
    fenced = lambda: set(replicas().values()) == {"0"} and site.one("SELECT count(*) AS n FROM training_jobs")["n"] == 0

    def refused_restore(which):
        try:
            return "accepted: " + local.restore(which)
        except SystemExit as error:
            return str(error)
    # 1. Somebody who can write to the backup volume, but does not have the key.
    made = {"20200101T000000Z": "echo 0 >{0}/jobs; (cd {0} && sha256sum database.dump store.tar jobs >SHA256SUMS)",  # other content, hashes made to fit
            "20200102T000000Z": "true",                                                                             # genuine content under another name
            "20200103T000000Z": "printf x >>{0}/store.tar",                                                         # changed file, hashes left
            "20200104T000000Z": "rm {0}/SIGNATURE"}
    answers = {}
    for fake, change in made.items():
        on_volume(f"cp -a {name} {fake}; " + change.replace("{0}", fake))
        answers[fake] = refused_restore(fake)
        answers[fake] = answers[fake][-160:] if fenced() and not files_on_store(on_volume) else "NOT FENCED " + answers[fake]
        on_volume(f"rm -rf {fake}")
    expect(checks, "substituted_backups_refused", all("proof" in a or "not made with the key" in a or "FAILED" in a for a in answers.values()) and not any(a.startswith(("accepted", "NOT FENCED")) for a in answers.values()), answers)
    # Backups as they were made and signed before 2026-12-31, by this very platform: one lacks a file which is no checkpoint, the others hold a
    # spoiled archive of a comparison. On 2026-12-31 the second kind also carried a list, without a hash for these archives.
    old, answers = "20200105T000000Z", {}
    swap = lambda which: f"mkdir -p x/store; echo {spoiled[which]} | base64 -d >x/store/{which}; tar --delete -f store.tar store/{which}; tar -C x -rf store.tar store/{which}; rm -r x"
    for what, change in {"report.json": "tar --delete -f store.tar store/report.json; rm files", **{which: swap(which) + "; rm files" for which in pair.NAMES},
                         "paired.zip, listed": swap("paired.zip") + "; sed -i 's/^[0-9a-f]*\\(  .*zip\\)$/" + "-" * 64 + "\\1/' files"}.items():
        on_volume(f"cp -a {name} {old}; cd {old}; {change}; sha256sum $(ls | grep -v -e SHA256SUMS -e SIGNATURE) >SHA256SUMS")
        signature = hmac.new((PRIVATE / "backup-key").read_text().encode(), f"tensorramp-backup-1\n{old}\n{on_volume(f'cat {old}/SHA256SUMS').stdout}".encode(), hashlib.sha256).hexdigest()
        on_volume(f"echo {signature} >{old}/SIGNATURE")
        said = refused_restore(old)
        answers[what] = {"refused": what.split(",")[0] + ": FAILED" in said and "missing or differs from the database" in said, "closed": fenced() and not files_on_store(on_volume), "said": said[-200:]}
        on_volume(f"rm -rf {old}")
    expect(checks, "older_incomplete_or_spoiled_backups_refused", all(a["refused"] and a["closed"] for a in answers.values()), {**answers, "replicas": replicas()})
    # 2. A genuine restore is killed while it is inside its transaction: a lock holds it there.
    holder = subprocess.Popen(["kubectl", "--context", local.CONTEXT, "-n", CONTROL, "exec", "postgres-0", "--", "psql", "-U", "tensorramp", "-d", "tensorramp", "-c",
                               "BEGIN; LOCK TABLE training_jobs IN ACCESS SHARE MODE; SELECT pg_sleep(120)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=local.ENV)
    said_first = []
    thread = threading.Thread(target=lambda: said_first.append(refused_restore(name)))
    thread.start()
    try:
        site.wait(lambda: site.one("SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND application_name = 'psql'")["n"], "the restore inside its transaction", 90)
        kubectl("-n", CONTROL, "delete", "pod", "-l", "job-name=restore-" + name.lower(), "--grace-period=0", "--force")
        thread.join(120)
    finally:
        site.rows("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND (query LIKE '%pg_sleep(120)%' OR wait_event_type = 'Lock')")
        holder.wait(30)
    expect(checks, "interrupted_restore_stays_closed", said_first and not said_first[0].startswith("accepted") and fenced(), {"said": said_first[0][-200:] if said_first else None, "replicas": replicas()})
    site.engine.dispose()
    site.stack.close()
    began_restore = time.monotonic()
    said = local.restore(name)
    done = time.monotonic()
    site = Site.bare()
    after = {**state(), "files": files(), "sha256_of_all_files": hashes()}
    expect(checks, "everything_is_back", after == before, {"said": said, "different": [k for k in before if after[k] != before[k]], "jobs": after["jobs"], "checkpoints": after["checkpoints"], "files": after["files"],
                                                           "seconds": {"install": round(installed - lost, 1), "restore": round(done - began_restore, 1)}})
    open_ = site.one("SELECT (SELECT count(*) FROM console_sessions WHERE ended_at IS NULL) + (SELECT count(*) FROM worker_credentials WHERE revoked_at IS NULL) AS n")["n"]
    expect(checks, "nobody_is_still_signed_in", open_ == 0)
    try:
        refused = local.restore(name)
    except SystemExit as error:
        refused = "NOTHING CHANGED" in str(error) and "already holds jobs" in str(error)
    expect(checks, "never_over_existing_data", refused is True)
    site.reconnect()
    for worker, node in (("one", "control"), ("two", "second")):
        local.worker(worker, NODES[node])
    site = Site()
    job = site.submit(cpu_manifest(4), "one")
    site.finished(job)
    expect(checks, "works_again", site.job(job)["state"] == "succeeded")


def timings(checks):
    """Eight short jobs, four per node, without pauses. Database clock; the agent asks for work twice a second."""
    import statistics
    site, manifest = Site(), cpu_manifest(8)
    jobs = [site.submit(manifest, worker) for _ in range(4) for worker in ("one", "two")]
    for job in jobs:
        site.finished(job)
    found = {}
    for job in jobs:
        when = {e["kind"]: e["occurred_at"] for e in site.rows("SELECT kind, occurred_at FROM scheduling_events WHERE job_id = :j ORDER BY id", j=job)}
        row = site.one("SELECT reserved_at, released_at FROM resource_reservations WHERE job_id = :j", j=job)
        result = site.one("SELECT created_at FROM managed_results WHERE job_id = :j", j=job)["created_at"]
        dispatch = site.one("SELECT acknowledged_at FROM dispatches WHERE job_id = :j", j=job)["acknowledged_at"]
        for name, start, end in (("reserved_to_dispatched", row["reserved_at"], dispatch), ("pod_created_to_workload_ready", when["container_created"], when["worker_ready"]),
                                 ("ready_to_result", when["worker_ready"], result), ("result_to_capacity_free", result, row["released_at"])):
            found.setdefault(name, []).append((end - start).total_seconds())
    expect(checks, "seconds", True, {name: {"median": round(statistics.median(v), 2), "min": round(min(v), 2), "max": round(max(v), 2), "n": len(v)}
                                     for name, v in found.items()})
    restores = [r["s"] for r in site.rows("SELECT (details->>'restore_seconds')::float AS s FROM scheduling_events WHERE kind = 'worker_ready' AND (details->>'restore_step')::int > 0")]
    expect(checks, "checkpoint_restore_seconds", True, {"n": len(restores), "max": round(max(restores), 3) if restores else None})


DRILLS = {"client": client, "partition": lost_node, "reset": reset, "console": console, "alerts": alerts, "disaster": disaster, "timings": timings, "reinstall": reinstall, "bounds": bounds, "recovery": recovery, "restarts": restarts, "preemption": preemption, "lost-node": lost_node, "outside": outside,
          "backup-alerts": backup_alerts, "identities": identities, "image": image, "startup": startup, "given-up": given_up, "last-checkpoint": last_checkpoint, "transfer": transfer, "upgrade": upgrade}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in DRILLS:
        raise SystemExit(__doc__)
    name, checks, began = sys.argv[1], {}, time.monotonic()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    try:
        DRILLS[name](checks)
        complete = True
    except (SystemExit, Exception) as error:
        print(f"STOPPED {type(error).__name__}: {error}")
        complete = False
    passed = complete and all(c["passed"] for c in checks.values())
    record = {"drill": name, "finished_at": datetime.now(timezone.utc).isoformat(), "seconds": round(time.monotonic() - began, 1),
              "hardware": ("two x86-64 virtual machines with k3s" if local.K3S else "local kind cluster in Docker on one arm64 Mac") + "; CPU only; no GPU, real or simulated", "complete": complete, "passed": passed, "checks": checks}
    (EVIDENCE / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{name}.json").write_text(json.dumps(record, indent=1, default=str))
    print(f"{name}: {'passed' if passed else 'FAILED'}, {record['seconds']} s")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

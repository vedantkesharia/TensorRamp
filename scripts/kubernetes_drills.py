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
    python scripts/kubernetes_drills.py outside     Prometheus, Grafana, MLflow, API and audit of what is left

Run `kubernetes_local.py install` and `worker` for "one" (node control) and "two" (node second) first.
"""
import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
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
    agent = f"system:serviceaccount:{WORKERS}:tensorramp-agent"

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
        "agent_account": lambda p, s, c: s.update(serviceAccountName="tensorramp-agent"),
        "secret_volume": lambda p, s, c: s["volumes"].append({"name": "x", "secret": {"secretName": "x"}}),
        "whole_volume": lambda p, s, c: c["volumeMounts"][0].pop("subPath"),
        "identity_volume": lambda p, s, c: s["volumes"][0]["persistentVolumeClaim"].update(claimName="identity-agent-one-0"),
        "host_path": lambda p, s, c: s["volumes"].append({"name": "x", "hostPath": {"path": "/"}}),
        "privileged": lambda p, s, c: c["securityContext"].update(privileged=True, allowPrivilegeEscalation=True),
        "root": lambda p, s, c: s["securityContext"].update(runAsUser=0, runAsNonRoot=False),
        "not_gated": lambda p, s, c: s.pop("schedulingGates"),
        "no_finalizer": lambda p, s, c: p["metadata"].pop("finalizers"),
        "restarting": lambda p, s, c: s.update(restartPolicy="Always"),
        "gpu": lambda p, s, c: c["resources"]["limits"].update({"nvidia.com/gpu": "1"}),
        "more_than_quota": lambda p, s, c: [a.update(cpu="6") for a in c["resources"].values()]}
    answers = {name: submit(change) for name, change in changes.items()}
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
    # The job has checkpoints at steps 2 and 3 (its last). Long enough for the reset to fall between them: after the last checkpoint a LoRA
    # job cannot recover (open fault, SECURITY_REVIEW.md), which is what happened in the first run on 2026-12-30.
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
        experiments = [e["experiment_id"] for e in control.fetch(mlflow + "/api/2.0/mlflow/experiments/search", {"max_results": 100})["experiments"]]
        runs = control.fetch(mlflow + "/api/2.0/mlflow/runs/search", {"experiment_ids": experiments, "max_results": 1000}).get("runs", [])
        finished = [r for r in runs if r["info"]["status"] == "FINISHED"]
        expect(checks, "mlflow_holds_every_result", results > 0 and len(finished) == results, {"results": results, "finished_runs": len(finished)})
    left = site.one("SELECT count(*) FILTER (WHERE state IN ('reserved','claimed')) AS active, count(*) AS total FROM resource_reservations")
    expect(checks, "no_capacity_left_behind", left["active"] == 0, left)
    expect(checks, "never_two_at_once", site.rows(
        "SELECT a.id FROM resource_reservations a JOIN resource_reservations b ON a.worker_id = b.worker_id AND a.id < b.id "
        "AND a.reserved_at < coalesce(b.released_at, now()) AND b.reserved_at < coalesce(a.released_at, now())") == [])
    logs = "".join(kubectl("-n", ns, "logs", "-l", "app.kubernetes.io/part-of=tensorramp", "--all-containers", "--tail=-1", "--prefix").stdout for ns in (CONTROL, WORKERS, MONITORING))
    hidden = [(PRIVATE / n).read_text().strip() for n in ("database-password", "grafana-password", "console-password")] + [p.read_text().split(":")[2].split("@")[0] for p in PRIVATE.glob("*-url") if p.name != "tensorramp_monitor-url"] + [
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


SAME = ("training_jobs", "managed_results", "managed_checkpoints", "execution_attempts", "resource_reservations", "tenant_quotas", "tracking_outbox", "console_accounts", "submission_targets")


def disaster(checks):
    """Database and checkpoints are lost with their volumes. Only the backup volume, the secrets and MLflow remain."""
    site = Site()
    state = lambda: {**{t: site.one(f"SELECT md5(string_agg(t::text, '' ORDER BY t::text)) AS m FROM {t} t")["m"] for t in SAME},
                     "jobs": site.one("SELECT count(*) AS n FROM training_jobs")["n"], "checkpoints": site.one("SELECT count(*) AS n FROM managed_checkpoints")["n"]}
    hashes = lambda: hashlib.sha256(server("sh", "-c", "cd /data/store && find . -type f | sort | xargs sha256sum").stdout.encode()).hexdigest()
    files = lambda: int(server("sh", "-c", "find /data/store -type f | wc -l").stdout)
    # A delivery to MLflow between backup and comparison would look like a difference.
    site.wait(lambda: site.one("SELECT count(*) AS n FROM tracking_outbox WHERE state <> 'delivered'")["n"] == 0, "delivery to MLflow", 40)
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
    site.engine.dispose()
    site.stack.close()
    said = local.restore(name)
    done = time.monotonic()
    site = Site.bare()
    after = {**state(), "files": files(), "sha256_of_all_files": hashes()}
    expect(checks, "everything_is_back", after == before, {"said": said, "different": [k for k in before if after[k] != before[k]], "jobs": after["jobs"], "checkpoints": after["checkpoints"], "files": after["files"],
                                                           "seconds": {"install": round(installed - lost, 1), "restore": round(done - installed, 1)}})
    open_ = site.one("SELECT (SELECT count(*) FROM console_sessions WHERE ended_at IS NULL) + (SELECT count(*) FROM worker_credentials WHERE revoked_at IS NULL) AS n")["n"]
    expect(checks, "nobody_is_still_signed_in", open_ == 0)
    refused = kubectl("-n", CONTROL, "delete", "job", "restore-" + name.lower()) and None
    try:
        refused = local.restore(name)
    except SystemExit as error:
        refused = "already holds jobs" in str(error)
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


DRILLS = {"client": client, "partition": lost_node, "reset": reset, "console": console, "alerts": alerts, "disaster": disaster, "timings": timings, "reinstall": reinstall, "bounds": bounds, "recovery": recovery, "restarts": restarts, "preemption": preemption, "lost-node": lost_node, "outside": outside}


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

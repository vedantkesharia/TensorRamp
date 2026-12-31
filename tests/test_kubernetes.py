"""Pods as a container runtime, and the charts. Offline: the Kubernetes API here is SIMULATED and no GPU is involved.

Real pods are exercised by scripts/kubernetes_drills.py on a local cluster.
"""
import copy
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import yaml

import comparison_support
from observability_support import disposable_postgres
from tensorramp import kubernetes_runtime as k8s
from tensorramp import local_execution, remote_server, worker_agent
from tensorramp.kubernetes_runtime import FINALIZER, ClusterError, KubernetesRuntime, pod_name, training_pod

ROOT = Path(__file__).resolve().parents[1]
CHARTS = ROOT / "deploy/kubernetes"
HELM = ROOT / ".local/k8s/bin/helm"
IMAGE, NAME = "sha256:" + "b" * 64, "docker.io/library/tensorramp-cpu-worker:test"
GPU = "GPU-00000000-0000-0000-0000-00000000000a"


class FakeCluster:
    """SIMULATED API server and node: stores pods, applies the patches of the runtime, ends pods on request."""
    namespace = "workers"

    def __init__(self, uid="cluster-uid"):
        self.uid, self.pods, self.deleted, self.changes = uid, {}, [], []
        self.stops = True  # whether the node answers

    def namespace_uid(self):
        return self.uid

    def create(self, pod):
        pod = copy.deepcopy(pod)
        pod["metadata"]["uid"] = str(uuid4())
        for change in self.changes:
            change(pod)
        self.pods[pod["metadata"]["name"]] = pod
        return copy.deepcopy(pod)

    def get(self, name):
        return copy.deepcopy(self.pods.get(name))

    def patch(self, name, uid, *changes):
        pod = self.pods[name]
        assert pod["metadata"]["uid"] == uid
        for change in changes:
            if change["op"] == "remove" and change["path"] == "/spec/schedulingGates":
                del pod["spec"]["schedulingGates"]
                self.run(name)
            elif change["op"] == "remove":
                pod["metadata"]["finalizers"].remove(FINALIZER)
        if pod["metadata"].get("deletionTimestamp") and not pod["metadata"]["finalizers"]:
            del self.pods[name]

    def delete(self, name, uid):
        pod = self.pods[name]
        assert pod["metadata"]["uid"] == uid
        self.deleted.append(name)
        pod["metadata"]["deletionTimestamp"] = "now"
        if self.stops and pod["spec"].get("nodeName"):
            self.end(name, 137)

    def run(self, name, node="node-a", image=NAME.split(":")[0] + "@" + IMAGE):
        pod = self.pods[name]
        pod["spec"]["nodeName"] = node
        pod["status"] = {"containerStatuses": [{"state": {"running": {"startedAt": "now"}}, "imageID": image}]}

    def end(self, name, code, **state):
        self.pods[name]["status"] = {"containerStatuses": [{"imageID": "", "state": {"terminated": {
            "exitCode": code, "containerID": "containerd://x", **state}}}]}


@pytest.fixture
def cluster():
    return FakeCluster()


@pytest.fixture
def runtime(cluster, tmp_path):
    (tmp_path / "identity").mkdir(mode=0o700)
    (tmp_path / "volume").mkdir()
    return KubernetesRuntime(cluster, tmp_path / "identity", node="node-a", claim="staging-a", volume_root=tmp_path / "volume",
                             images={IMAGE: NAME}, cpu_millicores=1500, ram_bytes=2 * 1024**3)


@pytest.fixture
def launch(runtime):
    def create(owner=None):
        owner = owner or str(uuid4())
        staging = runtime.volume_root / "agent" / owner
        staging.mkdir(parents=True)
        return owner, staging, runtime.create(owner, "agent", staging, IMAGE, 1000, 1024**3)
    return create


def test_pod_is_inert_until_its_identity_is_recorded(cluster, runtime, launch):
    owner, staging, container_id = launch()
    pod = cluster.pods[pod_name(owner)]
    assert re.fullmatch(r"[0-9a-f]{64}", container_id) and k8s.gated(pod) and FINALIZER in pod["metadata"]["finalizers"]
    spec, container = pod["spec"], pod["spec"]["containers"][0]
    assert container["resources"]["limits"] == container["resources"]["requests"] == {"cpu": "1000m", "memory": str(1024**3)}
    assert spec["restartPolicy"] == "Never" and spec["automountServiceAccountToken"] is False
    assert container["volumeMounts"][0]["subPath"] == "agent/" + owner
    assert spec["securityContext"]["runAsUser"] == os.getuid() and container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    process = runtime.start(owner, container_id, staging, None)
    assert "schedulingGates" not in cluster.pods[pod_name(owner)]["spec"] and process.poll() is None
    # Lines travel through the pipes in both directions; the workload's end of output arrives after the pod's end.
    process.stdin.write("request\n")
    with open(staging / "worker.stdin") as inside, open(staging / "worker.stdout", "w") as output:
        assert inside.readline() == "request\n"
        print("answer", file=output)
    assert process.stdout.readline() == "answer\n"
    cluster.end(pod_name(owner), 0)
    assert process.stdout.readline() == "" and process.wait(5) == 0 and runtime.exited_cleanly(owner, container_id)
    assert runtime.remove(owner, container_id, True) == container_id and cluster.pods == {}
    assert runtime.remove(owner, container_id, False) == container_id  # repeated after a lost answer


@pytest.mark.parametrize("change", [
    lambda pod: pod["spec"].update(hostNetwork=True), lambda pod: pod["spec"].update(automountServiceAccountToken=True),
    lambda pod: pod["spec"].update(nodeName="other"), lambda pod: pod["metadata"].update(finalizers=[]),
    lambda pod: pod["spec"].pop("schedulingGates"), lambda pod: pod["spec"].update(initContainers=[{}]),
    lambda pod: pod["spec"]["containers"].append(copy.deepcopy(pod["spec"]["containers"][0])),
    lambda pod: pod["spec"]["containers"][0].update(image="other"), lambda pod: pod["spec"]["volumes"].append({"name": "x"}),
    lambda pod: pod["spec"]["containers"][0]["resources"]["limits"].update(cpu="2"),
    lambda pod: pod["spec"]["containers"][0]["securityContext"].update(privileged=True),
    lambda pod: pod["spec"]["containers"][0]["env"].append({"name": "X", "value": "1"})])
def test_a_pod_that_the_cluster_changed_is_refused(cluster, launch, change):
    cluster.changes.append(change)
    with pytest.raises(RuntimeError, match="differs"):
        launch()


def test_defaults_and_rewritten_amounts_are_accepted(cluster, launch):
    def rewrite(pod):
        pod["spec"]["dnsPolicy"] = "ClusterFirst"
        pod["spec"]["containers"][0]["terminationMessagePath"] = "/dev/termination-log"
        for values in pod["spec"]["containers"][0]["resources"].values():
            values.update(cpu="1", memory="1Gi")
    cluster.changes.append(rewrite)
    launch()
    assert [k8s.amount(text) for text in ("1500m", "2", "1Ki", "1k")] == [1500, 2000, 1024000, 1000000]


def test_missing_or_forcibly_deleted_pod_is_no_proof(cluster, runtime, launch, monkeypatch):
    monkeypatch.setattr(k8s, "STOP_SECONDS", 0.3)
    owner, staging, container_id = launch()
    runtime.start(owner, container_id, staging, None).terminate()
    name = pod_name(owner)
    cluster.stops = False
    cluster.run(name)  # still running on a node that does not answer
    with pytest.raises(RuntimeError, match="not confirmed the end"):
        runtime.remove(owner, container_id, False)
    # What a returning node writes when it has lost track of a container.
    cluster.end(name, 137, reason="ContainerStatusUnknown")
    with pytest.raises(RuntimeError, match="not confirmed the end"):
        runtime.remove(owner, container_id, False)
    cluster.end(name, 137, containerID="")
    with pytest.raises(RuntimeError, match="not confirmed the end"):
        runtime.remove(owner, container_id, False)
    record = cluster.pods.pop(name)  # someone removed the finalizer by hand
    with pytest.raises(RuntimeError, match="without proof"):
        runtime.remove(owner, container_id, False)
    cluster.pods[name] = record
    cluster.end(name, 137)
    assert runtime.remove(owner, container_id, False) == container_id


def test_unrecorded_pods_and_foreign_pods(cluster, runtime, launch):
    assert runtime.remove(str(uuid4()), None, False) is None  # nothing was created
    owner, _, container_id = launch()
    assert runtime.remove(owner, None, False) == container_id and cluster.pods == {}  # still gated, so it never ran
    owner, staging, container_id = launch()
    runtime.start(owner, container_id, staging, None)
    with pytest.raises(RuntimeError, match="not inert"):
        runtime.remove(owner, None, False)
    with pytest.raises(RuntimeError, match="ownership"):
        runtime.remove(owner, "0" * 64, False)
    with pytest.raises(RuntimeError, match="voluntarily"):
        runtime.remove(owner, container_id, True)
    assert pod_name(owner) in cluster.pods


def test_a_released_pod_that_no_node_took_is_provably_unstarted(cluster, runtime, launch, monkeypatch):
    owner, staging, container_id = launch()
    monkeypatch.setattr("tensorramp.kubernetes_runtime.ROOM_SECONDS", 0.5)
    monkeypatch.setattr(cluster, "run", lambda *_: cluster.pods[pod_name(owner)].update(
        status={"conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]}))
    with pytest.raises(RuntimeError, match="no room"):
        runtime.start(owner, container_id, staging, None)
    assert runtime.remove(owner, container_id, False) == container_id


def test_room_that_is_still_being_freed_does_not_cost_an_attempt(cluster, runtime, launch, monkeypatch):
    """The scheduler may count the pod before for a moment longer. Seen with two CPUs on 2026-12-30: "Insufficient cpu", attempt lost."""
    owner, staging, container_id = launch()
    run, looks = cluster.run, []
    monkeypatch.setattr(cluster, "run", lambda name: cluster.pods[name].update(
        status={"conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]}))
    get = cluster.get

    def later(name):
        looks.append(name)
        if len(looks) == 4:
            run(name)
        return get(name)
    monkeypatch.setattr(cluster, "get", later)
    process = runtime.start(owner, container_id, staging, None)
    assert process is not None and len(looks) >= 4
    runtime.remove(owner, container_id, False)


@pytest.mark.parametrize("where", [{"node": "node-b"}, {"image": "docker.io/library/other@sha256:" + "c" * 64}])
def test_wrong_node_or_image_gets_no_work(cluster, runtime, launch, where):
    owner, staging, container_id = launch()
    cluster.run, run = lambda name: run(name, **where), cluster.run
    with pytest.raises(RuntimeError, match="another node or with another image"):
        runtime.start(owner, container_id, staging, None)


def test_nothing_starts_or_goes_on_after_the_lease_ended(cluster, runtime, launch, monkeypatch):
    """Without a control plane the agent used to release the pod and hand it the job, although another worker might already have it."""
    owner, staging, container_id = launch()

    def over():
        raise RuntimeError("Lease ended")
    with pytest.raises(RuntimeError, match="Lease ended"):
        runtime.start(owner, container_id, staging, None, over)
    assert k8s.gated(cluster.get(pod_name(owner))), "the pod was never offered to a node"
    # It ends while the node still prepares the container.
    owner, staging, container_id = launch()
    monkeypatch.setattr(cluster, "run", lambda name: None)
    asked = []

    def soon():
        asked.append(1)
        if len(asked) > 3:
            over()
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="Lease ended"):
        runtime.start(owner, container_id, staging, None, soon)
    assert time.monotonic() - began < 5


def test_a_pod_given_up_while_it_starts_still_leaves_a_proof(cluster, runtime, launch, monkeypatch):
    """Measured on Kubernetes 1.36: a pod that is deleted before its container exists ends as ContainerStatusUnknown. That is no proof, so
    the capacity stayed held for good. The agent now lets the node start the container, which gets no job, and ends it then."""
    owner, staging, container_id = launch()
    name = pod_name(owner)

    def assigned(name):
        cluster.pods[name]["spec"]["nodeName"] = "node-a"
        cluster.pods[name]["status"] = {}
    started, delete = cluster.run, cluster.delete

    def deleted(name, uid):
        delete(name, uid)
        if not cluster.pods[name]["status"].get("containerStatuses", [{}])[0].get("state", {}).get("terminated", {}).get("containerID") or not begun:
            cluster.pods[name]["status"] = {"containerStatuses": [{"state": {"terminated": {"exitCode": 137, "reason": "ContainerStatusUnknown"}}}]}
    begun = []
    monkeypatch.setattr(cluster, "run", assigned)
    monkeypatch.setattr(cluster, "delete", deleted)
    monkeypatch.setattr(k8s, "STOP_SECONDS", 0.5)

    def over():
        if cluster.pods[name]["spec"].get("nodeName"):
            raise RuntimeError("Lease ended")
    with pytest.raises(RuntimeError, match="Lease ended"):
        runtime.start(owner, container_id, staging, None, over)
    # The node does not even know the pod yet: nothing is claimed, and nothing is destroyed that could become the proof.
    with pytest.raises(RuntimeError, match="has not confirmed"):
        runtime.remove(owner, container_id, False)
    assert not cluster.deleted

    def later():
        begun.append(1)
        started(name)
    timer = threading.Timer(0.2, later)
    timer.start()
    assert runtime.remove(owner, container_id, False) == container_id
    assert cluster.deleted == [name] and begun


def test_a_container_that_can_never_start_is_given_up_without_a_proof(cluster, runtime, launch, monkeypatch):
    owner, staging, container_id = launch()
    pod = cluster.pods[pod_name(owner)]
    del pod["spec"]["schedulingGates"]
    pod["spec"]["nodeName"] = "node-a"
    pod["status"] = {"startTime": "2026-01-01T00:00:00Z", "containerStatuses": [{"state": {"waiting": {"reason": "CreateContainerError"}}}]}
    cluster.stops = False
    monkeypatch.setattr(k8s, "STOP_SECONDS", 0.3)
    with pytest.raises(RuntimeError, match="has not confirmed"):
        runtime.remove(owner, container_id, False)
    assert cluster.deleted == [pod_name(owner)]


def test_an_ended_lease_is_known_without_the_control_plane():
    lease = worker_agent.Lease(None, "d", {}, 3, time.monotonic())
    lease.require()
    lease.deadline = time.monotonic() - 0.1
    with pytest.raises(worker_agent.Unreachable):
        lease.require()


@pytest.mark.parametrize("seen, accepted", [(IMAGE, True), ("sha256:" + "c" * 64, False), (None, False)])
def test_a_name_that_means_another_image_on_the_node_creates_no_pod(cluster, runtime, launch, seen, accepted):
    runtime.pod = "agent-one-0"
    statuses = [{"name": "training-image", "imageID": "docker.io/library/x@" + seen}] if seen else []
    cluster.pods["agent-one-0"] = {"metadata": {"uid": "u"}, "spec": {}, "status": {"initContainerStatuses": statuses}}
    if accepted:
        launch()
    else:
        with pytest.raises(RuntimeError, match="another image"):
            launch()
    assert len(cluster.pods) == 1 + accepted


@pytest.mark.parametrize("state, repeated", [("40P01", True), ("40001", True), ("23514", False)])
def test_a_short_database_fault_does_not_cost_the_attempt(state, repeated):
    from sqlalchemy.exc import DBAPIError
    calls = []

    def renew():
        calls.append(1)
        if len(calls) == 1:
            raise DBAPIError("x", {}, type("Fault", (Exception,), {"sqlstate": state})())
        return "done"
    if repeated:
        assert local_execution.LocalWorker._repeated(renew) == "done" and len(calls) == 2
    else:  # a refusal by a guard is final
        with pytest.raises(DBAPIError):
            local_execution.LocalWorker._repeated(renew)
        assert len(calls) == 1


def test_pipes_replaced_by_links_are_refused(runtime, launch, tmp_path):
    owner, staging, container_id = launch()
    (staging / "worker.stdout").unlink()
    (staging / "worker.stdout").symlink_to(tmp_path / "identity" / "runtime")
    with pytest.raises(OSError):
        runtime.start(owner, container_id, staging, None)
    (staging / "worker.stdout").unlink()
    (staging / "worker.stdout").write_text("")
    with pytest.raises(RuntimeError, match="named pipe"):
        runtime.start(owner, container_id, staging, None)


def test_identity_is_bound_to_namespace_and_node(cluster, runtime, tmp_path):
    options = dict(claim="c", volume_root=tmp_path, images={IMAGE: NAME}, cpu_millicores=1, ram_bytes=1)
    KubernetesRuntime(cluster, tmp_path / "identity", node="node-a", **options)
    for changed, node in ((FakeCluster("recreated"), "node-a"), (cluster, "node-b")):
        with pytest.raises(RuntimeError, match="another namespace or node"):
            KubernetesRuntime(changed, tmp_path / "identity", node=node, **options)
    with pytest.raises(ValueError):
        runtime.approve_image("sha256:" + "c" * 64)
    assert int(runtime.info()["NCPU"] * 1000) == 1500


def test_api_errors_are_unknown_never_gone(cluster, runtime, launch, monkeypatch):
    owner, staging, container_id = launch()
    process = runtime.start(owner, container_id, staging, None)

    def broken(*_):
        raise ClusterError(500)
    monkeypatch.setattr(cluster, "get", broken)
    assert process.poll() is None
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(0.1)
    process.terminate()
    with pytest.raises(ClusterError):
        runtime.remove(owner, container_id, False)


def test_gpu_pods_can_be_described_but_not_created(runtime, tmp_path):
    pod = training_pod("o", "a", NAME, "gpu-node", "c", "s", 1000, 1024, uid=1, gid=1, gpu_uuid=GPU)
    assert pod["spec"]["containers"][0]["resources"]["limits"]["nvidia.com/gpu"] == "1" and pod["spec"]["runtimeClassName"] == "nvidia"
    assert "NVIDIA_VISIBLE_DEVICES" not in json.dumps(pod)
    with pytest.raises(ValueError):
        training_pod("o", "a", NAME, "n", "c", "s", 1, 1, uid=1, gid=1, gpu_uuid="0")
    with pytest.raises(RuntimeError, match="disabled"):
        runtime.create("o", "a", tmp_path, IMAGE, 1000, 1024, gpu_uuid=GPU)
    assert not runtime.has_nvidia_runtime()
    base = ["run", "--identity", "x", "--server", "https://x", "--staging", "x", "--runtime", "kubernetes", "--node", "n", "--volume-claim", "c",
            "--volume-root", "/", "--image-id", IMAGE, "--image-reference", NAME, "--capacity-cpu-millicores", "1", "--capacity-ram-bytes", "1"]
    for extra in (["--enable-physical-gpu", "--gpu-image-id", IMAGE], ["--image-id", IMAGE]):
        with pytest.raises(SystemExit):
            worker_agent.main(base + extra)


def test_heartbeats_that_waited_in_the_queue_keep_a_workload_alive(tmp_path):
    """The loop may be blocked by a lost control plane for longer than the workload may be silent."""
    script = "import time\nfor _ in range(80): print('{\"type\":\"heartbeat\"}', flush=True); time.sleep(.1)\nprint('end', flush=True)"
    process = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    renewals = []

    class Worker(local_execution.LocalWorker):
        def _renew(self):
            renewals.append(time.monotonic())
            if len(renewals) == 1:
                time.sleep(5.5)

        def _abort(self, error):
            pass
    worker = Worker(None, process, (tmp_path / "err").open("w"), tmp_path, tmp_path, "j", "w", 1, None, "cpu", None, 0, 30, 0.1, None,
                    SimpleNamespace(cleanup=lambda: None))
    with pytest.raises(ValueError):  # the invalid last line, not a timeout
        worker.run()
    assert len(renewals) == 80


@pytest.mark.parametrize("lease_seconds, starts", [(30, True), (4, False)])
def test_a_slow_start_is_limited_by_the_lease_not_by_the_heartbeat(tmp_path, lease_seconds, starts):
    """Loading PyTorch took more than 5 s on a busy machine, and a healthy worker was ended."""
    script = "import time; time.sleep(6); print('end', flush=True)"
    process = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    worker = local_execution.LocalWorker(None, process, (tmp_path / "err").open("w"), tmp_path, tmp_path, "j", "w", 1, None, "cpu", None, 0,
                                         lease_seconds, 0.1, None, SimpleNamespace(cleanup=lambda: None))
    worker._abort = lambda error: None
    with pytest.raises(ValueError if starts else RuntimeError, match=None if starts else "timed out"):
        worker.run()


def test_metrics_listener_stays_private_and_answers_probes():
    import urllib.error
    import urllib.request
    from sqlalchemy import create_engine
    for address in ("0.0.0.0", "8.8.8.8"):
        with pytest.raises(ValueError):
            remote_server.main(["--pki", "x", "--store", "x", "--private-network", "--metrics-host", address])
    with pytest.raises(ValueError):
        remote_server.main(["--pki", "x", "--store", "x", "--metrics-host", "10.0.0.1"])
    server = remote_server.metrics_server(create_engine("postgresql+psycopg://x@127.0.0.1:1/x"), 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert urllib.request.urlopen(base + "/healthz").status == 200  # a lost database is no reason to restart
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(base + "/ready")
        assert refused.value.code == 503
    finally:
        server.shutdown()
        server.server_close()


# Charts ---------------------------------------------------------------------------------------------------------------

needs_helm = pytest.mark.skipif(not HELM.exists(), reason="project-local helm is not installed (docs/KUBERNETES_RUNBOOK.md)")


def render(chart, *options, ok=True):
    done = subprocess.run([str(HELM), "template", "one", str(CHARTS / chart), *options], capture_output=True, text=True, timeout=60)
    if not ok:
        assert done.returncode, "expected a refusal"
        return done.stderr
    assert not done.returncode, done.stderr[-2000:]
    return [item for item in yaml.safe_load_all(done.stdout) if item]


API = ("--set", "workers.apiServer.cidrs={10.0.0.1/32}")
CONSOLE = ("--set", "console.enabled=true,console.name=console.internal")
WORKER = ("--set", f"node=n,training.imageId={IMAGE}")


def templates(items):
    return {i["metadata"]["name"]: (i["spec"]["jobTemplate"]["spec"] if i["kind"] == "CronJob" else i["spec"])["template"]["spec"]
            for i in items if i["kind"] in ("Deployment", "StatefulSet", "CronJob")}


@needs_helm
def test_every_container_is_restricted_bounded_and_probed():
    usual = {"postgres", "api", "worker-server", "mlflow", "exporter", "prometheus", "grafana", "alerts", "backup"}
    assert set(templates(render("tensorramp", *API))) == usual
    pods = {**templates(render("tensorramp", *API, *CONSOLE)), **templates(render("tensorramp-worker", *WORKER))}
    assert set(pods) == usual | {"console", "agent-one"}
    for name, pod in pods.items():
        assert pod["securityContext"]["runAsNonRoot"] and pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
        assert pod["automountServiceAccountToken"] is (name == "agent-one") and pod["serviceAccountName"] != "default"
        assert not any(pod.get(key) for key in ("hostNetwork", "hostPID", "hostIPC")) and "hostPath" not in json.dumps(pod)
        assert pod["terminationGracePeriodSeconds"]
        for container in pod["containers"] + pod.get("initContainers", []):
            assert container["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
            assert set(container["resources"]["limits"]) == {"cpu", "memory"} == set(container["resources"]["requests"])
        for container in pod["containers"]:
            if container["name"] not in ("publisher", "backup"):  # a loop without a port, and a job that ends
                assert {"startupProbe", "readinessProbe", "livenessProbe"} <= set(container), container["name"]
    server = pods["worker-server"]["containers"][0]
    assert server["livenessProbe"]["httpGet"]["path"] == "/healthz" and server["readinessProbe"]["httpGet"]["path"] == "/ready"


@needs_helm
def test_secrets_are_only_named_and_the_authority_key_has_one_reader():
    items = render("tensorramp", *API, *CONSOLE) + render("tensorramp-worker", *WORKER)
    assert not [i for i in items if i["kind"] == "Secret"]
    readers = {name for name, pod in templates(items).items() if "tensorramp-ca-key" in json.dumps(pod)}
    assert readers == {"worker-server"}
    assert "tensorramp-database" not in json.dumps(templates(items)["agent-one"])
    # The owner of the tables serves only the steps that change schema, roles or the registered store. Every service has a limited role.
    accounts = {}
    for name, pod in templates(items).items():
        for container in pod.get("initContainers", []) + pod["containers"]:
            for entry in container.get("env") or []:
                if entry["name"] == "TENSORRAMP_DATABASE_URL":
                    source = entry["valueFrom"]["secretKeyRef"]
                    accounts[name, container["name"]] = source["key"] if source["name"] == "tensorramp-database-roles" else "owner " + source["key"]
    assert accounts == {("worker-server", "migrate"): "owner url", ("worker-server", "roles"): "owner url", ("worker-server", "store"): "owner url",
                        ("worker-server", "worker-server"): "scheduler-url", ("api", "wait-for-schema"): "scheduler-url", ("api", "api"): "scheduler-url",
                        ("mlflow", "wait-for-schema"): "tracking-url", ("mlflow", "publisher"): "tracking-url",
                        ("console", "wait-for-schema"): "console_read-url"}
    api = {entry["name"]: entry["valueFrom"]["secretKeyRef"] for entry in templates(items)["console"]["containers"][0]["env"]}
    assert api == {f"TENSORRAMP_CONSOLE_{name.upper()}_DATABASE_URL": {"name": "tensorramp-database-roles", "key": f"console_{name}-url"} for name in ("read", "auth", "changes")}
    assert {name for name, pod in templates(items).items() if '"key": "password"' in json.dumps(pod)} == {"postgres", "backup"}
    mounts = {c["name"] for c in templates(items)["worker-server"]["containers"] + templates(items)["worker-server"]["initContainers"]
              if any(m["name"] == "authority" for m in c.get("volumeMounts", []))}
    assert mounts == {"keys"}


@needs_helm
def test_every_volume_is_bound_from_the_start_and_backups_have_one_reader():
    """A claim that only a nightly job uses stays pending until the first night, and `helm upgrade --wait` fails."""
    items = render("tensorramp", *API, *CONSOLE)
    lasting = [i["spec"]["template"]["spec"] for i in items if i["kind"] in ("Deployment", "StatefulSet")]
    used = {v["persistentVolumeClaim"]["claimName"] for pod in lasting for v in pod.get("volumes", []) if "persistentVolumeClaim" in v}
    assert used >= {i["metadata"]["name"] for i in items if i["kind"] == "PersistentVolumeClaim"}
    assert not [m for pod in lasting for c in pod["containers"] + pod.get("initContainers", []) for m in c.get("volumeMounts", []) if m["name"] == "backups"]


@needs_helm
def test_network_starts_closed_and_agents_have_few_rights():
    items = render("tensorramp", *API)
    policies = [i for i in items if i["kind"] == "NetworkPolicy"]
    closed = {p["metadata"]["namespace"] for p in policies if p["spec"]["podSelector"] == {} and set(p["spec"]["policyTypes"]) == {"Ingress", "Egress"}
              and "ingress" not in p["spec"] and "egress" not in p["spec"]}
    assert closed == {"tensorramp-control", "tensorramp-workers", "tensorramp-monitoring"}
    named = {p["metadata"]["name"]: p["spec"] for p in policies}
    assert "ingress" not in named["api"] and "ingress" not in named["mlflow"] and "ingress" not in named["grafana"] and "ingress" not in named["agent"]
    assert not any("training" in json.dumps(p["spec"]["podSelector"]) for p in policies)
    role, = [i for i in items if i["kind"] == "Role"]
    assert role["rules"] == [{"apiGroups": [""], "resources": ["pods"], "verbs": ["create", "get", "patch", "delete"]},
                             {"apiGroups": [""], "resources": ["namespaces"], "resourceNames": ["tensorramp-workers"], "verbs": ["get"]}]
    assert not [i for i in items if i["kind"] in ("ClusterRole", "ClusterRoleBinding", "Ingress")]
    assert all(i["spec"].get("type", "ClusterIP") == "ClusterIP" for i in items if i["kind"] == "Service")
    assert "cidrs is required" in render("tensorramp", ok=False)
    without = {p["metadata"]["name"]: p for p in render("tensorramp", *API, "--set", "workerServer.enrollment=false") if p["kind"] == "NetworkPolicy"}
    assert "9444" not in json.dumps(without)


@needs_helm
def test_gpu_stays_off_unless_every_switch_is_turned():
    items = render("tensorramp", *API)
    quota, = [i for i in items if i["kind"] == "ResourceQuota"]
    assert quota["spec"]["hard"]["requests.nvidia.com/gpu"] == "0"
    text = json.dumps(items + render("tensorramp-worker", *WORKER))
    assert "enable-physical-gpu" not in text and "GPUs are disabled" in text and "runtimeClassName" not in text
    profile = ("-f", str(CHARTS / "tensorramp-worker/values-gpu.yaml"))
    assert "gpu.imageId is required" in render("tensorramp-worker", *WORKER, *profile, ok=False)
    pod = templates(render("tensorramp-worker", *WORKER, *profile, "--set", f"gpu.imageId={IMAGE}"))["agent-one"]
    assert pod["nodeSelector"]["nvidia.com/gpu.count"] == "1" and pod["runtimeClassName"] == "nvidia"
    assert "nvidia.com/gpu" not in pod["containers"][0]["resources"]["limits"]  # the agent watches; only training pods hold a device
    arguments = pod["containers"][0]["args"]
    assert "--enable-physical-gpu" in arguments and "--runtime=kubernetes" in arguments  # which the agent refuses


@needs_helm
def test_rendering_is_reproducible_and_data_outlives_the_release():
    first, second = render("tensorramp", *API), render("tensorramp", *API)
    assert first == second
    claims = [i for i in first if i["kind"] == "PersistentVolumeClaim"]
    assert len(claims) == 7 and all(c["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep" for c in claims)
    # Running agents keep their account, limits and closed network when the control plane is uninstalled.
    workers = [i for i in first if i["metadata"].get("namespace") == "tensorramp-workers" or i["kind"].startswith("ValidatingAdmission") or i["kind"] == "PriorityClass"]
    assert len(workers) == 10 and all(i["metadata"]["annotations"] == {"helm.sh/resource-policy": "keep"} for i in workers)
    files = {i["metadata"]["name"]: i["data"] for i in first if i["kind"] == "ConfigMap"}
    assert files["prometheus"]["rules.yml"].strip() == (ROOT / "observability/prometheus/rules.yml").read_text().strip()
    for path in (ROOT / "observability/grafana/dashboards").glob("*.json"):
        assert json.loads(files["grafana-dashboards"][path.name]) == json.loads(path.read_text())
    agent, = [i for i in render("tensorramp-worker", *WORKER) if i["kind"] == "StatefulSet"]
    # A node without the training image must not get as far as accepting work.
    pod = agent["spec"]["template"]["spec"]
    assert "--image-reference=" + pod["initContainers"][0]["image"] in pod["containers"][0]["args"]
    assert agent["spec"]["replicas"] == 1 and agent["spec"]["persistentVolumeClaimRetentionPolicy"] == {"whenDeleted": "Retain", "whenScaled": "Retain"}


@needs_helm
def test_console_is_off_and_when_on_only_its_https_port_can_be_opened():
    assert "console" not in {i["metadata"]["name"] for i in render("tensorramp", *API) if i["kind"] in ("Service", "Deployment")}
    assert "console.name is required" in render("tensorramp", *API, "--set", "console.enabled=true", ok=False)
    closed, opened = (render("tensorramp", *API, *CONSOLE, *more) for more in ((), ("--set", "console.allowedCidrs={10.1.0.0/16}")))
    rule = lambda items: next(i["spec"] for i in items if i["kind"] == "NetworkPolicy" and i["metadata"]["name"] == "console")  # noqa: E731
    assert "ingress" not in rule(closed) and rule(opened)["ingress"] == [{"from": [{"ipBlock": {"cidr": "10.1.0.0/16"}}], "ports": [{"port": 3443}]}]
    for items, address in ((closed, "--address=127.0.0.1"), (opened, "--address=$(POD_ADDRESS)")):
        api, web, edge = templates(items)["console"]["containers"]
        # The API and the web server never leave the pod; the origin is the address people type.
        assert "--host" not in json.dumps(api) and "--origin" in api["command"] and "https://console.internal:3443" in api["command"]
        assert web["command"][web["command"].index("--hostname") + 1] == "127.0.0.1" and "ports" not in api and "ports" not in web
        assert address in edge["args"] and ("--private-network" in edge["args"]) == (items is opened)
    plain = templates(render("tensorramp", *API, *CONSOLE, "--set", "console.port=443"))["console"]["containers"][0]["command"]
    assert "https://console.internal" in plain


@needs_helm
def test_alerts_have_a_receiver_and_mail_opens_one_way_out():
    items = render("tensorramp", *API)
    config = yaml.safe_load(next(i for i in items if i["kind"] == "ConfigMap" and i["metadata"]["name"] == "prometheus")["data"]["prometheus.yml"])
    assert config["alerting"]["alertmanagers"][0]["static_configs"] == [{"targets": ["alerts:9095"]}]
    named = {i["metadata"]["name"]: i["spec"] for i in items if i["kind"] == "NetworkPolicy"}
    assert "9095" in json.dumps(named["prometheus"]["egress"]) and "9095" in json.dumps(named["alerts"]["ingress"]) and "ipBlock" not in json.dumps(named["alerts"])
    assert "alerts" in json.dumps(named["prometheus"]["ingress"])  # it asks whether metrics are missing
    assert "--mail" not in json.dumps(templates(items)["alerts"])
    assert "serverCidrs is required" in render("tensorramp", *API, "--set", "alerts.mail.enabled=true", ok=False)
    items = render("tensorramp", *API, "--set", "alerts.mail.enabled=true,alerts.mail.serverCidrs={192.0.2.7/32}")
    named = {i["metadata"]["name"]: i["spec"] for i in items if i["kind"] == "NetworkPolicy"}
    assert named["alerts"]["egress"][-1] == {"to": [{"ipBlock": {"cidr": "192.0.2.7/32"}}], "ports": [{"port": 587}]}
    assert "--mail=/mail/mail.json" in templates(items)["alerts"]["containers"][0]["args"]


@needs_helm
def test_the_nightly_backup_reads_the_store_and_runs_where_it_is():
    items = render("tensorramp", *API)
    job = next(i for i in items if i["kind"] == "CronJob")["spec"]
    pod = job["jobTemplate"]["spec"]["template"]["spec"]
    assert job["concurrencyPolicy"] == "Forbid" and pod["restartPolicy"] == "Never"
    assert {"name": "checkpoints", "mountPath": "/data", "readOnly": True} in pod["containers"][0]["volumeMounts"]
    assert "worker-server" in json.dumps(pod["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"])
    script = next(i for i in items if i["kind"] == "ConfigMap" and i["metadata"]["name"] == "backup")["data"]["backup.sh"]
    assert script.strip() == (CHARTS / "tensorramp/files/backup.sh").read_text().strip()
    assert not [i for i in render("tensorramp", *API, "--set", "backup.enabled=false") if i["metadata"]["name"] in ("backup", "backups") and i["kind"] in ("CronJob", "PersistentVolumeClaim")]


def test_store_registration_is_part_of_both_deployments():
    """Without it the first checkpoint of a new deployment is refused."""
    assert 'register-store --store "$BASE/store"' in (ROOT / "deploy/aws/control-plane.sh").read_text()
    assert "register-store, --store, /data/store" in (CHARTS / "tensorramp/templates/control-plane.yaml").read_text()


CLUSTER = r"""
set -eu
mkdir -p /tmp/db /data/store /backups /key /tmp/bin; head -c 32 /dev/urandom | sha256sum | cut -c1-64 >/key/key
chown -R postgres /tmp/db /data /backups /key; chmod 711 /tmp/bin
run() { gosu postgres "$@"; }
fail() { echo "FAILED: $1"; exit 1; }
run initdb -D /tmp/db -A trust >/dev/null; run pg_ctl -D /tmp/db -o "-c listen_addresses=" -l /tmp/db.log -w start >/dev/null
export PGUSER=postgres PGDATABASE=postgres KEEP=2
one() { psql -qAtc "$1"; }
schema() { one "
  CREATE TABLE training_jobs (id int); CREATE TABLE managed_checkpoints (uri text, artifact_manifest json);
  CREATE TABLE artifacts (uri text, sha256 text); CREATE TABLE inference_benchmarks (archive_uri text, archive_sha256 text);
  CREATE TABLE experiment_comparisons (bundle_uri text, bundle_sha256 text NOT NULL); CREATE TABLE experiment_comparison_pairs (bundle_uri text, bundle_sha256 text NOT NULL);
  CREATE TABLE snapshot_stores (root text, device bigint, inode bigint); CREATE TABLE console_sessions (ended_at timestamptz, end_reason text);
  CREATE TABLE worker_certificates (revoked_at timestamptz); CREATE TABLE worker_credentials (revoked_at timestamptz); CREATE TABLE worker_identities (revoked_at timestamptz);
  CREATE TABLE console_audit_events (id serial, origin text, action text, outcome text, reason text)"; }
schema
run mkdir /data/store/checkpoint-a; run sh -c 'echo weights >/data/store/checkpoint-a/state.pt'
sum=$(sha256sum /data/store/checkpoint-a/state.pt | cut -c1-64)
one "INSERT INTO training_jobs VALUES (1), (2); INSERT INTO snapshot_stores VALUES ('/data/store', 1, 1); INSERT INTO console_sessions VALUES (NULL, NULL);
  INSERT INTO worker_certificates VALUES (NULL); INSERT INTO worker_credentials VALUES (NULL); INSERT INTO worker_identities VALUES (NULL);
  INSERT INTO managed_checkpoints VALUES ('file:///data/store/checkpoint-a', '[{\"path\": \"state.pt\", \"sha256\": \"$sum\"}]')"
backup() { run sh /backup.sh >/tmp/said 2>&1 || fail "backup: $(cat /tmp/said)"; sleep 1.1; ls /backups | grep -v ^2999 | sort | tail -n 1; }
lose() { one "DROP SCHEMA public CASCADE; CREATE SCHEMA public"; schema; rm -rf /data/store /data/.restoring; run mkdir /data/store; }
empty() { [ "$(one "SELECT (SELECT count(*) FROM training_jobs) + (SELECT count(*) FROM console_sessions) + (SELECT count(*) FROM worker_identities)")" = 0 ] || fail "$1: something became visible"; }
failed() { if run sh /backup.sh >/tmp/said 2>&1; then fail "$1: accepted"; fi; sleep 1.1; }
last() { one "SELECT action FROM console_audit_events ORDER BY id DESC LIMIT 1"; }
resign() { (cd "$1"; [ -e files ] && more=files || more=; sha256sum database.dump $more jobs store.tar >SHA256SUMS); perl -MDigest::SHA=hmac_sha256_hex -e 'local $/; open K, "<", "/key/key"; $k = <K>; print hmac_sha256_hex("tensorramp-backup-1\n$ARGV[0]\n" . <STDIN>, $k)' "${1##*/}" <"$1/SHA256SUMS" >"$1/SIGNATURE"; }
refused() { if run sh /restore.sh "$@" >/tmp/said 2>&1; then fail "accepted: $*"; fi; }
"""


def in_postgres(script, seed=None):
    """The scripts of the chart in the image they run in, against a throwaway PostgreSQL inside that container."""
    if subprocess.run(["docker", "image", "inspect", "postgres:17"], capture_output=True).returncode:
        pytest.skip("The PostgreSQL image is not here")
    files = CHARTS / "tensorramp/files"
    done = subprocess.run(["docker", "run", "--rm", "-i", "--pull=never", "--network=none", "--tmpfs", "/tmp:exec,mode=1777", "-v", f"{files}/backup.sh:/backup.sh:ro",
                           "-v", f"{files}/restore.sh:/restore.sh:ro", *(["-v", f"{seed}:/seed:ro"] if seed else []), "--entrypoint", "bash", "postgres:17", "-c", CLUSTER + script + "\necho equal"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and done.stdout.strip().endswith("equal"), done.stdout[-800:] + done.stderr[-1500:]


def test_a_cluster_backup_is_kept_until_it_is_replaced_by_a_proven_one():
    in_postgres(r"""
for round in 1 2 3; do last=$(backup); done
[ "$(ls /backups | wc -l)" = 2 ] || fail "kept: $(ls /backups)"
[ "$(one "SELECT count(*) FROM console_audit_events WHERE action = 'platform_backed_up'")" = 3 ] || fail "not recorded"
[ "$(one "SELECT reason FROM console_audit_events ORDER BY id DESC LIMIT 1")" = "backup $last" ] || fail "name"
# A failed backup changes nothing, is not shown, and is recorded.
before=$(ls /backups); printf '#!/bin/sh\nexit 1\n' >/tmp/bin/pg_dump; chmod 755 /tmp/bin/pg_dump
if PATH=/tmp/bin:$PATH run sh /backup.sh >/dev/null 2>&1; then fail "a failed dump was accepted"; fi
[ "$(ls /backups | grep -v unfinished)" = "$before" ] && [ "$(one "SELECT action FROM console_audit_events ORDER BY id DESC LIMIT 1")" = platform_backup_failed ] || fail "failure"
# Folders that only look like backups push out no real one.
for fake in 29990101T000000Z 29990102T000000Z 29990103T000000Z; do run mkdir /backups/$fake; done; sleep 1.1
good=$(backup)
[ -d "/backups/$last" ] && [ -d "/backups/$good" ] && [ -d /backups/29990101T000000Z ] || fail "a fake displaced a backup: $(ls /backups)"
rmdir /backups/2999*
# After a loss the nightly backups of the empty platform do not remove the ones that still hold the jobs.
lose; for round in 1 2 3 4; do backup >/dev/null; done
[ -d "/backups/$last" ] && [ -d "/backups/$good" ] && [ "$(ls /backups | wc -l)" = 4 ] || fail "after a loss: $(ls /backups)"
""")


@pytest.mark.parametrize("damage, said", [
    ("rm /data/store/checkpoint-a/state.pt", "missing from the backup"),
    ("rm -r /data/store/checkpoint-a", "missing from the backup"),
    ("run sh -c 'echo other >/data/store/checkpoint-a/state.pt'", "missing from the backup"),
    ("run sh -c ': >/data/store/checkpoint-a/state.pt'", "missing from the backup"),
    ("""one "INSERT INTO artifacts VALUES ('file:///data/store/checkpoint-a/report.json', '$sum')" """, "missing from the backup"),
    ("""one "INSERT INTO experiment_comparisons VALUES ('file:///data/store/bundle.zip', '$sum')" """, "missing from the backup"),
    ("""one "INSERT INTO inference_benchmarks VALUES ('file:///evidence/run.zip', '$sum')" """, "outside the store"),
    ("""one "UPDATE managed_checkpoints SET uri = 'file:///data/store/../store/checkpoint-a'" """, "outside the store"),
    ("run ln -s /etc/passwd /data/store/link", "not a file or folder"),
])
def test_an_incomplete_cluster_backup_is_never_signed_and_removes_nothing(damage, said):
    """Found by Codex: it was signed, recorded as a success, and after KEEP nights the last complete one was gone."""
    in_postgres(rf"""
older=$(backup); good=$(backup); mkdir /tmp/safe; cp -a /data/store /tmp/safe/
one "CREATE TABLE before AS SELECT * FROM managed_checkpoints"
{damage}
for night in 1 2 3 4; do
  failed "night $night"; grep -q "{said}" /tmp/said || fail "$(cat /tmp/said)"
  [ "$(last)" = platform_backup_failed ] || fail "not recorded as failed"
  [ "$(ls /backups | tr '\n' ' ')" = "$older $good " ] || fail "night $night: $(ls /backups)"
done
[ "$(one "SELECT count(*) FROM console_audit_events WHERE action = 'platform_backed_up'")" = 2 ] || fail "a failure counted as a success"
# Repaired, the next one is good again; and the last good one from before restores everything.
rm -rf /data/store; cp -a /tmp/safe/store /data/; one "TRUNCATE artifacts, experiment_comparisons, inference_benchmarks, managed_checkpoints; INSERT INTO managed_checkpoints SELECT * FROM before; DROP TABLE before"
backup >/dev/null; [ "$(last)" = platform_backed_up ] && [ ! -d /backups/$older ] && [ -d /backups/$good ] || fail "after the repair: $(ls /backups)"
lose; run sh /restore.sh $good >/tmp/said || fail "restore: $(cat /tmp/said)"
""")


def test_artifacts_inside_the_store_are_part_of_a_complete_backup():
    in_postgres(r"""
run sh -c 'echo report >/data/store/checkpoint-a/report.json'; run sh -c 'echo x >/data/store/bundle.zip'
one "INSERT INTO artifacts VALUES ('file:///data/store/checkpoint-a/report.json', '$(sha256sum /data/store/checkpoint-a/report.json | cut -c1-64)'); INSERT INTO experiment_comparisons VALUES ('file:///data/store/bundle.zip', '$(sha256sum /data/store/bundle.zip | cut -c1-64)')"
name=$(backup); lose; run sh /restore.sh $name >/tmp/said || fail "restore"
grep -q "2 jobs, 3 files" /tmp/said || fail "$(cat /tmp/said)"
""")


def test_a_kept_backup_that_was_damaged_later_does_not_count():
    in_postgres(r"""
good=$(backup); bad=$(backup); echo damage >>/backups/$bad/store.tar
new=$(backup); grep -q "damaged.*$bad" /tmp/said || fail "not noticed: $(cat /tmp/said)"
[ -d /backups/$good ] && [ -d /backups/$new ] || fail "the damaged one displaced a good one: $(ls /backups)"
newest=$(backup); [ ! -d /backups/$good ] && [ -d /backups/$new ] && [ -d /backups/$newest ] || fail "two good ones are enough: $(ls /backups)"
""")


def test_signed_backups_from_before_the_check_displace_nothing_and_go_last():
    """They may lack a file, and nobody looked. They stay until KEEP checked ones exist, and can still be restored."""
    in_postgres(r"""
for i in 1 2 3; do name=$(backup); done
for old in /backups/2*; do rm -f $old/files; resign $old; done
olds=$(ls /backups); first=$(backup)
for old in $olds; do [ -d /backups/$old ] || fail "removed too early: $old"; done
grep -q "before backups were checked" /tmp/said || fail "$(cat /tmp/said)"
second=$(backup); [ "$(ls /backups | tr '
' ' ')" = "$first $second " ] || fail "$(ls /backups)"
rm /backups/$second/files; resign /backups/$second; chown -R postgres /backups; lose
run sh /restore.sh $second >/tmp/said || fail "an older format: $(cat /tmp/said)"
""")


@pytest.mark.parametrize("override", ["", "unproven"])
@pytest.mark.parametrize("damage, said", [
    ("rm checkpoint-a/report.json", "missing or differs from the database"),
    ("echo other >checkpoint-a/report.json", "missing or differs from the database"),
    ("rm run.zip", "missing or differs from the database"),
    ("rm bundle.zip", "missing or differs from the database"),
    ("rm pair.zip", "missing or differs from the database"),
    ("rm checkpoint-a/state.pt", "missing or differs from the database"),
    ("outside", "outside the store"),
    ("", ""),
])
def test_an_older_backup_is_restored_only_with_every_file_it_names(damage, said, override):
    """Signed backups from before 2026-12-31 were never checked, and the restore looked only at checkpoints. Found by Codex."""
    in_postgres(rf"""
cd /data/store; run sh -c 'echo report >checkpoint-a/report.json; for n in run bundle pair; do echo $n >$n.zip; done'
hash() {{ sha256sum "$1" | cut -c1-64; }}
one "INSERT INTO artifacts VALUES ('file:///data/store/checkpoint-a/report.json', '$(hash checkpoint-a/report.json)');
  INSERT INTO inference_benchmarks VALUES ('file:///data/store/run.zip', '$(hash run.zip)');
  INSERT INTO experiment_comparisons VALUES ('file:///data/store/bundle.zip', '$(hash bundle.zip)'); INSERT INTO experiment_comparison_pairs VALUES ('file:///data/store/pair.zip', '$(hash pair.zip)')"
name=$(backup); b=/backups/$name
if [ "{damage}" = outside ]; then
  one "UPDATE artifacts SET uri = 'file:///evidence/report.json'"; run sh -c "pg_dump --format=custom --file=$b/database.dump"
else
  mkdir /tmp/old; tar -C /tmp/old -xf $b/store.tar; (cd /tmp/old/store; {damage or ":"}); tar -C /tmp/old -cf $b/store.tar store
fi
rm $b/files; resign $b; chown -R postgres /backups; cd /; lose
if [ -z "{damage}" ]; then
  run sh /restore.sh $name {override} >/tmp/said || fail "a complete older backup: $(cat /tmp/said)"
  grep -q "2 jobs, 5 files" /tmp/said || fail "$(cat /tmp/said)"
else
  for try in 1 2; do refused $name {override}; grep -q "{said}" /tmp/said || fail "$(cat /tmp/said)"; empty "a restore with a missing file"; done
fi
""")


@pytest.fixture(scope="module")
def compared(tmp_path_factory):
    """The real, migrated schema with a registered pair of comparisons, and its three archives, for the container of `in_postgres`."""
    if subprocess.run(["docker", "image", "inspect", "postgres:17"], capture_output=True).returncode:
        pytest.skip("The PostgreSQL image is not here")
    from sqlalchemy import create_engine
    folder = tmp_path_factory.mktemp("compared")
    with disposable_postgres(monitoring=False) as server:
        engine = create_engine(server.url("tensorramp_test"))
        comparison_support.add_pair(engine, {name: f"file:///data/store/{name}" for name in comparison_support.NAMES})
        engine.dispose()
        for name, only in (("full", ()), ("schema", ("--schema-only",))):
            dump = subprocess.run(["docker", "exec", server.container, "pg_dump", "-U", "tensorramp", "--no-owner", "--no-privileges", *only, "tensorramp_test"], capture_output=True, check=True)
            (folder / f"{name}.sql").write_bytes(dump.stdout)
    for name in comparison_support.NAMES:
        (folder / name).write_bytes(comparison_support.archive(name))
        (folder / f"spoiled-{name}").write_bytes(comparison_support.spoiled(comparison_support.archive(name)))
    for path in (folder, *folder.iterdir()):
        path.chmod(0o755)
    return folder


REAL = r"""
export PGDATABASE=real
fresh() { run dropdb --if-exists real; run createdb real; run psql -q -v ON_ERROR_STOP=1 -o /dev/null -f "/seed/$1.sql"; }
lose() { fresh schema; rm -rf /data/store /data/.restoring; run mkdir /data/store; }
fresh full; rm -rf /data/store; run mkdir /data/store; run cp /seed/lora.zip /seed/qlora.zip /seed/paired.zip /data/store
undashed() { ! grep -q '^-' "$1/files" || fail "a file without a hash: $(cat "$1/files")"; }
# As such backups were made: `unlisted` before 2026-12-31, `dashes` on that day, when these archives were listed without a hash.
older() { cp -a /backups/$good /backups/$1; case $2 in unlisted) rm /backups/$1/files ;; dashes) sed -i "s/^.*zip$/$(printf '%064d' 0 | tr 0 -)  &/; s/^\(-*  \)[-0-9a-f]*  /\1/" /backups/$1/files ;; esac; }
swap() { rm -rf /tmp/old; mkdir /tmp/old; tar -C /tmp/old -xf $1/store.tar; cp /seed/spoiled-$2 /tmp/old/store/$2; tar -C /tmp/old -cf $1/store.tar store; }
"""


@pytest.mark.parametrize("name", comparison_support.NAMES)
def test_an_archive_of_a_comparison_must_have_its_recorded_hash_in_a_cluster(compared, name):
    """Both comparison tables record a hash, and backup and restore only looked whether the file is there. Found by Codex."""
    in_postgres(REAL + rf"""
good=$(backup); [ "$(grep -c zip$ /backups/$good/files)" = 3 ] || fail "$(cat /backups/$good/files)"
# In place, with the same name and size.
run cp /seed/spoiled-{name} /data/store/{name}
for night in 1 2; do
  failed "a spoiled archive"; grep -q "missing from the backup or differ, first: store/{name}" /tmp/said || fail "$(cat /tmp/said)"
  [ "$(last)" = platform_backup_failed ] && [ "$(ls /backups)" = "$good" ] || fail "$(last), $(ls /backups)"
done
older 20260101T000000Z unlisted; older 20260102T000000Z dashes; older 20260103T000000Z unlisted; older 20260104T000000Z dashes; older 20260105T000000Z listed
for bad in 20260101T000000Z 20260102T000000Z 20260105T000000Z; do swap /backups/$bad {name}; done
for old in /backups/20260*; do resign $old; done
chown -R postgres /backups; lose
for bad in 20260101T000000Z 20260102T000000Z 20260105T000000Z; do for how in "" unproven; do
  refused $bad $how; grep -q "missing or differs from the database" /tmp/said || fail "$(cat /tmp/said)"; empty "a spoiled archive"
done; done
# Older backups with the right archives are still good.
for old in 20260103T000000Z 20260104T000000Z $good; do
  run sh /restore.sh $old >/tmp/said || fail "$old: $(cat /tmp/said)"
  grep -q "2 jobs, 3 files" /tmp/said && cmp /seed/{name} /data/store/{name} || fail "$(cat /tmp/said)"
  lose
done
""", compared)


def test_a_backup_that_lists_archives_without_a_hash_displaces_no_checked_one(compared):
    in_postgres(REAL + r"""
good=$(backup); undashed /backups/$good
older 20991230T000000Z dashes; older 20991231T000000Z dashes; for old in /backups/2099*; do resign $old; done; chown -R postgres /backups
run sh /backup.sh >/tmp/said 2>&1 || fail "$(cat /tmp/said)"
[ -d /backups/$good ] && [ "$(grep -c "from before backups were checked" /tmp/said)" = 2 ] || fail "$(cat /tmp/said) $(ls /backups)"
""", compared)


@pytest.mark.parametrize("command, how", [("tar", "kill -9 $PPID"), ("sync", "kill -9 $PPID"), ("mv", "exit 1"), ("pg_restore", "exit 1"),
                                          ("tar", "/usr/bin/tar \"$@\"; for a in \"$@\"; do case $a in */store.tar) truncate -s 700 $a;; esac; done; exit 1")])
def test_an_interrupted_cluster_backup_leaves_the_others_and_no_success(command, how):
    in_postgres(rf"""
older=$(backup); good=$(backup)
cat >/tmp/bin/{command} <<'SH'
#!/bin/sh
{how}
SH
chmod 755 /tmp/bin/{command}
for night in 1 2 3; do
  if PATH=/tmp/bin:$PATH run sh /backup.sh >/tmp/said 2>&1; then fail "accepted"; fi; sleep 1.1
  [ "$(ls /backups | grep -v unfinished | tr '\n' ' ')" = "$older $good " ] || fail "$(ls /backups)"
  [ "$(ls /backups | grep -c unfinished)" -le 1 ] || fail "remains pile up"
done
[ "$(one "SELECT count(*) FROM console_audit_events WHERE action = 'platform_backed_up'")" = 2 ] || fail "a success was recorded"
new=$(backup); [ "$(ls /backups | tr '\n' ' ')" = "$good $new " ] || fail "after it: $(ls /backups)"
""")


def test_a_cluster_restore_is_complete_or_invisible_and_can_be_repeated():
    in_postgres(r"""
name=$(backup); lose
printf '#!/bin/sh\n[ -e /tmp/killed ] && exit 0\ntouch /tmp/killed\nfor p in /proc/[0-9]*; do [ "$(cat $p/comm 2>/dev/null)" != psql ] || kill -9 ${p#/proc/}; done\n' >/tmp/bin/sync; chmod 755 /tmp/bin/sync
# Killed after the files moved and before the database committed: the worst moment.
if PATH=/tmp/bin:$PATH run sh /restore.sh $name >/dev/null 2>&1; then fail "the kill had no effect"; fi
[ -e /tmp/killed ] && [ -f /data/store/checkpoint-a/state.pt ] || fail "not killed at the right moment"
sleep 1; empty "after the kill"
run sh /restore.sh $name >/tmp/said || fail "the repetition"
grep -q "restored $name: 2 jobs, 1 files" /tmp/said || fail "$(cat /tmp/said)"
[ "$(one "SELECT (SELECT count(*) FROM console_sessions WHERE ended_at IS NULL) + (SELECT count(*) FROM worker_certificates WHERE revoked_at IS NULL)
  + (SELECT count(*) FROM worker_credentials WHERE revoked_at IS NULL) + (SELECT count(*) FROM worker_identities WHERE revoked_at IS NULL)")" = 0 ] || fail "still signed in"
[ "$(one "SELECT inode FROM snapshot_stores")" = "$(stat -c %i /data/store)" ] && [ ! -e /data/.restoring ] || fail "store identity"
refused $name; grep -q "NOTHING CHANGED: the database already holds jobs" /tmp/said || fail "$(cat /tmp/said)"
[ "$(one "SELECT count(*) FROM training_jobs")" = 2 ] || fail "existing data"
""")


@pytest.mark.parametrize("change, said", [
    ("echo x >>$b/store.tar; resum", "was not made with the key"),  # files and list replaced together
    ("mv $b /backups/20200101T000000Z; name=20200101T000000Z", "was not made with the key"),  # an old backup under another name
    ("rm $b/SIGNATURE", "carries no proof"),
    ("echo x >>$b/database.dump", "FAILED"),
    ("tar -C /tmp/evil -cf $b/store.tar store; resign", "not a file or folder"),
    ("tar -C /data -cf $b/store.tar --transform 's,^store/checkpoint-a/state.pt,store/../../escaped,' -P store; resign", "outside the store"),
    ("run sh -c 'echo other >/data/store/checkpoint-a/state.pt'; tar -C /data -cf $b/store.tar store; resign", "missing or differs from the database"),
    ("mkdir -p /tmp/none/store; tar -C /tmp/none -cf $b/store.tar store; resign", "missing or differs from the database"),
])
def test_a_substituted_or_inconsistent_cluster_backup_is_refused(change, said):
    in_postgres(rf"""
name=$(backup); b=/backups/$name
mkdir -p /tmp/evil/store; ln -s /etc/passwd /tmp/evil/store/link
resum() {{ (cd $b; sha256sum database.dump store.tar jobs >SHA256SUMS); }}
resign() {{ resum; perl -MDigest::SHA=hmac_sha256_hex -e 'local $/; open K, "<", "/key/key"; $k = <K>; print hmac_sha256_hex("tensorramp-backup-1
$ARGV[0]
" . <STDIN>, $k)' $name <$b/SHA256SUMS >$b/SIGNATURE; }}
{change}
chown -R postgres /backups; lose
refused $name; grep -q "{said}" /tmp/said || fail "$(cat /tmp/said)"
empty "a refused backup"; [ ! -e /escaped ] && [ ! -e /data/escaped ] || fail "escaped"
""")


@needs_helm
def test_mlflow_in_the_chart_refuses_foreign_host_names():
    """Otherwise a website could reach it through the browser of somebody with an open port-forward."""
    command = next(c["command"] for c in templates(render("tensorramp", *API))["mlflow"]["containers"] if c["name"] == "mlflow")
    assert command[command.index("--gunicorn-opts") + 1] == "-c /opt/mlflow_guard.py"
    assert "COPY backend/tensorramp/mlflow_guard.py /opt/mlflow_guard.py" in (CHARTS.parents[1] / "docker/mlflow/Dockerfile").read_text()


@needs_helm
def test_a_restart_leaves_private_folders_private():
    """Without this policy Kubernetes gives the group rights to every file at each start, on all volumes that kind does not have.
    PostgreSQL and the worker agent then refuse their own folders. Found with k3s on two machines, 2026-12-30."""
    pods = {**templates(render("tensorramp", *API, *CONSOLE)), **templates(render("tensorramp-worker", *WORKER))}
    grouped = {name: pod["securityContext"] for name, pod in pods.items() if "fsGroup" in pod.get("securityContext", {})}
    assert {"postgres", "worker-server", "mlflow"} <= set(grouped) and any(name.startswith("agent") for name in grouped)
    assert all(context.get("fsGroupChangePolicy") == "OnRootMismatch" for context in grouped.values())


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh"])
@pytest.mark.parametrize("opens", [True, False])
def test_backup_and_restore_wait_until_the_network_rules_know_their_pod(script, opens, tmp_path):
    """k3s refuses a new pod's connections for a fraction of a second. On 2026-12-30 all three tries of a backup failed on that."""
    source = (ROOT / "deploy/kubernetes/tensorramp/files" / script).read_text()
    wait = source.split("# Wait for the database.")[1].split("# Reachable.")[0]
    assert not any(word in source.split("# Wait for the database.")[0].split("set -eu")[1] for word in ("psql", "pg_dump", "pg_restore"))
    (tmp_path / "pg_isready").write_text(f'#!/bin/sh\necho x >>"{tmp_path}/tries"\n[ {int(opens)} = 1 ] && [ "$(wc -l <"{tmp_path}/tries")" -ge 3 ]\n')
    (tmp_path / "sleep").write_text("#!/bin/sh\n")
    for name in ("pg_isready", "sleep"):
        (tmp_path / name).chmod(0o755)
    done = subprocess.run(["sh", "-euc", "#" + wait + "echo reachable"], capture_output=True, text=True, timeout=30, env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert (done.returncode == 0 and "reachable" in done.stdout) if opens else (done.returncode == 1 and "not reachable" in done.stderr)


@needs_helm
def test_an_agent_has_its_own_account_and_only_its_own_pods():
    items = render("tensorramp-worker", *WORKER)
    account, = [i["metadata"]["name"] for i in items if i["kind"] == "ServiceAccount"]
    pod, agent = templates(items)["agent-one"], next(i for i in items if i["kind"] == "StatefulSet")
    assert account == pod["serviceAccountName"] == agent["metadata"]["name"] == "agent-one"
    assert next(i for i in items if i["kind"] == "RoleBinding")["subjects"] == [{"kind": "ServiceAccount", "name": "agent-one", "namespace": "tensorramp-workers"}]
    assert f"--volume-claim=staging-{account}-0" in pod["containers"][0]["args"], "the rule derives the volume from the account"
    rules = {i["metadata"]["name"]: i["spec"] for i in render("tensorramp", *API) if i["kind"] == "ValidatingAdmissionPolicy"}
    assert set(rules) == {"tensorramp-agent-pods", "tensorramp-agent-own-pods"}
    for rule in rules.values():  # every account of the namespace, so an account without a volume of its own may do nothing
        assert rule["failurePolicy"] == "Fail" and "startsWith('system:serviceaccount:tensorramp-workers:')" in rule["matchConditions"][0]["expression"]
    text = json.dumps(rules)
    assert text.count("'staging-' + ") == 2 and "startsWith('staging-')" not in text
    assert not [i for i in render("tensorramp", *API) if i["kind"] == "ServiceAccount" and i["metadata"]["name"] == "tensorramp-agent"]


@needs_helm
def test_a_failed_migration_and_a_missing_database_end_the_pod():
    """It used to try for ever and say only that it waits, whatever the reason was."""
    items = render("tensorramp", *API)
    scripts = next(i["data"] for i in items if i["kind"] == "ConfigMap" and "migrate.py" in i.get("data", {}))
    environment = {**os.environ, "TENSORRAMP_DATABASE_URL": "postgresql+psycopg://somebody:secret-word@127.0.0.1:1/x", "WAIT_SECONDS": "1"}
    done = subprocess.run([sys.executable, "-c", scripts["migrate.py"]], env=environment, capture_output=True, text=True, timeout=30, cwd=ROOT)
    assert done.returncode == 1 and "cannot be reached: OperationalError" in done.stderr and "secret-word" not in done.stderr and "somebody" not in done.stderr
    migrate = next(c for c in templates(items)["worker-server"]["initContainers"] if c["name"] == "migrate")
    assert {"name": "config", "mountPath": "/config"} in migrate["volumeMounts"]
    assert "WAIT_SECONDS" in scripts["wait-for-schema.py"]

"""Training pods for the remote worker agent: the operations of worker_agent.DockerRuntime on one Kubernetes node.

TensorRamp has already decided what runs, when and with how much capacity. Kubernetes only starts and stops the one pod
that this agent orders, on this agent's node. It never retries, moves or replaces a pod.

- **Inert until recorded.** A pod is created with a scheduling gate. The gate goes only after the control plane has
  committed the pod's identity, like the container ID between `docker create` and `docker start`.
- **A missing pod proves nothing.** Every pod carries a finalizer, so its record stays until this agent has read, from the
  status that the node wrote, that the container ended. A forced deletion, a lost node or an unknown container state
  leaves the capacity quarantined.
- **No exec, attach or log access.** Agent and workload exchange lines through two named pipes on their shared volume. If
  the agent dies, the workload reads the end of its input and stops.

CPU only. training_pod() can describe a GPU pod for review and tests; create() refuses to submit one.
"""
import copy
import hashlib
import http.client
import json
import os
import platform
import re
import ssl
import stat
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import pki
from .nvidia import UUID as GPU_UUID

ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
GATE, FINALIZER = "tensorramp.org/recorded", "tensorramp.org/termination-proof"
OWNER, AGENT, COMPONENT = "tensorramp.org/owner", "tensorramp.org/agent", "app.kubernetes.io/component"
PRIORITY_CLASS, SERVICE_ACCOUNT = "tensorramp-training", "tensorramp-training"
PIPES = ("worker.stdin", "worker.stdout")
COMMAND = "exec python -m tensorramp_ml.local_worker <worker.stdin >worker.stdout 2>>worker.stderr"
SCHEDULE_SECONDS, STOP_SECONDS = 45, 20
START_SECONDS = 60  # a container that a node could not start in this time is given up, even without a proof
ROOM_SECONDS = 10  # the scheduler may still count the pod that just ended
_ID = re.compile(r"[0-9a-f]{64}")


class ClusterError(RuntimeError):
    def __init__(self, status, reason=""):
        super().__init__(f"Kubernetes API request failed ({status} {reason})")
        self.status = status


class Cluster:
    """The few API calls this agent may make, in its own namespace, with its mounted service account."""

    def __init__(self, account=ACCOUNT, address=None):
        self.account = account
        self.namespace = (account / "namespace").read_text().strip()
        self.host, self.port = address or (os.environ["KUBERNETES_SERVICE_HOST"], int(os.environ["KUBERNETES_SERVICE_PORT"]))
        self.context = ssl.create_default_context(cafile=str(account / "ca.crt"))

    def request(self, method, path, body=None, *, content="application/json"):
        connection = http.client.HTTPSConnection(self.host, self.port, timeout=10, context=self.context)
        try:
            # Read each time: the kubelet replaces the token before it expires.
            headers = {"Authorization": "Bearer " + (self.account / "token").read_text().strip(), "Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = content
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            data = json.loads(response.read(8 * 1024**2) or b"{}")
        except (http.client.HTTPException, ValueError) as error:
            raise ClusterError(0, type(error).__name__) from error
        finally:
            connection.close()
        if response.status >= 300:
            raise ClusterError(response.status, data.get("reason", ""))
        return data

    def _pods(self, name=""):
        return f"/api/v1/namespaces/{self.namespace}/pods" + (f"/{name}" if name else "")

    def namespace_uid(self):
        return self.request("GET", "/api/v1/namespaces/" + self.namespace)["metadata"]["uid"]

    def create(self, pod):
        return self.request("POST", self._pods(), pod)

    def get(self, name):
        """The pod, or None if the API holds no record of it."""
        try:
            return self.request("GET", self._pods(name))
        except ClusterError as error:
            if error.status == 404:
                return None
            raise

    def patch(self, name, uid, *changes):
        """JSON patch that applies only to exactly this pod, not to a later one with the same name."""
        return self.request("PATCH", self._pods(name), [{"op": "test", "path": "/metadata/uid", "value": uid}, *changes],
                            content="application/json-patch+json")

    def delete(self, name, uid):
        """Ask the node to stop the pod. Never with grace period 0: that would drop the record without asking the node."""
        try:
            self.request("DELETE", self._pods(name), {"kind": "DeleteOptions", "apiVersion": "v1", "gracePeriodSeconds": 1,
                                                      "preconditions": {"uid": uid}})
        except ClusterError as error:
            if error.status != 404:
                raise


def pod_name(owner):
    return "tensorramp-" + owner


def training_pod(owner, agent_id, image, node, claim, sub_path, cpu_millicores, ram_bytes, *, uid, gid, gpu_uuid=None):
    """One reservation as a pod: its exact capacity on one node, no network identity, no token, no privileges.

    With gpu_uuid it describes the future GPU form. The device plugin hands out any free GPU of the node, so this is only
    valid on a node with a single GPU, whose UUID the agent must then verify.
    """
    amounts = {"cpu": f"{cpu_millicores}m", "memory": str(ram_bytes)}
    pod = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": pod_name(owner), "finalizers": [FINALIZER],
                     "labels": {OWNER: owner, AGENT: agent_id, COMPONENT: "training"}},
        "spec": {
            "schedulingGates": [{"name": GATE}],
            "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
                {"matchFields": [{"key": "metadata.name", "operator": "In", "values": [node]}]}]}}},
            "restartPolicy": "Never", "terminationGracePeriodSeconds": 1, "priorityClassName": PRIORITY_CLASS,
            "serviceAccountName": SERVICE_ACCOUNT, "automountServiceAccountToken": False, "enableServiceLinks": False,
            "securityContext": {"runAsNonRoot": True, "runAsUser": uid, "runAsGroup": gid, "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{
                "name": "training", "image": image, "imagePullPolicy": "Never", "workingDir": "/work", "command": ["/bin/sh", "-c", COMMAND],
                "env": [{"name": "HOME", "value": "/work"}, {"name": "TMPDIR", "value": "/work"}],
                "resources": {"requests": dict(amounts), "limits": dict(amounts)},
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                "volumeMounts": [{"name": "work", "mountPath": "/work", "subPath": sub_path}, {"name": "tmp", "mountPath": "/tmp"}]}],
            "volumes": [{"name": "work", "persistentVolumeClaim": {"claimName": claim}},
                        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}}]}}
    if gpu_uuid is not None:
        if not GPU_UUID.fullmatch(gpu_uuid):
            raise ValueError("A GPU is assigned by its full UUID")
        pod["metadata"]["annotations"] = {"tensorramp.org/reserved-gpu": gpu_uuid}
        pod["spec"]["runtimeClassName"] = "nvidia"
        for amount in pod["spec"]["containers"][0]["resources"].values():
            amount["nvidia.com/gpu"] = "1"
    return pod


_UNITS = {"": 1000, "m": 1, **{unit: 1000 * 1000 ** (i + 1) for i, unit in enumerate("kMGT")},
          **{unit + "i": 1000 * 1024 ** (i + 1) for i, unit in enumerate("KMGT")}}


def amount(text):
    """A Kubernetes quantity in thousandths. The API server rewrites them: 1000m becomes 1."""
    number, unit = re.fullmatch(r"([0-9]+)([a-zA-Z]*)", text).groups()
    return int(number) * _UNITS[unit]


def _amounts(spec):
    spec = copy.deepcopy(spec)
    for container in spec["containers"]:
        container["resources"] = {kind: {name: amount(value) for name, value in values.items()}
                                  for kind, values in container["resources"].items() if kind in ("requests", "limits")}
    return spec


def _includes(actual, wanted):
    """Whether everything that was asked for is still there. Added defaults are allowed inside objects, not in lists."""
    if isinstance(wanted, dict):
        return isinstance(actual, dict) and all(_includes(actual.get(key), value) for key, value in wanted.items())
    if isinstance(wanted, list):
        return isinstance(actual, list) and len(actual) == len(wanted) and all(map(_includes, actual, wanted))
    return actual == wanted


def verify_isolation(pod, wanted):
    """Compare what the API server stored with the request: an admission webhook may have changed it."""
    spec = pod["spec"]
    if (len(spec["containers"]) != 1 or not _includes(_amounts(spec), _amounts(wanted["spec"])) or not _includes(pod["metadata"], wanted["metadata"]) or spec.get("nodeName")
            or any(spec.get(name) for name in ("initContainers", "ephemeralContainers", "hostNetwork", "hostPID", "hostIPC"))
            or any(spec["containers"][0]["securityContext"].get(name) for name in ("privileged", "runAsUser", "runAsGroup"))
            or spec["containers"][0]["securityContext"]["capabilities"].get("add") or spec["containers"][0].get("envFrom")):
        raise RuntimeError("The stored pod differs from the reservation")


def _statuses(pod):
    status = pod.get("status", {})
    return [*status.get("initContainerStatuses", ()), *status.get("containerStatuses", ()), *status.get("ephemeralContainerStatuses", ())]


def ended(pod):
    """The exit code if the node reported that the container ended, else None.

    "ContainerStatusUnknown" is what a node writes when it lost track of a container: that is not proof.
    """
    statuses = _statuses(pod)
    if len(statuses) != 1:
        return None
    state = statuses[0].get("state", {}).get("terminated")
    if not state or not state.get("containerID") or state.get("reason") == "ContainerStatusUnknown":
        return None
    return state["exitCode"]


def gated(pod):
    """Whether the pod still holds its gate: it was never offered to a node, so nothing can have started."""
    return bool(pod["spec"].get("schedulingGates")) and not pod["spec"].get("nodeName") and not _statuses(pod)


def never_ran(pod):
    """Whether no node had the pod when its deletion began. The API assigns no node to a pod that is being deleted."""
    return bool(pod["metadata"].get("deletionTimestamp")) and not pod["spec"].get("nodeName") and not _statuses(pod)


def starting(pod):
    """Whether a node has the pod but has not made its container yet.

    Deleted now, it would end as "ContainerStatusUnknown", the same as a lost container, and its capacity would be held for good. The
    container gets no job, so letting it start and then ending it is harmless, and its end is a proof.
    """
    if not pod["spec"].get("nodeName") or pod["metadata"].get("deletionTimestamp"):
        return False
    if any(state.get("containerID") for item in _statuses(pod) for state in (item, *(item.get("state") or {}).values())) or any(
            (item.get("state") or {}).get("running") for item in _statuses(pod)):
        return False
    seen = pod.get("status", {}).get("startTime")  # set by the node when it first knows the pod
    return seen is None or datetime.now(timezone.utc) - datetime.fromisoformat(seen.replace("Z", "+00:00")) < timedelta(seconds=START_SECONDS)


class PodProcess:
    """A running pod with the part of subprocess.Popen that the broker loop uses."""

    def __init__(self, runtime, owner, container_id, staging):
        self.runtime, self.owner, self.container_id = runtime, owner, container_id
        self.returncode = None
        self._closed, self._lock = threading.Event(), threading.Lock()
        # Both ends are open here first, so neither side waits for the other. All of them close with this process.
        self.stdin = os.fdopen(self._pipe(staging / PIPES[0], os.O_RDWR), "w", buffering=1)
        self.stdout = os.fdopen(self._pipe(staging / PIPES[1], os.O_RDONLY), "r")
        self._own_end = os.fdopen(self._pipe(staging / PIPES[1], os.O_WRONLY), "wb", buffering=0)
        self._watcher = threading.Thread(target=self._watch, daemon=True)

    @staticmethod
    def _pipe(path, mode):
        """Open a named pipe without waiting and without following a link."""
        fd = os.open(path, mode | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            os.close(fd)
            raise RuntimeError("Expected a named pipe")
        os.set_blocking(fd, True)
        return fd

    def _watch(self):
        # Until the container has ended, this end keeps the pipe open; closing it then gives the reader its end of file.
        while not self._closed.wait(1.0) and self.poll() is None:
            pass
        with self._lock:
            self._own_end.close()

    def watch(self):
        self._watcher.start()

    def poll(self):
        if self.returncode is None:
            try:
                pod = self.runtime.owned(self.owner, self.container_id)
                self.returncode = None if pod is None else ended(pod)
            except (RuntimeError, OSError):
                pass  # unknown is not ended
        return self.returncode

    def wait(self, timeout):
        until = time.monotonic() + timeout
        while self.poll() is None:
            if time.monotonic() >= until:
                raise subprocess.TimeoutExpired("pod", timeout)
            time.sleep(0.2)
        return self.returncode

    def terminate(self):
        try:
            self.runtime.stop(self.owner, self.container_id)
        except (RuntimeError, OSError):
            pass  # reclaim repeats it and reports what it could not prove
        finally:
            self._closed.set()

    kill = terminate


class KubernetesRuntime:
    startup_seconds = 90  # the first import of the libraries from a cold volume

    def __init__(self, cluster, directory, *, node, claim, volume_root, images, cpu_millicores, ram_bytes, pod=None):
        if 0 in (os.getuid(), os.getgid()):
            raise RuntimeError("The agent and its workloads need a non-root identity")
        self.cluster, self.node, self.claim, self.pod = cluster, node, claim, pod
        self.volume_root, self.images = Path(volume_root).resolve(), dict(images)
        self.capacity = cpu_millicores, ram_bytes
        self.proofs = pki.private_directory(directory / "terminated", create=True)
        identity, record = f"{cluster.namespace_uid()}/{node}", directory / "runtime"
        if not record.exists():
            pki.write_private(record, identity)
        self.daemon_id = pki.read_private(record).decode()
        if self.daemon_id != identity:
            raise RuntimeError("This identity belongs to another namespace or node")

    def info(self):
        """The approved share of the node, in the form of `docker info`. The node enforces it as cgroup v2 limits."""
        return {"ID": self.daemon_id, "OSType": "linux", "CgroupVersion": "2", "MemoryLimit": True, "SwapLimit": True,
                "CPUCfsQuota": True, "Architecture": platform.machine(), "NCPU": self.capacity[0] / 1000, "MemTotal": self.capacity[1]}

    def has_nvidia_runtime(self):
        return False

    def approve_image(self, image_id):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) or not self.images.get(image_id):
            raise ValueError("An immutable image ID and its name on the nodes are required")
        if self.pod:
            # The agent's own pod ran a container with this name on this node. If the name means another image there, nothing is created.
            # A name that is given to another image later is noticed in start(), before the workload gets any data.
            own = self.cluster.get(self.pod) or {}
            seen = [item.get("imageID", "") for item in own.get("status", {}).get("initContainerStatuses", ()) if item["name"] == "training-image"]
            if len(seen) != 1 or not seen[0].endswith(image_id):
                raise RuntimeError("The name of the training image means another image on this node")

    def container_id(self, pod):
        """64 hexadecimal digits that stand for exactly this pod of exactly this namespace."""
        return hashlib.sha256(f"{self.daemon_id}/{pod['metadata']['uid']}".encode()).hexdigest()

    def owned(self, owner, container_id=None):
        """The pod of this launch, or None. Raises if another pod has its place."""
        pod = self.cluster.get(pod_name(owner))
        if pod is None:
            return None
        if pod["metadata"].get("labels", {}).get(OWNER) != owner or container_id and self.container_id(pod) != container_id:
            raise RuntimeError("Pod ownership mismatch")
        return pod

    def create(self, owner, agent_id, staging, image_id, cpu_millicores, ram_bytes, gpu_uuid=None):
        if gpu_uuid is not None:
            raise RuntimeError("GPU pods are not verified and stay disabled")
        self.approve_image(image_id)
        for name in PIPES:
            os.mkfifo(staging / name, 0o600)
        wanted = training_pod(owner, agent_id, self.images[image_id], self.node, self.claim,
                              staging.resolve().relative_to(self.volume_root).as_posix(), cpu_millicores, ram_bytes,
                              uid=os.getuid(), gid=os.getgid())
        pod = self.cluster.create(wanted)
        verify_isolation(pod, wanted)
        self._image_id = image_id
        return self.container_id(pod)

    def start(self, owner, container_id, staging, stderr, authority=lambda: None):
        """Release the gate and return once the node runs the approved image. Nothing was sent to the workload yet.

        `authority` raises when the lease has ended: then the pod is not started, or is given up at once."""
        pod = self.owned(owner, container_id)
        if pod is None:
            raise RuntimeError("The pod disappeared before its start")
        process = PodProcess(self, owner, container_id, staging)
        try:
            authority()
            self.cluster.patch(pod["metadata"]["name"], pod["metadata"]["uid"], {"op": "remove", "path": "/spec/schedulingGates"})
            until = time.monotonic() + SCHEDULE_SECONDS
            room = time.monotonic() + ROOM_SECONDS
            while True:
                authority()
                pod = self.owned(owner, container_id)
                if pod is None or pod["metadata"].get("deletionTimestamp") or ended(pod) is not None:
                    raise RuntimeError("The pod ended before it was used")
                statuses, conditions = _statuses(pod), pod.get("status", {}).get("conditions") or []
                if statuses and statuses[0].get("state", {}).get("running"):
                    if pod["spec"].get("nodeName") != self.node or not statuses[0].get("imageID", "").endswith(self._image_id):
                        raise RuntimeError("The pod runs on another node or with another image")
                    process.watch()
                    return process
                if time.monotonic() >= room and any(c["type"] == "PodScheduled" and c["status"] == "False" and c.get("reason") == "Unschedulable" for c in conditions):
                    raise RuntimeError("The node has no room for an admitted reservation")
                if statuses and (statuses[0].get("state", {}).get("waiting") or {}).get("reason", "").startswith(("Err", "Create", "ImagePull", "Invalid")):
                    raise RuntimeError("The node cannot start the pod")
                if time.monotonic() >= until:
                    raise RuntimeError("The pod did not start in time")
                time.sleep(0.2)
        except BaseException:
            process._closed.set()
            for stream in (process.stdin, process.stdout, process._own_end):
                stream.close()
            raise

    def stop(self, owner, container_id=None):
        pod = self.owned(owner, container_id)
        if pod is not None and not pod["metadata"].get("deletionTimestamp"):
            self.cluster.delete(pod["metadata"]["name"], pod["metadata"]["uid"])

    def exited_cleanly(self, owner, container_id):
        pod = self.owned(owner, container_id)
        return pod is not None and ended(pod) == 0

    def remove(self, owner, container_id, voluntary):
        """Stop exactly the pod of this launch and prove that its container ended, or raise. Returns its ID, None if there was none."""
        pod = self.owned(owner, container_id)
        if pod is None:
            if container_id is None:
                return None
            # The finalizer keeps the record until this agent has the proof, so only its own note explains an absence.
            if not (self.proofs / container_id).exists():
                raise RuntimeError("The pod's record is gone without proof that its container ended")
            return container_id
        if container_id is None and not gated(pod):
            raise RuntimeError("Unrecorded pod is not inert")
        if voluntary and ended(pod) != 0:
            raise RuntimeError("Preempted pod is not confirmed voluntarily exited")
        container_id = self.container_id(pod)
        until = time.monotonic() + STOP_SECONDS
        while True:
            pod = self.owned(owner, container_id)
            if pod is None:
                raise RuntimeError("The pod's record vanished before the proof")
            if not starting(pod):
                self.stop(owner, container_id)
            if never_ran(pod) or ended(pod) is not None and pod["spec"].get("nodeName") == self.node:
                break
            if time.monotonic() >= until:
                raise RuntimeError("The node has not confirmed the end of the container")
            time.sleep(0.2)
        pki.write_private(self.proofs / container_id, "never assigned" if never_ran(pod) else "ended on node")
        try:
            finalizers = pod["metadata"].get("finalizers") or []
            if FINALIZER in finalizers:
                self.cluster.patch(pod["metadata"]["name"], pod["metadata"]["uid"],
                                   {"op": "test", "path": f"/metadata/finalizers/{finalizers.index(FINALIZER)}", "value": FINALIZER},
                                   {"op": "remove", "path": f"/metadata/finalizers/{finalizers.index(FINALIZER)}"})
        except ClusterError as error:
            if error.status != 404:
                raise
        return container_id

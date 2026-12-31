"""Remote worker agent: a separate process that executes dispatches in local containers.

It holds its own certificate, key and scoped credential, and nothing else: no database URL, no administrator access and
no authority key. The training container receives none of these; it has no network and sees only its staging directory.
The agent itself can control the local container runtime, so whoever controls the agent controls that runtime.
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from uuid import UUID, uuid4

from . import oplog, pki
from . import nvidia
from .domain import Manifest
from .local_execution import LocalWorker
from .managed_workloads import CPU_RUNTIME, GPU_RUNTIME, classify
from .physical_cpu import _checked, _command, _docker_env, _info
from .remote_dispatch import AUTHORITY, ENVIRONMENT
from .resource_contracts import HardwareInventory
from .worker_checkpoint_transfer import MAX_TRANSFER_BYTES, _checkpoint_files, _extract_archive, pack
from .worker_client import AGENT_PROTOCOL, Client, Identity, Refused, Unreachable, enroll
from .worker_runtime import (CudaContainerImage, LinuxContainerRuntime, remove_owned_container,
                             reserved_container_arguments, verify_gpu_isolation)

HEARTBEAT_SECONDS = 2
INVENTORY_SECONDS = 20
MAX_WORKLOADS = 4  # the control plane decides how many run; this only bounds a mistake
GPU_STARTUP_SECONDS = 120  # a first container start may load gigabytes of libraries from a cold disk
GPU_CLEAR_SECONDS = 10  # the driver needs a moment after a process ends
MARGIN_SECONDS = 1.0  # stop this long before the lease ends by our own clock


class DockerRuntime:
    """The one local container runtime of this agent. Its identity is fixed on first use.

    kubernetes_runtime.KubernetesRuntime offers the same operations with pods.
    """
    startup_seconds = None  # the workload runs as soon as start() returns

    def __init__(self, directory):
        if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
            raise ValueError("Unset Docker endpoint overrides")
        self.socket = _checked(_command("context", "inspect", "--format", "{{.Endpoints.docker.Host}}"))
        record = directory / "runtime"
        if not record.exists():
            pki.write_private(record, self.info()["ID"])
        self.daemon_id = pki.read_private(record).decode()

    def info(self):
        return _info(self.socket)

    def __call__(self, *args):
        return _command("--host", self.socket, *args)

    def has_nvidia_runtime(self):
        return "nvidia" in json.loads(_checked(self("info", "--format", "{{json .Runtimes}}")))

    def remove(self, owner, container_id, voluntary):
        # Absence proves nothing if this is not the runtime that created the container.
        if self.info()["ID"] != self.daemon_id:
            raise RuntimeError("Local Docker daemon identity changed")
        return remove_owned_container(self, owner, container_id, voluntary=voluntary)


    def approve_image(self, image_id):
        LinuxContainerRuntime(image_id, docker=self).validate()

    def create(self, owner, agent_id, staging, image_id, cpu_millicores, ram_bytes, gpu_uuid=None):
        """An inert container; the caller records its ID before start()."""
        container_id = _checked(self(*reserved_container_arguments(
            owner, staging, image_id, cpu_millicores, ram_bytes, labels=("org.tensorramp.agent=" + agent_id,), gpu_uuid=gpu_uuid)))
        if gpu_uuid:
            container, = json.loads(_checked(self("container", "inspect", container_id)))
            verify_gpu_isolation(container, gpu_uuid, staging)
        return container_id

    def start(self, owner, container_id, staging, stderr, authority=lambda: None):
        authority()
        return subprocess.Popen(["docker", "--host", self.socket, "start", "-ai", container_id],
                                env=_docker_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                text=True, bufsize=1, close_fds=True, start_new_session=True)

    def exited_cleanly(self, owner, container_id):
        response = self("container", "inspect", container_id)
        if response.returncode:
            return False
        container, = json.loads(response.stdout)
        return (container["Id"] == container_id and container["State"]["Status"] == "exited"
                and container["State"]["ExitCode"] == 0)


def open_inside(root, relative):
    """Open a regular file below root without following any link that the workload may have created."""
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        *parents, name = relative.split("/")
        for part in parents:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        stream = os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), "rb")
    finally:
        os.close(directory)
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError("Workload output must be a regular file")
    return stream


class _NoCleanup:
    """The agent removes the container itself, after the broker loop has ended."""

    def __init__(self, launch_id, preemption_capable):
        self.launch_id, self.preemption_capable = launch_id, preemption_capable

    def cleanup(self):
        pass


class RemoteAttempt(LocalWorker):
    """The existing broker loop with authenticated requests in place of database transactions."""

    def __init__(self, lease, process, stderr, staging, work, manifest, kind, heartbeat_seconds, on_event):
        checkpoint = work["checkpoint"]
        super().__init__(None, process, stderr, staging, None, work["job_id"], work["worker_id"],
                         lease.authority["fencing_token"], manifest, kind, checkpoint and checkpoint["id"],
                         checkpoint["step"] if checkpoint else 0, work["lease_seconds"], heartbeat_seconds, on_event,
                         _NoCleanup(lease.authority["launch_id"], work["preemption_capable"]))
        self.lease = lease
        self.check_gpu = None
        self.startup_timeout = GPU_STARTUP_SECONDS if work["gpu"] else lease.docker.startup_seconds

    def _starting(self):
        if self.startup_timeout:
            self.lease.renew()

    def _ready(self, restore_seconds):
        gpu = self.check_gpu() if self.check_gpu else None
        self.lease.post("ready", restore_step=self.start_step, restore_seconds=restore_seconds,
                        initialization_seconds=self.initialization_seconds, **({"gpu": gpu} if gpu else {}))

    def _renew(self):
        self.lease.renew()

    def _publish(self, step, source, checkpoint_id):
        names, limit = _checkpoint_files(self.manifest)
        with self.lease.kept():
            answer = self._upload(f"checkpoints/{checkpoint_id}", source, sorted(names), limit,
                                  **({"parent_id": self.parent_id} if self.parent_id else {}))
        if answer["step"] != step:
            raise ValueError("Worker checkpoint step mismatch")
        return checkpoint_id

    def _upload(self, path, source, names, limit, **query):
        with tempfile.TemporaryDirectory(prefix="agent-upload-", dir=self.staging.parent) as temporary:
            streams = []
            try:
                for name in names:
                    streams.append(open_inside(source, name))
                    if not 0 < os.fstat(streams[-1].fileno()).st_size <= limit:
                        raise ValueError("Workload output exceeds its size limit")
                archive = Path(temporary) / "upload.zip"
                pack(zip(names, streams), archive)
            finally:
                for stream in streams:
                    stream.close()
            with archive.open("rb") as file:
                return self.lease.call("PUT", path, query={**self.lease.authority, **query}, file=file)

    def _pause_request(self, checkpoint_id):
        return self.lease.post("pause", checkpoint_id=checkpoint_id)["request_id"]

    def _confirm_exit(self):
        return self.lease.confirm_exit()

    def _complete(self, event):
        with self.lease.kept():
            if self.workload_kind != "llm-fixture":
                return self.lease.post("result", checkpoint_id=self.parent_id, validation=event["validation"])["result_id"]
            root = self.staging / "llm-output"
            with open_inside(root, "result.json") as stream:
                steps = json.loads(stream.read(16 * 1024**2))["checkpoints"]
            files, limit = _checkpoint_files(self.manifest)
            names = ["manifest.json", "selection.json", "result.json",
                     *(f"checkpoints/step-{int(step):06d}/{name}" for step in steps for name in sorted(files))]
            # The server takes the last checkpoint out of this archive, so that it and the result become valid together.
            return self._upload("result", root, names, limit, checkpoint_id=self.held_id,
                                **({"parent_id": self.parent_id} if self.parent_id else {}))["result_id"]

    def _abort(self, error):
        pass  # reported once by the agent, for failures inside and outside this loop


def _ours(name):
    """Whether this is the name of a folder that an agent makes: one per job, or one for a transfer."""
    if name.startswith(("agent-upload-", "agent-download-")):
        return True
    try:
        return str(UUID(name)) == name
    except ValueError:
        return False


class Lease:
    """Authority for one attempt as this agent can prove it: bounded by its own clock, never extended by silence."""

    def __init__(self, client, dispatch_id, authority, seconds, sent):
        self.client, self.base = client, f"/worker/dispatches/{dispatch_id}/"
        self.authority, self.seconds = authority, seconds
        self.container_id, self.docker = None, None
        self._renewed(sent)

    def _renewed(self, sent):
        # Counted from before the request, so it always ends before the control plane's own deadline.
        self.last, self.deadline = sent, sent + self.seconds - MARGIN_SECONDS

    def call(self, method, path, body=None, **options):
        return self.client.call(method, self.base + path, body, deadline=self.deadline, **options)

    def post(self, path, **fields):
        return self.call("POST", path, {**self.authority, **fields})

    def require(self):
        """Nothing may start, and nothing be handed to a workload, after the lease ended by our own clock."""
        if time.monotonic() >= self.deadline:
            raise Unreachable("Lease ended without a renewal")

    def renew(self, *, force=False):
        now = time.monotonic()
        if now >= self.deadline:
            raise Unreachable("Lease ended without a renewal")
        if not force and now - self.last < self.seconds / 6:
            return
        try:
            self.client.call("POST", self.base + "renew",
                             {name: self.authority[name] for name in ("owner_id", "epoch", "fencing_token")}, until=self.deadline)
            self._renewed(now)
        except Unreachable:
            pass  # keep working until the deadline; the next message tries again

    @contextmanager
    def kept(self):
        """Renew in the background while a transfer occupies the broker loop."""
        done = threading.Event()

        def loop():
            while not done.wait(self.seconds / 6):
                try:
                    self.renew(force=True)
                except (Refused, Unreachable):
                    break
            self.client.close()
        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join(timeout=15)

    def confirm_exit(self):
        if not self.docker.exited_cleanly(self.authority["launch_id"], self.container_id):
            return False
        return self.post("exited", container_id=self.container_id)["confirmed"]


class Agent:
    def __init__(self, identity, url, staging, images, *, heartbeat_seconds=0.5, poll_seconds=0.5,
                 checkpoint_pause_seconds=0, on_event=None, gpus=None, gpu_images=(), runtime=None, status=None):
        for name in ("TENSORRAMP_DATABASE_URL", "TENSORRAMP_TEST_DATABASE_URL"):
            if name in os.environ:
                raise ValueError("A worker agent must not be given database access")
        self.identity, self.client = identity, Client(identity, url)
        self.staging = pki.private_directory(staging, create=True).resolve()
        self.left = [path for path in self.staging.iterdir() if path.is_dir() and not path.is_symlink() and _ours(path.name)]
        self.docker = runtime or DockerRuntime(identity.directory)
        self.status = status  # directory for the files that health probes look at
        self.images = tuple(images)
        for image in self.images:
            self.docker.approve_image(image)
        # Without `gpus` this agent observes no GPU, starts no GPU work and confirms no GPU as free.
        self.gpus, self.gpu_images, self.generation = gpus, {}, None
        if gpus is None and gpu_images:
            raise ValueError("GPU images need physical GPU execution to be enabled")
        for image in gpu_images:
            checked = CudaContainerImage(image, docker=self.docker)
            checked.validate()
            self.gpu_images[image] = checked.cuda_version
        self.gpu_lock = threading.Lock()
        self.heartbeat_seconds, self.poll_seconds = heartbeat_seconds, poll_seconds
        self.pause, self.on_event = checkpoint_pause_seconds, on_event
        self.stop = threading.Event()
        self.work = {}  # dispatch ID -> thread
        self.current = False  # whether the control plane is known to understand this agent

    def observe_gpus(self):
        """Report what this host sees of its GPUs. A failed observation is reported as such, never as the last good one."""
        with self.gpu_lock:
            devices, problem, snapshot = [], None, {"driver_version": "0", "cuda_version": "0"}
            try:
                snapshot = self.gpus.snapshot()
                if not self.docker.has_nvidia_runtime():
                    raise nvidia.GpuProblem("container_runtime")
                own = set(_checked(self.docker("ps", "--quiet", "--no-trunc", "--filter",
                                               "label=org.tensorramp.agent=" + self.identity.agent_id)).split())
                needed = min(self.gpu_images.values(), key=nvidia.version)
                for uuid, device in snapshot["devices"].items():
                    status, reason = self.gpus.assess(snapshot, uuid, cuda_version=needed, own=own)
                    devices.append({**{name: device[name] for name in (
                        "uuid", "model", "compute_capability", "total_bytes", "used_bytes", "free_bytes", "utilization_percent")},
                        "process_count": None if device["processes"] is None else len(device["processes"]),
                        "status": status, "reason": reason})
            except nvidia.GpuProblem as error:
                devices, problem = [], error.reason
            except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
                devices, problem = [], "container_runtime"
            generation = self.gpus.generation(self.docker.daemon_id, snapshot["driver_version"])
            self.client.call("PUT", "/worker/gpus", {
                "source": self.gpus.source, "runtime_generation": generation, "problem": problem, "devices": devices,
                "driver_version": snapshot["driver_version"], "cuda_version": snapshot["cuda_version"]})
            self.generation = generation

    def gpu_evidence(self, uuid):
        """Names the device and the current state of this host, as last accepted by the control plane."""
        generation = self.gpus.generation(self.docker.daemon_id, self.gpus.snapshot()["driver_version"])
        if generation != self.generation:
            self.observe_gpus()
        return {"uuid": uuid, "runtime_generation": self.generation}

    def gpu_cleared(self, uuid, container_id, seconds):
        """Evidence that a removed container left nothing on its GPU, or why that cannot be shown. Changes nothing."""
        if self.gpus is None:
            raise nvidia.GpuProblem("gpu_disabled")
        until = time.monotonic() + seconds
        while True:
            try:
                self.gpus.check_cleared(uuid, container_id)
                return {**self.gpu_evidence(uuid), "clear": True}
            except nvidia.GpuProblem as problem:
                if time.monotonic() >= until:
                    return {**self.gpu_evidence(uuid), "clear": False, "reason": problem.reason}
            time.sleep(0.5)

    def heartbeat(self):
        """Returns whether something changed that the control plane should be told at once."""
        protocol = self.client.call("POST", "/worker/heartbeat").get("protocol")
        before, self.current = self.current, type(protocol) is int and protocol >= AGENT_PROTOCOL
        if before and not self.current:
            oplog.observed("worker_outdated", reason="control_plane")
        return before != self.current

    def report_inventory(self):
        info = self.docker.info()
        usable = (info["ID"] == self.docker.daemon_id and info["OSType"] == "linux" and info["CgroupVersion"] == "2"
                  and all(info[key] for key in ("MemoryLimit", "SwapLimit", "CPUCfsQuota")))
        self.client.call("PUT", "/worker/inventory", HardwareInventory(
            worker_id=self.identity.agent_id, execution_environment=ENVIRONMENT, architecture=info["Architecture"],
            classification="physical", health="healthy" if usable and (self.current or self.work) else "unhealthy",
            cpu_millicores=int(info["NCPU"] * 1000), ram_bytes=info["MemTotal"],
            generation=time.time_ns()).model_dump(mode="json"))  # later than any earlier process of this agent

    def reclaim(self, dispatch_id, authority, container_id, voluntary, deadline=None, gpu=None, gpu_seconds=1):
        """Remove one container, then report proof or the lack of it. Without an answer it is repeated later."""
        evidence = {}
        try:
            container_id, confirmed = self.docker.remove(authority["launch_id"], container_id, voluntary), True
            if gpu:
                evidence = {"gpu": self.gpu_cleared(gpu["uuid"], container_id, gpu_seconds)}
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError) as error:
            confirmed, evidence = False, {}
            self.stop.wait(2)  # a broken runtime is retried, but not in a tight loop
            oplog.observed("worker_failed", error_class=type(error).__name__, launch_id=authority["launch_id"])
        self.client.call("POST", f"/worker/dispatches/{dispatch_id}/termination",
                         {**authority, "confirmed": confirmed, "container_id": container_id, **evidence}, deadline=deadline)
        if evidence:
            self.observe_gpus()  # so that a device given back is offered again at once

    def execute(self, dispatch_id):
        """Run one dispatch to its end. Every path that got authority ends with a termination report."""
        client = self.client
        lease = staging = gpu = None
        voluntary, reason = False, "launch_failed"
        try:
            claimed = client.call("POST", f"/worker/dispatches/{dispatch_id}/claim", {"owner_id": str(uuid4())})
            sent = time.monotonic()
            body = {name: claimed[name] for name in ("owner_id", "epoch", "reservation_id", "launch_id")}
            granted = client.call("POST", f"/worker/dispatches/{dispatch_id}/acknowledge", body, deadline=sent + 8)
            authority = {**body, "attempt_id": granted["attempt_id"], "fencing_token": granted["fencing_token"]}
            # The shortest lease the control plane can be configured with, until it says which one applies.
            lease = Lease(client, dispatch_id, authority, 3, sent)
            lease.docker = self.docker
            work = lease.post("workload")
            lease.seconds = work["lease_seconds"]
            lease._renewed(sent)
            gpu = work["gpu"]
            if work["image_id"] not in (self.gpu_images if gpu else self.images):
                raise ValueError("This agent does not run the requested image")
            manifest = Manifest.model_validate(work["manifest"])
            kind = classify(manifest, runtime_name=GPU_RUNTIME if gpu else CPU_RUNTIME)
            staging = self.staging / str(uuid4())
            staging.mkdir(mode=0o700)
            with lease.kept():
                if work["checkpoint"]:
                    self.download(lease, work["checkpoint"], manifest, staging / "resume")
                if gpu:
                    self.gpus.check_launch(gpu["uuid"], gpu["vram_bytes"], self.gpu_images[work["image_id"]])
                container_id = self.docker.create(authority["launch_id"], self.identity.agent_id, staging, work["image_id"],
                                                  work["cpu_millicores"], work["ram_bytes"], gpu["uuid"] if gpu else None)
                lease.container_id = container_id
                lease.post("container", container_id=container_id, **({"gpu": self.gpu_evidence(gpu["uuid"])} if gpu else {}))  # nothing starts before this is committed
            reason = "workload_failed"
            with lease.kept() if self.docker.startup_seconds else nullcontext():
                attempt = self.start(lease, work, manifest, kind, staging)
            outcome = attempt.run(stop_event=self.stop, on_checkpoint=lambda *_: self.stop.wait(self.pause),
                                  on_held=lambda: self.stop.wait(self.pause))
            voluntary, reason = outcome.get("type") == "paused", None
        except (Refused, Unreachable) as error:
            reason = "authority_lost"
            oplog.observed("worker_failed", error_class=type(error).__name__)
        except Exception as error:
            oplog.observed("worker_failed", error_class=type(error).__name__)
        finally:
            try:
                if lease is not None:
                    self.finish(dispatch_id, lease, voluntary, "agent_stopping" if reason and self.stop.is_set() else reason, gpu)
            finally:
                if staging is not None:
                    self.discard(staging)
                client.close()

    def finish(self, dispatch_id, lease, voluntary, reason, gpu=None):
        deadline = time.monotonic() + (10 + GPU_CLEAR_SECONDS if gpu else 10)
        try:
            if reason is not None:
                self.client.call("POST", f"/worker/dispatches/{dispatch_id}/failure",
                                 {**lease.authority, "reason": reason}, deadline=time.monotonic() + 1)
        except (Refused, Unreachable):
            pass  # the control plane ends the attempt by itself when its lease expires
        try:
            self.reclaim(dispatch_id, lease.authority, lease.container_id, voluntary, deadline, gpu, GPU_CLEAR_SECONDS)
        except (Refused, Unreachable) as error:
            oplog.observed("worker_failed", error_class=type(error).__name__, reason="termination_unreported")

    def start(self, lease, work, manifest, kind, staging):
        stderr = (staging / "worker.stderr").open("xb")
        try:
            process = self.docker.start(lease.authority["launch_id"], lease.container_id, staging, stderr, lease.require)
        except BaseException:
            stderr.close()
            raise
        gpu = work["gpu"]
        attempt = RemoteAttempt(lease, process, stderr, staging, work, manifest, kind, self.heartbeat_seconds, self.on_event)
        if gpu:
            def check():
                self.gpus.check_running(gpu["uuid"], lease.container_id)
                return self.gpu_evidence(gpu["uuid"])
            attempt.check_gpu = check
        try:
            lease.require()
            process.stdin.write(json.dumps({"manifest": manifest.model_dump(mode="json"),
                                            "resume": work["checkpoint"] is not None, "host_processor": None,
                                            "heartbeat_seconds": self.heartbeat_seconds,
                                            "runtime_name": GPU_RUNTIME if gpu else CPU_RUNTIME,
                                            **({"gpu": gpu} if gpu else {})}) + "\n")
            process.stdin.flush()
            attempt.emit("worker_spawned", start_step=attempt.start_step)
        except BaseException:
            attempt.close()
            raise
        return attempt

    def download(self, lease, checkpoint, manifest, destination):
        with tempfile.TemporaryDirectory(prefix="agent-download-", dir=self.staging) as temporary:
            archive = Path(temporary) / "checkpoint.zip"
            while True:
                digest, size = hashlib.sha256(), 0
                with archive.open("wb") as target:
                    def sink(chunk):
                        nonlocal size
                        size += len(chunk)
                        if size > MAX_TRANSFER_BYTES:
                            raise Refused(413)
                        digest.update(chunk)
                        target.write(chunk)
                    try:
                        headers = self.client.call("GET", f"{lease.base}checkpoints/{checkpoint['id']}",
                                                   query=lease.authority, sink=sink, until=lease.deadline)
                    except Unreachable:
                        if time.monotonic() + 0.5 >= lease.deadline:
                            raise
                        time.sleep(0.5)
                        continue  # a partial file is started again, never continued
                break
            expected = {name.lower(): value for name, value in headers.items()}.get("x-checkpoint-sha256")
            if digest.hexdigest() != expected:
                raise ValueError("Downloaded checkpoint does not match its hash")
            _extract_archive(archive, destination, manifest)

    def discard(self, staging):
        for path in (staging, *staging.rglob("*")):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o700)
        shutil.rmtree(staging, ignore_errors=True)

    def poll(self):
        """Settle what an earlier process or a lost connection left behind, then take new work."""
        self.work = {name: thread for name, thread in self.work.items() if thread.is_alive()}
        # Taken before asking, so a workload that ends in between is not mistaken for an abandoned one.
        own = set(self.work)
        waiting = self.client.call("GET", "/worker/reclamations")["reclamations"]
        for item in waiting:
            if item["dispatch_id"] in own:
                continue
            self.reclaim(item["dispatch_id"], {name: item[name] for name in AUTHORITY}, item["container_id"],
                         item["voluntary"], gpu=item["gpu"])
        for item in self.client.call("GET", "/worker/dispatches")["dispatches"]:
            if item["state"] == "acknowledged" and item["dispatch_id"] not in own:
                # Ours, but this process is not running it: a previous process was. It appears as a reclamation next.
                self.client.call("POST", f"/worker/dispatches/{item['dispatch_id']}/failure",
                                 {**{name: item[name] for name in AUTHORITY}, "reason": "agent_restarted"})
                return
        if not waiting:  # every container of an earlier process is proven gone, so nobody uses its files any more
            while self.left:
                self.discard(self.left.pop())
        if not self.current:
            return
        for item in self.client.call("GET", "/worker/dispatches")["dispatches"]:
            if (item["state"] in ("pending", "claimed") and item["dispatch_id"] not in own
                    and len(own) < MAX_WORKLOADS and not self.stop.is_set()):
                thread = threading.Thread(target=self.execute, args=(item["dispatch_id"],))
                self.work[item["dispatch_id"]] = thread
                thread.start()
                return

    def _touch(self, name):
        if self.status is not None:
            (self.status / name).touch()

    def run(self):
        next_heartbeat = next_inventory = next_rotation = 0
        started = False
        try:
            while not self.stop.is_set():
                now = time.monotonic()
                self._touch("loop")
                try:
                    if not started:
                        self.client.finish_rotation()
                        self.client.confirm()
                        started = True
                    if now >= next_heartbeat:
                        next_heartbeat = now + HEARTBEAT_SECONDS
                        if self.heartbeat():
                            next_inventory = 0
                    if now >= next_inventory:
                        if self.gpus is not None:
                            self.observe_gpus()
                        self.report_inventory()
                        next_inventory = now + INVENTORY_SECONDS
                    if now >= next_rotation:
                        next_rotation = now + 30
                        if self.client.certificate_due():
                            self.client.rotate_credential()
                            self.client.rotate_certificate()
                    self.poll()
                    self._touch("connected")
                except (Refused, Unreachable, nvidia.GpuProblem) as error:  # no observation: its GPUs soon count as unobserved
                    oplog.observed("worker_disconnected", error_class=type(error).__name__)
                    self.stop.wait(1)
                self.stop.wait(self.poll_seconds)
        finally:
            self.stop.set()
            for thread in self.work.values():
                thread.join()
            self.client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    join = commands.add_parser("enroll", help="exchange an invitation for this worker's identity")
    join.add_argument("--invitation", type=Path, required=True)
    run = commands.add_parser("run")
    for command in (join, run):
        command.add_argument("--identity", type=Path, required=True)
        command.add_argument("--server", required=True, help="https://host:port")
    run.add_argument("--staging", type=Path, required=True)
    run.add_argument("--image-id", action="append", default=[], help="allowed immutable CPU image ID; repeatable")
    run.add_argument("--enable-physical-gpu", action="store_true", help="observe and use approved NVIDIA GPUs; off by default")
    run.add_argument("--gpu-image-id", action="append", default=[], help="allowed immutable CUDA image ID; repeatable")
    run.add_argument("--status-directory", type=Path, help="touch 'loop' and 'connected' here for health probes")
    run.add_argument("--runtime", choices=("docker", "kubernetes"), default="docker")
    group = run.add_argument_group("kubernetes", "training runs in pods next to this agent; CPU only")
    group.add_argument("--node", help="the node of this agent; its pods run nowhere else")
    group.add_argument("--volume-claim", help="claim that holds --staging; mounted at --volume-root")
    group.add_argument("--volume-root", type=Path)
    group.add_argument("--pod", help="name of the agent's own pod, whose first container shows which image the name means on this node")
    group.add_argument("--image-reference", help="name under which the nodes hold the one allowed image")
    group.add_argument("--capacity-cpu-millicores", type=int)
    group.add_argument("--capacity-ram-bytes", type=int)
    commands.add_parser("gpus", help="show this host's GPUs as an operator needs them for approval; changes nothing")
    run.add_argument("--heartbeat-seconds", type=float, default=0.5)
    run.add_argument("--checkpoint-pause-seconds", type=float, default=0)
    options = parser.parse_args(argv)
    if options.command == "gpus":
        snapshot = nvidia.NvidiaHost().snapshot()
        print(json.dumps({**snapshot, "devices": [{name: device[name] for name in ("uuid", "model", "total_bytes", "compute_capability")}
                                                  for device in snapshot["devices"].values()]}, indent=2))
        return
    if options.command == "run" and (not options.image_id and not options.gpu_image_id
                                     or options.enable_physical_gpu != bool(options.gpu_image_id)):
        parser.error("name at least one image; --enable-physical-gpu and --gpu-image-id belong together")
    kubernetes = options.command == "run" and options.runtime == "kubernetes"
    if kubernetes and (options.enable_physical_gpu or len(options.image_id) != 1 or None in (
            options.node, options.volume_claim, options.volume_root, options.image_reference,
            options.capacity_cpu_millicores, options.capacity_ram_bytes)):
        parser.error("the kubernetes runtime needs all of its options and one CPU image; it runs no GPU work yet")
    os.umask(0o077)
    oplog.configure("worker_agent")
    if options.command == "enroll":
        print("agent", enroll(options.identity, options.invitation, options.server))
        return
    runtime = None
    if kubernetes:
        from .kubernetes_runtime import KubernetesRuntime, Cluster
        runtime = KubernetesRuntime(Cluster(), options.identity, node=options.node, claim=options.volume_claim,
                                    volume_root=options.volume_root, images={options.image_id[0]: options.image_reference},
                                    cpu_millicores=options.capacity_cpu_millicores, ram_bytes=options.capacity_ram_bytes, pod=options.pod)
    agent = Agent(Identity(options.identity), options.server, options.staging, options.image_id,
                  heartbeat_seconds=options.heartbeat_seconds, checkpoint_pause_seconds=options.checkpoint_pause_seconds,
                  on_event=lambda event: print(json.dumps(event), flush=True),
                  gpus=nvidia.NvidiaHost() if options.enable_physical_gpu else None, gpu_images=options.gpu_image_id,
                  runtime=runtime, status=options.status_directory)
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: agent.stop.set())
    agent.run()


if __name__ == "__main__":
    sys.exit(main())

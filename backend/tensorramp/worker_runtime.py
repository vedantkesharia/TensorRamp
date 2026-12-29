"""Worker launch boundary for restricted local CPU processes."""
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Dict, Protocol
from uuid import uuid4

from .nvidia import UUID


# What kernels, Docker and people call the two supported processor families, and what an image calls them.
ARCHITECTURES = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64", "amd64": "amd64"}


def sandbox_profile(workspace: Path, staging: Path, store: Path):
    quote = lambda path: json.dumps(str(path), ensure_ascii=False)
    return """(version 1)
(allow default)
(deny network*)
(deny signal)
(deny mach-lookup)
(deny process-fork)
(deny file-read-data (subpath %s))
(deny file-read-data (subpath %s))
(deny file-write*)
(allow file-read-data (subpath %s) (subpath %s) (subpath %s) (subpath %s))
(deny file-read-data (subpath %s))
(allow file-write* (literal "/dev/null") (subpath %s))
""" % tuple(quote(path) for path in (
        Path.home().resolve(), workspace, workspace / ".venv", workspace / "ml",
        workspace / "backend" / "tensorramp", staging, store, staging,
    ))


def gpu_request(uuid):
    """Value of `--gpus`: one device by UUID, and only the driver parts that CUDA and nvidia-smi need."""
    if not UUID.fullmatch(uuid):
        raise ValueError("A GPU is assigned by its full UUID")
    return f'device={uuid},"capabilities=compute,utility"'


def reserved_container_arguments(owner, staging, image_id, cpu_millicores, ram_bytes, *, labels=(), gpu_uuid=None):
    """Arguments of `docker create` for one reservation: no network, no privileges, only its staging directory.

    With gpu_uuid the NVIDIA runtime adds exactly that device. The kernel, through the container's device rules, then
    refuses every other GPU; a visibility variable alone would not.
    """
    if "," in str(staging) or "\n" in str(staging):
        raise ValueError("Unsupported container staging path")
    ram = str(ram_bytes)
    return ["create", "--interactive", "--pull=never", "--name", "tensorramp-cpu-" + owner,
            "--label", "org.tensorramp.owner=" + owner, *(part for label in labels for part in ("--label", label)),
            "--network=none", "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", f"--pids-limit={512 if gpu_uuid else 128}",
            *(("--gpus", gpu_request(gpu_uuid)) if gpu_uuid else ()),
            "--memory=" + ram, "--memory-swap=" + ram, f"--cpus={cpu_millicores // 1000}.{cpu_millicores % 1000:03d}",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--mount", f"type=bind,src={staging},dst=/work", "--env", "HOME=/work",
            "--env", "TMPDIR=/work", image_id]


def verify_gpu_isolation(container, gpu_uuid, staging):
    """Compare what the container runtime recorded with what was asked for, before the container may start."""
    host, config = container["HostConfig"], container["Config"]
    requests = host.get("DeviceRequests") or []
    mounts = [(mount.get("Type"), mount.get("Source"), mount.get("Destination")) for mount in container.get("Mounts") or []]
    user = (config.get("User") or "").split(":")
    if (len(requests) != 1 or requests[0].get("DeviceIDs") != [gpu_uuid] or requests[0].get("Count") not in (0, None)
            or requests[0].get("Driver") not in ("", "nvidia", None) or host.get("Devices")
            or host.get("Privileged") is not False or host.get("NetworkMode") != "none"
            or host.get("ReadonlyRootfs") is not True or host.get("CapDrop") != ["ALL"] or host.get("CapAdd")
            or not any(option.startswith("no-new-privileges") for option in host.get("SecurityOpt") or [])
            or host.get("PidMode") or host.get("IpcMode") not in ("", "private", None) or host.get("VolumesFrom")
            or not host.get("Memory") or not host.get("NanoCpus") or not host.get("PidsLimit")
            or mounts != [("bind", str(staging), "/work")] or len(user) != 2 or "0" in user or not all(user)
            or any(item.partition("=")[0] in ("NVIDIA_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES") for item in config.get("Env") or [])):
        raise RuntimeError("Container isolation does not match the GPU reservation")


def _absent(result):
    return result.returncode and ("No such container" in result.stderr or "No such object" in result.stderr)


def remove_owned_container(docker, owner, container_id=None, *, voluntary=False):
    """Remove exactly the container of this launch and prove its absence, or raise.

    docker must address the runtime that created the container: any other one would "prove" absence falsely.
    Returns the immutable ID, or None if no container exists.
    """
    inspect = docker("container", "inspect", container_id or "tensorramp-cpu-" + owner)
    if inspect.returncode:
        if _absent(inspect):
            return container_id
        raise RuntimeError("Cannot establish container state")
    container, = json.loads(inspect.stdout)
    if ((container_id and container["Id"] != container_id) or
            (container["Config"].get("Labels") or {}).get("org.tensorramp.owner") != owner):
        raise RuntimeError("Container ownership mismatch")
    if not container_id and container["State"]["Status"] != "created":
        raise RuntimeError("Unrecorded container is not inert")
    container_id = container["Id"]
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise RuntimeError("Invalid immutable container identity")
    if voluntary and (container["State"]["Status"] != "exited" or container["State"]["ExitCode"] != 0):
        raise RuntimeError("Preempted container is not confirmed voluntarily exited")
    result = docker("container", "rm", *(() if voluntary else ("--force",)), container_id)
    if result.returncode:
        raise RuntimeError("Local Docker command failed")
    if not _absent(docker("container", "inspect", container_id)):
        raise RuntimeError("Cannot confirm container removal")
    return container_id


class WorkerRuntime(Protocol):
    def validate(self) -> None: ...

    def launch(self, *, workspace: Path, staging: Path, store: Path,
               env: Dict[str, str], stderr: IO[bytes]) -> subprocess.Popen: ...

    def cleanup(self) -> None: ...


class MacSandboxRuntime:
    def validate(self):
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise RuntimeError("macOS sandbox-exec is required; no unsandboxed fallback")

    def launch(self, *, workspace, staging, store, env, stderr):
        return subprocess.Popen(
            ["/usr/bin/sandbox-exec", "-p", sandbox_profile(workspace, staging, store),
             str(workspace / ".venv" / "bin" / "python"), "-m", "tensorramp_ml.local_worker"],
            cwd=staging, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=stderr, text=True, bufsize=1, close_fds=True,
        )

    def cleanup(self):
        pass


class LinuxContainerRuntime:
    # Only an image for this very machine: emulation would change speed and, for training, results.
    architecture, label, module = ARCHITECTURES.get(platform.machine(), "unsupported"), "cpu-worker-v1", "tensorramp_ml.local_worker"
    allowed_env = {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "PYTHONPATH",
                   "PYTHONDONTWRITEBYTECODE", "HF_HUB_OFFLINE", "HF_DATASETS_OFFLINE"}

    def __init__(self, image_id, *, docker=None):
        if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise ValueError("An immutable local worker image ID is required")
        self.image_id = image_id
        self.container_id = None
        self.owner = uuid4().hex
        self.docker = docker
        self.preemption_capable = False

    def _docker(self, *args):
        if self.docker is not None:
            return self.docker(*args)
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=15)

    def validate(self):
        if 0 in (os.getuid(), os.getgid(), os.geteuid(), os.getegid()):
            raise RuntimeError("Container worker requires a non-root host identity")
        result = self._docker("image", "inspect", self.image_id)
        if result.returncode:
            raise RuntimeError("Approved local worker image is unavailable")
        image, = json.loads(result.stdout)
        config = image["Config"]
        if (image["Id"] != self.image_id or image["Os"] != "linux" or image["Architecture"] != self.architecture
                or (config.get("Labels") or {}).get("org.tensorramp.runtime") != self.label
                or config.get("User") != "65532:65532" or config.get("Entrypoint")
                or config.get("Cmd") != ["python", "-m", self.module]
                or config.get("Volumes") or config.get("Healthcheck")
                or any(item.partition("=")[0] not in self.allowed_env for item in config.get("Env") or [])):
            raise ValueError("Invalid local worker image")
        self.preemption_capable = (config.get("Labels") or {}).get("org.tensorramp.preemption") == "checkpoint-boundary-v1"

    def launch(self, *, workspace, staging, store, env, stderr):
        if "," in str(staging) or "\n" in str(staging):
            raise ValueError("Container staging path contains an unsupported character")
        name = "tensorramp-cpu-" + self.owner
        command = [
            "docker", "run", "--rm", "--interactive", "--pull=never", "--name", name,
            "--label", "org.tensorramp.owner=" + self.owner,
            "--network=none", "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128",
            "--memory=1g", "--cpus=1", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--mount", f"type=bind,src={staging},dst=/work",
            "--env", "HOME=/work", "--env", "TMPDIR=/work", self.image_id,
        ]
        process = subprocess.Popen(command, cwd=workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=stderr, text=True, bufsize=1, close_fds=True)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                inspect = self._docker("container", "inspect", name)
                if inspect.returncode == 0:
                    container, = json.loads(inspect.stdout)
                    if container["Config"]["Labels"].get("org.tensorramp.owner") != self.owner:
                        raise RuntimeError("Container ownership mismatch")
                    self.container_id = container["Id"]
                    return process
                if process.poll() is not None:
                    raise RuntimeError("Container worker failed to start")
                if "No such container" not in inspect.stderr:
                    raise RuntimeError("Cannot inspect container worker")
                time.sleep(0.1)
            raise RuntimeError("Container worker startup timed out")
        except BaseException:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            inspect = self._docker("container", "inspect", name)
            if inspect.returncode == 0:
                container, = json.loads(inspect.stdout)
                if container["Config"]["Labels"].get("org.tensorramp.owner") == self.owner:
                    self.container_id = container["Id"]
                    self.cleanup()
            elif "No such container" not in inspect.stderr:
                raise RuntimeError("Cannot confirm container cleanup")
            raise

    def cleanup(self):
        if self.container_id is None:
            return
        inspect = self._docker("container", "inspect", self.container_id)
        if inspect.returncode:
            if "No such container" in inspect.stderr:
                self.container_id = None
                return
            raise RuntimeError("Cannot inspect owned container for cleanup")
        container, = json.loads(inspect.stdout)
        if container["Id"] != self.container_id or container["Config"]["Labels"].get("org.tensorramp.owner") != self.owner:
            raise RuntimeError("Refusing to stop a container with mismatched ownership")
        result = self._docker("container", "stop", "--time", "2", self.container_id)
        if result.returncode and "No such container" not in result.stderr:
            raise RuntimeError("Cannot stop owned worker container")
        self.container_id = None


class CudaContainerImage(LinuxContainerRuntime):
    """Checks a CUDA worker image. Containers are created from it by the remote agent only."""
    architecture, label, module = "amd64", "cuda-worker-v1", "tensorramp_ml.cuda_worker"

    def validate(self):
        super().validate()
        image, = json.loads(self._docker("image", "inspect", self.image_id).stdout)
        self.cuda_version = image["Config"]["Labels"].get("org.tensorramp.cuda", "")
        if not re.fullmatch(r"\d+\.\d+", self.cuda_version):
            raise ValueError("The CUDA worker image does not name its CUDA version")

    def launch(self, **_):
        raise RuntimeError("Physical GPUs are used through a remote worker agent only")


def worker_runtime(name: str, image_id=None) -> WorkerRuntime:
    if name == "macos-sandbox":
        if image_id is not None:
            raise ValueError("macOS worker does not accept a container image")
        return MacSandboxRuntime()
    if name == "linux-container":
        return LinuxContainerRuntime(image_id)
    if name in ("nvidia-container", "kubernetes"):
        raise RuntimeError(f"{name} worker runtime is not configured or verified")
    raise ValueError("Unknown worker runtime")

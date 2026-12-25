"""Worker launch boundary for restricted local CPU processes."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Dict, Protocol
from uuid import uuid4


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
            raise RuntimeError("Approved local CPU worker image is unavailable")
        image, = json.loads(result.stdout)
        config = image["Config"]
        allowed_env = {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "PYTHONPATH",
                       "PYTHONDONTWRITEBYTECODE", "HF_HUB_OFFLINE", "HF_DATASETS_OFFLINE"}
        if (image["Id"] != self.image_id or image["Os"] != "linux" or image["Architecture"] != "arm64"
                or (config.get("Labels") or {}).get("org.tensorramp.runtime") != "cpu-worker-v1"
                or config.get("User") != "65532:65532" or config.get("Entrypoint")
                or config.get("Cmd") != ["python", "-m", "tensorramp_ml.local_worker"]
                or config.get("Volumes") or config.get("Healthcheck")
                or any(item.partition("=")[0] not in allowed_env for item in config.get("Env") or [])):
            raise ValueError("Invalid local CPU worker image")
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

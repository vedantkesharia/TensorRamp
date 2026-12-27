"""What a worker host itself can observe about its NVIDIA GPUs.

Everything here runs in the agent, outside any workload, and reads the driver's own tool and the host's process table.
Nothing a training process says is used. Missing, contradictory or unknown information always counts against the
device: it is then not offered, not started on, and not reported as given back. Nothing here stops a process or resets a GPU.
"""
import hashlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

SMI = "/usr/bin/nvidia-smi"  # fixed: a name looked up in PATH could be replaced
UUID = re.compile(r"GPU-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CONTAINER = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
MIB = 1024**2
# Memory that may stay in use on an idle GPU. More than this without a visible process is unexplained. Provisional.
IDLE_BYTES = 1024 * MIB
REASONS = ("observation_failed", "container_runtime", "missing", "identity_mismatch", "mig_enabled", "compute_mode",
           "driver_incompatible", "unhealthy", "capability", "processes_unknown", "foreign_process", "own_process",
           "wrong_device", "no_process", "memory", "container_present", "gpu_disabled")


class GpuProblem(RuntimeError):
    """A device cannot be used or its state cannot be proven. `reason` is one of REASONS."""

    def __init__(self, reason):
        assert reason in REASONS
        super().__init__("GPU check failed: " + reason)
        self.reason = reason


def version(text):
    if not re.fullmatch(r"\d+(\.\d+)+", text or ""):
        raise GpuProblem("observation_failed")
    return tuple(map(int, text.split(".")))


def _text(node, path):
    value = node.findtext(path)
    return value.strip() if value and value.strip() else None


def _mib(node, path):
    match = re.fullmatch(r"(\d+) MiB", _text(node, path) or "")
    if not match:
        raise GpuProblem("observation_failed")
    return int(match[1]) * MIB


def _absent(value):
    return value is None or value in ("N/A", "[N/A]")


def parse(xml, capabilities):
    """One snapshot from `nvidia-smi -q -x` plus the compute capability, which that output does not contain."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        raise GpuProblem("observation_failed") from None
    if root.tag != "nvidia_smi_log":
        raise GpuProblem("observation_failed")
    known = {}
    for line in capabilities.strip().splitlines():
        uuid, _, capability = (part.strip() for part in line.partition(","))
        if uuid in known or not re.fullmatch(r"\d+\.\d+", capability):
            raise GpuProblem("observation_failed")
        known[uuid] = capability
    devices = {}
    for node in root.findall("gpu"):
        uuid = _text(node, "uuid")
        if not UUID.fullmatch(uuid or "") or uuid in devices or uuid not in known:
            raise GpuProblem("observation_failed")
        section = node.find("processes")
        processes = None  # unknown, which is not the same as none
        if section is not None and (len(section) or not (section.text or "").strip()):
            processes = []
            for item in section.findall("process_info"):
                pid = _text(item, "pid")
                if not (pid or "").isdigit():
                    processes = None
                    break
                processes.append(int(pid))
        errors = [_text(node, "ecc_errors/volatile/" + name) for name in
                  ("dram_uncorrectable", "sram_uncorrectable", "sram_uncorrectable_parity", "sram_uncorrectable_secded",
                   "double_bit/total")]
        pending = [_text(node, "retired_pages/pending_retirement"), _text(node, "retired_pages/pending_blacklist"),
                   _text(node, "remapped_rows/remapped_row_pending"), _text(node, "remapped_rows/remapped_row_failure")]
        action = _text(node, "gpu_recovery_action")
        utilization = re.fullmatch(r"(\d+) %", _text(node, "utilization/gpu_util") or "")
        devices[uuid] = {
            "uuid": uuid, "model": _text(node, "product_name") or "", "compute_capability": known[uuid],
            "total_bytes": _mib(node, "fb_memory_usage/total"), "used_bytes": _mib(node, "fb_memory_usage/used"),
            "free_bytes": _mib(node, "fb_memory_usage/free"),
            "mig": _text(node, "mig_mode/current_mig"), "compute_mode": _text(node, "compute_mode"),
            "healthy": (all(_absent(value) or value == "0" for value in errors)
                        and all(_absent(value) or value in ("No", "0") for value in pending)
                        and (_absent(action) or action == "None")),
            "utilization_percent": int(utilization[1]) if utilization else None, "processes": processes}
    if set(devices) != set(known) or _text(root, "attached_gpus") != str(len(devices)):
        raise GpuProblem("observation_failed")
    driver, cuda = _text(root, "driver_version"), _text(root, "cuda_version")
    version(driver), version(cuda)
    return {"driver_version": driver, "cuda_version": cuda, "devices": devices}


def precisions(capability):
    """Precisions with hardware support, by compute capability. FP16 training was only ever tested at 7.0 or higher."""
    major = version(capability)[0]
    return ["fp32"] + (["fp16"] if major >= 7 else []) + (["bf16"] if major >= 8 else [])


class NvidiaHost:
    """The GPUs of this Linux host. Tests replace the two inputs, and `source` with them, so no fake can look real."""
    source = "nvidia-smi"

    def __init__(self):
        if sys.platform != "linux":
            raise RuntimeError("Physical NVIDIA GPUs need a Linux worker host; there is no fallback")
        self.smi, self.proc = SMI, Path("/proc")

    def _run(self, *arguments):
        try:
            result = subprocess.run([self.smi, *arguments], capture_output=True, text=True, timeout=15,
                                    env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        except (OSError, subprocess.TimeoutExpired):
            raise GpuProblem("observation_failed") from None
        if result.returncode:
            raise GpuProblem("observation_failed")
        return result.stdout

    def snapshot(self):
        return parse(self._run("-q", "-x"), self._run("--query-gpu=uuid,compute_cap", "--format=csv,noheader"))

    def generation(self, daemon_id, driver_version):
        """Changes with a reboot, another container runtime or another driver. Old evidence then stops counting."""
        try:
            boot = (self.proc / "sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            raise GpuProblem("observation_failed") from None
        return hashlib.sha256("\n".join((boot, daemon_id, driver_version)).encode()).hexdigest()

    def owner(self, pid):
        """The container a host process belongs to, None for any other process."""
        try:
            found = set(CONTAINER.findall((self.proc / str(pid) / "cgroup").read_text()))
        except OSError:
            raise GpuProblem("processes_unknown") from None
        return found.pop() if len(found) == 1 else None

    def container_processes(self, container_id):
        """Every live process of a container, whether or not it uses a GPU."""
        # With a restricted /proc, other users' processes would look absent.
        if self.owner(1) is not None:
            raise GpuProblem("processes_unknown")
        found = []
        for path in self.proc.iterdir():
            if path.name.isdigit():
                try:
                    if container_id in (path / "cgroup").read_text():
                        found.append(int(path.name))
                except (FileNotFoundError, ProcessLookupError):
                    continue  # ended while being read
                except OSError:
                    raise GpuProblem("processes_unknown") from None
        return found

    def assess(self, snapshot, uuid, *, cuda_version, own=()):
        """(status, reason) of one device: ready, in_use by our own containers, blocked, or missing."""
        device = snapshot["devices"].get(uuid)
        if device is None:
            return "missing", "missing"
        if device["mig"] not in (None, "N/A", "Disabled"):
            return "blocked", "mig_enabled"
        if device["compute_mode"] not in ("Default", "Exclusive_Process"):
            return "blocked", "compute_mode"
        if version(snapshot["cuda_version"]) < version(cuda_version):
            return "blocked", "driver_incompatible"
        if not device["healthy"]:
            return "blocked", "unhealthy"
        if "fp16" not in precisions(device["compute_capability"]):
            return "blocked", "capability"
        if device["processes"] is None:
            return "blocked", "processes_unknown"
        if device["processes"]:
            try:
                owners = {self.owner(pid) for pid in device["processes"]}
            except GpuProblem as problem:
                return "blocked", problem.reason
            return ("in_use", None) if owners <= set(own) else ("blocked", "foreign_process")
        if device["used_bytes"] > IDLE_BYTES:
            return "blocked", "memory"
        return "ready", None

    def check_launch(self, uuid, vram_bytes, cuda_version):
        """Immediately before a container is created: exactly this device, unused, with enough free memory."""
        snapshot = self.snapshot()
        status, reason = self.assess(snapshot, uuid, cuda_version=cuda_version)
        if status != "ready":
            raise GpuProblem(reason or "own_process")
        if snapshot["devices"][uuid]["free_bytes"] < vram_bytes:
            raise GpuProblem("memory")
        return snapshot

    def check_running(self, uuid, container_id):
        """The container computes on its assigned device and on no other, and nothing else uses that device."""
        devices = self.snapshot()["devices"]
        if uuid not in devices:
            raise GpuProblem("missing")
        if any(device["processes"] is None for device in devices.values()):
            raise GpuProblem("processes_unknown")
        used = {name: {self.owner(pid) for pid in device["processes"]} for name, device in devices.items()}
        if any(container_id in owners for name, owners in used.items() if name != uuid):
            raise GpuProblem("wrong_device")
        if not used[uuid]:
            raise GpuProblem("no_process")
        if used[uuid] != {container_id}:
            raise GpuProblem("foreign_process")

    def check_cleared(self, uuid, container_id):
        """After the container was removed: no process of it is left, and no process at all uses the device.

        Memory is checked too, but only as an extra reason to refuse. Low memory use alone proves nothing.
        """
        if container_id is not None and self.container_processes(container_id):
            raise GpuProblem("container_present")
        device = self.snapshot()["devices"].get(uuid)
        if device is None:
            raise GpuProblem("missing")
        if device["processes"] is None:
            raise GpuProblem("processes_unknown")
        if device["processes"]:
            raise GpuProblem("foreign_process")
        if device["used_bytes"] > IDLE_BYTES:
            raise GpuProblem("memory")

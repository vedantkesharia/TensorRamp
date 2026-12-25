"""Trusted local Docker CPU capacity and termination proof.

Only a persisted container ID can be started. Removal by that ID prevents a
late start from reviving an execution after its reservation has been reclaimed.
"""
import json
import os
import re
import subprocess
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import func, select, text, or_
from sqlalchemy.orm import Session

from .models import Job, LocalCPUPool, ResourceReservation, WorkerInventory, SupervisedJob, PreemptionRequest
from .resource_contracts import HardwareInventory
from .resources import active_for_job, report_inventory, release
from .admission import event
from .worker_runtime import LinuxContainerRuntime


def _docker_env():
    return {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR") if name in os.environ}


def _command(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=15, env=_docker_env())


def _checked(result):
    if result.returncode:
        raise RuntimeError("Local Docker command failed")
    return result.stdout.strip()


def _info(socket):
    if not socket.startswith("unix:///"):
        raise ValueError("Only a local Unix Docker socket is supported")
    fields = ("ID", "NCPU", "MemTotal", "Architecture", "OSType", "MemoryLimit", "SwapLimit", "CPUCfsQuota", "CgroupVersion")
    template = "{" + ",".join(json.dumps(key) + ":{{json ." + key + "}}" for key in fields) + "}"
    return json.loads(_checked(_command("--host", socket, "info", "--format", template)))


def enroll_pool(engine, cpu_millicores, ram_bytes):
    """Explicit operator enrollment, one physical pool per local Docker daemon."""
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise ValueError("Unset Docker endpoint overrides before enrollment")
    socket = _checked(_command("context", "inspect", "--format", "{{.Endpoints.docker.Host}}"))
    info = _info(socket)
    worker_id = str(uuid5(NAMESPACE_URL, "tensorramp:local-docker:" + info["ID"]))
    with Session(engine) as session, session.begin():
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": worker_id})
        pool = session.get(LocalCPUPool, worker_id)
        _report(session, worker_id, info, cpu_millicores, ram_bytes)
        if pool is None:
            session.add(LocalCPUPool(worker_id=worker_id, daemon_id=info["ID"], socket=socket,
                detected_cpu_millicores=info["NCPU"] * 1000, detected_ram_bytes=info["MemTotal"]))
        elif pool.socket != socket or pool.daemon_id != info["ID"]:
            raise ValueError("Conflicting local Docker identity")
        else:
            pool.detected_cpu_millicores = info["NCPU"] * 1000
            pool.detected_ram_bytes = info["MemTotal"]
    return worker_id


def _report(session, worker_id, info, cpu, ram):
    if (type(cpu) is not int or not 1 <= cpu <= info["NCPU"] * 1000
            or type(ram) is not int or not 6 * 1024**2 <= ram <= info["MemTotal"]):
        raise ValueError("Allocatable capacity exceeds detected local Docker capacity")
    if not all(info[key] for key in ("MemoryLimit", "SwapLimit", "CPUCfsQuota")) or info["CgroupVersion"] != "2":
        raise ValueError("CPU pool requires supported cgroup v2 CPU, memory and swap limits")
    if info["OSType"] != "linux" or info["Architecture"] not in ("aarch64", "arm64"):
        raise ValueError("Only the approved ARM64 Linux CPU runtime is supported")
    row = session.get(WorkerInventory, worker_id)
    report_inventory(session, HardwareInventory(worker_id=worker_id, execution_environment="local-docker-cpu",
        architecture=info["Architecture"], classification="physical", health="healthy",
        cpu_millicores=cpu, ram_bytes=ram, generation=row.report["generation"] + 1 if row else 1))


def refresh_pool(engine, worker_id):
    with Session(engine) as session, session.begin():
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": worker_id})
        pool = session.get(LocalCPUPool, worker_id)
        if pool is None:
            raise ValueError("CPU pool is not enrolled")
        info = _info(pool.socket)
        if info["ID"] != pool.daemon_id:
            raise RuntimeError("Local Docker daemon identity changed")
        row = session.get(WorkerInventory, worker_id)
        _report(session, worker_id, info, row.report["cpu_millicores"], row.report["ram_bytes"])


def _docker_for(pool, *args):
    if _info(pool.socket)["ID"] != pool.daemon_id:
        raise RuntimeError("Local Docker daemon identity changed")
    return _command("--host", pool.socket, *args)


def validate_pool_image(engine, worker_id, image_id):
    with Session(engine) as session:
        pool = session.get(LocalCPUPool, worker_id)
        if pool is None:
            raise ValueError("CPU pool not enrolled")
        runtime = LinuxContainerRuntime(image_id, docker=lambda *args: _docker_for(pool, *args))
        runtime.validate()
        return runtime.preemption_capable


def _remove_owned(pool, row):
    """Confirm absence by immutable ID on the original daemon, or fail closed."""
    container_id = row.container_id
    identifier = container_id or "tensorramp-cpu-" + row.launch_id
    inspect = _docker_for(pool, "container", "inspect", identifier)
    if inspect.returncode:
        if "No such container" in inspect.stderr or "No such object" in inspect.stderr:
            return
        raise RuntimeError("Cannot establish container state")
    container, = json.loads(inspect.stdout)
    if ((container_id and container["Id"] != container_id) or
            (container["Config"].get("Labels") or {}).get("org.tensorramp.owner") != row.launch_id):
        raise RuntimeError("Container ownership mismatch")
    if not container_id and container["State"]["Status"] != "created":
        raise RuntimeError("Unrecorded container is not inert")
    container_id = container["Id"]
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise RuntimeError("Invalid immutable container identity")
    row.container_id = container_id
    if row.release_reason == "preempted":
        if container["State"]["Status"] != "exited" or container["State"]["ExitCode"] != 0:
            raise RuntimeError("Preempted container is not confirmed voluntarily exited")
        _checked(_docker_for(pool, "container", "rm", container_id))
    else:
        _checked(_docker_for(pool, "container", "rm", "--force", container_id))
    inspect = _docker_for(pool, "container", "inspect", container_id)
    if not inspect.returncode or not ("No such container" in inspect.stderr or "No such object" in inspect.stderr):
        raise RuntimeError("Cannot confirm container removal")


def reclaim(engine, job_id, launch_id, token, *, broker_cleanup=False):
    """Remove exactly the container for the reservation; stale calls are no-ops."""
    with Session(engine) as session, session.begin():
        job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
        row = active_for_job(session, job_id)
        if (job is None or row is None or row.launch_id != launch_id or row.fencing_token != token
                or row.runtime_state is None):
            return False
        if row.runtime_state == "terminated":
            if job.state != "running" or job.lease_token != token:
                release(session, job_id, reason=row.release_reason or "terminated", token=token)
            return True
        if not broker_cleanup and row.runtime_state not in ("reclaiming", "quarantined"):
            return False
        pool = session.get(LocalCPUPool, row.worker_id)
        try:
            _remove_owned(pool, row)
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError):
            if row.runtime_state != "quarantined":
                row.runtime_state = "quarantined"
                event(session, job_id, "resource_quarantined", row)
            return False
        row.runtime_state = "terminated"
        event(session, job_id, "container_removed", row, container_id=row.container_id)
        if job.state != "running" or job.lease_token != token:
            released = release(session, job_id, reason=row.release_reason or "terminated", token=token)
            if released and job.state == "queued":
                enrollment = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True)
                if enrollment is not None:
                    enrollment.next_attempt_at = max(enrollment.next_attempt_at, row.released_at)
        return True


def confirm_voluntary_exit(engine, job_id, launch_id, token):
    """Inspect the immutable owned container outside the DB lock, then fence proof."""
    from .preemption import confirm_termination
    with Session(engine) as session:
        request = session.scalar(select(PreemptionRequest).where(PreemptionRequest.victim_job_id == job_id,
            PreemptionRequest.fencing_token == token, PreemptionRequest.launch_id == launch_id))
        if request is None:
            return False
        if request.state in ("termination_confirmed", "completed"):
            return True
        if request.state != "stopping":
            return False
        row = session.get(ResourceReservation, request.reservation_id)
        pool = session.get(LocalCPUPool, request.worker_id)
        if not row.container_id or pool is None:
            return False
        container_id, reservation_id = row.container_id, row.id
        try:
            response = _docker_for(pool, "container", "inspect", container_id)
            if response.returncode:
                return False
            container, = json.loads(response.stdout)
            if (container["Id"] != container_id or (container["Config"].get("Labels") or {}).get("org.tensorramp.owner") != launch_id
                    or container["State"]["Status"] != "exited" or container["State"]["ExitCode"] != 0):
                return False
        except (OSError, RuntimeError, subprocess.TimeoutExpired, KeyError, ValueError):
            return False
    with Session(engine) as session, session.begin():
        return confirm_termination(session, job_id, reservation_id, token, container_id)


def reconcile_containers(engine, worker_id):
    """Reclaim terminated-authority attempts from any supervisor group."""
    from .leases import reconcile_expired
    with Session(engine) as session:
        ids = session.execute(select(ResourceReservation.job_id, ResourceReservation.launch_id,
            ResourceReservation.fencing_token).join(Job, Job.id == ResourceReservation.job_id).where(
            ResourceReservation.worker_id == worker_id, ResourceReservation.state == "claimed",
            or_(Job.state != "running", Job.lease_expires_at <= func.clock_timestamp(),
                ResourceReservation.runtime_state.in_(("reclaiming", "quarantined")),
                ResourceReservation.id.in_(select(PreemptionRequest.reservation_id).where(PreemptionRequest.state == "stopping"))))
            .order_by(ResourceReservation.reserved_at).limit(100)).all()
    for job_id, launch_id, token in ids:
        confirm_voluntary_exit(engine, job_id, launch_id, token)
        with Session(engine) as session, session.begin():
            reconcile_expired(session, job_id)
        reclaim(engine, job_id, launch_id, token)


class ReservedContainerRuntime(LinuxContainerRuntime):
    def __init__(self, image_id, engine, job_id, worker_id, launch_id, token):
        super().__init__(image_id)
        self.engine, self.job_id, self.launch_id, self.token = engine, job_id, launch_id, token
        self.owner = launch_id
        with Session(engine) as session:
            self.pool = session.get(LocalCPUPool, worker_id)
            if self.pool is None:
                raise ValueError("CPU pool not enrolled")
            session.expunge(self.pool)

    def _docker(self, *args):
        return _docker_for(self.pool, *args)

    def launch(self, *, workspace, staging, store, env, stderr):
        if "," in str(staging) or "\n" in str(staging):
            raise ValueError("Unsupported container staging path")
        # Hold the job lock through creation and identity publication. A process
        # cannot start before the identity transaction has committed.
        with Session(self.engine) as session, session.begin():
            job = session.get(Job, self.job_id, with_for_update=True, populate_existing=True)
            row = active_for_job(session, self.job_id)
            now = session.scalar(select(func.clock_timestamp()))
            if (row is None or row.launch_id != self.launch_id or row.fencing_token != self.token
                    or row.runtime_state != "pending" or job.state != "running" or job.lease_expires_at <= now):
                raise RuntimeError("CPU launch authority lost")
            ram = str(row.ram_bytes)
            cpus = f"{row.cpu_millicores // 1000}.{row.cpu_millicores % 1000:03d}"
            container_id = _checked(self._docker("create", "--interactive", "--pull=never",
                "--name", "tensorramp-cpu-" + self.owner, "--label", "org.tensorramp.owner=" + self.owner,
                "--network=none", "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128",
                "--memory=" + ram, "--memory-swap=" + ram, "--cpus=" + cpus,
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
                "--mount", f"type=bind,src={staging},dst=/work", "--env", "HOME=/work",
                "--env", "TMPDIR=/work", self.image_id))
            if not re.fullmatch(r"[0-9a-f]{64}", container_id):
                raise RuntimeError("Invalid container identity")
            row.container_id, row.runtime_state = container_id, "created"
            self.container_id = container_id
            event(session, job.id, "container_created", row, container_id=container_id)
            expired = job.lease_expires_at <= session.scalar(select(func.clock_timestamp()))
        if expired:
            raise RuntimeError("CPU lease expired during container creation")
        # No name-based start: an expired reservation's container may have been
        # removed by reconciliation between commit and this call.
        return subprocess.Popen(["docker", "--host", self.pool.socket, "start", "-ai", container_id],
            cwd=workspace, env=_docker_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            text=True, bufsize=1, close_fds=True)

    def cleanup(self):
        if reclaim(self.engine, self.job_id, self.launch_id, self.token, broker_cleanup=True):
            self.container_id = None

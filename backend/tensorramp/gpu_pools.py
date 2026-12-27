"""Physical NVIDIA GPUs of remote workers: approved devices, what their agent observes, and proof that one is free again.

A GPU is schedulable only while all of this holds: an operator approved its UUID for that worker, the worker's own agent
observed it recently as healthy and unused, and no reservation holds it. A reservation ends only with evidence from the
same agent for the same attempt: the container is gone and nothing uses the device. The database enforces the last rule.
The caller has authenticated the agent and holds its row lock in this transaction.
"""
import re
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from . import nvidia
from .models import GPUObservation, GPURelease, Job, LocalCPUPool, WorkerInventory

ENVIRONMENT = "remote-agent-nvidia"
SIMULATED_ENVIRONMENT = "simulated-nvidia"  # tests only: can never hold a device that nvidia-smi reported, or the reverse
SOURCES = {ENVIRONMENT: "nvidia-smi", SIMULATED_ENVIRONMENT: "simulated"}
ARCHITECTURES = ("x86_64", "amd64")
FRESH_SECONDS = 60  # three of the agent's inventory intervals
MAX_DEVICES = 8
_GENERATION = re.compile(r"[0-9a-f]{64}")


def approved_devices(devices):
    """The operator's explicit list. Each entry: uuid, model, total_bytes, compute_capability."""
    if not 1 <= len(devices) <= MAX_DEVICES or len({device["uuid"] for device in devices}) != len(devices):
        raise ValueError("Approve one to eight distinct GPUs")
    found = []
    for device in devices:
        if not nvidia.UUID.fullmatch(device["uuid"]):
            raise ValueError("A physical GPU is approved by its full UUID")
        precisions = nvidia.precisions(device["compute_capability"])
        if "fp16" not in precisions:
            raise ValueError("The GPU does not support FP16 training")
        found.append({"id": device["uuid"], "vendor": "nvidia", "model": device["model"],
                      "total_vram_bytes": device["total_bytes"], "allocatable_vram_bytes": device["total_bytes"],
                      "compute_capability": device["compute_capability"], "precisions": precisions,
                      "availability": "unavailable"})  # until its agent has observed it
    return found


def _pool(session, agent_id):
    pool = session.scalar(select(LocalCPUPool).where(LocalCPUPool.agent_id == agent_id))
    row = session.get(WorkerInventory, pool.worker_id, populate_existing=True) if pool else None
    return row if row is not None and row.report["execution_environment"] in SOURCES else None


def observe(session, agent_id, report):
    """Store the latest observation of every approved device. A device that was not reported is recorded as missing."""
    row = _pool(session, agent_id)
    if row is None:
        return False
    if report["source"] != SOURCES[row.report["execution_environment"]]:
        raise ValueError("Simulated and physical GPUs cannot be mixed")
    seen = {device["uuid"]: device for device in report["devices"]}
    if len(seen) != len(report["devices"]):
        raise ValueError("Duplicate GPU identity")
    now = session.scalar(select(func.clock_timestamp()))
    for approved in row.report["devices"]:
        device = seen.get(approved["id"])
        if device is None:
            status, reason, details = "missing", report["problem"] or "missing", {}
        else:
            status, reason, details = device["status"], device["reason"], {k: v for k, v in device.items() if k != "uuid"}
            if (device["model"], device["total_bytes"], device["compute_capability"]) != (
                    approved["model"], approved["total_vram_bytes"], approved["compute_capability"]):
                status, reason = "blocked", "identity_mismatch"
        values = dict(agent_id=agent_id, source=report["source"], runtime_generation=report["runtime_generation"],
                      status=status, reason=reason, observed_at=now,
                      report={**details, "driver_version": report["driver_version"], "cuda_version": report["cuda_version"]})
        session.execute(insert(GPUObservation).values(device_id=approved["id"], **values).on_conflict_do_update(
            index_elements=[GPUObservation.device_id], set_=values))
    session.flush()
    return True


def _observation(session, device_id):
    return session.get(GPUObservation, device_id, populate_existing=True)


def ready(session, device_id, now):
    """The last observation is recent and found the device healthy and unused."""
    row = _observation(session, device_id)
    return row is not None and row.status == "ready" and row.observed_at > now - timedelta(seconds=FRESH_SECONDS)


def with_availability(session, devices, now):
    return [{**device, "availability": "available" if ready(session, device["id"], now) else "unavailable"}
            for device in devices]


def _current_generation(session, reservation, evidence):
    """The evidence names the reserved device and comes from the host state that the agent reported last."""
    if evidence is None or evidence["uuid"] != reservation.device_id:
        raise ValueError("Evidence for the reserved GPU is required")
    row, generation = _observation(session, reservation.device_id), evidence["runtime_generation"]
    if row is None or not _GENERATION.fullmatch(generation or "") or generation != row.runtime_generation:
        raise ValueError("Outdated GPU runtime generation")
    return generation


def container_created(session, reservation, evidence):
    if reservation.device_id is None:
        if evidence is not None:
            raise ValueError("This reservation has no GPU")
        return
    reservation.runtime_generation = _current_generation(session, reservation, evidence)


def check_ready(session, reservation, evidence):
    """The agent saw the container's process on the reserved device, on the same boot, runtime and driver it was created on."""
    if reservation.device_id is None:
        if evidence is not None:
            raise ValueError("This reservation has no GPU")
        return
    if _current_generation(session, reservation, evidence) != reservation.runtime_generation:
        raise ValueError("The worker host changed after the container was created")


def record_release(session, agent_id, reservation, container_id, evidence):
    """Store what is proven so far. Returns the record: its device_confirmed_at stays empty until the device is clear too.

    The container is already proven gone when this is called. That alone never frees the GPU.
    """
    generation = _current_generation(session, reservation, evidence)
    now = session.scalar(select(func.clock_timestamp()))
    row = session.get(GPURelease, reservation.id, with_for_update=True, populate_existing=True)
    if row is None:
        row = GPURelease(reservation_id=reservation.id, device_id=reservation.device_id, agent_id=agent_id,
                         attempt_id=reservation.attempt_id, fencing_token=reservation.fencing_token,
                         container_id=container_id, runtime_generation=generation, workload_ended_at=now)
        session.add(row)
    elif row.device_confirmed_at is None:
        row.runtime_generation = generation
    if evidence["clear"] and row.device_confirmed_at is None:
        row.device_confirmed_at = now
    session.flush()
    return row


def require_device(session, job_id, token, hardware):
    """A result must name the reserved GPU. This catches mistakes; the reservation, not the result, is the authority."""
    from .resources import active_for_job
    row = active_for_job(session, job_id)
    if (row is None or row.fencing_token != token or row.device_id is None
            or hardware.get("selected_gpu_uuid") != row.device_id or hardware.get("assigned_gpu_uuids") != [row.device_id]):
        raise ValueError("The result does not come from the reserved GPU")


def lifecycle(session, reservation):
    """Where a physical GPU reservation stands, in words an operator can act on."""
    if reservation.state == "released":
        return "released"
    if reservation.state == "reserved":
        return "reserved"
    evidence = session.get(GPURelease, reservation.id)
    if reservation.runtime_state == "quarantined":
        return "quarantined, workload ended" if evidence else "quarantined, state unknown"
    if evidence is not None and evidence.device_confirmed_at is not None:
        return "safe to release"
    if evidence is not None:
        return "workload ended, device not confirmed"
    if reservation.runtime_state == "reclaiming":
        return "termination requested"
    job = session.get(Job, reservation.job_id)
    now = session.scalar(select(func.clock_timestamp()))
    if job.state == "running" and job.lease_token == reservation.fencing_token and job.lease_expires_at > now:
        return "running" if reservation.runtime_state == "running" else "starting"
    return "state unknown"

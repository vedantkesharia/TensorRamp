"""Opt-in local job supervision using PostgreSQL as execution authority."""
import json
import logging
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, TimeoutError as SQLTimeoutError
from sqlalchemy.orm import Session

from .domain import Manifest
from .leases import reconcile_expired, supervised_retry_delay
from .managed_workloads import CPU_RUNTIME, GPU_RUNTIME
from .models import Job, SupervisedJob, SupervisorGroup, ResourceReservation, LocalCPUPool, SchedulingPool
from .snapshot_lifecycle import _root
from .worker_runtime import worker_runtime
from . import resources, admission, oplog


def enroll(session, job_id, group_id, *, retry_base_seconds=1, cpu_request=None, tenant_id=None, estimated_cost_microusd=0, base_priority=0, eligible_at=None, deadline_at=None):
    job_id, group_id = str(UUID(job_id)), str(UUID(group_id))
    if type(base_priority) is not int or not 0 <= base_priority <= 100:
        raise ValueError("Priority must be an integer between 0 and 100")
    for timestamp in (eligible_at, deadline_at):
        if timestamp is not None and (not isinstance(timestamp, datetime) or timestamp.utcoffset() is None):
            raise ValueError("Scheduling dates require timezone-aware timestamps")
    if eligible_at is not None and deadline_at is not None and deadline_at < eligible_at:
        raise ValueError("Deadline precedes eligibility")
    if type(retry_base_seconds) is not int or not 0 <= retry_base_seconds <= 3600:
        raise ValueError("Invalid retry backoff")
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
    if job is None or job.state != "queued":
        raise ValueError("Only queued jobs can be enrolled")
    from .managed_workloads import classify, is_llm_manifest
    manifest = Manifest.model_validate(job.specification)
    group = session.get(SupervisorGroup, group_id)
    if is_llm_manifest(manifest):
        classify(manifest, runtime_name=group.runtime if group is not None else None)
    if cpu_request is not None:
        from .resource_contracts import ResourceRequirements
        cpu_request = ResourceRequirements.model_validate(cpu_request)
        if cpu_request.gpu_count or cpu_request.ram_bytes < 6 * 1024**2 or cpu_request.workload_type != "training" or resources.requirements(job) is not None:
            raise ValueError("CPU enrollment requires a legacy CPU training manifest and positive RAM")
        cpu_request = cpu_request.model_dump(mode="json")
    if tenant_id is not None:
        tenant_id = str(UUID(tenant_id))
        if cpu_request is None and resources.requirements(job) is None:
            raise ValueError("Tenant accounting requires resource-backed enrollment")
    if (type(estimated_cost_microusd) is not int or not 0 <= estimated_cost_microusd <= 2**63 - 1
            or (estimated_cost_microusd and (tenant_id is None or cpu_request is not None
                or (group is not None and group.runtime == CPU_RUNTIME)))):
        raise ValueError("Nonzero estimates need a tenant and a GPU request")
    existing = session.get(SupervisedJob, job_id, with_for_update=True)
    if existing is not None:
        if (existing.group_id, existing.retry_base_seconds, existing.cpu_request, existing.tenant_id, existing.estimated_cost_microusd) != (group_id, retry_base_seconds, cpu_request, tenant_id, estimated_cost_microusd):
            raise ValueError("Conflicting supervision enrollment")
        if (existing.base_priority != base_priority or existing.deadline_at != deadline_at
                or (eligible_at is not None and existing.eligible_at != eligible_at)):
            raise ValueError("Conflicting scheduling attributes")
        return job_id
    now = session.scalar(select(func.clock_timestamp()))
    eligible_at = eligible_at or now
    session.add(SupervisedJob(job_id=job_id, group_id=group_id, retry_base_seconds=retry_base_seconds,
                              launch_count=job.lease_token, cpu_request=cpu_request, tenant_id=tenant_id,
                              estimated_cost_microusd=estimated_cost_microusd, base_priority=base_priority,
                              submitted_at=job.created_at, eligible_at=eligible_at,
                              next_attempt_at=max(now, eligible_at), deadline_at=deadline_at))
    admission.event(session, job_id, "job_enrolled", tenant_id=tenant_id, group_id=group_id,
                    arrival_at=job.created_at.isoformat())
    return job_id


def _directory(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("Expected an existing canonical directory")
    return path


def _directories(store, staging, logs):
    store = _root(store)
    staging, logs = _directory(staging), _directory(logs)
    workspace = Path(__file__).resolve().parents[2]
    paths = (store, staging, logs)
    if any(not p.is_relative_to(workspace) for p in paths):
        raise ValueError("Supervisor directories must be within the workspace")
    if any(a == b or a in b.parents or b in a.parents for i, a in enumerate(paths) for b in paths[i + 1:]):
        raise ValueError("Supervisor directories must be disjoint")
    # Apply the same protected-evidence exclusions to all supervisor-owned directories.
    for path in paths:
        _root(path)
    return paths


def _job_ids(engine, group_id):
    with Session(engine) as session:
        return list(session.scalars(select(SupervisedJob.job_id).join(
            Job, Job.id == SupervisedJob.job_id).where(
            SupervisedJob.group_id == group_id, Job.state.in_(("queued", "running")))
            .order_by(SupervisedJob.job_id)))


def _reconcile(engine, job_id):
    with Session(engine) as session, session.begin():
        job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
        item = session.get(SupervisedJob, job_id, with_for_update=True)
        if job is None or item is None:
            raise ValueError("Supervised job disappeared")
        state = reconcile_expired(session, job_id)
        return state


def _ensure_group(engine, group_id, store, staging, logs, runtime, image_id, concurrency, cpu_worker_id=None, scheduler_pool_id=None, preemption_capable=False):
    settings = {"store": str(store), "staging": str(staging), "logs": str(logs),
                "runtime": runtime, "image_id": image_id, "concurrency": concurrency, "cpu_worker_id": cpu_worker_id, "scheduler_pool_id": scheduler_pool_id, "preemption_capable": preemption_capable}
    with Session(engine) as session, session.begin():
        if scheduler_pool_id is not None:
            from .models import WorkerInventory
            pool = session.get(SchedulingPool, scheduler_pool_id)
            inventory = session.get(WorkerInventory, scheduler_pool_id)
            if pool is None or inventory is None or not (
                (runtime == CPU_RUNTIME and cpu_worker_id == scheduler_pool_id) or
                (runtime == GPU_RUNTIME and cpu_worker_id == scheduler_pool_id and resources._physical_gpus(inventory)) or
                (runtime == "simulated-gpu" and inventory.report["classification"] == "simulated")):
                raise ValueError("Scheduling pool does not match group runtime")
        session.execute(insert(SupervisorGroup).values(id=group_id, **settings)
                        .on_conflict_do_nothing(index_elements=[SupervisorGroup.id]))
        group = session.get(SupervisorGroup, group_id, with_for_update=True)
        if any(getattr(group, key) != value for key, value in settings.items()):
            raise ValueError("Supervisor group configuration differs from persisted configuration")


def _active_in_session(session, group_id, now):
    rows = session.execute(select(Job.state, SupervisedJob.launch_id, SupervisedJob.launch_expires_at)
                           .join(SupervisedJob, SupervisedJob.job_id == Job.id)
                           .where(SupervisedJob.group_id == group_id)).all()
    return sum(state == "running" or (state == "queued" and launch_id is not None
               and expiry is not None and expiry > now) for state, launch_id, expiry in rows)


def _active_counts_in_session(session, group_ids, now):
    """Count active executions for multiple groups in one database snapshot."""
    if not group_ids:
        return {}
    rows = session.execute(
        select(SupervisedJob.group_id, func.count())
        .join(Job, SupervisedJob.job_id == Job.id)
        .where(
            SupervisedJob.group_id.in_(group_ids),
            (Job.state == "running") | (
                (Job.state == "queued") & SupervisedJob.launch_id.is_not(None)
                & (SupervisedJob.launch_expires_at > now)
            ),
        )
        .group_by(SupervisedJob.group_id)
    ).all()
    return dict(rows)


def _reserve(engine, job_id, group_id, startup_seconds):
    with engine.connect().execution_options(isolation_level="READ COMMITTED") as connection, \
            Session(bind=connection) as session, session.begin():
        return _reserve_in_session(session, job_id, group_id, startup_seconds)


def _reserve_in_session(session, job_id, group_id, startup_seconds, *, pool_id=None,
                        placement="first_fit", competing_requests=(), compatibility_demand=None,
                        selection=None, durable_dispatch=False):
    group = session.get(SupervisorGroup, group_id, with_for_update=True)
    if group is None:
        raise ValueError("Unknown supervisor group")
    if group.scheduler_pool_id != pool_id:
        raise ValueError("Policy-bound group requires pool scheduling")
    now = session.scalar(select(func.clock_timestamp()))
    if _active_in_session(session, group_id, now) >= group.concurrency:
        return None
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    item = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True)
    if job is None or item is None or item.group_id != group_id:
        raise ValueError("Supervised job disappeared")
    now = session.scalar(select(func.clock_timestamp()))
    if job.state != "queued":
        return None
    from .managed_workloads import classify, is_llm_manifest
    manifest = Manifest.model_validate(job.specification)
    workload_kind = None
    if is_llm_manifest(manifest):
        workload_kind = classify(manifest, runtime_name=group.runtime)
    if item.launch_id is not None:
        if item.launch_expires_at is None:
            raise ValueError("Invalid launch reservation")
        if item.launch_expires_at > now:
            return None
        resources.release(session, job_id, reason="startup_expired", launch_id=item.launch_id)
        now = session.scalar(select(func.clock_timestamp()))
        item.next_attempt_at = max(item.next_attempt_at, now, item.launch_expires_at
                                   + timedelta(seconds=supervised_retry_delay(item)))
        item.launch_id = item.launch_worker_id = item.launch_expires_at = None
    if item.next_attempt_at > now:
        return None
    if item.launch_count - item.preemptions_completed >= job.max_attempts:
        job.state = "failed"
        oplog.stage(session, "job_failed", job_id=job_id, fencing_token=job.lease_token, reason="attempts_exhausted")
        return {"exhausted": True, "job_id": job_id}
    request = resources.requirements(job)
    launch_id = str(uuid4())
    if resources.active_for_job(session, job_id) is not None:
        return None
    if group.runtime == GPU_RUNTIME:
        if (group.cpu_worker_id is None or request is None or item.cpu_request is not None
                or workload_kind != "llm-fixture" or request.gpu_count != 1):
            return None
        reservation = resources.allocate(session, job, launch_id, request, cpu_worker_id=group.cpu_worker_id,
            enrollment=item, pool_id=pool_id, placement=placement, competing_requests=competing_requests,
            compatibility_demand=compatibility_demand)
        if reservation is None:
            return None
        worker_id = reservation.worker_id
    elif group.runtime == CPU_RUNTIME:
        from .resource_contracts import ResourceRequirements
        if group.cpu_worker_id is None:
            return None
        if item.cpu_request is None:
            if (request is None or workload_kind != "llm-fixture" or request.gpu_count
                    or request.min_vram_bytes or request.precisions or request.gpu_vendor
                    or request.gpu_model or request.ram_bytes <= 0
                    or request.workload_type != "training"):
                return None
        else:
            if request is not None:
                return None
            request = ResourceRequirements.model_validate(item.cpu_request)
        reservation = resources.allocate(session, job, launch_id, request, cpu_worker_id=group.cpu_worker_id,
            enrollment=item, pool_id=pool_id, placement=placement, competing_requests=competing_requests,
            compatibility_demand=compatibility_demand)
        if reservation is None:
            return None
        worker_id = reservation.worker_id
    elif group.runtime == "simulated-gpu":
        if request is None:
            return None
        reservation = resources.allocate(session, job, launch_id, request, enrollment=item, pool_id=pool_id,
            placement=placement, competing_requests=competing_requests, compatibility_demand=compatibility_demand)
        if reservation is None:
            return None
        worker_id = reservation.worker_id
    else:
        if request is not None or item.cpu_request is not None or item.tenant_id is not None:
            return None
        worker_id = str(uuid4())
    if selection is not None:
        item.queued_age_us = selection["wait_us"]
        item.last_effective_priority = selection["effective_priority"]
        item.last_policy_version = selection["policy_version"]
        admission.event(session, job_id, "policy_selected", reservation, **selection)
    item.launch_count += 1
    item.launch_id, item.launch_worker_id = launch_id, worker_id
    item.launch_expires_at = session.scalar(select(func.clock_timestamp())) + timedelta(seconds=startup_seconds)
    if durable_dispatch:
        if group.runtime not in (CPU_RUNTIME, GPU_RUNTIME):
            raise ValueError("Durable dispatch requires a physical reservation")
        from .dispatch import create
        create(session, job, item, reservation)
    return {"job_id": job_id, "launch_id": item.launch_id, "worker_id": item.launch_worker_id,
            "launch_count": item.launch_count}

def _release_unclaimed(engine, launch):
    with Session(engine) as session, session.begin():
        job = session.scalar(select(Job).where(Job.id == launch["job_id"]).with_for_update())
        item = session.get(SupervisedJob, launch["job_id"], with_for_update=True)
        if job and item and job.state == "queued" and item.launch_id == launch["launch_id"]:
            if "dispatch_id" in launch:
                from .models import Dispatch
                dispatch = session.get(Dispatch, launch["dispatch_id"], with_for_update=True)
                if (dispatch is None or dispatch.state != "claimed" or
                        dispatch.owner_id != launch["dispatch_owner"] or dispatch.epoch != launch["dispatch_epoch"] or
                        dispatch.owner_expires_at <= session.scalar(select(func.clock_timestamp()))):
                    return
                dispatch.state = "abandoned"
                oplog.stage(session, "dispatch_abandoned", job_id=job.id, dispatch_id=dispatch.id,
                            worker_id=dispatch.worker_id, dispatch_epoch=dispatch.epoch, reason="launch_failed")
            now = session.scalar(select(func.clock_timestamp()))
            resources.release(session, job.id, reason="launch_failed", launch_id=item.launch_id)
            item.launch_id = item.launch_worker_id = item.launch_expires_at = None
            item.next_attempt_at = max(session.scalar(select(func.clock_timestamp())),
                                       now + timedelta(seconds=supervised_retry_delay(item)))


def _active(engine, group_id):
    with Session(engine) as session:
        now = session.scalar(select(func.clock_timestamp()))
        return _active_in_session(session, group_id, now)


def run_watch(stop, command, *, restart_seconds=1.0, max_restarts=5, on_event=None):
    if (isinstance(restart_seconds, bool) or not isinstance(restart_seconds, (int, float))
            or not math.isfinite(restart_seconds) or not 0.1 <= restart_seconds <= 60):
        raise ValueError("Invalid supervisor restart delay")
    if type(max_restarts) is not int or not 0 <= max_restarts <= 100:
        raise ValueError("Invalid supervisor restart limit")
    def emit(kind, **fields):
        if on_event is not None:
            on_event({"type": kind, "time": datetime.now(timezone.utc).isoformat(), **fields})
    restarts = 0
    while not stop.is_set():
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, close_fds=True)
        emit("supervisor_process_started", pid=process.pid, restart_count=restarts)
        try:
            while process.poll() is None and not stop.wait(0.1):
                pass
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        emit("supervisor_process_exited", pid=process.pid, exit_code=process.returncode)
        if stop.is_set():
            return
        if restarts >= max_restarts:
            raise RuntimeError("Supervisor restart limit exhausted")
        restarts += 1
        stop.wait(min(60, restart_seconds * (2 ** min(restarts - 1, 8))))


def _spawn(launch, *, store, staging, logs, runtime, image_id, lease_seconds, heartbeat_seconds,
           checkpoint_pause_seconds):
    workspace = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-m", "tensorramp.supervisor", "worker",
               "--job-id", launch["job_id"], "--worker-id", launch["worker_id"],
               "--supervised-launch-id", launch["launch_id"], "--store", str(store),
               "--staging-root", str(staging), "--runtime", runtime,
               "--lease-seconds", str(lease_seconds), "--heartbeat-seconds", str(heartbeat_seconds),
               "--checkpoint-pause-seconds", str(checkpoint_pause_seconds)]
    if image_id is not None:
        command.extend(["--image-id", image_id])
    if "dispatch_id" in launch:
        command.extend(["--dispatch-owner", launch["dispatch_owner"],
                        "--dispatch-epoch", str(launch["dispatch_epoch"]),
                        "--dispatch-receiver-group", launch["receiver_group_id"]])
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ["HOME"],
           "TMPDIR": str(staging), "PYTHONPATH": os.pathsep.join((str(workspace / "backend"), str(workspace / "ml"))),
           "TENSORRAMP_DATABASE_URL": os.environ["TENSORRAMP_DATABASE_URL"], "HF_HUB_OFFLINE": "1",
           "HF_DATASETS_OFFLINE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    if "TENSORRAMP_LOG_LEVEL" in os.environ:
        env["TENSORRAMP_LOG_LEVEL"] = os.environ["TENSORRAMP_LOG_LEVEL"]
    log_id = launch["launch_id"] + ("-" + str(launch["dispatch_epoch"]) if "dispatch_id" in launch else "")
    with (logs / (log_id + ".jsonl")).open("x") as output, \
            (logs / (log_id + ".stderr")).open("x") as errors:
        return subprocess.Popen(command, cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=errors, close_fds=True)


def run_service(engine, stop, *, group_id, store, staging, logs, runtime="macos-sandbox", image_id=None,
                concurrency=1, interval_seconds=0.2, lease_seconds=30, heartbeat_seconds=1.0,
                startup_seconds=20, checkpoint_pause_seconds=0, on_event=None, cpu_worker_id=None, scheduler_pool_id=None):
    group_id = str(UUID(group_id))
    if type(concurrency) is not int or not 1 <= concurrency <= 16:
        raise ValueError("Invalid supervisor concurrency")
    if (isinstance(interval_seconds, bool) or not isinstance(interval_seconds, (int, float))
            or not math.isfinite(interval_seconds) or not 0.05 <= interval_seconds <= 60):
        raise ValueError("Invalid polling interval")
    if type(startup_seconds) is not int or not 1 <= startup_seconds <= 300:
        raise ValueError("Invalid broker startup timeout")
    if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
        raise ValueError("Invalid lease duration")
    if (isinstance(heartbeat_seconds, bool) or not isinstance(heartbeat_seconds, (int, float))
            or not math.isfinite(heartbeat_seconds) or not 0 < heartbeat_seconds < lease_seconds / 3):
        raise ValueError("Invalid heartbeat interval")
    if (isinstance(checkpoint_pause_seconds, bool) or not isinstance(checkpoint_pause_seconds, (int, float))
            or not math.isfinite(checkpoint_pause_seconds) or not 0 <= checkpoint_pause_seconds < lease_seconds / 3):
        raise ValueError("Invalid checkpoint pause")
    store, staging, logs = _directories(store, staging, logs)
    preemption_capable = False
    if runtime == "resource-cpu":
        from .physical_cpu import refresh_pool, reconcile_containers, validate_pool_image
        cpu_worker_id = str(UUID(cpu_worker_id))
        refresh_pool(engine, cpu_worker_id)
        preemption_capable = validate_pool_image(engine, cpu_worker_id, image_id)
    else:
        if cpu_worker_id is not None:
            raise ValueError("CPU pool requires resource-cpu runtime")
        worker_runtime(runtime, image_id).validate()
    _ensure_group(engine, group_id, store, staging, logs, runtime, image_id, concurrency, cpu_worker_id, scheduler_pool_id, preemption_capable)
    next_refresh = time.monotonic() + 30
    children = {}
    dispatcher_id = str(uuid4())
    def emit(kind, **fields):
        if on_event is not None:
            on_event({"type": kind, "time": datetime.now(timezone.utc).isoformat(),
                      "group_id": group_id, **fields})
    lock_name = "tensorramp.local-supervisor." + group_id
    with engine.connect() as leader:
        if not leader.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:name, 0))"), {"name": lock_name}):
            emit("supervisor_busy")
            return
        leader.commit()
        try:
            emit("supervisor_started")
            errors = 0
            while not stop.is_set():
                try:
                    leader.execute(text("SELECT 1"))
                    leader.commit()
                    for launch_id, (process, launch) in list(children.items()):
                        code = process.poll()
                        if code is not None:
                            _release_unclaimed(engine, launch)
                            emit("broker_exited", job_id=launch["job_id"], launch_id=launch_id, exit_code=code)
                            del children[launch_id]
                    ids = _job_ids(engine, group_id)
                    for job_id in ids:
                        try:
                            state = _reconcile(engine, job_id)
                            if state is not None:
                                emit("attempt_reconciled", job_id=job_id, state=state)
                        except (OperationalError, SQLTimeoutError):
                            raise
                        except Exception as error:
                            emit("job_error", job_id=job_id, error_type=type(error).__name__)
                    if runtime == "resource-cpu":
                        reconcile_simulated_reservations(engine)
                        reconcile_containers(engine, cpu_worker_id)
                        if time.monotonic() >= next_refresh:
                            refresh_pool(engine, cpu_worker_id)
                            next_refresh = time.monotonic() + 30
                    capacity = max(0, min(concurrency - _active(engine, group_id),
                                          concurrency - len(children)))
                    # Pool-bound groups rank globally; this service dispatches only its own launches.
                    for job_id in (range(max(0, concurrency - len(children))) if scheduler_pool_id else ids):
                        if stop.is_set():
                            break
                        try:
                            launch = None
                            use_dispatch = scheduler_pool_id is not None and runtime == "resource-cpu"
                            if use_dispatch:
                                from .dispatch import claim_next
                                launch = claim_next(engine, group_id, dispatcher_id, startup_seconds,
                                    exclude=[entry[1]["dispatch_id"] for entry in children.values() if "dispatch_id" in entry[1]])
                            if launch is None and capacity == 0:
                                break
                            if scheduler_pool_id:
                                if launch is None:
                                    from .scheduling import reserve_next
                                    reserved = reserve_next(engine, group_id, startup_seconds,
                                        poll_seconds=max(5, int(interval_seconds * 3) + 1), durable_dispatch=use_dispatch)
                                    if reserved and reserved.get("exhausted"):
                                        emit("attempts_exhausted", job_id=reserved["job_id"])
                                        continue
                                    launch = (claim_next(engine, group_id, dispatcher_id, startup_seconds,
                                        exclude=[entry[1]["dispatch_id"] for entry in children.values() if "dispatch_id" in entry[1]])
                                        if reserved and use_dispatch else reserved)
                            else:
                                launch = _reserve(engine, job_id, group_id, startup_seconds)
                            if launch is None:
                                if scheduler_pool_id:
                                    break
                                continue
                            job_id = launch["job_id"]
                            if launch.get("exhausted"):
                                emit("attempts_exhausted", job_id=job_id)
                                continue
                            try:
                                process = _spawn(launch, store=store, staging=staging, logs=logs,
                                                 runtime=runtime, image_id=image_id, lease_seconds=lease_seconds,
                                                 heartbeat_seconds=heartbeat_seconds,
                                                 checkpoint_pause_seconds=checkpoint_pause_seconds)
                            except (OSError, ValueError) as error:
                                _release_unclaimed(engine, launch)
                                emit("broker_start_failed", job_id=job_id, error_type=type(error).__name__)
                                continue
                            children[launch["launch_id"]] = (process, launch)
                            emit("broker_started", **launch, pid=process.pid)
                            capacity = max(0, capacity - 1)
                            with Session(engine) as session, session.begin():
                                reservation = session.scalar(select(ResourceReservation).where(
                                    ResourceReservation.launch_id == launch["launch_id"]))
                                if reservation is not None:
                                    admission.event(session, job_id, "broker_dispatched", reservation)
                        except (OperationalError, SQLTimeoutError):
                            raise
                        except Exception as error:
                            emit("job_error", job_id=job_id, error_type=type(error).__name__)
                    errors = 0
                    stop.wait(interval_seconds)
                except (OperationalError, SQLTimeoutError) as error:
                    errors += 1
                    emit("supervisor_database_error", error_type=type(error).__name__, consecutive_errors=errors)
                    oplog.observed("control_plane_database_error", level=logging.ERROR,
                                   error_class=type(error).__name__)
                    if leader.invalidated:
                        raise RuntimeError("Supervisor leadership connection lost") from error
                    stop.wait(min(30, interval_seconds * (2 ** min(errors - 1, 8))))
        finally:
            for process, _ in children.values():
                if process.poll() is None:
                    process.terminate()
            deadline = time.monotonic() + 10
            for process, _ in children.values():
                try:
                    process.wait(timeout=max(0.1, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            emit("supervisor_stopped")
            leader.rollback()
            leader.execute(text("SELECT pg_advisory_unlock(hashtextextended(:name, 0))"), {"name": lock_name})
            leader.commit()


def configure_simulated_group(engine, group_id, concurrency=1, scheduler_pool_id=None):
    """Bind a group to control-plane simulation; it has no runtime directories."""
    group_id = str(UUID(group_id))
    if type(concurrency) is not int or not 1 <= concurrency <= 16:
        raise ValueError("Invalid simulation concurrency")
    _ensure_group(engine, group_id, "", "", "", "simulated-gpu", None, concurrency, scheduler_pool_id=scheduler_pool_id)
    return group_id


def reconcile_simulated_reservations(engine, *, batch_size=100, worker_ids=None):
    """Reconcile expired authority across groups, or only for the given workers. Physical containers retain
    their reservations until the separate runtime reclaimer proves removal.
    """
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Invalid reconciliation batch size")
    with Session(engine) as session:
        ids = list(session.scalars(select(ResourceReservation.job_id)
            .join(Job, Job.id == ResourceReservation.job_id)
            .join(SupervisedJob, SupervisedJob.job_id == Job.id)
            .where(
                ((ResourceReservation.state == "reserved") &
                 (SupervisedJob.launch_expires_at <= func.clock_timestamp())) |
                ((ResourceReservation.state == "claimed") &
                 (Job.lease_expires_at <= func.clock_timestamp())),
                ResourceReservation.worker_id.in_(worker_ids) if worker_ids is not None else true())
            .order_by(ResourceReservation.job_id).limit(batch_size)))
    for job_id in ids:
        with Session(engine) as session, session.begin():
            job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
            item = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True)
            row = resources.active_for_job(session, job_id)
            if row is None or item is None or job is None:
                continue
            now = session.scalar(select(func.clock_timestamp()))
            if row.state == "reserved" and job.state == "queued" and row.launch_id == item.launch_id and item.launch_expires_at is not None and item.launch_expires_at <= now:
                resources.release(session, job_id, reason="startup_expired", launch_id=row.launch_id)
                item.next_attempt_at = max(item.next_attempt_at, row.released_at, item.launch_expires_at + timedelta(seconds=supervised_retry_delay(item)))
                item.launch_id = item.launch_worker_id = item.launch_expires_at = None
            elif row.state == "claimed" and job.state == "running":
                reconcile_expired(session, job_id)


def reconcile_unavailable_simulated_launches(engine, pool_id, *, batch_size=100):
    """Release unstarted simulated launches whose selected inventory is unavailable."""
    from .models import SchedulingPoolMember, WorkerInventory
    with Session(engine) as session:
        ids = list(session.scalars(select(ResourceReservation.job_id)
            .join(SchedulingPoolMember, SchedulingPoolMember.worker_id == ResourceReservation.worker_id)
            .join(WorkerInventory, WorkerInventory.worker_id == ResourceReservation.worker_id)
            .where(SchedulingPoolMember.pool_id == pool_id, ResourceReservation.state == "reserved",
                   ResourceReservation.runtime_state.is_(None),
                   WorkerInventory.report["classification"].as_string() == "simulated",
                   (WorkerInventory.report["health"].as_string() != "healthy") |
                   (WorkerInventory.reported_at <= func.clock_timestamp() -
                    timedelta(seconds=resources.FRESH_SECONDS)))
            .order_by(ResourceReservation.job_id).limit(batch_size)))
    for job_id in ids:
        with Session(engine) as session, session.begin():
            job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
            item = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True)
            row = resources.active_for_job(session, job_id)
            if (job is None or item is None or row is None or job.state != "queued"
                    or row.state != "reserved" or row.runtime_state is not None
                    or item.launch_id != row.launch_id):
                continue
            inventory = session.get(WorkerInventory, row.worker_id, with_for_update=True, populate_existing=True)
            now = session.scalar(select(func.clock_timestamp()))
            if inventory is None or inventory.report["classification"] != "simulated":
                continue
            if resources._fresh(inventory, now):
                continue
            resources.release(session, job_id, reason="worker_unavailable", launch_id=row.launch_id)
            item.launch_id = item.launch_worker_id = item.launch_expires_at = None
            item.next_attempt_at = max(item.next_attempt_at, now)


def reserve_next_simulated(engine, group_id, startup_seconds=30):
    """Discover explicitly enrolled jobs in FIFO order and reserve the first fit."""
    if type(startup_seconds) is not int or not 1 <= startup_seconds <= 300:
        raise ValueError("Invalid startup duration")
    with Session(engine) as session:
        group = session.get(SupervisorGroup, group_id)
        if group is None or group.runtime != "simulated-gpu":
            raise ValueError("Expected an explicitly configured simulated GPU group")
    reconcile_simulated_reservations(engine)
    if group.scheduler_pool_id is not None:
        reconcile_unavailable_simulated_launches(engine, group.scheduler_pool_id)
        from .scheduling import reserve_next
        return reserve_next(engine, group_id, startup_seconds)
    for job_id in _job_ids(engine, group_id):
        _reconcile(engine, job_id)
    with Session(engine) as session:
        ids = list(session.scalars(select(Job.id).join(SupervisedJob, SupervisedJob.job_id == Job.id)
                   .where(SupervisedJob.group_id == group_id, Job.state == "queued")
                   .order_by(Job.created_at, Job.id)))
    for job_id in ids:
        launch = _reserve(engine, job_id, group_id, startup_seconds)
        if launch and not launch.get("exhausted"):
            return launch
    return None

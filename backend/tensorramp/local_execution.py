"""Experimental macOS local CPU worker broker; no database access in the worker."""
import json
import math
import os
import platform
import queue
import subprocess
import threading
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tensorramp.domain import Manifest
from . import oplog
from .checkpoints import copy_for_recovery, latest_for_recovery, publish
from .leases import claim, register_worker, renew
from .managed_results import publish_final_result
from .models import Job, ManagedCheckpoint, ResourceReservation
from .worker_runtime import sandbox_profile as _sandbox_profile, worker_runtime

_MAX_MESSAGE = 65536


def _duration(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid worker duration")
    return value


def _directory(path):
    path = Path(path)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Expected an existing non-symlink directory")
    return path.resolve()


def _terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class LocalWorker:
    def __init__(self, engine, process, stderr, staging, store, job_id, worker_id,
                 token, manifest, workload_kind, parent_id, start_step, lease_seconds, heartbeat_seconds,
                 on_event, runtime, acknowledged_dispatch=None, worker_authorization=None):
        self.engine, self.process, self.stderr = engine, process, stderr
        self.staging, self.store = staging, store
        self.job_id, self.worker_id, self.token = job_id, worker_id, token
        self.manifest, self.workload_kind = manifest, workload_kind
        self.parent_id, self.start_step = parent_id, start_step
        self.lease_seconds, self.heartbeat_seconds = lease_seconds, heartbeat_seconds
        self.on_event = on_event
        self.runtime = runtime
        self.acknowledged_dispatch = acknowledged_dispatch
        self.worker_authorization = worker_authorization
        self._running = False
        self.held_id = None  # the last checkpoint of an LLM job, published together with the result
        self.startup_timeout = None  # longer limit for the first message only
        self.initialization_seconds = None

    def _starting(self):
        """Called while a new workload has not said anything yet."""

    def emit(self, event_type, **fields):
        if self.on_event:
            self.on_event({"type": event_type, "time": datetime.now(timezone.utc).isoformat(),
                           "job_id": self.job_id, "worker_id": self.worker_id,
                           "fencing_token": self.token, **fields})

    def close(self):
        try:
            try:
                _terminate(self.process)
            finally:
                self.runtime.cleanup()
        finally:
            self.process.stdin.close()
            self.process.stdout.close()
            self.stderr.close()

    @staticmethod
    def _repeated(operation):
        """Run one transaction, and again after a short fault of the database: a deadlock, or a lost connection.

        Only for operations that change nothing when they had already succeeded. Lease and token are checked each time, so a
        repetition cannot bring back authority. Every other error is final.
        """
        for pause in (0.1, 0.4, None):
            try:
                return operation()
            except DBAPIError as error:
                if pause is None or not (error.connection_invalidated or getattr(error.orig, "sqlstate", None) in ("40P01", "40001")):
                    raise
                oplog.observed("control_plane_database_error", error_class=type(error.orig).__name__)
                time.sleep(pause)

    # The control-plane operations of one attempt. A remote agent replaces them with authenticated requests.
    def _ready(self, restore_seconds):
        if getattr(self.runtime, "launch_id", None) is None:
            return
        from .resources import active_for_job, mark_running
        with Session(self.engine) as session, session.begin():
            job = session.get(Job, self.job_id, with_for_update=True, populate_existing=True)
            reservation = active_for_job(session, self.job_id)
            if (job is None or job.state != "running" or job.lease_token != self.token
                    or job.lease_expires_at <= session.scalar(select(func.clock_timestamp()))
                    or reservation is None or reservation.fencing_token != self.token
                    or reservation.runtime_state != "created"):
                raise RuntimeError("Worker ready without current container authority")
            mark_running(session, job, reservation, self.start_step, restore_seconds)

    def _renew(self):
        with Session(self.engine) as session, session.begin():
            if self.acknowledged_dispatch is None:
                renewed = renew(session, self.job_id, self.worker_id, self.token, self.lease_seconds)
            else:
                from .worker_auth import authenticate
                from .worker_dispatch import renew as renew_dispatch
                agent = authenticate(session, self.worker_authorization)
                dispatch = self.acknowledged_dispatch
                renewed = (
                    agent is not None and agent.id == dispatch["agent_id"]
                    and renew_dispatch(
                        session, agent.id, dispatch["dispatch_id"], dispatch["owner_id"],
                        dispatch["epoch"], self.token,
                    )
                )
            if not renewed:
                raise RuntimeError("Worker lease or dispatch authority lost")

    def _publish(self, step, source, checkpoint_id):
        with Session(self.engine) as session, session.begin():
            publish(session, job_id=self.job_id, worker_id=self.worker_id, token=self.token,
                    checkpoint_id=checkpoint_id, parent_id=self.parent_id, source=source, store=self.store)
            if session.get(ManagedCheckpoint, checkpoint_id).step != step:
                raise ValueError("Worker checkpoint step mismatch")
        return checkpoint_id

    def _pause_request(self, checkpoint_id):
        from .preemption import accept_checkpoint
        with Session(self.engine) as session, session.begin():
            return accept_checkpoint(session, self.job_id, self.worker_id, self.token, checkpoint_id)

    def _confirm_exit(self):
        from .physical_cpu import confirm_voluntary_exit
        return confirm_voluntary_exit(self.engine, self.job_id, self.runtime.launch_id, self.token)

    def _complete(self, event):
        with Session(self.engine) as session, session.begin():
            if self.workload_kind == "llm-fixture":
                from .managed_results import publish_llm_completion
                return publish_llm_completion(
                    session, job_id=self.job_id, worker_id=self.worker_id,
                    token=self.token, checkpoint_id=self.held_id, parent_id=self.parent_id,
                    bundle=self.staging / "llm-output", store=self.store,
                )
            return publish_final_result(
                session, job_id=self.job_id, worker_id=self.worker_id, token=self.token,
                checkpoint_id=self.parent_id, validation=event["validation"],
            )

    def _abort(self, error):
        if getattr(self.runtime, "preemption_capable", False):
            from .preemption import abort_attempt
            with Session(self.engine) as session, session.begin():
                session.get(Job, self.job_id, with_for_update=True)
                abort_attempt(session, self.job_id, self.token, "broker_failure", failed=True)

    def run(self, *, on_checkpoint=None, on_held=None, stop_event=None):
        if self._running:
            raise RuntimeError("Worker has already been run")
        self._running = True
        messages = queue.Queue(maxsize=32)
        stop_reader = threading.Event()

        def enqueue(message):
            while not stop_reader.is_set():
                try:
                    messages.put(message, timeout=0.1)
                    return
                except queue.Full:
                    continue

        def read_output():
            try:
                while True:
                    line = self.process.stdout.readline(_MAX_MESSAGE + 1)
                    if not line:
                        enqueue(None)
                        return
                    if len(line) > _MAX_MESSAGE or not line.endswith("\n"):
                        enqueue(ValueError("Invalid worker message length"))
                        return
                    enqueue(line)
            except OSError as error:
                enqueue(error)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        started = False
        last_step = self.start_step
        pause_request = None
        message_timeout = max(5.0, self.heartbeat_seconds * 4)
        # Loading the libraries can take longer than a heartbeat on a busy machine. Until the first message the lease is the limit.
        deadline = perf_counter() + (self.startup_timeout or max(message_timeout, self.lease_seconds))
        silent = True
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Broker stopping")
                remaining = deadline - perf_counter()
                try:
                    # First what has arrived: this loop may itself have waited, for example for a lost control plane.
                    message = messages.get(timeout=max(0, min(0.2, remaining)))
                except queue.Empty:
                    if remaining <= 0:
                        raise RuntimeError("Worker heartbeat timed out")
                    if silent:
                        self._starting()
                    continue
                silent = False
                deadline = perf_counter() + message_timeout
                if message is None:
                    raise RuntimeError(f"Worker event stream closed before completion (exit {self.process.poll()})")
                if isinstance(message, Exception):
                    raise RuntimeError("Worker protocol failed") from message
                event = json.loads(message)
                if not isinstance(event, dict):
                    raise ValueError("Invalid worker event")
                kind = event.get("type")
                start_fields = {"type", "step", "restore_seconds"}
                if self.workload_kind == "llm-fixture":
                    start_fields.add("initialization_seconds")
                if (kind == "started" and not started and set(event) == start_fields
                        and event["step"] == self.start_step):
                    restore_seconds = _duration(event["restore_seconds"])
                    initialization_seconds = (_duration(event["initialization_seconds"])
                                              if self.workload_kind == "llm-fixture" else None)
                    started = True
                    self.initialization_seconds = initialization_seconds
                    self._ready(restore_seconds)
                    fields = {"step": self.start_step, "restore_seconds": restore_seconds}
                    if initialization_seconds is not None:
                        fields["initialization_seconds"] = initialization_seconds
                    self.emit("worker_ready", **fields)
                elif kind == "heartbeat" and event == {"type": "heartbeat"}:
                    self._repeated(self._renew)
                elif (kind == "checkpoint" and started and
                      set(event) == {"type", "step", "compute_cpu_seconds", "compute_wall_seconds",
                                     "checkpoint_save_seconds"}):
                    step = event["step"]
                    if type(step) is not int or not last_step < step <= self.manifest.training_config["steps"]:
                        raise ValueError("Invalid worker checkpoint progression")
                    metrics = {key: _duration(event[key]) for key in
                               ("compute_cpu_seconds", "compute_wall_seconds", "checkpoint_save_seconds")}
                    if self.workload_kind == "llm-fixture" and step == self.manifest.training_config["steps"]:
                        self.held_id, last_step, held = str(uuid4()), step, metrics
                        if on_held:
                            on_held()
                        self.process.stdin.write(json.dumps({"type": "continue"}) + "\n")
                        self.process.stdin.flush()
                        continue
                    publication_start = perf_counter()
                    checkpoint_root = self.staging / (
                        "llm-output/checkpoints" if self.workload_kind == "llm-fixture" else "checkpoints"
                    )
                    checkpoint_id = self._repeated(partial(self._publish, step, checkpoint_root / f"step-{step:06d}", str(uuid4())))
                    self.parent_id, last_step = checkpoint_id, step
                    self.emit("checkpoint_published", step=step, checkpoint_id=checkpoint_id,
                              publication_seconds=perf_counter() - publication_start, **metrics)
                    if on_checkpoint:
                        on_checkpoint(self, checkpoint_id, step)
                    if getattr(self.runtime, "preemption_capable", False):
                        pause_request = self._pause_request(checkpoint_id)
                    command = {"type": "pause", "request_id": pause_request} if pause_request else {"type": "continue"}
                    self.process.stdin.write(json.dumps(command) + "\n")
                    self.process.stdin.flush()
                elif kind == "paused" and pause_request and event == {"type": "paused", "request_id": pause_request, "step": last_step}:
                    if self.process.wait(timeout=5) != 0:
                        raise RuntimeError("Cooperative worker exit failed")
                    if not self._confirm_exit():
                        raise RuntimeError("Could not confirm voluntary termination")
                    self.emit("worker_preempted", step=last_step, request_id=pause_request, checkpoint_id=self.parent_id)
                    return event
                elif (kind == "completed" and started
                      and set(event) == ({"type", "step"} if self.workload_kind == "llm-fixture"
                                         else {"type", "step", "validation"})):
                    if event["step"] != self.manifest.training_config["steps"] or last_step != event["step"]:
                        raise ValueError("Worker did not publish its final checkpoint")
                    if self.process.wait(timeout=5) != 0:
                        raise RuntimeError("Worker exited unsuccessfully")
                    publication_start = perf_counter()
                    result_id = self._repeated(partial(self._complete, event))
                    if self.held_id is not None:
                        self.parent_id = self.held_id
                        self.emit("checkpoint_published", step=last_step, checkpoint_id=self.held_id,
                                  publication_seconds=perf_counter() - publication_start, **held)
                    self.emit("worker_completed", step=event["step"], result_id=result_id)
                    return {**event, "result_id": result_id}
                else:
                    raise ValueError("Unexpected worker event")
        except Exception as error:
            self._abort(error)
            self.emit("worker_failed", error_type=type(error).__name__)
            # The attempt itself changes only when its lease expires and the reconciler commits that.
            oplog.observed("worker_failed", job_id=self.job_id, worker_id=self.worker_id, fencing_token=self.token,
                           error_class=type(error).__name__)
            raise
        finally:
            stop_reader.set()
            try:
                self.close()
            finally:
                reader.join(timeout=5)


def start_local_worker(engine, *, job_id, worker_id, store, staging_root,
                       lease_seconds=30, heartbeat_seconds=1.0, runtime_name="macos-sandbox",
                       runtime_image_id=None, on_event=None, supervised_launch_id=None,
                       dispatch_owner=None, dispatch_epoch=None, dispatch_receiver_group=None,
                       acknowledged_dispatch=None, worker_authorization=None):
    """Claim a job and launch a network-denied native worker without DB credentials."""
    preemption_capable = False
    if runtime_name == "resource-cpu":
        from .physical_cpu import validate_pool_image
        preemption_capable = validate_pool_image(engine, worker_id, runtime_image_id)
        runtime = None
    else:
        runtime = worker_runtime(runtime_name, runtime_image_id)
        runtime.validate()
    if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
        raise ValueError("Invalid lease duration")
    if isinstance(heartbeat_seconds, bool) or not isinstance(heartbeat_seconds, (int, float)) or not 0 < heartbeat_seconds < lease_seconds / 3:
        raise ValueError("Heartbeat interval must be less than one third of the lease")
    worker_id = str(UUID(worker_id))
    if acknowledged_dispatch is not None:
        expected = {"agent_id", "dispatch_id", "owner_id", "epoch", "reservation_id",
                    "launch_id", "receiver_group_id", "attempt_id", "fencing_token"}
        if (not isinstance(acknowledged_dispatch, dict)
                or set(acknowledged_dispatch) != expected
                or any(not isinstance(acknowledged_dispatch[key], str) for key in
                       ("agent_id", "dispatch_id", "owner_id", "reservation_id", "launch_id",
                        "receiver_group_id", "attempt_id"))
                or any(type(acknowledged_dispatch[key]) is not int for key in ("epoch", "fencing_token"))
                or dispatch_owner is not None or dispatch_epoch is not None
                or dispatch_receiver_group is not None or not isinstance(worker_authorization, str)
                or supervised_launch_id != acknowledged_dispatch["launch_id"]
                or lease_seconds != 30):
            raise ValueError("Invalid acknowledged worker dispatch")
    elif worker_authorization is not None:
        raise ValueError("Worker credentials require an acknowledged dispatch")
    store, staging_root = _directory(store), _directory(staging_root)
    if store.is_relative_to(staging_root) or staging_root.is_relative_to(store):
        raise ValueError("Worker staging and checkpoint store must be disjoint")
    workspace = Path(__file__).resolve().parents[2]
    host_processor = platform.processor() if runtime_name == "macos-sandbox" else None
    if runtime_name == "macos-sandbox" and not host_processor:
        raise RuntimeError("Cannot establish host CPU identity")
    with Session(engine, expire_on_commit=False) as session, session.begin():
        job = session.get(Job, job_id)
        if job is None:
            raise ValueError("Unknown job")
        manifest = Manifest.model_validate(job.specification)
        from .managed_workloads import classify
        workload_kind = classify(manifest, runtime_name=runtime_name)
        from .resources import ACTIVE
        # Read only to select the runtime. claim() revalidates under the worker,
        # job and reservation locks in their canonical order.
        reservation = session.scalar(select(ResourceReservation).where(
            ResourceReservation.job_id == job_id, ResourceReservation.state.in_(ACTIVE)))
        physical = reservation is not None and reservation.runtime_state is not None
        if physical != (runtime_name == "resource-cpu"):
            raise ValueError("CPU reservation and runtime mismatch")
        if manifest.resources is not None and manifest.resources.gpu_count:
            raise ValueError("Simulated resource jobs cannot launch local worker")
        if manifest.resources is not None and not physical:
            raise ValueError("Resource-bearing jobs require a physical CPU reservation")
        if not physical:
            register_worker(session, worker_id, 0, simulated=True)
        if acknowledged_dispatch is not None:
            from .worker_dispatch import attach_acknowledged
            token = attach_acknowledged(
                session, acknowledged_dispatch["agent_id"], acknowledged_dispatch["dispatch_id"],
                acknowledged_dispatch["owner_id"], acknowledged_dispatch["epoch"],
                acknowledged_dispatch["reservation_id"], acknowledged_dispatch["launch_id"],
                acknowledged_dispatch["receiver_group_id"], acknowledged_dispatch["attempt_id"],
                acknowledged_dispatch["fencing_token"], worker_authorization,
            )
        else:
            token = claim(session, job_id, worker_id, lease_seconds, launch_id=supervised_launch_id,
                          dispatch_owner=dispatch_owner, dispatch_epoch=dispatch_epoch,
                          dispatch_receiver_group=dispatch_receiver_group)
        if token is not None:
            job.managed_result_required = True
        checkpoint = latest_for_recovery(session, job_id) if token is not None else None
    if token is None:
        raise RuntimeError("Job is not claimable")
    if physical:
        from .physical_cpu import ReservedContainerRuntime
        runtime = ReservedContainerRuntime(runtime_image_id, engine, job_id, worker_id, supervised_launch_id, token)
        runtime.preemption_capable = preemption_capable
    staging = staging_root / str(uuid4())
    staging.mkdir(mode=0o700)
    recovery_start = perf_counter()
    if checkpoint is not None:
        copy_for_recovery(checkpoint, manifest, staging, store).rename(staging / "resume")
    recovery_copy_seconds = perf_counter() - recovery_start
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(staging), "TMPDIR": str(staging),
        "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1",
        "PYTHONPATH": os.pathsep.join((str(workspace / "backend"), str(workspace / "ml"))),
    }
    stderr = (staging / "worker.stderr").open("xb")
    try:
        process = runtime.launch(workspace=workspace, staging=staging, store=store, env=env, stderr=stderr)
    except Exception:
        try:
            runtime.cleanup()
        finally:
            stderr.close()
        raise
    try:
        process.stdin.write(json.dumps({"manifest": manifest.model_dump(mode="json"),
                                        "resume": checkpoint is not None,
                                        "host_processor": host_processor,
                                        "heartbeat_seconds": heartbeat_seconds,
                                        "runtime_name": runtime_name}) + "\n")
        process.stdin.flush()
    except Exception:
        try:
            _terminate(process)
        finally:
            try:
                runtime.cleanup()
            finally:
                process.stdin.close()
                process.stdout.close()
                stderr.close()
        raise
    worker = LocalWorker(engine, process, stderr, staging, store, job_id, worker_id, token, manifest,
                         workload_kind, checkpoint.id if checkpoint else None, checkpoint.step if checkpoint else 0,
                         lease_seconds, heartbeat_seconds, on_event, runtime,
                         acknowledged_dispatch, worker_authorization)
    try:
        worker.emit("worker_spawned", pid=process.pid, start_step=worker.start_step,
                    checkpoint_id=worker.parent_id, recovery_copy_seconds=recovery_copy_seconds,
                    container_id=getattr(runtime, "container_id", None))
    except Exception:
        worker.close()
        raise
    return worker

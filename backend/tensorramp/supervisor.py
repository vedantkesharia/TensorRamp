"""Explicitly scoped local broker and reconciler processes."""
import argparse
import json
import logging
import select
import signal
import sys
import threading
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from . import oplog
from .config import Settings
from .legacy_inventory import inventory
from .local_execution import start_local_worker
from .local_supervision import _directories, enroll, run_service, run_watch
from .reconciliation import run_reconciler


def _emit(event):
    print(json.dumps(event, separators=(",", ":"), allow_nan=False), flush=True)


def _local_engine():
    url = make_url(Settings.from_env().database_url)
    if (url.drivername != "postgresql+psycopg" or url.host not in ("localhost", "127.0.0.1", "::1")
            or url.port != 55439 or url.database not in ("tensorramp_dev", "tensorramp_test", "tensorramp_acceptance", "tensorramp_restored") or url.query):
        raise ValueError("Supervisor requires the dedicated local TensorRamp PostgreSQL database")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})


def _uuid(value):
    return str(UUID(value))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    worker = commands.add_parser("worker")
    worker.add_argument("--job-id", type=_uuid, required=True)
    worker.add_argument("--worker-id", type=_uuid, required=True)
    worker.add_argument("--store", required=True)
    worker.add_argument("--staging-root", required=True)
    worker.add_argument("--lease-seconds", type=int, default=30)
    worker.add_argument("--heartbeat-seconds", type=float, default=1.0)
    worker.add_argument("--runtime", default="macos-sandbox")
    worker.add_argument("--image-id", help="Immutable local image ID for the Linux CPU worker")
    worker.add_argument("--checkpoint-ack", action="store_true",
                        help="Wait for a line containing 'continue' after each checkpoint (fault testing)")
    worker.add_argument("--supervised-launch-id", type=_uuid)
    worker.add_argument("--dispatch-owner", type=_uuid)
    worker.add_argument("--dispatch-epoch", type=int)
    worker.add_argument("--dispatch-receiver-group", type=_uuid)
    worker.add_argument("--checkpoint-pause-seconds", type=float, default=0,
                        help="Bounded checkpoint pause for controlled fault tests")
    reconciler = commands.add_parser("reconcile")
    reconciler.add_argument("--job-id", type=_uuid, required=True)
    reconciler.add_argument("--interval-seconds", type=float, default=1.0)
    registration = commands.add_parser("enroll")
    registration.add_argument("--job-id", type=_uuid, required=True)
    registration.add_argument("--group-id", type=_uuid, required=True)
    registration.add_argument("--retry-base-seconds", type=int, default=1)
    registration.add_argument("--cpu-millicores", type=int)
    registration.add_argument("--ram-bytes", type=int)
    registration.add_argument("--tenant-id", type=_uuid)
    registration.add_argument("--estimated-cost-microusd", type=int, default=0)
    registration.add_argument("--base-priority", type=int, default=0)
    registration.add_argument("--eligible-at", type=datetime.fromisoformat)
    registration.add_argument("--deadline-at", type=datetime.fromisoformat)
    policy = commands.add_parser("configure-scheduler")
    policy.add_argument("--worker-id", type=_uuid, required=True)
    policy.add_argument("--ordering", default="fifo")
    policy.add_argument("--placement", default="first_fit")
    policy.add_argument("--aging-seconds", type=int, default=10)
    policy.add_argument("--starvation-seconds", type=int, default=120)
    policy.add_argument("--window-seconds", type=int, default=3600)
    policy.add_argument("--enable-preemption", action="store_true")
    simulation = commands.add_parser("configure-simulation-group")
    simulation.add_argument("--group-id", type=_uuid, required=True)
    simulation.add_argument("--scheduler-pool-id", type=_uuid, required=True)
    simulation.add_argument("--concurrency", type=int, default=1)
    tenant = commands.add_parser("configure-tenant")
    tenant.add_argument("--tenant-id", type=_uuid, required=True)
    for name in ("max-jobs", "max-cpu-millicores", "max-ram-bytes", "max-gpus", "max-vram-bytes"):
        tenant.add_argument("--" + name, type=int, required=True)
    tenant.add_argument("--budget-microusd", type=int, default=0)
    tenant.add_argument("--weight", type=int, default=1)
    cancel = commands.add_parser("cancel-resource")
    cancel.add_argument("--job-id", type=_uuid, required=True)
    cancel.add_argument("--launch-id", type=_uuid, required=True)
    cancel.add_argument("--fencing-token", type=int)
    pool = commands.add_parser("enroll-cpu-pool")
    pool.add_argument("--cpu-millicores", type=int, required=True)
    pool.add_argument("--ram-bytes", type=int, required=True)
    reclaim_pool = commands.add_parser("reconcile-cpu-pool")
    reclaim_pool.add_argument("--cpu-worker-id", type=_uuid, required=True)
    inventory_command = commands.add_parser("inventory")
    inventory_command.add_argument("--root", required=True)
    inventory_command.add_argument("--max-entries", type=int, default=10000)
    for name in ("service", "watch"):
        service = commands.add_parser(name)
        service.add_argument("--group-id", type=_uuid, required=True)
        service.add_argument("--store", required=True)
        service.add_argument("--staging-root", required=True)
        service.add_argument("--log-root", required=True)
        service.add_argument("--runtime", default="macos-sandbox")
        service.add_argument("--image-id")
        service.add_argument("--cpu-worker-id", type=_uuid)
        service.add_argument("--scheduler-pool-id", type=_uuid)
        service.add_argument("--concurrency", type=int, default=1)
        service.add_argument("--interval-seconds", type=float, default=0.2)
        service.add_argument("--lease-seconds", type=int, default=30)
        service.add_argument("--heartbeat-seconds", type=float, default=1.0)
        service.add_argument("--startup-seconds", type=int, default=20)
        service.add_argument("--checkpoint-pause-seconds", type=float, default=0,
                             help="Bounded checkpoint pause for controlled fault tests")
        if name == "watch":
            service.add_argument("--restart-seconds", type=float, default=1.0)
            service.add_argument("--max-restarts", type=int, default=5)
    args = parser.parse_args(argv)
    engine = None
    oplog.configure({"worker": "broker", "reconcile": "reconciler"}.get(args.command, "supervisor"))
    try:
        engine = _local_engine()
        if args.command == "inventory":
            _emit(inventory(engine, args.root, max_entries=args.max_entries))
        elif args.command == "configure-scheduler":
            from .scheduling import configure_pool
            version = configure_pool(engine, args.worker_id, ordering=args.ordering, placement=args.placement,
                aging_seconds=args.aging_seconds, starvation_seconds=args.starvation_seconds, window_seconds=args.window_seconds, preemption_enabled=args.enable_preemption)
            _emit({"type": "scheduler_configured", "worker_id": args.worker_id, "version": version})
        elif args.command == "configure-simulation-group":
            from .local_supervision import configure_simulated_group
            configure_simulated_group(engine, args.group_id, args.concurrency, args.scheduler_pool_id)
            _emit({"type": "simulation_group_configured", "group_id": args.group_id})
        elif args.command == "configure-tenant":
            from .admission import configure_tenant
            with Session(engine) as session, session.begin():
                configure_tenant(session, args.tenant_id, max_jobs=args.max_jobs,
                    max_cpu_millicores=args.max_cpu_millicores, max_ram_bytes=args.max_ram_bytes,
                    max_gpus=args.max_gpus, max_vram_bytes=args.max_vram_bytes, budget_microusd=args.budget_microusd, weight=args.weight)
            _emit({"type": "tenant_configured", "tenant_id": args.tenant_id})
        elif args.command == "cancel-resource":
            from .resources import cancel_pending, cancel_running
            with Session(engine) as session, session.begin():
                cancelled = (cancel_pending(session, args.job_id, args.launch_id) if args.fencing_token is None
                    else cancel_running(session, args.job_id, args.launch_id, args.fencing_token))
            _emit({"type": "resource_cancellation", "accepted": cancelled})
        elif args.command == "reconcile-cpu-pool":
            from .physical_cpu import reconcile_containers
            from .local_supervision import reconcile_simulated_reservations
            reconcile_simulated_reservations(engine)
            reconcile_containers(engine, args.cpu_worker_id)
            _emit({"type": "cpu_pool_reconciliation", "worker_id": args.cpu_worker_id})
        elif args.command == "enroll-cpu-pool":
            from .physical_cpu import enroll_pool
            _emit({"type": "cpu_pool_enrolled", "worker_id": enroll_pool(engine, args.cpu_millicores, args.ram_bytes)})
        elif args.command == "enroll":
            request = None
            if args.cpu_millicores is not None or args.ram_bytes is not None:
                request = {"cpu_millicores": args.cpu_millicores, "ram_bytes": args.ram_bytes}
            with Session(engine) as session, session.begin():
                enroll(session, args.job_id, args.group_id, retry_base_seconds=args.retry_base_seconds, cpu_request=request, tenant_id=args.tenant_id,
                       estimated_cost_microusd=args.estimated_cost_microusd, base_priority=args.base_priority,
                       eligible_at=args.eligible_at, deadline_at=args.deadline_at)
            _emit({"type": "job_enrolled", "job_id": args.job_id, "group_id": args.group_id})
        elif args.command in ("service", "watch"):
            _, _, logs = _directories(args.store, args.staging_root, args.log_root)
            log_path = Path(logs) / (args.command + "-" + str(uuid4()) + ".jsonl")
            stop = threading.Event()
            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
            try:
                with log_path.open("x") as stream:
                    def emit(event):
                        stream.write(json.dumps(event, separators=(",", ":"), allow_nan=False) + "\n")
                        stream.flush()
                    if args.command == "service":
                        run_service(engine, stop, group_id=args.group_id, store=args.store,
                                    staging=args.staging_root, logs=logs, runtime=args.runtime, image_id=args.image_id,
                                    concurrency=args.concurrency, interval_seconds=args.interval_seconds,
                                    lease_seconds=args.lease_seconds, heartbeat_seconds=args.heartbeat_seconds,
                                    startup_seconds=args.startup_seconds,
                                    checkpoint_pause_seconds=args.checkpoint_pause_seconds, on_event=emit, cpu_worker_id=args.cpu_worker_id, scheduler_pool_id=args.scheduler_pool_id)
                    else:
                        command = [sys.executable, "-m", "tensorramp.supervisor", "service",
                                   "--group-id", args.group_id, "--store", args.store,
                                   "--staging-root", args.staging_root, "--log-root", args.log_root,
                                   "--runtime", args.runtime, "--concurrency", str(args.concurrency),
                                   "--interval-seconds", str(args.interval_seconds),
                                   "--lease-seconds", str(args.lease_seconds),
                                   "--heartbeat-seconds", str(args.heartbeat_seconds),
                                   "--startup-seconds", str(args.startup_seconds),
                                   "--checkpoint-pause-seconds", str(args.checkpoint_pause_seconds)]
                        if args.image_id is not None:
                            command.extend(["--image-id", args.image_id])
                        if args.cpu_worker_id is not None:
                            command.extend(["--cpu-worker-id", args.cpu_worker_id])
                        if args.scheduler_pool_id is not None:
                            command.extend(["--scheduler-pool-id", args.scheduler_pool_id])
                        run_watch(stop, command, restart_seconds=args.restart_seconds,
                                  max_restarts=args.max_restarts, on_event=emit)
            finally:
                signal.signal(signal.SIGTERM, previous)
        elif args.command == "reconcile":
            stop = threading.Event()
            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
            try:
                run_reconciler(engine, stop, interval_seconds=args.interval_seconds,
                               job_id=args.job_id, on_event=_emit)
            finally:
                signal.signal(signal.SIGTERM, previous)
        else:
            stop = threading.Event()

            def acknowledge(_worker, _checkpoint_id, _step):
                if args.checkpoint_pause_seconds:
                    if not 0 < args.checkpoint_pause_seconds < args.lease_seconds / 3:
                        raise ValueError("Invalid checkpoint pause")
                    if stop.wait(args.checkpoint_pause_seconds):
                        raise RuntimeError("Broker stopping")
                if args.checkpoint_ack:
                    while not stop.is_set():
                        if select.select([sys.stdin], [], [], 0.1)[0]:
                            if sys.stdin.readline().strip() != "continue":
                                raise RuntimeError("Checkpoint acknowledgement missing")
                            return
                    raise RuntimeError("Broker stopping")

            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
            try:
                local = start_local_worker(
                    engine, job_id=args.job_id, worker_id=args.worker_id, store=args.store,
                    staging_root=args.staging_root, lease_seconds=args.lease_seconds,
                    heartbeat_seconds=args.heartbeat_seconds, runtime_name=args.runtime,
                    runtime_image_id=args.image_id, on_event=_emit,
                    supervised_launch_id=args.supervised_launch_id,
                    dispatch_owner=args.dispatch_owner, dispatch_epoch=args.dispatch_epoch,
                    dispatch_receiver_group=args.dispatch_receiver_group,
                )
                try:
                    try:
                        result = local.run(on_checkpoint=acknowledge, stop_event=stop)
                    except RuntimeError as error:
                        if stop.is_set() and str(error) == "Broker stopping":
                            _emit({"type": "broker_stopped", "job_id": args.job_id})
                            return
                        raise
                    _emit({"type": "worker_result", "job_id": args.job_id, "result": result})
                finally:
                    local.close()
            finally:
                signal.signal(signal.SIGTERM, previous)
    except Exception as error:
        _emit({"type": "supervisor_failed", "command": args.command, "error_type": type(error).__name__})
        # Covers a broker that fails before its worker runs, for example when the container cannot be created.
        oplog.observed("process_failed", level=logging.ERROR, job_id=getattr(args, "job_id", None),
                       worker_id=getattr(args, "worker_id", None), error_class=type(error).__name__)
        raise
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    main()

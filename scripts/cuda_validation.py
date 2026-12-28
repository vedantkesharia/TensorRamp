"""Bounded validation of the native CUDA worker on a real Linux NVIDIA host. Disabled unless --physical-gpu-approved is given.

On the worker host:    host       what this machine offers, compared with what the CUDA image needs; starts nothing
                       isolation  one container with one GPU: identity, isolation, forced stop, proof that the device is free
On the control plane:  submit     the small generated FP16 LoRA job in configs/cuda-validation-job.json
                       evidence   everything the database recorded about one job, without credentials or paths

It never installs, downloads, resets a GPU or touches a process or container that it did not start. docs/CUDA_WORKER.md
gives the order, the failure drills and the shutdown.
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
JOB = ROOT / "configs/cuda-validation-job.json"  # generated_job(12), written once
CUDA = "12.8"
GIB = 1024**3

# Runs inside the container with the agent's own restrictions. It reports; the host decides.
PROBE = r'''
import glob, json, os, socket, subprocess, sys
def refused(action):
    try: action()
    except OSError: return True
    return False
import torch
status = dict(line.split(":\t", 1) for line in open("/proc/self/status").read().splitlines() if ":\t" in line)
wider = subprocess.run([sys.executable, "-c", "import torch;print(torch.cuda.device_count())"], capture_output=True, text=True,
                       env={**os.environ, "CUDA_VISIBLE_DEVICES": "0,1,2,3,4,5,6,7", "NVIDIA_VISIBLE_DEVICES": "all"})
properties = torch.cuda.get_device_properties(0)
held = torch.ones(256, 1024, 1024, device="cuda")
value = {"uuids": ["GPU-" + str(properties.uuid).removeprefix("GPU-")], "device_count": torch.cuda.device_count(),
         "device_count_when_asking_for_all": wider.stdout.strip(), "nodes": sorted(glob.glob("/dev/nvidia[0-9]*")),
         "model": properties.name, "cuda": torch.version.cuda, "torch": torch.__version__,
         "fp16_sum": float((held[:1].half() * 2).float().sum()), "uid": os.getuid(),
         "effective_capabilities": int(status["CapEff"].strip(), 16), "no_new_privileges": status["NoNewPrivs"].strip() == "1",
         "root_read_only": refused(lambda: open("/probe", "w")), "docker_socket": os.path.exists("/var/run/docker.sock"),
         "network_refused": refused(lambda: socket.create_connection(("1.1.1.1", 443), 2)),
         "secret_names": sorted(n for n in os.environ if any(w in n for w in ("TOKEN", "SECRET", "PASSWORD", "DATABASE", "AWS_")))}
print(json.dumps(value), flush=True)
sys.stdin.read()
'''


def judge(seen, uuid, uid):
    """Names of the isolation properties that do not hold."""
    wanted = {"uuids": [uuid], "device_count": 1, "device_count_when_asking_for_all": "1", "uid": uid, "effective_capabilities": 0,
              "no_new_privileges": True, "root_read_only": True, "docker_socket": False, "network_refused": True, "secret_names": [],
              "cuda": CUDA, "fp16_sum": 2.0 * 1024 * 1024}
    return [name for name, value in wanted.items() if seen.get(name) != value] + (["nodes"] if len(seen.get("nodes", ())) != 1 else [])


def save(directory, name, value):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{name}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    data = json.dumps({"kind": name, "recorded_at": datetime.now(timezone.utc).isoformat(), **value}, indent=2, sort_keys=True, default=str)
    with path.open("x") as target:
        target.write(data + "\n")
    print(json.dumps({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "passed": value["passed"]}))
    return 0 if value["passed"] else 1


def problem(function, *arguments):
    from tensorramp.nvidia import GpuProblem
    try:
        function(*arguments)
    except GpuProblem as error:
        return error.reason
    return None


def host_report(host, docker):
    snapshot = host.snapshot()
    devices = [{**{k: v for k, v in device.items() if k != "processes"}, "process_count": len(device["processes"] or ()),
                "assessment": host.assess(snapshot, uuid, cuda_version=CUDA)} for uuid, device in snapshot["devices"].items()]
    runtime = docker.has_nvidia_runtime()
    return {"passed": runtime and any(device["assessment"][0] == "ready" for device in devices), "nvidia_runtime": runtime,
            "source": host.source, "driver_version": snapshot["driver_version"], "driver_cuda_version": snapshot["cuda_version"],
            "devices": devices, "kernel": platform.release(), "machine": platform.machine(), "cpus": os.cpu_count(),
            "free_disk_bytes": shutil.disk_usage(ROOT).free}


def isolation(host, docker, image_id, uuid):
    from tensorramp.physical_cpu import _checked, _docker_env
    from tensorramp.worker_runtime import CudaContainerImage, remove_owned_container, reserved_container_arguments, verify_gpu_isolation
    image = CudaContainerImage(image_id, docker=docker)
    image.validate()
    host.check_launch(uuid, GIB, image.cuda_version)
    owner, checks, process = str(uuid4()), {}, None
    with tempfile.TemporaryDirectory(prefix="tensorramp-isolation-") as staging:
        container = _checked(docker(*reserved_container_arguments(owner, Path(staging), image_id, 2000, 8 * GIB, gpu_uuid=uuid),
                                    "python", "-c", PROBE))
        try:
            verify_gpu_isolation(json.loads(_checked(docker("container", "inspect", container)))[0], uuid, Path(staging))
            began = time.monotonic()
            process = subprocess.Popen(["docker", "--host", docker.socket, "start", "-ai", container], env=_docker_env(),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
            # The probe holds its input open; a broken one must not block the validation for ever.
            watchdog = threading.Timer(180, process.kill)
            watchdog.start()
            line = process.stdout.readline()
            watchdog.cancel()
            seen, start_seconds = json.loads(line or "{}"), time.monotonic() - began
            checks = {"running_container_owns_the_device": problem(host.check_running, uuid, container),
                      "launch_beside_it": problem(host.check_launch, uuid, GIB, image.cuda_version),
                      "clear_while_it_runs": problem(host.check_cleared, uuid, container)}
        finally:
            began = time.monotonic()
            removed = remove_owned_container(docker, owner, container)
            if process is not None:
                process.stdin.close()
                process.wait(timeout=30)
        while (remaining := problem(host.check_cleared, uuid, container)) and time.monotonic() - began < 60:
            time.sleep(0.5)
        released = time.monotonic() - began
    failed = judge(seen, uuid, os.getuid())
    passed = (not failed and removed == container and remaining is None and checks["running_container_owns_the_device"] is None
              and checks["launch_beside_it"] is not None and checks["clear_while_it_runs"] is not None)
    return {"passed": passed, "source": host.source, "image_id": image_id, "gpu": uuid, "inside": seen, "failed": failed,
            "host_checks": checks, "after_removal": remaining, "import_and_start_seconds": round(start_seconds, 3),
            "forced_removal_until_clear_seconds": round(released, 3)}


def generated_job(steps):
    from tensorramp_ml.llm_contract import make_generated_cuda_manifest
    from tensorramp_ml.llm_fixture import create_fixture
    from tensorramp_ml.llm_spec import FIXTURE, LLMConfig, make_llm_manifest
    config = LLMConfig(tokenizer_revision="0" * 40, dataset_revision="0" * 40, device="cpu", precision="fp32", rank=2, alpha=4,
                       dropout=0.1, steps=steps, accumulation=2, max_sequence_length=128, max_new_tokens=4, train_examples=4,
                       validation_examples=2, test_examples=2, unseen_examples=2, gradient_checkpointing=False)
    manifest = make_llm_manifest(config, create_fixture(config)[2].fingerprint, model=FIXTURE, every_steps=1)
    return make_generated_cuda_manifest(manifest, cpu_millicores=2000, ram_bytes=8 * GIB, vram_bytes=4 * GIB)


def submit(url, group_id, tenant_id=None, cost_microusd=0):
    """Uses the stored job, so that the control plane needs no ML packages."""
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session
    from tensorramp.app import create_app
    from tensorramp.local_supervision import enroll
    with TestClient(create_app(url, trusted=True)) as client:
        answer = client.post("/jobs", json=json.loads(JOB.read_text()))
        answer.raise_for_status()
        job_id = answer.json()["id"]
        with Session(client.app.state.engine) as session, session.begin():
            enroll(session, job_id, group_id, tenant_id=tenant_id, estimated_cost_microusd=cost_microusd)
    return job_id


def job_evidence(url, job_id):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from tensorramp import gpu_pools
    from tensorramp.models import (Dispatch, ExecutionAttempt, GPUObservation, GPURelease, Job, ManagedCheckpoint, ManagedResult,
                                   ResourceReservation, SchedulingEvent, TrackingOutbox)
    fields = lambda row, names: {name: getattr(row, name) for name in names.split()}
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            job = session.get(Job, job_id)
            if job is None:
                raise SystemExit("Unknown job")
            every = lambda model, order: list(session.scalars(select(model).where(model.job_id == job_id).order_by(order)))
            reservations = every(ResourceReservation, ResourceReservation.reserved_at)
            releases = [session.get(GPURelease, row.id) for row in reservations]
            result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id))
            observed = [session.get(GPUObservation, row.device_id) for row in reservations if row.device_id]
            value = {
                "job": fields(job, "id state lease_token execution_failures created_at"),
                "attempts": [fields(r, "id worker_id fencing_token state failure_reason ended_at")
                             for r in every(ExecutionAttempt, ExecutionAttempt.fencing_token)],
                "dispatches": [fields(r, "id state epoch fencing_token created_at acknowledged_at") for r in every(Dispatch, Dispatch.created_at)],
                "reservations": [{**fields(r, "id device_id vram_bytes state runtime_state container_id runtime_generation fencing_token "
                                           "attempt_id reserved_at released_at"), "lifecycle": gpu_pools.lifecycle(session, r)} for r in reservations],
                "releases": [r and fields(r, "reservation_id device_id agent_id attempt_id fencing_token container_id runtime_generation "
                                          "workload_ended_at device_confirmed_at") for r in releases],
                "observation_sources": sorted({r.source for r in observed if r}),
                "checkpoints": [fields(r, "id step fencing_token metadata_sha256") for r in every(ManagedCheckpoint, ManagedCheckpoint.step)],
                "events": [{"kind": r.kind, "at": r.occurred_at, **{k: r.details[k] for k in (
                    "reason", "restore_step", "restore_seconds", "queue_wait_seconds", "reserved_seconds") if k in r.details}}
                    for r in every(SchedulingEvent, SchedulingEvent.occurred_at)],
                "result": result and {"id": result.id, "hardware": result.result_metadata["result"].get("hardware"),
                                      "tracking_queued": session.scalar(select(TrackingOutbox.result_id).where(
                                          TrackingOutbox.result_id == result.id)) is not None}}
    finally:
        engine.dispose()
    value["passed"] = (job.state == "succeeded" and bool(reservations) and result is not None
                       and all(row.state == "released" for row in reservations)
                       and all(row is not None and row.device_confirmed_at for row in releases))
    value["hardware_evidence"] = value["observation_sources"] == ["nvidia-smi"]  # anything else is a simulation
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--physical-gpu-approved", action="store_true", help="this session was approved to use this GPU host")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("host", "isolation", "submit", "evidence"):
        command = commands.add_parser(name)
        if name != "submit":
            command.add_argument("--output", type=Path, required=True)
        if name == "isolation":
            command.add_argument("--image-id", required=True)
            command.add_argument("--gpu", required=True, help="full UUID of an idle GPU")
        if name == "submit":
            command.add_argument("--group-id", required=True)
            command.add_argument("--tenant-id")
            command.add_argument("--estimated-cost-microusd", type=int, default=0)
        if name == "evidence":
            command.add_argument("--job-id", required=True)
    options = parser.parse_args(argv)
    if not options.physical_gpu_approved:
        parser.error("physical GPU validation is disabled; it needs an approved session and --physical-gpu-approved")
    if options.command in ("submit", "evidence"):
        url = os.environ["TENSORRAMP_DATABASE_URL"]
        if options.command == "submit":
            print(submit(url, options.group_id, options.tenant_id, options.estimated_cost_microusd))
            return 0
        return save(options.output, "job", job_evidence(url, options.job_id))
    from tensorramp.nvidia import NvidiaHost
    from tensorramp.pki import private_directory
    from tensorramp.worker_agent import DockerRuntime
    host, docker = NvidiaHost(), DockerRuntime(private_directory(options.output, create=True))
    if options.command == "host":
        return save(options.output, "host", host_report(host, docker))
    return save(options.output, "isolation", isolation(host, docker, options.image_id, options.gpu))


if __name__ == "__main__":
    sys.exit(main())

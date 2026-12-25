"""Isolated worker protocol for the generated, offline managed LoRA fixture."""
import json
import queue
import sys
import threading
import time
from pathlib import Path
from threading import Event, Lock, Thread
from time import perf_counter, process_time

from tensorramp.domain import Manifest
from tensorramp_ml.llm_fixture import create_fixture
from tensorramp_ml.llm_runner import run_workload
from tensorramp_ml.llm_spec import LLMConfig


def run_request(request):
    manifest = Manifest.model_validate(request["manifest"])
    from tensorramp.managed_workloads import classify
    if classify(manifest, runtime_name=request.get("runtime_name", "macos-sandbox")) != "llm-fixture":
        raise ValueError("Unsupported local managed LLM workload")
    config = LLMConfig.model_validate(manifest.training_config)
    heartbeat_seconds = request["heartbeat_seconds"]
    if (isinstance(heartbeat_seconds, bool) or not isinstance(heartbeat_seconds, (int, float))
            or not 0 < heartbeat_seconds <= 60):
        raise ValueError("Invalid heartbeat interval")

    lock, stop, disconnected = Lock(), Event(), Event()
    commands = queue.Queue(maxsize=1)

    def emit(message):
        with lock:
            print(json.dumps(message, separators=(",", ":"), allow_nan=False), flush=True)

    def heartbeat():
        while not stop.wait(heartbeat_seconds):
            try:
                emit({"type": "heartbeat"})
            except BrokenPipeError:
                disconnected.set()
                return

    def read_commands():
        while not stop.is_set():
            line = sys.stdin.readline()
            if not line:
                disconnected.set()
                return
            try:
                commands.put(line, timeout=1)
            except queue.Full:
                disconnected.set()
                return

    heartbeat_thread = Thread(target=heartbeat, daemon=True)
    command_thread = Thread(target=read_commands, daemon=True)
    heartbeat_thread.start()
    command_thread.start()
    try:
        emit({"type": "heartbeat"})
        initialized_at = perf_counter()
        tokenizer, _, prepared, model_factory = create_fixture(config)
        if prepared.fingerprint != manifest.dataset_fingerprint:
            raise ValueError("Generated dataset does not match the submitted manifest")
        resume_path = Path.cwd() / "resume" if request["resume"] else None
        if request["resume"] != bool(resume_path and resume_path.is_dir()):
            raise ValueError("Resume checkpoint availability does not match the request")

        compute_cpu_seconds = 0.0
        compute_wall_seconds = 0.0

        def started(trainer, restore_seconds):
            emit({"type": "started", "step": trainer.step,
                  "restore_seconds": restore_seconds,
                  "initialization_seconds": perf_counter() - initialized_at})

        def step_finished(metric, cpu_seconds):
            nonlocal compute_cpu_seconds, compute_wall_seconds
            compute_cpu_seconds += cpu_seconds
            compute_wall_seconds += metric["seconds"]

        def checkpoint_ready(_path, trainer, save_seconds):
            nonlocal compute_cpu_seconds, compute_wall_seconds
            emit({
                "type": "checkpoint", "step": trainer.step,
                "compute_cpu_seconds": compute_cpu_seconds,
                "compute_wall_seconds": compute_wall_seconds,
                "checkpoint_save_seconds": save_seconds,
            })
            compute_cpu_seconds = compute_wall_seconds = 0.0
            while True:
                if disconnected.is_set():
                    raise RuntimeError("Broker disconnected")
                try:
                    command = json.loads(commands.get(timeout=0.1))
                    break
                except queue.Empty:
                    continue
            if command != {"type": "continue"}:
                raise ValueError("Checkpoint acknowledgement required")

        if disconnected.is_set():
            raise RuntimeError("Broker disconnected during worker initialization")
        result = run_workload(
            manifest, prepared, tokenizer, model_factory(),
            Path.cwd() / "llm-output", resume=resume_path, trusted=resume_path is not None,
            deadline=time.monotonic() + config.max_runtime_seconds,
            on_started=started, on_step=step_finished,
            on_checkpoint=checkpoint_ready,
        )
        emit({"type": "completed", "step": result.final_step})
    finally:
        stop.set()
        heartbeat_thread.join(timeout=5)


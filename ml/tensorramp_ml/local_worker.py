"""CPU worker driven through private stdin/stdout pipes by the local broker."""
import json
import queue
import sys
import threading
from pathlib import Path
from time import perf_counter, process_time

from tensorramp.domain import Manifest
from .checkpoint import restore_checkpoint, save_checkpoint
from .training import Trainer


def main():
    request = json.loads(sys.stdin.readline())
    manifest = Manifest.model_validate(request["manifest"])
    from tensorramp.managed_workloads import is_llm_manifest
    if is_llm_manifest(manifest):
        from .managed_llm_worker import run_request
        run_request(request)
        return
    heartbeat_seconds = request["heartbeat_seconds"]
    if not isinstance(heartbeat_seconds, (int, float)) or not 0 < heartbeat_seconds <= 60:
        raise ValueError("Invalid heartbeat interval")
    work = Path.cwd()
    trainer = Trainer(manifest)
    host_processor = request["host_processor"]
    restore_seconds = 0.0
    if request["resume"]:
        _, restore_seconds = restore_checkpoint(trainer, work / "resume", trusted=True, host_processor=host_processor)
    lock = threading.Lock()
    stop = threading.Event()
    disconnected = threading.Event()
    commands = queue.Queue(maxsize=1)

    def emit(message):
        with lock:
            print(json.dumps(message, separators=(",", ":")), flush=True)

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
            commands.put(line)

    thread = threading.Thread(target=heartbeat, daemon=True)
    reader = threading.Thread(target=read_commands, daemon=True)
    thread.start()
    reader.start()
    try:
        emit({"type": "started", "step": trainer.step, "restore_seconds": restore_seconds})
        emit({"type": "heartbeat"})
        compute_cpu_seconds = compute_wall_seconds = 0.0
        while trainer.step < trainer.config.steps:
            if disconnected.is_set():
                raise RuntimeError("Broker disconnected")
            cpu_start, wall_start = process_time(), perf_counter()
            trainer.train_step()
            compute_cpu_seconds += process_time() - cpu_start
            compute_wall_seconds += perf_counter() - wall_start
            if trainer.step % trainer.checkpoint_config.every_steps == 0 or trainer.step == trainer.config.steps:
                _, save_seconds = save_checkpoint(trainer, work / "checkpoints", host_processor=host_processor)
                emit({"type": "checkpoint", "step": trainer.step, "compute_cpu_seconds": compute_cpu_seconds,
                      "compute_wall_seconds": compute_wall_seconds, "checkpoint_save_seconds": save_seconds})
                while True:
                    try:
                        command = json.loads(commands.get(timeout=0.1))
                        break
                    except queue.Empty:
                        if disconnected.is_set():
                            raise RuntimeError("Broker disconnected")
                if (set(command) == {"type", "request_id"} and command["type"] == "pause"
                        and isinstance(command["request_id"], str) and trainer.step < trainer.config.steps):
                    emit({"type": "paused", "request_id": command["request_id"], "step": trainer.step})
                    return
                if command != {"type": "continue"}:
                    raise ValueError("Checkpoint acknowledgement required")
        emit({"type": "completed", "step": trainer.step, "validation": trainer.evaluate()})
    finally:
        stop.set()
        thread.join()


if __name__ == "__main__":
    main()

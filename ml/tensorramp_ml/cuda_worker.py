"""Entry point of the CUDA worker image: prove liveness while the libraries load, check the device, then train.

The checks here protect the run, not the machine: a workload could lie. What isolates the GPU is the container runtime,
and what the control plane believes about the device comes from the agent on the host.
"""
import json
import os
import sys
import threading


def check_device(manifest, gpu):
    """Refuse to train unless this process sees exactly the assigned GPU and can use it as requested."""
    from .llm_contract import validate_llm_manifest
    from .llm_runtime import QLORA_BACKEND_VERSION, preflight
    config, _ = validate_llm_manifest(manifest)
    report = preflight()  # raises without CUDA, with more than one visible device or with other library versions
    if report["assigned_gpu_uuids"] != [gpu["uuid"]] or report["selected_gpu_uuid"] != gpu["uuid"]:
        raise RuntimeError("The container does not see exactly the assigned GPU")
    if not report.get(config.precision + "_supported"):
        raise RuntimeError("The assigned GPU does not support the requested precision")
    if report["free_vram_bytes"] < gpu["vram_bytes"]:
        raise RuntimeError("The assigned GPU has less free memory than reserved")
    if manifest.training_method == "qlora" and report["bitsandbytes"] != QLORA_BACKEND_VERSION:
        raise RuntimeError("QLoRA requires the pinned bitsandbytes backend")
    return report


def main():
    request = json.loads(sys.stdin.readline())
    os.environ.setdefault("TENSORRAMP_EXECUTION_ENVIRONMENT", "managed-container")  # a manual check on Kaggle names itself
    stop, seconds = threading.Event(), request["heartbeat_seconds"]

    def heartbeat():
        while True:
            print('{"type":"heartbeat"}', flush=True)
            if stop.wait(seconds):
                return
    # Loading CUDA libraries from a cold disk can take longer than the broker waits for a message.
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        from tensorramp.domain import Manifest
        from .managed_llm_worker import run_request
        check_device(Manifest.model_validate(request["manifest"]), request["gpu"])
    finally:
        stop.set()
        thread.join()
    run_request(request)


if __name__ == "__main__":
    main()

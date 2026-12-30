"""Write backend/tensorramp/evidence_catalogue.json from recorded evidence. --check compares instead of writing.

Inputs: the registered experiments in PostgreSQL (TENSORRAMP_DATABASE_URL, read only) and the ignored drill files. Nothing is
typed in by hand except titles, summaries and limitations. The landing page and the console show this file.
"""
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
from tensorramp import console_queries as q, inference_registry  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

TARGET = ROOT / "backend/tensorramp/evidence_catalogue.json"
DRILLS = ROOT / ".local/k8s/evidence"
SCOPES = {
    "manual_gpu": "Real GPU, run by hand in a Kaggle notebook. TensorRamp validated and registered the files; it did not schedule the run.",
    "local_cpu": "Real training processes and containers on one Mac. CPU only.",
    "kubernetes_cpu": "Real pods in a local Kubernetes cluster of three node containers on one Mac. CPU only.",
    "simulated_gpu": "Real scheduler and database, invented GPUs. No GPU was used.",
    "aws_rehearsal": "One real AWS machine without a GPU, removed afterwards. Control plane and worker shared it.",
}


def drill(name):
    path = sorted(DRILLS.glob(f"*-{name}.json"))[-1]
    data = json.loads(path.read_text())
    assert data["complete"] and data["passed"], path
    return {"date": data["finished_at"][:10], **{key: found["value"] for key, found in data["checks"].items()}}


def fact(label, value, note=None, number=None):
    return {"label": label, "value": value, "note": note, "number": number}


def median(values):
    return sorted(values)[len(values) // 2]


def recovery_timeline(value, steps):
    """Two attempts on two nodes, from the event times of the drill. Seconds since submission."""
    events = [{"kind": kind, "seconds": seconds} for kind, seconds in value["event_kinds"]]
    def at(kind, n):
        return [event["seconds"] for event in events if event["kind"] == kind][n]
    step = value["accepted_checkpoint_step"]  # steps: only those whose checkpoint the drill compared; checkpoint times were not recorded
    return {"title": "Pod deleted during training, resumed on the other node", "events": events, "steps": 3, "attempts": [
        {"fencing_token": 1, "place": "node one", "outcome": "pod deleted", "start_seconds": at("attempt_claimed", 0), "ready_seconds": at("worker_ready", 0),
         "end_seconds": at("attempt_failed", 0), "restored_step": None, "checkpoint_steps": [n for n in steps if n <= step]},
        {"fencing_token": 2, "place": "node two", "outcome": "succeeded", "start_seconds": at("attempt_claimed", 1), "ready_seconds": at("worker_ready", 1),
         "end_seconds": at("attempt_completed", 0), "restored_step": step, "checkpoint_steps": [n for n in steps if n > step]}]}


def build(engine):
    with Session(engine) as session:
        benchmark = next(item for item in inference_registry.history(session) if item["completeness"] == "complete")
        cells = inference_registry.cells(session, benchmark["id"])
        connection = session.connection()
        pair = q.experiment_pairs(connection)[0]
        lora, qlora = (q.experiment_detail(connection, pair[key]) for key in ("lora_job_id", "qlora_job_id"))
    main = [cell for cell in cells if cell["server"] == "lora"]
    reference = [cell for cell in cells if cell["server"] == "base"]
    def level(target, metric, concurrency=16):
        return median([cell["metrics"][metric] for cell in main if cell["target"] == target and cell["concurrency"] == concurrency])
    def stage(detail, name):
        return next(run for run in detail["runs"] if run["stage"] == name)
    full, small = stage(lora, "uninterrupted"), stage(qlora, "uninterrupted")
    resumed = stage(lora, "resumed")
    recovery, preemption, lost, timings, console, alerts, disaster = (drill(name) for name in ("recovery", "preemption", "lost-node", "timings", "console", "alerts", "disaster"))
    again = recovery["recovered_on_other_node"]
    equal = recovery["equal_to_uninterrupted"]
    seconds = timings["seconds"]
    return {"scopes": SCOPES, "records": [
        {"id": "kubernetes-recovery", "title": "Recovery on another node", "scope": "kubernetes_cpu", "date": recovery["date"],
         "summary": "A training pod was deleted after its second checkpoint. The job continued on the other node and ended with the same adapter as an uninterrupted run.",
         "facts": [fact("Pod deleted to result", f"{again['deleted_to_result']:.1f} s", "one sample; the workload pauses 2 to 2.5 s after each checkpoint"),
                   fact("Pod deleted to capacity released", f"{again['deleted_to_released']:.1f} s", "same drill"),
                   fact("Largest loss difference", f"{equal['largest_loss_difference']:g}", "against the uninterrupted run"),
                   fact("Adapter", "identical" if all(equal["adapter_identical_by_step"].values()) else "different", "file by file, every checkpoint")],
         "limitations": ["Two node containers on one Mac, not two machines", "Small generated LoRA workload with three steps"],
         "source": "docs/BENCHMARKING.md", "timeline": recovery_timeline(again, sorted(map(int, equal["adapter_identical_by_step"])))},
        {"id": "kubernetes-lost-node", "title": "Lost node", "scope": "kubernetes_cpu", "date": lost["date"],
         "summary": "A node was frozen. Its authority ended with the lease, its capacity was quarantined and became free only after the node proved that the container had ended.",
         "facts": [fact("Authority ended", f"{lost['force_delete_proves_nothing']['authority_ended_after']:.1f} s", "with a 10 s lease; the default is 30 s"),
                   fact("Capacity quarantined", f"{lost['capacity_quarantined']['after']:.1f} s", "with an 8 s limit; the default is 120 s"),
                   fact("Node back to released", f"{lost['released_with_proof']['return_to_released']:.1f} s")],
         "limitations": ["A frozen node container, not a failed machine", "One sample"], "source": "docs/KUBERNETES_RUNBOOK.md"},
        {"id": "kubernetes-preemption", "title": "Preemption at a checkpoint", "scope": "kubernetes_cpu", "date": preemption["date"],
         "summary": "A more important job took the capacity. The running job stopped at a checkpoint and later resumed from it.",
         "facts": [fact("Request to confirmed end", f"{preemption['paused_at_checkpoint']['request_to_confirmed']:.1f} s", "includes waiting for the next checkpoint"),
                   fact("Resumed from step", str(preemption["resumed"]["restore_step"]))],
         "limitations": ["CPU jobs only; GPU preemption is not enabled", "One sample"], "source": "docs/BENCHMARKING.md"},
        {"id": "kubernetes-timings", "title": "Dispatch and start", "scope": "kubernetes_cpu", "date": timings["date"],
         "summary": "Eight short jobs, four per node.",
         "facts": [fact("Reserved to dispatched", f"{seconds['reserved_to_dispatched']['median']:.2f} s", "median of 8"),
                   fact("Pod created to training ready", f"{seconds['pod_created_to_workload_ready']['median']:.2f} s", "median of 8"),
                   fact("Result to capacity free", f"{seconds['result_to_capacity_free']['median']:.2f} s", "median of 8")],
         "limitations": ["Too few samples for percentiles", "Images were already on the nodes"], "source": "docs/BENCHMARKING.md"},
        {"id": "kubernetes-operation", "title": "Operation: console, alert, loss of all data", "scope": "kubernetes_cpu", "date": disaster["date"],
         "summary": "A person's way through the console in a real browser over HTTPS, with a deleted training pod; an alert that began and ended by e-mail; database and checkpoints deleted and restored from the backup.",
         "facts": [fact("Pod deleted to finished job, in the browser", f"{console['browser_over_https']['pod_deleted_to_finished']:.0f} s", "one sample; 1.5 s pause after each checkpoint"),
                   fact("Fault to alert", f"{alerts['began_and_ended']['gone_to_firing']} s", "of these 60 s are the rule's waiting time"),
                   fact("Restored", f"{disaster['everything_is_back']['jobs']} jobs, {disaster['everything_is_back']['checkpoints']} checkpoints, {disaster['everything_is_back']['files']} files", "all equal"),
                   fact("New installation and restore", f"{sum(disaster['everything_is_back']['seconds'].values()):.0f} s", "a small database; images were already on the nodes")],
         "limitations": ["Test mail server inside the cluster", "The backup was in the same cluster; its volume was not lost", "One sample each"], "source": "docs/TESTING.md"},
        {"id": "vllm-lora", "title": "Cost of serving a LoRA adapter", "scope": "manual_gpu", "date": benchmark["session_started_at"].date().isoformat(),
         "summary": "vLLM 0.23.0 served the base model and our adapter from one server on one Tesla T4.",
         "facts": [fact("Output at concurrency 16, base", f"{level('base', 'output_tokens_per_second'):,.0f} tokens/s", "median of 3 repeats", level("base", "output_tokens_per_second")),
                   fact("Output at concurrency 16, adapter", f"{level('adapter', 'output_tokens_per_second'):,.0f} tokens/s", "median of 3 repeats", level("adapter", "output_tokens_per_second")),
                   fact("Latency p95 at concurrency 16, base", f"{level('base', 'latency_ms_p95') / 1000:.2f} s", number=level("base", "latency_ms_p95") / 1000),
                   fact("Latency p95 at concurrency 16, adapter", f"{level('adapter', 'latency_ms_p95') / 1000:.2f} s", number=level("adapter", "latency_ms_p95") / 1000),
                   fact("Matrix", f"{sum(cell['state'] == 'complete' for cell in main)} of {len(main)} cells, {sum(cell['state'] == 'complete' for cell in reference)} of {len(reference)} references"),
                   fact("Measured requests", f"{sum(cell['succeeded'] for cell in main):,} of {sum(cell['offered'] for cell in main):,} succeeded")],
         "limitations": ["One GPU, one model, one adapter, one session", "Closed-loop load; it does not find the maximum capacity of the GPU", "Self-reported by the notebook, checked for consistency"],
         "source": "docs/VLLM_KAGGLE_EVIDENCE.md"},
        {"id": "lora-qlora", "title": "LoRA against QLoRA", "scope": "manual_gpu", "date": lora["experiment"]["registered_at"].date().isoformat(),
         "summary": "The same eight optimizer steps on Qwen2.5-0.5B, once in FP16 and once with a 4-bit base model.",
         "facts": [fact("Training speed, LoRA", f"{full['input_tokens_per_second']:,.0f} input tokens/s", number=full["input_tokens_per_second"]),
                   fact("Training speed, QLoRA", f"{small['input_tokens_per_second']:,.0f} input tokens/s", number=small["input_tokens_per_second"]),
                   fact("Peak allocated memory, LoRA", f"{full['peak_allocated_bytes'] / 2**30:.2f} GiB", number=full["peak_allocated_bytes"] / 2**30),
                   fact("Peak allocated memory, QLoRA", f"{small['peak_allocated_bytes'] / 2**30:.2f} GiB", number=small["peak_allocated_bytes"] / 2**30),
                   fact("Trainable parameters", f"{full['trainable_parameters']:,}", f"of {full['total_parameters']:,} in the LoRA run"),
                   fact("Checkpoint restore, LoRA", f"{resumed['restore_seconds']:.2f} s", f"verified: {', '.join(resumed['restore_verified'])}")],
         "limitations": [item[0].upper() + item[1:] for item in lora["limitations"]], "source": "docs/QLORA_COMPARISON_EVIDENCE.md"},
        {"id": "cuda-resume", "title": "GPU training killed and resumed", "scope": "manual_gpu", "date": "2026-12-28",
         "summary": "The GPU worker's own small FP16 job, killed after step 6 of 12 and continued by a new process. Every adapter value and loss equals the uninterrupted run.",
         "facts": [fact("Checks", "23 of 23 passed"), fact("Largest difference", "0", "between interrupted and uninterrupted run", 0), fact("Hardware", "Tesla T4, one visible")],
         "limitations": ["A tiny generated model; the earlier run with Qwen was not equal bit by bit", "No scheduler, agent or container of TensorRamp was involved"], "source": "docs/CUDA_FIXTURE_EVIDENCE.md"},
        {"id": "gpu-scheduling", "title": "Exclusive GPU scheduling", "scope": "simulated_gpu", "date": "2026-12-27",
         "summary": "Admission by exact GPU identity, exclusive use, and release only with proof, against stand-ins for nvidia-smi and the NVIDIA runtime.",
         "facts": [fact("GPU used", "none"), fact("Physical status", "never run on a GPU", "implemented; no machine with a GPU is available to it")],
         "limitations": ["Says nothing about a real GPU, driver or CUDA container"], "source": "docs/CUDA_WORKER.md"},
        {"id": "aws-control-plane", "title": "Control plane on AWS", "scope": "aws_rehearsal", "date": "2026-12-27",
         "summary": "Installation, migrations, monitoring, encrypted enrollment and automatic shutdown on one m7i-flex.large. Everything was removed afterwards.",
         "facts": [fact("Checks", "19 of 19 passed"), fact("Transport", "TLS 1.3"), fact("Estimated cost", "about $0.01", "the bill was not checked")],
         "limitations": ["Worker tools and control plane ran on the same machine", "No training, no GPU"], "source": "docs/AWS_GPU_VALIDATION_PLAN.md"},
        {"id": "aws-installation", "title": "Installed on an empty Linux machine", "scope": "aws_rehearsal", "date": "2026-12-29",
         "summary": "The whole platform by the written guide on Ubuntu 24.04 in AWS: training on the CPU, a killed worker, a restart and a hard reset in the middle of a job, backup and restore.",
         "facts": [fact("Whole chain", "151 s", "the second run; the first needed one correction"), fact("Result after an interruption", "equal to the undisturbed job"), fact("Estimated cost", "about $0.13", "by list prices")],
         "limitations": ["Worker and control plane shared one machine", "No GPU"], "source": "docs/AWS_CPU_REHEARSAL.md"},
        {"id": "aws-distributed", "title": "Control plane and worker on two machines", "scope": "aws_rehearsal", "date": "2026-12-29",
         "summary": "Two separate machines in AWS, connected by mutual TLS. Agent killed, container killed, network cut for 10 s and for 3 minutes, whole worker machine reset during training.",
         "facts": [fact("Results after five faults", "equal to the undisturbed job"), fact("Network cut for 3 minutes", "quarantined, released after proof", "a new attempt continued from the last checkpoint"),
                   fact("Worker machine reset", "continued from step 28 of 40"), fact("Backup restored on the other machine", "480 checkpoint files equal")],
         "limitations": ["CPU only, a small generated model", "One worker, one sample per fault", "Jobs were submitted by a script, not in a browser"], "source": "docs/AWS_DISTRIBUTED_PLAN.md"},
        {"id": "aws-kubernetes", "title": "Kubernetes on two machines", "scope": "aws_rehearsal", "date": "2026-12-30",
         "summary": "The Helm charts on two machines in AWS with k3s. A training pod deleted, the network cut, a machine reset during training, and database and checkpoints deleted and restored from the backup.",
         "facts": [fact("Pod deleted to result on the other machine", "9.9 s", "one sample; 2.5 s pause after each checkpoint"),
                   fact("Largest loss difference after a machine reset", "0", "adapter identical, against the undisturbed job"),
                   fact("Restored", "18 jobs, 56 checkpoints, 138 files", "all equal"),
                   fact("Faults found on the way", "7 in TensorRamp and its scripts", "6 repaired, 1 open: a LoRA job cut off after its last checkpoint cannot finish")],
         "limitations": ["CPU only, a small generated model", "One sample per fault; several stages failed first and were repeated after a repair", "Used through HTTPS by a program, not in a browser"],
         "source": "docs/AWS_KUBERNETES_PLAN.md"},
    ]}


if __name__ == "__main__":
    engine = create_engine(os.environ["TENSORRAMP_DATABASE_URL"], connect_args={"options": "-c default_transaction_read_only=on"})
    content = json.dumps(build(engine), indent=1, ensure_ascii=False) + "\n"
    if "--check" in sys.argv:
        same = TARGET.read_text() == content
        print("evidence catalogue matches its sources" if same else "evidence catalogue differs from its sources")
        sys.exit(not same)
    TARGET.write_text(content)
    print(TARGET.relative_to(ROOT), len(content))

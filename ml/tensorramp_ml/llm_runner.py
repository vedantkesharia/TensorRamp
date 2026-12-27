"""Manual, bounded LLM pilot. All public downloads require explicit approval."""
import argparse
import json
import time
from time import process_time
import uuid
from pathlib import Path
from tensorramp.domain import Manifest
from .artifacts import write_json
from .llm_contract import validate_llm_bundle, validate_llm_manifest
from .llm_spec import LLMConfig, QWEN, make_llm_manifest
from .llm_data import prepare_dataset
from .llm_runtime import preflight, download_data, load_base, runtime_fingerprint
from .llm_eval import evaluate
from .llm_artifacts import LLMResult, FILES, record, validate_evaluation
from .llm_checkpoint import save, restore
from .llm_training import LLMTrainer, seed_all
from .spec import digest


def run_workload(manifest, prepared, tokenizer, model, output, *, stop_at=None, resume=None, trusted=False,
                 deadline=None, baseline_record=None, telemetry=None, on_started=None,
                 on_step=None, on_checkpoint=None):
    import torch
    config, checkpoint = validate_llm_manifest(manifest)
    started = time.monotonic()
    deadline = min(deadline, started+config.max_runtime_seconds) if deadline else started+config.max_runtime_seconds

    def check_deadline():
        if time.monotonic() >= deadline:
            raise TimeoutError("Experiment deadline exceeded; use the last published checkpoint")

    if prepared.fingerprint != manifest.dataset_fingerprint:
        raise ValueError("Prepared dataset mismatch")
    runtime = runtime_fingerprint(config.device)
    partitions = {"validation": prepared.validation, "test": prepared.test, "unseen": prepared.unseen}
    baseline = None
    if resume is not None and baseline_record is not None:
        raise ValueError("Resume uses the baseline already stored in the checkpoint")
    if baseline_record is not None:
        if baseline_record["manifest_sha256"] != digest(manifest.model_dump(mode="json")) or baseline_record["runtime"] != runtime:
            raise ValueError("Baseline provenance mismatch")
        baseline = baseline_record["evaluation"]
        validate_evaluation(baseline, prepared.selection, config)
    elif resume is None:
        seed_all(manifest.seed, config.device)
        baseline = {name: evaluate(model, tokenizer, rows, config, check_deadline) for name, rows in partitions.items()}
    trainer = LLMTrainer(model, tokenizer, prepared, manifest)
    trainer.baseline = baseline
    parent_hash = None
    restore_seconds = 0.0
    if resume is not None:
        restore_started = time.perf_counter()
        meta = restore(trainer, resume, runtime, trusted=trusted)
        restore_seconds = time.perf_counter() - restore_started
        if telemetry is not None:
            telemetry["restore_seconds"] = restore_seconds
            telemetry["restore_verified"] = ["adapter", "optimizer", "scheduler", "scaler", "rng", "sampler"]
        parent_hash = digest(meta.model_dump(mode="json"))
    starting_step = trainer.step
    end = config.steps if stop_at is None else stop_at
    if not starting_step < end <= config.steps:
        raise ValueError("Invalid stop step")
    output.mkdir(parents=True, exist_ok=False)
    if on_started is not None:
        on_started(trainer, restore_seconds)
    write_json(output/"manifest.json", manifest.model_dump(mode="json"))
    write_json(output/"selection.json", prepared.selection)
    paths = ["manifest.json", "selection.json"]
    checkpoints = []
    memory = {}
    if config.device == "cuda":
        free, total = torch.cuda.mem_get_info()
        memory.update(free_before_training_bytes=free, total_bytes=total)
        torch.cuda.reset_peak_memory_stats()
    while trainer.step < end:
        cpu_started = process_time()
        trainer.train_step(check_deadline)
        if on_step is not None:
            on_step(trainer.history[-1], process_time() - cpu_started)
        if trainer.step % checkpoint.every_steps == 0 or trainer.step == end:
            checkpoint_started = time.perf_counter()
            path = save(trainer, output/"checkpoints", runtime)
            checkpoint_seconds = time.perf_counter() - checkpoint_started
            if telemetry is not None:
                telemetry["checkpoint_seconds"].append({"step": trainer.step,
                    "seconds": checkpoint_seconds})
            checkpoints.append(trainer.step)
            paths.extend((path/name).relative_to(output).as_posix() for name in FILES | {"checkpoint.json"})
            if on_checkpoint is not None:
                on_checkpoint(path, trainer, checkpoint_seconds)
    if config.device == "cuda":
        memory.update(peak_allocated_bytes=torch.cuda.max_memory_allocated(), peak_reserved_bytes=torch.cuda.max_memory_reserved())
    evaluation = None
    if end == config.steps:
        evaluation = {name: evaluate(trainer.model, tokenizer, rows, config, check_deadline) for name, rows in partitions.items()}
    segment = trainer.history[starting_step:]
    seconds = sum(item["seconds"] for item in segment)
    performance = {"training_seconds": seconds, "input_tokens": sum(item["input_tokens"] for item in segment),
                   "supervised_tokens": sum(item["supervised_tokens"] for item in segment)}
    performance["input_tokens_per_second"] = performance["input_tokens"]/seconds if seconds else None
    result = LLMResult(
        schema_version="2", experiment_id=uuid.uuid4(), manifest_revision="1",
        manifest_sha256=digest(manifest.model_dump(mode="json")), status="completed" if end == config.steps else "interrupted",
        hardware=runtime, starting_step=starting_step, final_step=end, history=trainer.history,
        baseline=trainer.baseline, evaluation=evaluation, parameters=trainer.evidence(), memory=memory, performance=performance,
        duration_seconds=time.monotonic()-started, checkpoints=checkpoints, parent_checkpoint_sha256=parent_hash,
        artifacts=[record(output, name) for name in sorted(paths)],
    )
    write_json(output/"result.json", result.model_dump(mode="json"))
    validate_llm_bundle(output)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preflight")
    prepare = commands.add_parser("prepare")
    prepare.add_argument("config", type=Path)
    prepare.add_argument("output", type=Path)
    prepare.add_argument("--model", default=QWEN)
    prepare.add_argument("--method", choices=["lora", "qlora"], default="lora")
    prepare.add_argument("--approve-public-download", action="store_true")
    baseline = commands.add_parser("baseline")
    baseline.add_argument("manifest", type=Path)
    baseline.add_argument("output", type=Path)
    baseline.add_argument("--approve-public-download", action="store_true")
    run = commands.add_parser("run")
    run.add_argument("manifest", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--stop-at", type=int)
    run.add_argument("--baseline", type=Path)
    run.add_argument("--resume", type=Path)
    run.add_argument("--trust-local-checkpoint", action="store_true")
    run.add_argument("--telemetry", type=Path)
    run.add_argument("--approve-public-download", action="store_true")
    verify = commands.add_parser("validate")
    verify.add_argument("bundle", type=Path)
    args = parser.parse_args()
    if args.command == "preflight":
        print(preflight())
    elif args.command == "prepare":
        config = LLMConfig.model_validate_json(args.config.read_bytes())
        tokenizer, splits = download_data(config, args.model, approved=args.approve_public_download)
        prepared = prepare_dataset(splits, tokenizer, config)
        manifest = make_llm_manifest(config, prepared.fingerprint, model=args.model, method=args.method)
        args.output.mkdir(parents=True, exist_ok=False)
        write_json(args.output/"manifest.json", manifest.model_dump(mode="json"))
        write_json(args.output/"selection.json", prepared.selection)
        print("Prepared and froze dataset selection", prepared.fingerprint)
    elif args.command in ("run", "baseline"):
        started = time.monotonic()
        manifest = Manifest.model_validate_json(args.manifest.read_bytes())
        config, _ = validate_llm_manifest(manifest)
        tokenizer, splits = download_data(config, manifest.model_reference, approved=args.approve_public_download)
        prepared = prepare_dataset(splits, tokenizer, config)
        if prepared.fingerprint != manifest.dataset_fingerprint:
            raise ValueError("Pinned data differs from frozen selection")
        model = load_base(manifest, config, approved=args.approve_public_download)
        if args.command == "baseline":
            def check_deadline():
                if time.monotonic()-started >= config.max_runtime_seconds:
                    raise TimeoutError("Baseline deadline exceeded")
            seed_all(manifest.seed, config.device)
            evidence = {name: evaluate(model, tokenizer, rows, config, check_deadline)
                        for name, rows in (("validation", prepared.validation), ("test", prepared.test), ("unseen", prepared.unseen))}
            validate_evaluation(evidence, prepared.selection, config)
            write_json(args.output, {"manifest_sha256": digest(manifest.model_dump(mode="json")),
                                    "runtime": runtime_fingerprint(config.device), "evaluation": evidence})
            print("Baseline frozen", args.output)
            return
        if args.telemetry is not None and args.telemetry.exists():
            raise FileExistsError(args.telemetry)
        baseline_record = json.loads(args.baseline.read_text()) if args.baseline else None
        telemetry = {"restore_seconds": None, "restore_verified": [], "checkpoint_seconds": []}
        result = run_workload(manifest, prepared, tokenizer, model, args.output, stop_at=args.stop_at,
                              resume=args.resume, trusted=args.trust_local_checkpoint,
                              deadline=started+config.max_runtime_seconds, baseline_record=baseline_record,
                              telemetry=telemetry)
        if args.telemetry is not None:
            telemetry["experiment_id"] = str(result.experiment_id)
            telemetry["manifest_sha256"] = result.manifest_sha256
            write_json(args.telemetry, telemetry)
        print(result.status, result.final_step, result.parameters, result.memory)
    else:
        _, result = validate_llm_bundle(args.bundle)
        print("Validated", result.experiment_id, result.status)


if __name__ == "__main__":
    main()

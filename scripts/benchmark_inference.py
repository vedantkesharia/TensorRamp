"""Run the streaming benchmark client against TensorRamp's local fake endpoint (synthetic evidence only)."""
import argparse
import json
from pathlib import Path

from tensorramp_ml.artifacts import write_json
from tensorramp_ml.inference_benchmark import run_benchmark
from tensorramp_ml.inference_fake_server import serve
from tensorramp_ml.inference_spec import Workload, validate_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", type=Path, default=Path("configs/inference-synthetic-v1.json"))
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--fake", action="store_true", help="start an in-process fake server for this run")
    target.add_argument("--endpoint", help="running fake server, http://<loopback>:<port>")
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--requests", type=int)
    parser.add_argument("--warmup", type=int)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    value = json.loads(args.workload.read_text())
    for name, override in (("concurrency", args.concurrency), ("measured_requests", args.requests),
                           ("warmup_requests", args.warmup)):
        if override is not None:
            value[name] = override
    workload = Workload.model_validate(value)
    if args.fake:
        with serve(workload.model) as server:
            report = run_benchmark(workload, server.url)
    else:
        report = run_benchmark(workload, args.endpoint)
    write_json(args.output, report.model_dump(mode="json"))
    validate_report(args.output.read_bytes())
    print(json.dumps({"evidence_class": report.evidence_class, "notice": report.evidence_notice,
                      "status": report.status, "summary": report.summary.model_dump(mode="json", exclude_none=True)},
                     indent=2))
    return 0 if report.status == "completed" and not report.summary.failed else 1


if __name__ == "__main__":
    raise SystemExit(main())

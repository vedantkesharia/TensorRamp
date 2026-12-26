"""Measure client overhead against the fake server in a separate process. Synthetic; needs no GPU.

Run it on the machine that will host the real benchmark: a client near one busy core would distort results.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from tensorramp_ml.artifacts import write_json
from tensorramp_ml.inference_benchmark import client_environment, run_benchmark
from tensorramp_ml.inference_matrix import CONCURRENCY, make_workload

MODEL = "tensorramp/fake-stream"
TOKENS, FIRST_DELAY, GAP = 128, .02, .004


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 16, 32])
    parser.add_argument("--requests", type=int, default=160, help="maximum per level; low levels use fewer")
    parser.add_argument("--max-cores", type=float, default=.5, help="fail above this mean client CPU use, at the levels the benchmark matrix uses")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    server = subprocess.Popen([sys.executable, "-m", "tensorramp_ml.inference_fake_server", "--model", MODEL,
                               "--tokens", str(TOKENS), "--first-delay", str(FIRST_DELAY), "--gap", str(GAP)],
                              stdout=subprocess.PIPE, text=True)
    levels = []
    try:
        url = server.stdout.readline().strip()
        if not url:
            raise RuntimeError("Fake server did not start")
        for concurrency in args.concurrency:
            count = min(args.requests, 20 + 20 * concurrency)
            report = run_benchmark(make_workload(f"overhead-c{concurrency}", MODEL, concurrency=concurrency,
                                                 measured=count, warmup=min(concurrency, 16)), url)
            summary, cpu = report.summary, report.client_cpu
            levels.append({
                "concurrency": concurrency, "requests": count, "failed": summary.failed,
                "ttft_p50_ms": summary.ttft_ms.p50.value, "ttft_p95_ms": summary.ttft_ms.p95.value,
                "tpot_p50_ms": summary.tpot_ms.p50.value, "latency_p50_ms": summary.latency_ms.p50.value,
                "output_tokens_per_second": summary.output_token_throughput_per_second.value,
                "client_mean_cores": cpu.mean_cores, "client_cpu_ms_per_request": cpu.cpu_seconds * 1000 / count})
    finally:
        server.terminate()
        server.wait(timeout=10)
        server.stdout.close()
    passed = all(not level["failed"] and (level["concurrency"] > max(CONCURRENCY) or level["client_mean_cores"] <= args.max_cores)
                 for level in levels)
    result = {"schema_version": "1", "kind": "inference_client_overhead", "evidence_class": "synthetic",
              "script": {"tokens": TOKENS, "first_delay_ms": FIRST_DELAY * 1000, "gap_ms": GAP * 1000},
              "note": "Excess over the script combines server sleep overshoot, transport and client time.",
              "max_cores": args.max_cores, "max_cores_applies_up_to_concurrency": max(CONCURRENCY), "passed": passed, "client_environment": client_environment(),
              "levels": levels}
    write_json(args.output, result)
    print(json.dumps({"passed": passed, "levels": levels}, indent=1))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

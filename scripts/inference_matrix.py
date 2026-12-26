"""Run one step of the base-versus-adapter benchmark: pilot, freeze, a planned cell, or the adapter check.

Without --manual-gpu every step accepts only the fake server (a rehearsal with synthetic evidence).
"""
import argparse
import json
from pathlib import Path

from tensorramp_ml.artifacts import write_json
from tensorramp_ml.inference_benchmark import run_benchmark
from tensorramp_ml.inference_matrix import (ADAPTER_NAME, QWEN, cell_problems, check_workload, compare_outputs,
                                            freeze_plan, load_plan, pilot_workload, planned_workload)
from tensorramp_ml.inference_spec import Provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["pilot", "freeze", "cell", "adapter-check"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--endpoint")
    parser.add_argument("--manual-gpu", action="store_true")
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--pilot", type=Path, help="pilot report, for freeze")
    parser.add_argument("--plan", type=Path, help="frozen plan, for cell")
    parser.add_argument("--index", type=int, choices=range(18), help="position in the frozen order, for cell")
    args = parser.parse_args()
    if args.manual_gpu != (args.provenance is not None):
        parser.error("--manual-gpu and --provenance go together")
    needed = {"pilot": (args.endpoint,), "freeze": (args.pilot,), "cell": (args.endpoint, args.plan, args.index),
              "adapter-check": (args.endpoint,)}[args.step]
    if None in needed:
        parser.error(f"missing an option required by {args.step}")
    if args.output.exists():
        raise FileExistsError(args.output)
    source = Provenance.model_validate_json(args.provenance.read_bytes()) if args.manual_gpu else None
    base, adapter = (source.base_model, source.adapter_name) if source else (QWEN, ADAPTER_NAME)

    if args.step == "freeze":
        plan = freeze_plan(args.pilot.read_bytes())
        write_json(args.output, plan.model_dump(mode="json"))
        print(json.dumps({"slo": plan.slo.model_dump(), "cells": len(plan.cells)}))
        return 0
    if args.step == "adapter-check":
        reports = [run_benchmark(check_workload(model), args.endpoint, provenance=source)
                   for model in (base, adapter, base)]
        result = compare_outputs(*reports)
        write_json(args.output, {"result": result, "reports": [report.model_dump(mode="json") for report in reports]})
        print(json.dumps(result))
        return 0 if result["adapter_applied"] else 1
    if args.step == "pilot":
        workload = pilot_workload(base)
    else:
        plan = load_plan(args.plan.read_bytes())
        if (plan.base_model, plan.adapter_name) != (base, adapter) or (
                plan.pilot_evidence_class != ("manual_gpu" if source else "synthetic")):
            raise ValueError("Plan was frozen for different models or a different evidence class")
        workload = planned_workload(plan, args.index)
    report = run_benchmark(workload, args.endpoint, provenance=source)
    write_json(args.output, report.model_dump(mode="json"))
    problems = cell_problems(report)
    print(json.dumps({"workload": workload.workload_id, "evidence_class": report.evidence_class,
                      "status": report.status, "problems": problems}))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

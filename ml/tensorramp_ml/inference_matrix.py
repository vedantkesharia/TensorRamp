"""Fixed base-versus-adapter workload: prompts, shuffled cells, frozen SLOs and result checks."""
from datetime import datetime, timezone
import hashlib
import math
import random
from typing import List, Literal

from pydantic import Field

from .artifacts import SHA, Contract
from .inference_spec import SLO, Prompt, Workload, validate_report
from .llm_data import messages
from .llm_spec import QWEN, QWEN_REVISION

ADAPTER_NAME = "tensorramp-lora-v4"
CONCURRENCY, REPEATS, WARMUP = (1, 4, 16), 3, 16
MEASURED = {1: 40, 4: 200, 16: 200}
SEED = 23
MAX_TOKENS = 128
PROMPT_TOKENS = (384, 640)      # accepted range around 512, checked against server usage
CHECK_PROMPTS, MIN_STABLE = 8, 4
# Experiment versions differ only in the time limit of one cell, which includes its warmup. v1 cut off the slower adapter
# cells on Kaggle; it is kept so that its evidence can still be validated. New runs use VERSION.
RUN_SECONDS = {"v1": 120, "v2": 300}
VERSION = "v2"
SAFE_SHARE = .8                 # a cell predicted to need more of its limit than this must not be started
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"ticket_number": {"type": "string"}, "customer_name": {"type": "string"},
                   "product": {"type": "string"}, "city": {"type": "string"},
                   "priority": {"type": "string", "enum": ["low", "normal", "high"]},
                   "refund_requested": {"type": "boolean"}},
    "required": ["ticket_number", "customer_name", "product", "city", "priority", "refund_requested"]}
NAMES = ("Amara Holt", "Jonas Reed", "Leila Marsh", "Tomas Vale", "Priya Lane", "Oscar Finch", "Nadia Brook", "Hugo Stone")
PRODUCTS = ("desk lamp", "travel kettle", "garden hose", "office chair", "wall clock", "phone stand", "water filter")
CITIES = ("Leeds", "Porto", "Tampa", "Nagoya", "Lyon", "Perth", "Calgary", "Galway")
NOTES = (
    "The parcel arrived later than the date shown in the confirmation message.",
    "The customer checked the packing list and found every listed part in the box.",
    "Our agent asked for a photo and received a clear picture the same afternoon.",
    "The courier left the delivery with a neighbour because nobody answered the door.",
    "The customer prefers to be contacted by email and not by telephone.",
    "A previous request about a different order was closed without further action.",
    "The team confirmed that the warranty period has not ended for this item.",
    "The customer said the instructions were easy to follow but the final step was unclear.",
    "A replacement part is in stock and can be sent from the regional warehouse.",
    "The agent read the notes back to the customer, who agreed that they were correct.",
    "No other household items were affected and nobody was hurt.",
    "The customer thanked the agent and asked for a written summary of the call.",
    "The original receipt is attached to the account and shows the full amount paid.",
    "The supervisor reviewed the notes and agreed with the suggested next step.",
    "The customer works during the day and is easiest to reach after dinner.",
    "Stock levels were checked and the same colour is available in both sizes.",
    "The agent explained how long each option would take and what it would cost.",
    "The label on the box was damaged but the contents were dry and complete.",
    "Another call was planned in case the customer had questions about the repair.",
    "The account address was confirmed and no changes were needed.")


def rows(count, seed=SEED):
    """Generated documents in the training layout; not dataset examples and not for judging quality."""
    source, result = random.Random(seed), []
    for index in range(count):
        name, product, city = source.choice(NAMES), source.choice(PRODUCTS), source.choice(CITIES)
        refund = source.choice(("asked for a refund", "did not ask for a refund"))
        result.append({"schema": SCHEMA, "document": "\n".join((
            f"Support ticket TR-{1000 + index}", f"Customer: {name}, {city}", f"Product: {product}",
            f"Priority: {source.choice(('low', 'normal', 'high'))}",
            f"{name} contacted support about a {product} and {refund}.",
            " ".join(source.sample(NOTES, len(NOTES)))))})
    return result


def make_workload(name, model, *, concurrency, measured, warmup, slo=None, max_tokens=MAX_TOKENS, ignore_eos=True,
                  max_run_seconds=120):
    prompts, system = [], None
    for index, row in enumerate(rows(measured + warmup)):
        system, user = (message["content"] for message in messages(row))
        prompts.append(Prompt(id=f"doc-{index:03d}", content=user, max_tokens=max_tokens))
    return Workload(schema_version="1", workload_id=name, model=model, prompts=prompts, system=system,
                    distinct_prompts=True, temperature=0, seed=SEED, ignore_eos=ignore_eos,
                    warmup_requests=warmup, measured_requests=measured, concurrency=concurrency,
                    request_timeout_seconds=60, max_run_seconds=max_run_seconds, slo=slo)


def server_arguments(adapter_path, *, port=8000, adapter_name=ADAPTER_NAME):
    """Arguments after `vllm serve` for the one server used by every cell; without a path, the same server minus LoRA.

    Triton is named because it is the reviewed attention backend for compute capability 7.5: FlashAttention needs 8.0,
    and FlashInfer would be auto-selected but compiles its kernels on first use.
    """
    lora = [] if adapter_path is None else [
        "--enable-lora", "--lora-modules", f"{adapter_name}={adapter_path}", "--max-lora-rank", "8", "--max-loras", "1"]
    return [QWEN, "--revision", QWEN_REVISION, "--tokenizer-revision", QWEN_REVISION, "--host", "127.0.0.1",
            "--port", str(port), "--dtype", "half", "--max-model-len", "2048", "--gpu-memory-utilization", "0.80",
            "--generation-config", "vllm", "--seed", "0", "--no-enable-prefix-caching",
            "--attention-backend", "TRITON_ATTN", *lora]


class Cell(Contract):
    index: int = Field(ge=0)
    target: Literal["base", "adapter"]
    concurrency: int
    repeat: int
    workload_sha256: str = Field(pattern=SHA)


class Plan(Contract):
    schema_version: Literal["1"]
    kind: Literal["inference_matrix_plan"]
    frozen_utc: str
    pilot_report_sha256: str = Field(pattern=SHA)
    pilot_evidence_class: Literal["synthetic", "manual_gpu"]
    version: Literal["v1", "v2"] = "v1"     # absent from plans written before v2
    order_seed: int
    base_model: str
    adapter_name: str
    slo: SLO
    cells: List[Cell]


def cell_workload(target, concurrency, repeat, slo, base_model=QWEN, adapter_name=ADAPTER_NAME, version=VERSION):
    return make_workload(f"base-adapter-{version}-{target}-c{concurrency}-r{repeat}",
                         base_model if target == "base" else adapter_name, concurrency=concurrency,
                         measured=MEASURED[concurrency], warmup=WARMUP, slo=slo,
                         max_run_seconds=RUN_SECONDS[version])


def cells(slo, base_model=QWEN, adapter_name=ADAPTER_NAME, seed=SEED, version=VERSION):
    order = [(target, concurrency, repeat) for target in ("base", "adapter")
             for concurrency in CONCURRENCY for repeat in range(1, REPEATS + 1)]
    random.Random(seed).shuffle(order)
    return [Cell(index=index, target=target, concurrency=concurrency, repeat=repeat,
                 workload_sha256=cell_workload(target, concurrency, repeat, slo, base_model, adapter_name,
                                               version).sha256())
            for index, (target, concurrency, repeat) in enumerate(order)]


def pilot_workload(base_model=QWEN):
    return make_workload("base-adapter-v1-pilot", base_model, concurrency=4, measured=40, warmup=WARMUP)


def adapter_pilot_workload(adapter_name=ADAPTER_NAME):
    """The pilot's load sent to the adapter. It only predicts cell times; the SLOs come from the base pilot alone."""
    return make_workload("base-adapter-v2-pilot-adapter", adapter_name, concurrency=4, measured=40, warmup=WARMUP)


def cell_seconds(base_pilot, adapter_pilot):
    """Upper planning estimate per target and concurrency, warmup included.

    It assumes that a request alone is as slow as at the pilot's concurrency of 4, and no throughput gain above 4.
    """
    result = {}
    for target, pilot in (("base", base_pilot), ("adapter", adapter_pilot)):
        latency = pilot.summary.latency_ms.mean.value / 1000
        for concurrency in CONCURRENCY:
            result[f"{target}-c{concurrency}"] = (MEASURED[concurrency] + WARMUP) * latency / min(concurrency, 4)
    return result


def slow_cells(seconds, version=VERSION):
    return sorted(name for name, value in seconds.items() if value > SAFE_SHARE * RUN_SECONDS[version])


def cell_problems(report):
    """Reasons a finished cell must not be used as a fixed-length measurement."""
    good = [record for record in report.requests if record.phase == "measured" and record.outcome == "success"]
    low, high = PROMPT_TOKENS
    checks = {
        f"status_{report.status}": report.status != "completed",
        "failed_requests": report.summary.failed > 0 or report.warmup.succeeded != report.warmup.planned,
        "output_length_not_fixed": any(r.completion_tokens != MAX_TOKENS or r.finish_reason != "length" for r in good),
        "prompt_tokens_missing_or_out_of_range": any(
            r.prompt_tokens is None or not low <= r.prompt_tokens <= high for r in good),
    }
    return [name for name, found in checks.items() if found]


def freeze_plan(pilot_bytes, *, adapter_name=ADAPTER_NAME, version=VERSION):
    """Derive SLOs from the pilot by a fixed rule: twice its p95, rounded up. No measured cell may precede this."""
    pilot = validate_report(pilot_bytes)
    if pilot.workload != pilot_workload(pilot.workload.model):
        raise ValueError("Report is not the pilot cell")
    problems = cell_problems(pilot)
    if problems:
        raise ValueError(f"Pilot cannot set SLOs: {', '.join(problems)}")
    if pilot.provenance is not None:
        adapter_name = pilot.provenance.adapter_name
    summary = pilot.summary

    def limit(distribution, step):
        return float(math.ceil(2 * distribution.p95.value / step) * step)
    slo = SLO(ttft_ms=limit(summary.ttft_ms, 10), latency_ms=limit(summary.latency_ms, 10),
              tpot_ms=limit(summary.tpot_ms, 1))
    return Plan(schema_version="1", kind="inference_matrix_plan", frozen_utc=datetime.now(timezone.utc).isoformat(),
                pilot_report_sha256=hashlib.sha256(pilot_bytes).hexdigest(), pilot_evidence_class=pilot.evidence_class,
                version=version, order_seed=SEED, base_model=pilot.workload.model, adapter_name=adapter_name, slo=slo,
                cells=cells(slo, pilot.workload.model, adapter_name, version=version))


def load_plan(data):
    plan = Plan.model_validate_json(data)
    if plan.cells != cells(plan.slo, plan.base_model, plan.adapter_name, plan.order_seed, plan.version):
        raise ValueError("Plan cells do not match their frozen SLOs, order or workloads")
    return plan


def planned_workload(plan, index):
    cell = plan.cells[index]
    return cell_workload(cell.target, cell.concurrency, cell.repeat, plan.slo, plan.base_model, plan.adapter_name,
                         plan.version)


def check_workload(model):
    """Natural-length greedy outputs, one at a time, for deciding whether the adapter is applied."""
    return make_workload("base-adapter-v1-check", model, concurrency=1, measured=CHECK_PROMPTS, warmup=0,
                         max_tokens=64, ignore_eos=False)


def compare_outputs(base_before, adapter, base_after):
    """The adapter counts as applied if it changes most outputs that the base model reproduces."""
    reports = (base_before, adapter, base_after)
    for report in reports:
        if report.workload != check_workload(report.workload.model) or report.summary.succeeded != CHECK_PROMPTS:
            raise ValueError("Expected three complete adapter-check reports")
    if base_before.workload != base_after.workload or adapter.workload.model == base_before.workload.model:
        raise ValueError("Expected base, adapter, base")
    if any(report.provenance != base_before.provenance for report in reports):
        raise ValueError("Adapter check must use one server")
    first, changed, again = ([record.content_sha256 for record in report.requests] for report in reports)
    stable = [index for index in range(CHECK_PROMPTS) if first[index] == again[index]]
    different = sum(first[index] != changed[index] for index in stable)
    return {"prompts": CHECK_PROMPTS, "base_reproduced": len(stable), "adapter_changed": different,
            "adapter_applied": len(stable) >= MIN_STABLE and 2 * different > len(stable)}

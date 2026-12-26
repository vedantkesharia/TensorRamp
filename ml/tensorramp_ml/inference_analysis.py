"""Metrics derived from validated benchmark reports and telemetry. Reports are not changed; everything is recomputable.

Three repetitions per cell show spread, not statistical significance: medians and ranges only.
"""
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
import json
import re
from statistics import median

from .inference_spec import percentile

ATTAINMENT = .95        # frozen before any measurement: a level is sustained if every repeat reaches it
CLIENT_CORES = .5       # above this mean CPU use the client itself may distort timings
NOTES = {
    "load": "Closed loop: concurrency is the load. Offered load falls when the server slows, so goodput is reported per "
            "concurrency level, not against an arrival rate.",
    "sustained": "Every repeat had no failed request and met the frozen SLO for at least 95% of requests. This is a statement "
                 "about the tested levels only, not the capacity of the GPU.",
    "repeats": "Median, minimum and maximum over repetitions on one server start. No significance is claimed. "
               "`ranges_overlap` true means the difference is not separated from run-to-run spread.",
    "input_tokens": "Prompt tokens reported by the server for successful requests, divided by the window.",
    "memory": "Whole-device memory. vLLM preallocates its KV cache, so compare the server's own model-loading and KV-cache "
              "figures instead.",
    "utilization": "Share of time any kernel was running, sampled once a second. Not a measure of used compute.",
    "server_gauges": "Sampled once a second from /metrics; short peaks can be missed.",
    "startup": "One start per server, each with an empty vLLM cache. The page cache can make the second start faster, so the "
               "difference is an observation and not the cost of loading the adapter, which vLLM does not report.",
    "inter_token": "Unavailable: chunks are not tokens. Gaps between chunks are reported as inter_chunk.",
}
LOG_FACTS = {
    "model_loading_gib": r"Model loading took ([\d.]+) GiB",
    "model_loading_seconds": r"Model loading took [\d.]+ GiB memory and ([\d.]+) seconds",
    "weights_seconds": r"Loading weights took ([\d.]+) seconds",
    "kv_cache_gib": r"Available KV cache memory: ([\d.]+) GiB",
    "kv_cache_tokens": r"GPU KV cache size: ([\d,]+) tokens",
    "graph_capture_seconds": r"Graph capturing finished in (\d+) secs",
    "graph_capture_gib": r"Graph capturing finished in \d+ secs, took ([\d.]+) GiB",
    "engine_init_seconds": r"init engine \(.*?\) took ([\d.]+) s",
    "compilation_seconds": r"compilation: ([\d.]+) s",
}


def log_facts(text):
    """Numbers vLLM 0.23.0 prints while starting; null if a line is absent."""
    facts = {}
    for name, pattern in LOG_FACTS.items():
        found = re.search(pattern, text)
        facts[name] = float(found[1].replace(",", "")) if found else None
    backend = re.search(r"Using (?:AttentionBackendEnum\.)?([A-Z_]+) backend", text)
    return {**facts, "attention_backend": backend[1] if backend else None,
            "adapter_logged": "Loaded new LoRA adapter" in text}


def rows(text):
    """Telemetry samples in time order; failed samples carry no values and are only counted."""
    values = [json.loads(line) for line in text.splitlines()]
    good = [(datetime.fromisoformat(row["utc"]), row) for row in values if "error" not in row]
    return sorted(good, key=lambda item: item[0]), len(values) - len(good)


def inside(samples, start, end):
    times = [time for time, _ in samples]
    return [row for _, row in samples[bisect_left(times, start):bisect_right(times, end)]]


def _values(sampled, key):
    return [row[key] for row in sampled if row.get(key) is not None]


def cell_metrics(report, gpu=(), server=()):
    """Flat numbers for one report. A value is null only with an entry in `unavailable`."""
    summary, workload = report.summary, report.workload
    measured = [record for record in report.requests if record.phase == "measured"]
    good = [record for record in measured if record.outcome == "success"]
    out, unavailable = {}, {}

    def put(name, metric):
        if hasattr(metric, "unavailable_reason"):
            if metric.value is None:
                unavailable[name] = metric.unavailable_reason
            metric = metric.value
        elif metric is None:
            unavailable[name] = "not_sampled"
        out[name] = metric

    latencies = {"ttft_ms": [r.ttft_ms for r in good], "latency_ms": [r.latency_ms for r in good],
                 "tpot_ms": [r.tpot_ms for r in good if r.tpot_ms is not None],
                 "inter_chunk_ms": [gap for r in good for gap in r.inter_chunk_ms]}
    for name, values in latencies.items():
        for percent in (50, 90, 95, 99):
            put(f"{name}_p{percent}", percentile(sorted(values), percent))
    put("requests_per_second", summary.request_throughput_per_second)
    put("output_tokens_per_second", summary.output_token_throughput_per_second)
    window = summary.window_seconds.value
    prompt = [record.prompt_tokens for record in good]
    if good and window and None not in prompt:
        out["input_tokens_per_second"] = sum(prompt) / window
    else:
        out["input_tokens_per_second"], unavailable["input_tokens_per_second"] = None, "prompt_token_counts_missing"
    parts = out["input_tokens_per_second"], out["output_tokens_per_second"]
    out["total_tokens_per_second"] = None if None in parts else sum(parts)
    if None in parts:
        unavailable["total_tokens_per_second"] = "token_counts_missing"
    put("goodput_requests_per_second", summary.goodput_requests_per_second)
    put("slo_attainment", summary.goodput_fraction)
    out["failure_rate"] = summary.failed / summary.offered if summary.offered else None
    out["timeout_rate"] = summary.failures.get("timeout", 0) / summary.offered if summary.offered else None
    for name in ("failure_rate", "timeout_rate"):
        if out[name] is None:
            unavailable[name] = "no_offered_requests"
    out["client_mean_cores"] = report.client_cpu.mean_cores

    sampled = {"gpu": [], "server": []}
    if measured:
        origin = datetime.fromisoformat(report.started_utc)
        start, end = (origin + timedelta(microseconds=edge / 1000) for edge in (
            min(r.start_ns for r in measured), max(r.end_ns for r in measured)))
        sampled = {"gpu": inside(gpu, start, end), "server": inside(server, start, end)}
    memory, busy = _values(sampled["gpu"], "used_mib"), _values(sampled["gpu"], "utilization_percent")
    put("gpu_memory_peak_mib", max(memory, default=None))
    put("gpu_memory_median_mib", median(memory) if memory else None)
    put("gpu_utilization_mean_percent", sum(busy) / len(busy) if busy else None)
    for key in ("running", "waiting", "kv_cache_usage"):
        put(f"server_{key}_max", max(_values(sampled["server"], key), default=None))
    preemptions = _values(sampled["server"], "preemptions")
    put("server_preemptions", preemptions[-1] - preemptions[0] if preemptions else None)
    out["gpu_samples"], out["server_samples"] = len(sampled["gpu"]), len(sampled["server"])
    warmup = [record for record in report.requests if record.phase == "warmup"]
    out["warmup_seconds"] = (max(r.end_ns for r in warmup) - min(r.start_ns for r in warmup)) / 1e9 if warmup else 0.
    out["measured_seconds"] = window
    if window is None:
        unavailable["measured_seconds"] = "no_measurement_window"
    return {"workload_id": workload.workload_id, "concurrency": workload.concurrency, "offered": summary.offered,
            "succeeded": summary.succeeded, "failures": summary.failures, "metrics": out, "unavailable": unavailable}


def spread(cells):
    """Median and range per metric; null if any repeat lacks the metric."""
    result = {}
    for name in cells[0]["metrics"]:
        values = [cell["metrics"][name] for cell in cells]
        result[name] = None if None in values else {"median": median(values), "min": min(values), "max": max(values)}
    return result


def _ratio(top, bottom):
    return None if top is None or bottom is None or not bottom["median"] else top["median"] / bottom["median"]


def _compare(changed, reference):
    compared = {}
    for name in ("ttft_ms_p50", "ttft_ms_p95", "tpot_ms_p50", "tpot_ms_p95", "latency_ms_p50", "latency_ms_p95",
                 "requests_per_second", "output_tokens_per_second", "goodput_requests_per_second"):
        a, b = changed[name], reference[name]
        compared[name] = None if _ratio(a, b) is None else {
            "ratio": _ratio(a, b), "ranges_overlap": a["min"] <= b["max"] and b["min"] <= a["max"]}
    return compared


def analyse(cells, repeats, startups=None, base_only=()):
    """`cells` are (target, cell_metrics) pairs from the matrix; `base_only` are cell_metrics without LoRA support."""
    groups = {}
    for target, cell in cells:
        groups.setdefault((target, cell["concurrency"]), []).append(cell)
    full = {key: spread(found) for key, found in groups.items() if len(found) == repeats}
    levels = [{"target": target, "concurrency": concurrency, "repeats": len(groups[target, concurrency]),
               "metrics": full.get((target, concurrency))} for target, concurrency in sorted(groups)]
    targets = {}
    for target in sorted({target for target, _ in groups}):
        tested = sorted(concurrency for name, concurrency in groups if name == target)
        sustained = {concurrency: (target, concurrency) in full and all(
            cell["metrics"]["failure_rate"] == 0 and (cell["metrics"]["slo_attainment"] or 0) >= ATTAINMENT
            for cell in groups[target, concurrency]) for concurrency in tested}
        first = full.get((target, 1))
        targets[target] = {
            "sustained": [concurrency for concurrency in tested if sustained[concurrency]],
            "maximum_tested_sustained_concurrency": max((c for c in tested if sustained[c]), default=None),
            "first_level_missing_slo": next((c for c in tested if (target, c) in full and not sustained[c]), None),
            "highest_tested_concurrency": tested[-1],
            "relative_to_concurrency_1": {str(c): {name: _ratio(full[target, c][name], first[name]) for name in (
                "ttft_ms_p50", "ttft_ms_p95", "latency_ms_p95", "tpot_ms_p95", "output_tokens_per_second")}
                for c in tested if c != 1 and first is not None and (target, c) in full}}
    both = sorted(c for target, c in full if target == "adapter" and ("base", c) in full)
    startups = startups or {}
    memory = None
    if {"lora", "base"} <= set(startups):
        memory = {name: None if None in (startups["lora"][name], startups["base"][name])
                  else startups["lora"][name] - startups["base"][name]
                  for name in ("seconds_to_ready", "model_loading_gib", "model_loading_seconds", "kv_cache_gib",
                               "kv_cache_tokens", "ready_used_mib")}
    return {"schema_version": "1", "notes": NOTES, "slo_attainment_threshold": ATTAINMENT,
            "cells": [{"target": target, **cell} for target, cell in cells], "levels": levels, "targets": targets,
            "adapter_relative_to_base": {str(c): _compare(full["adapter", c], full["base", c]) for c in both},
            "base_requests_with_lora_enabled_relative_to_without": {
                str(cell["concurrency"]): _compare(full["base", cell["concurrency"]], spread([cell]))
                for cell in base_only if ("base", cell["concurrency"]) in full},
            "base_only_cells": list(base_only), "startups": startups, "lora_server_minus_base_only_server": memory}

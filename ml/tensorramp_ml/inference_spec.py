"""Versioned workload, per-request evidence and report contracts for inference benchmarks."""
from datetime import datetime
import math
import re
from typing import Dict, List, Literal, Optional
from uuid import UUID

from pydantic import Field, field_validator, model_serializer, model_validator

from .artifacts import SHA, Contract
from .spec import digest

NS_PER_MS = 1_000_000
MARKER = "fake-stream-v1"
PERCENTILES = (50, 95, 99)
MIN_TAIL_SAMPLES = 2
FAILURES = ("connection_error", "http_error", "timeout", "cancelled", "malformed_stream",
            "interrupted_stream", "server_error", "empty_output", "unapproved_endpoint")
NOTICE = ("Synthetic evidence from a local fake endpoint. Timings describe the client and the fake "
          "server's script, not vLLM, CUDA or any language model.")
GPU_NOTICE = ("Self-reported manual GPU evidence. Client timings were measured, but the server, versions, GPU identity and "
              "adapter are declared by the operator. This is not proof of hardware identity or of a managed run.")
METHODOLOGY = {
    "clock": "Client time.monotonic_ns; offsets are nanoseconds from one per-run origin.",
    "load_model": "Closed loop: each of `concurrency` workers starts its next request after its previous one ends. "
                  "Offered load therefore falls when the server slows (coordinated omission); this is not an arrival-rate test.",
    "request_start": "Immediately before opening a new TCP connection; connection setup is included in latency and TTFT.",
    "request_end": "Read that completed the [DONE] event, or the moment a failure was classified.",
    "ttft": "First read completing an event with a non-empty content string, minus request start. "
            "Role-only, empty-content and keepalive events do not count; whitespace does.",
    "inter_chunk": "Gaps between successive reads that completed content events. Events coalesced into one read share one "
                   "arrival. A chunk is not assumed to be a token, so this is not inter-token latency.",
    "token_counts": "Only the server's final usage object; never inferred from chunks or text. For stop-terminated output "
                    "a server may count a stop token that produced no visible content.",
    "tpot": "(last content arrival - first content arrival) / (completion_tokens - 1), per request. Requires valid server "
            "usage with >= 2 tokens and >= 2 distinct arrivals. Biased low if the first chunk carries several tokens.",
    "success": "HTTP 200 event stream, valid chunks, finish_reason stop or length, non-empty content and [DONE].",
    "distributions": "Successful measured requests only, nearest-rank percentiles. A percentile needs at least "
                     "2 expected samples beyond it (p50: 4, p95: 40, p99: 200); this is a reporting floor, not a precision claim.",
    "window": "Earliest measured request start to latest measured request end, including failed requests.",
    "throughput": "Successful measured requests (or their server-reported output tokens) divided by the window.",
    "goodput": "Successful measured requests meeting every declared SLO, divided by the window (per second) "
               "and by offered, i.e. started, measured requests (fraction).",
    "warmup": "Warmup finishes before measurement starts. Its records are retained but excluded from the summary.",
}

GPU_METHODOLOGY = {
    **METHODOLOGY,
    "provenance": "Declared by the operator. The client only checks that the server lists both models, reports the declared "
                  "vLLM version and does not carry the fake server's marker.",
    "fixed_output": "With ignore_eos the model continues past its natural end, so output is for timing, not quality. Tokens "
                    "that render as empty text are counted by the server but have no content arrival, which biases TPOT low.",
    "targets": "Base and adapter requests use one LoRA-enabled server, unless the provenance declares no adapter. Base timings "
               "may differ between a server with LoRA enabled and one without.",
}
UNAVAILABLE = {
    "gpu_memory": "not captured: no GPU is involved and the client cannot observe one",
    "server_side_timing": "not captured: the client only sees network arrivals",
    "server_queue_time": "not captured: it is included in TTFT and cannot be separated by the client",
    "kv_and_prefix_cache": "not captured: the endpoint reports no cache state",
    "inter_token_latency": "not reported: the stream only shows chunk boundaries",
}
GPU_UNAVAILABLE = {
    **UNAVAILABLE,
    "gpu_memory": "not in this report: the client cannot observe it; see the separate sampler file if one was recorded",
    "kv_and_prefix_cache": "not captured by the client: prefix caching is only declared off in the server arguments",
    "hardware_identity": "not verified: GPU identifiers and versions are self-reported",
}


def omit_unset(names):
    """Serializer dropping optional fields added after version 1, so earlier hashes and reports are unchanged."""
    def serialize(self, handler):
        value = handler(self)
        return {key: item for key, item in value.items() if item is not None or key not in names}
    return model_serializer(mode="wrap")(serialize)


class Prompt(Contract):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    content: str = Field(min_length=1, max_length=65536)
    max_tokens: int = Field(ge=1, le=4096)


class SLO(Contract):
    ttft_ms: Optional[float] = Field(default=None, gt=0)
    latency_ms: Optional[float] = Field(default=None, gt=0)
    tpot_ms: Optional[float] = Field(default=None, gt=0)

    @model_validator(mode="after")
    def not_empty(self):
        if self.ttft_ms is None and self.latency_ms is None and self.tpot_ms is None:
            raise ValueError("An SLO needs at least one threshold")
        return self


class Workload(Contract):
    schema_version: Literal["1"]
    workload_id: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,63}$")
    model: str = Field(min_length=1, max_length=256)
    prompts: List[Prompt] = Field(min_length=1, max_length=256)
    temperature: float = Field(ge=0, le=2)
    seed: int = Field(ge=0, le=2**32 - 1)
    ignore_eos: bool
    warmup_requests: int = Field(ge=0, le=200)
    measured_requests: int = Field(ge=1, le=2000)
    concurrency: int = Field(ge=1, le=64)
    request_timeout_seconds: float = Field(gt=0, le=600)
    max_run_seconds: float = Field(gt=0, le=3600)
    slo: Optional[SLO] = None
    system: Optional[str] = Field(default=None, min_length=1, max_length=65536)
    # Every warmup and measured request gets its own prompt, instead of cycling through the list.
    distinct_prompts: Optional[Literal[True]] = None
    _serialize = omit_unset(("system", "distinct_prompts"))

    @model_validator(mode="after")
    def unique_prompts(self):
        if len({prompt.id for prompt in self.prompts}) != len(self.prompts):
            raise ValueError("Prompt identifiers must be unique")
        if self.distinct_prompts and (
                len(self.prompts) != self.measured_requests + self.warmup_requests
                or len({prompt.content for prompt in self.prompts}) != len(self.prompts)):
            raise ValueError("Distinct prompts need exactly one different prompt per request")
        return self

    def prompt_for(self, phase, index):
        if self.distinct_prompts and phase == "warmup":
            index += self.measured_requests
        return self.prompts[index % len(self.prompts)]

    def messages(self, prompt):
        system = [] if self.system is None else [{"role": "system", "content": self.system}]
        return system + [{"role": "user", "content": prompt.content}]

    def prompt_set_sha256(self):
        """Identity of what is asked, independent of request count, concurrency and SLO."""
        value = self.model_dump(mode="json")
        keys = ("model", "prompts", "temperature", "seed", "ignore_eos", "system", "distinct_prompts")
        return digest({key: value[key] for key in keys if key in value})

    def sha256(self):
        return digest(self.model_dump(mode="json"))

    def prompts_sha256(self):
        """Identity of the prompts alone, equal for matching base and adapter cells."""
        return digest([self.system, [prompt.model_dump(mode="json") for prompt in self.prompts]])


class RequestRecord(Contract):
    phase: Literal["warmup", "measured"]
    index: int = Field(ge=0)
    prompt_id: str
    start_ns: int = Field(ge=0)
    connected_ns: Optional[int] = Field(default=None, ge=0)
    end_ns: int = Field(ge=0)
    outcome: Literal[("success",) + FAILURES]
    detail: Optional[str] = Field(default=None, max_length=64)
    http_status: Optional[int] = None
    content_arrivals_ns: List[int]
    content_events: int = Field(ge=0)
    empty_events: int = Field(ge=0)
    content_chars: int = Field(ge=0)
    content_sha256: str = Field(pattern=SHA)
    finish_reason: Optional[str] = None
    prompt_tokens: Optional[int] = Field(default=None, ge=0)
    completion_tokens: Optional[int] = Field(default=None, ge=1)
    tokens_unavailable_reason: Optional[str] = None

    @model_validator(mode="after")
    def consistent(self):
        times = [self.start_ns, *([] if self.connected_ns is None else [self.connected_ns]),
                 *self.content_arrivals_ns, self.end_ns]
        if times != sorted(times) or len(set(self.content_arrivals_ns)) != len(self.content_arrivals_ns):
            raise ValueError("Request timestamps are not monotonic")
        if (len(self.content_arrivals_ns) > self.content_events
                or bool(self.content_arrivals_ns) != bool(self.content_events)):
            raise ValueError("Content arrivals do not match content events")
        if (self.completion_tokens is None) != (self.tokens_unavailable_reason is not None):
            raise ValueError("Token count must be either reported or explained")
        if self.outcome == "success" and not self.content_events:
            raise ValueError("Successful request has no content")
        return self

    @property
    def latency_ms(self):
        return (self.end_ns - self.start_ns) / NS_PER_MS

    @property
    def ttft_ms(self):
        return (self.content_arrivals_ns[0] - self.start_ns) / NS_PER_MS if self.content_arrivals_ns else None

    @property
    def inter_chunk_ms(self):
        times = self.content_arrivals_ns
        return [(b - a) / NS_PER_MS for a, b in zip(times, times[1:])]

    @property
    def tpot_ms(self):
        times = self.content_arrivals_ns
        if self.completion_tokens is None or self.completion_tokens < 2 or len(times) < 2:
            return None
        return (times[-1] - times[0]) / NS_PER_MS / (self.completion_tokens - 1)


class Metric(Contract):
    value: Optional[float] = None
    unavailable_reason: Optional[str] = None

    @model_validator(mode="after")
    def measured_or_explained(self):
        if (self.value is None) == (self.unavailable_reason is None):
            raise ValueError("A metric is either measured or explained as unavailable")
        return self


class Distribution(Contract):
    count: int = Field(ge=0)
    eligible_requests: int = Field(ge=0)
    minimum: Metric
    mean: Metric
    maximum: Metric
    p50: Metric
    p95: Metric
    p99: Metric


class Summary(Contract):
    planned: int
    offered: int
    not_started: int
    succeeded: int
    failed: int
    failures: Dict[str, int]
    peak_in_flight: int
    window_seconds: Metric
    latency_ms: Distribution
    ttft_ms: Distribution
    tpot_ms: Distribution
    inter_chunk_ms: Distribution
    requests_with_token_counts: int
    output_tokens: Metric
    request_throughput_per_second: Metric
    output_token_throughput_per_second: Metric
    slo_met: Metric
    goodput_requests_per_second: Metric
    goodput_fraction: Metric


class WarmupSummary(Contract):
    planned: int
    started: int
    succeeded: int


class ClientCPU(Contract):
    """User plus system CPU time of the client process during the measured phase only."""
    scope: Literal["client_process", "client_and_fake_server"]
    cpu_seconds: float = Field(ge=0)
    wall_seconds: float = Field(gt=0)
    mean_cores: float = Field(ge=0)

    @model_validator(mode="after")
    def consistent(self):
        if self.mean_cores != self.cpu_seconds / self.wall_seconds:
            raise ValueError("Client CPU accounting does not add up")
        return self


ADAPTER_FILES = ("adapter_config.json", "adapter_model.safetensors")
GPU_UUID = r"^GPU-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
VERSION = r"^[0-9]+(\.[0-9A-Za-z+]+)+$"


def argument(arguments, name):
    """Value of `--name value` or `--name=value`; the flag must appear exactly once."""
    found = [arguments[i + 1] if item == name and i + 1 < len(arguments) else item[len(name) + 1:]
             for i, item in enumerate(arguments) if item == name or item.startswith(name + "=")]
    return found[0] if len(found) == 1 else None


class Provenance(Contract):
    """Operator-declared server identity. Self-reported: nothing here proves which hardware ran."""
    attestation: Literal["self_reported"]
    vllm_version: str = Field(pattern=VERSION)
    torch_version: str = Field(pattern=VERSION)
    cuda_version: str = Field(pattern=VERSION)
    driver_version: str = Field(pattern=VERSION)
    server_python_version: str = Field(pattern=VERSION)
    server_arguments: List[str] = Field(min_length=1, max_length=200)
    base_model: str = Field(min_length=1, max_length=256)
    base_model_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    # Both explicitly null for a server started without LoRA support.
    adapter_name: Optional[str] = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    adapter_sha256: Optional[Dict[str, str]]
    assigned_gpu_uuids: List[str] = Field(min_length=1, max_length=16)
    selected_gpu_uuid: str
    session_started_utc: str

    @field_validator("session_started_utc")
    @classmethod
    def aware_timestamp(cls, value):
        try:
            aware = datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
        except ValueError:
            aware = False
        if not aware:
            raise ValueError("Session start must be an ISO timestamp with a UTC offset")
        return value

    @model_validator(mode="after")
    def consistent(self):
        uuids, arguments = self.assigned_gpu_uuids, self.server_arguments
        if (any(not re.fullmatch(GPU_UUID, value) for value in uuids) or len(set(uuids)) != len(uuids)
                or self.selected_gpu_uuid not in uuids):
            raise ValueError("Selected GPU must be one of the distinct assigned GPU UUIDs")
        hashes = self.adapter_sha256
        if (hashes is None) != (self.adapter_name is None):
            raise ValueError("Adapter name and hashes must be declared together")
        if hashes is not None and (set(hashes) != set(ADAPTER_FILES)
                                   or any(not re.fullmatch(SHA, value) for value in hashes.values())):
            raise ValueError("Both adapter files need a SHA-256 hash")
        if any(item.startswith(("--api-key", "--hf-token")) for item in arguments):
            raise ValueError("Server arguments must not contain credentials")
        if (argument(arguments, "--revision") != self.base_model_revision
                or argument(arguments, "--tokenizer-revision") != self.base_model_revision
                or argument(arguments, "--host") != "127.0.0.1"
                or arguments.count("--no-enable-prefix-caching") != 1
                or (any("lora" in item for item in arguments) if self.adapter_name is None else
                    not (argument(arguments, "--lora-modules") or "").startswith(self.adapter_name + "=")
                    or arguments.count("--enable-lora") != 1)):
            raise ValueError("Server arguments do not match the declared model, adapter and loopback setup")
        return self


class Report(Contract):
    schema_version: Literal["1"]
    kind: Literal["inference_benchmark"]
    evidence_class: Literal["synthetic", "manual_gpu"]
    evidence_notice: Literal[NOTICE, GPU_NOTICE]
    run_id: UUID
    started_utc: str
    status: Literal["completed", "cancelled", "run_deadline"]
    workload: Workload
    workload_sha256: str = Field(pattern=SHA)
    prompt_set_sha256: str = Field(pattern=SHA)
    endpoint: Dict[str, str]
    client_environment: Dict
    methodology: Dict[str, str]
    unavailable: Dict[str, str]
    warmup: WarmupSummary
    summary: Summary
    requests: List[RequestRecord]
    provenance: Optional[Provenance] = None
    client_cpu: Optional[ClientCPU] = None
    _serialize = omit_unset(("provenance", "client_cpu"))

    @model_validator(mode="after")
    def classes_stay_separate(self):
        if self.evidence_class == "synthetic":
            valid = (self.evidence_notice == NOTICE and self.provenance is None
                     and self.endpoint.get("synthetic_marker") == MARKER)
        else:
            source = self.provenance
            valid = (self.evidence_notice == GPU_NOTICE and "synthetic_marker" not in self.endpoint
                     and self.unavailable == GPU_UNAVAILABLE and source is not None
                     and self.workload.model in (source.base_model, source.adapter_name)
                     and self.client_cpu is not None and self.client_cpu.scope == "client_process")
        if not valid:
            raise ValueError("Report content does not match its evidence class")
        return self


def measured(value):
    return Metric(value=value)


def missing(reason):
    return Metric(unavailable_reason=reason)


def percentile(ordered, percent):
    """Nearest rank over sorted values, or the reason there are too few of them."""
    count, needed = len(ordered), math.ceil(MIN_TAIL_SAMPLES * 100 / (100 - percent))
    if count < needed:
        return missing(f"insufficient_samples:{count}<{needed}")
    return measured(ordered[math.ceil(percent * count / 100) - 1])


def distribution(values, eligible):
    ordered, count = sorted(values), len(values)
    result = {f"p{percent}": percentile(ordered, percent) for percent in PERCENTILES}
    basic = {"minimum": min, "mean": lambda items: math.fsum(items) / len(items), "maximum": max}
    for name, function in basic.items():
        result[name] = measured(function(ordered)) if ordered else missing("no_samples")
    return Distribution(count=count, eligible_requests=eligible, **result)


def peak_in_flight(records):
    # An end sorts before a start at the same instant.
    events = sorted([(r.start_ns, 1) for r in records] + [(r.end_ns, -1) for r in records])
    active = peak = 0
    for _, change in events:
        active += change
        peak = max(peak, active)
    return peak


def summarize(workload, records):
    """Summarize measured records only; reproducible from a saved report."""
    offered = [record for record in records if record.phase == "measured"]
    succeeded = [record for record in offered if record.outcome == "success"]
    window = (max(r.end_ns for r in offered) - min(r.start_ns for r in offered)) / 1e9 if offered else 0

    def per_second(value):
        return measured(value / window) if window > 0 else missing("no_measurement_window")

    counted = [r.completion_tokens for r in succeeded if r.completion_tokens is not None]
    if not succeeded:
        tokens = missing("no_successful_requests")
    elif len(counted) != len(succeeded):
        tokens = missing(f"server_token_counts_missing:{len(succeeded) - len(counted)}_of_{len(succeeded)}")
    else:
        tokens = measured(sum(counted))

    slo = workload.slo
    if slo is None:
        met = missing("no_slo_declared")
    elif not offered:
        met = missing("no_offered_requests")
    elif slo.tpot_ms is not None and any(r.tpot_ms is None for r in succeeded):
        met = missing("tpot_slo_not_evaluable")
    else:
        met = measured(sum(all(limit is None or value <= limit for value, limit in (
            (r.ttft_ms, slo.ttft_ms), (r.latency_ms, slo.latency_ms), (r.tpot_ms, slo.tpot_ms)))
            for r in succeeded))

    failures = {name: sum(r.outcome == name for r in offered) for name in FAILURES}
    return Summary(
        planned=workload.measured_requests, offered=len(offered),
        not_started=workload.measured_requests - len(offered),
        succeeded=len(succeeded), failed=len(offered) - len(succeeded),
        failures={name: count for name, count in failures.items() if count},
        peak_in_flight=peak_in_flight(offered),
        window_seconds=measured(window) if window > 0 else missing("no_measurement_window"),
        latency_ms=distribution([r.latency_ms for r in succeeded], len(succeeded)),
        ttft_ms=distribution([r.ttft_ms for r in succeeded], len(succeeded)),
        tpot_ms=distribution([r.tpot_ms for r in succeeded if r.tpot_ms is not None], len(succeeded)),
        inter_chunk_ms=distribution([gap for r in succeeded for gap in r.inter_chunk_ms], len(succeeded)),
        requests_with_token_counts=len(counted), output_tokens=tokens,
        request_throughput_per_second=per_second(len(succeeded)),
        output_token_throughput_per_second=tokens if tokens.value is None else per_second(tokens.value),
        slo_met=met,
        goodput_requests_per_second=met if met.value is None else per_second(met.value),
        goodput_fraction=met if met.value is None else measured(met.value / len(offered)))


def summarize_warmup(workload, records):
    warmup = [record for record in records if record.phase == "warmup"]
    return WarmupSummary(planned=workload.warmup_requests, started=len(warmup),
                         succeeded=sum(record.outcome == "success" for record in warmup))


def validate_report(data):
    """Validate saved JSON and recompute everything derived from its raw records."""
    report = Report.model_validate_json(data)
    workload, records = report.workload, report.requests
    if (report.workload_sha256 != workload.sha256()
            or report.prompt_set_sha256 != workload.prompt_set_sha256()):
        raise ValueError("Workload hash mismatch")
    if report.methodology != (METHODOLOGY if report.evidence_class == "synthetic" else GPU_METHODOLOGY):
        raise ValueError("Unknown measurement methodology")
    for phase, planned in (("warmup", workload.warmup_requests), ("measured", workload.measured_requests)):
        found = [record for record in records if record.phase == phase]
        if ([record.index for record in found] != list(range(len(found))) or len(found) > planned
                or (report.status == "completed" and len(found) != planned)
                or any(record.prompt_id != workload.prompt_for(phase, record.index).id for record in found)):
            raise ValueError("Request records do not match the workload")
    warmup_ends = [record.end_ns for record in records if record.phase == "warmup"]
    starts = [record.start_ns for record in records if record.phase == "measured"]
    if warmup_ends and starts and max(warmup_ends) > min(starts):
        raise ValueError("Warmup overlaps measurement")
    if report.summary != summarize(workload, records) or report.warmup != summarize_warmup(workload, records):
        raise ValueError("Summary does not match the raw request records")
    return report

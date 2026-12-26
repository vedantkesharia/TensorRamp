"""Synthetic protocol and measurement tests; no timing here is a serving result."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading

from pydantic import ValidationError
import pytest

from tensorramp_ml import inference_benchmark as client
from tensorramp_ml.inference_benchmark import Cancellation, Endpoint, EventParser, RequestFailure, StreamRecorder
from tensorramp_ml.inference_fake_server import DISCONNECT, DONE, FakeResponse, chunk, event, serve, stream, usage
from tensorramp_ml.inference_spec import (Report, RequestRecord, Workload, distribution, peak_in_flight, summarize,
                                          validate_report)

ROOT = Path(__file__).parents[1]
MODEL = "tensorramp/fake-stream"
MS = 1_000_000


def workload(**changes):
    value = dict(schema_version="1", workload_id="unit", model=MODEL, temperature=0, seed=1, ignore_eos=True,
                 prompts=[{"id": "a", "content": "first", "max_tokens": 32},
                          {"id": "b", "content": "second", "max_tokens": 32}],
                 warmup_requests=0, measured_requests=1, concurrency=1, request_timeout_seconds=10,
                 max_run_seconds=30)
    return Workload.model_validate({**value, **changes})


def run(responder, cancellation=None, **changes):
    with serve(MODEL, responder) as server:
        report = client.run_benchmark(workload(**changes), server.url, cancellation=cancellation)
    # Every run's saved form must validate and recompute.
    assert validate_report(report.model_dump_json()) == report
    return report, server


def record(index, start, arrivals, end, tokens=None, outcome="success", phase="measured"):
    return RequestRecord(phase=phase, index=index, prompt_id="ab"[index % 2], start_ns=start * MS, end_ns=end * MS,
                         outcome=outcome, content_arrivals_ns=[a * MS for a in arrivals],
                         content_events=len(arrivals), empty_events=0, content_chars=len(arrivals),
                         content_sha256="0" * 64, completion_tokens=tokens,
                         tokens_unavailable_reason="not_reported_by_server" if tokens is None else None)


# Stream parsing with controlled arrival times

@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_every_fragment_boundary_yields_the_same_events(newline):
    raw = (b": keepalive\n\ndata:\n\n" + chunk("h\u00e9llo") + b"event: x\ndata: one\ndata: two\n\n" + DONE
           ).replace(b"\n", newline)
    # json.dumps escapes non-ASCII, so add a raw multibyte payload as well.
    raw += b"data: " + "\u20ac".encode() + newline * 2
    expected = EventParser().feed(raw)
    assert expected[1:] == [b"one\ntwo", b"[DONE]", "\u20ac".encode()]
    for split in range(len(raw) + 1):
        parser = EventParser()
        assert parser.feed(raw[:split]) + parser.feed(raw[split:]) == expected
    parser = EventParser()
    assert [item for byte in raw for item in parser.feed(bytes([byte]))] == expected
    assert parser.empty_events == 2


def test_first_nonempty_content_and_tpot_use_exact_arrivals():
    recorder = StreamRecorder(32)
    first = chunk("A")
    for now, data in ((10, chunk("", role="assistant")), (20, b": ping\n\n"), (25, chunk("")),
                      (30, first[:15]), (50, first[15:]),          # an event counts when it completes
                      (70, chunk("BC") + chunk("D")),              # coalesced: two events, one arrival
                      (110, chunk("E")), (115, chunk(finish_reason="length")), (120, usage(3, 7) + DONE)):
        recorder.feed(data, now * MS)
    recorder.check_success()
    result = RequestRecord(phase="measured", index=0, prompt_id="a", start_ns=5 * MS, end_ns=120 * MS,
                           outcome="success", **recorder.evidence())
    assert result.ttft_ms == 45 and result.latency_ms == 115
    assert result.content_events == 4 and result.inter_chunk_ms == [20, 40]
    assert result.tpot_ms == 60 / 6          # denominator is server tokens - 1, not chunks - 1
    assert result.empty_events == 5 and result.content_chars == 5


def test_missing_invalid_and_partial_usage_are_unavailable():
    def evidence(*parts):
        recorder = StreamRecorder(32)
        recorder.feed(b"".join(parts), 1)
        return recorder.evidence()
    assert evidence(chunk("a"), DONE)["tokens_unavailable_reason"] == "not_reported_by_server"
    for bad in (0, -1, 33, True, "5", None):
        found = evidence(chunk("a"), event({"choices": [], "usage": {"completion_tokens": bad}}), DONE)
        assert (found["completion_tokens"], found["tokens_unavailable_reason"]) == (None, "invalid_server_usage")
    assert evidence(chunk("a"), usage(1, 5))["tokens_unavailable_reason"] == "stream_incomplete"
    assert evidence(chunk("a"), usage(1, 5), DONE)["completion_tokens"] == 5


@pytest.mark.parametrize("payload, outcome, detail", [
    (event(b"{broken"), "malformed_stream", "invalid_json"),
    (event([1]), "malformed_stream", "invalid_chunk"),
    (event({"choices": None}), "malformed_stream", "invalid_choices"),
    (event({"choices": [{"delta": {"content": 5}}]}), "malformed_stream", "invalid_content"),
    (chunk(reasoning_content="hidden"), "malformed_stream", "unsupported_delta"),
    (event({"error": {"message": "private"}}), "server_error", "error_event"),
])
def test_bad_events_are_classified(payload, outcome, detail):
    with pytest.raises(RequestFailure) as caught:
        StreamRecorder(32).feed(payload, 1)
    assert (caught.value.outcome, caught.value.detail) == (outcome, detail)


def test_unterminated_event_is_bounded(monkeypatch):
    monkeypatch.setattr(client, "MAX_EVENT_BYTES", 100)
    with pytest.raises(RequestFailure, match="event_too_large"):
        EventParser().feed(b"data: " + b"x" * 101)
    parser = EventParser()
    with pytest.raises(RequestFailure, match="event_too_large"):
        for _ in range(20):
            parser.feed(b"data: 1234567890\n")


# Aggregation from constructed records

def test_throughput_and_goodput_denominators():
    records = [record(0, 0, [0], 1, 9, phase="warmup"),
               record(0, 1000, [1100, 1200], 1200, 11), record(1, 1000, [1500, 1600], 1700, 21),
               record(2, 1200, [1300], 3000, outcome="timeout")]
    summary = summarize(workload(warmup_requests=1, measured_requests=4, concurrency=2, slo={"ttft_ms": 200}), records)
    assert (summary.planned, summary.offered, summary.not_started) == (4, 3, 1)
    assert (summary.succeeded, summary.failed, summary.failures) == (2, 1, {"timeout": 1})
    assert summary.window_seconds.value == 2           # includes the failed request, excludes warmup
    assert summary.request_throughput_per_second.value == 1
    assert summary.output_tokens.value == 32 and summary.output_token_throughput_per_second.value == 16
    assert summary.slo_met.value == 1 and summary.goodput_requests_per_second.value == .5
    assert summary.goodput_fraction.value == pytest.approx(1 / 3)
    assert summary.latency_ms.count == 2 and summary.peak_in_flight == 2


def test_partial_token_coverage_never_becomes_a_throughput():
    summary = summarize(workload(measured_requests=2, slo={"tpot_ms": 100}),
                        [record(0, 0, [1, 2], 3, 5), record(1, 3, [4, 5], 6)])
    assert summary.requests_with_token_counts == 1 and summary.tpot_ms.count == 1
    assert summary.tpot_ms.eligible_requests == 2
    assert summary.output_token_throughput_per_second.unavailable_reason == "server_token_counts_missing:1_of_2"
    assert summary.goodput_fraction.unavailable_reason == "tpot_slo_not_evaluable"
    assert summary.request_throughput_per_second.value is not None
    no_slo = summarize(workload(), [record(0, 0, [1], 2, 1)])
    assert no_slo.goodput_fraction.unavailable_reason == "no_slo_declared"
    assert no_slo.tpot_ms.count == 0               # one token has no inter-token interval


def test_percentiles_need_enough_samples():
    values = list(range(1, 201))
    full = distribution(values, 200)
    assert (full.p50.value, full.p95.value, full.p99.value) == (100, 190, 198)
    assert distribution(values[:199], 199).p99.unavailable_reason == "insufficient_samples:199<200"
    assert distribution(values[:39], 39).p95.value is None and distribution(values[:40], 40).p95.value == 38
    assert distribution([1, 2, 3], 3).p50.value is None and distribution([], 0).mean.value is None


def test_back_to_back_requests_are_not_concurrent():
    assert peak_in_flight([record(0, 0, [1], 5), record(1, 5, [6], 9)]) == 1


# Real loopback HTTP

def test_successful_stream_with_fragments_and_keepalives():
    raw = b": ping\n\n" + chunk("", role="assistant") + chunk("Hi ") + b"data:\n\n" + chunk("there") \
        + chunk("", finish_reason="stop") + usage(4, 2) + DONE
    report, server = run(lambda *_: FakeResponse([raw[i:i + 7] for i in range(0, len(raw), 7)]))
    result = report.requests[0]
    assert (result.outcome, result.http_status, result.finish_reason) == ("success", 200, "stop")
    assert (result.content_events, result.content_chars, result.completion_tokens) == (2, 8, 2)
    assert result.start_ns <= result.connected_ns < result.content_arrivals_ns[0] < result.end_ns
    sent = server.bodies[0]
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    assert sent["messages"] == [{"role": "user", "content": "first"}] and sent["max_tokens"] == 32


def test_ttft_waits_for_content_not_headers_or_role():
    report, _ = run(lambda *_: FakeResponse([chunk("", role="assistant"), .05, chunk("x"),
                                             chunk(finish_reason="length"), DONE]))
    result = report.requests[0]
    assert (result.content_arrivals_ns[0] - result.connected_ns) / MS >= 45
    assert result.tpot_ms is None and result.completion_tokens is None
    assert report.summary.output_tokens.unavailable_reason == "server_token_counts_missing:1_of_1"


def test_concurrency_reaches_but_never_exceeds_the_bound():
    # Each group of three must be in flight together or the barrier breaks.
    barrier = threading.Barrier(3)

    def responder(*_):
        response = stream(["a", "b"], tokens=2)
        response.steps.insert(1, lambda: barrier.wait(timeout=5))
        return response
    report, server = run(responder, measured_requests=12, concurrency=3)
    assert report.summary.succeeded == 12 and not barrier.broken
    assert server.peak_active == 3 and report.summary.peak_in_flight == 3
    assert [r.prompt_id for r in report.requests] == ["a", "b"] * 6


def test_warmup_is_separate_and_excluded():
    def responder(index, _):
        return stream(["slow", "x"], tokens=30, first_delay=.1) if index < 2 else stream(["y", "z"], tokens=2)
    report, server = run(responder, warmup_requests=2, measured_requests=5, concurrency=2)
    assert len(server.bodies) == 7 and len(report.requests) == 7
    assert (report.warmup.started, report.warmup.succeeded, report.summary.offered) == (2, 2, 5)
    assert report.summary.output_tokens.value == 10 and report.summary.ttft_ms.count == 5
    warm = [r for r in report.requests if r.phase == "warmup"]
    assert max(r.end_ns for r in warm) <= min(r.start_ns for r in report.requests if r.phase == "measured")


@pytest.mark.parametrize("response, outcome, detail", [
    (FakeResponse([b"private server text"], status=503), "http_error", "status_503"),
    (FakeResponse([b""], status=302), "http_error", "status_302"),
    (FakeResponse([chunk("a")], content_type="application/json"), "malformed_stream", "wrong_content_type"),
    (FakeResponse([chunk("a"), event(b"{broken"), DONE]), "malformed_stream", "invalid_json"),
    (FakeResponse([chunk("a"), DONE]), "malformed_stream", "missing_finish_reason"),
    (FakeResponse([chunk("a")]), "interrupted_stream", "eof_before_done"),
    (FakeResponse([chunk("a"), chunk("b")[:9], DISCONNECT]), "interrupted_stream", "IncompleteRead"),
    (FakeResponse([chunk("", finish_reason="stop"), usage(1, 1), DONE]), "empty_output", "no_content"),
    (FakeResponse([chunk("a"), event({"error": {"message": "x"}})]), "server_error", "error_event"),
    (FakeResponse([chunk("a"), DONE], marked=False), "unapproved_endpoint", "missing_synthetic_marker"),
])
def test_failures_are_classified_and_do_not_stop_the_run(response, outcome, detail):
    report, _ = run(lambda index, _: response if index == 0 else stream(["ok", "ok"], tokens=2), measured_requests=2)
    failed, good = report.requests
    assert (failed.outcome, failed.detail, good.outcome) == (outcome, detail, "success")
    assert failed.completion_tokens is None or outcome == "empty_output"
    assert report.status == "completed" and report.summary.failures == {outcome: 1}
    assert report.summary.latency_ms.count == 1 and "private" not in report.model_dump_json()


@pytest.mark.parametrize("dripping", [False, True])
def test_total_deadline_even_when_bytes_keep_arriving(dripping):
    steps = [b": ping\n\n", .02] * 100 if dripping else [chunk("a"), 2]
    report, _ = run(lambda *_: FakeResponse(steps), request_timeout_seconds=.2)
    result = report.requests[0]
    assert result.outcome == "timeout" and 200 <= result.latency_ms < 1500
    assert result.content_events == (0 if dripping else 1)
    assert report.summary.failures == {"timeout": 1} and report.summary.latency_ms.count == 0


@pytest.mark.parametrize("by_deadline", [False, True])
def test_cancellation_interrupts_reads_and_stops_new_requests(by_deadline):
    streaming, release, cancellation = threading.Event(), threading.Event(), Cancellation()

    def responder(*_):
        return FakeResponse([chunk("a"), streaming.set, lambda: release.wait(5)])

    def stop():
        if streaming.wait(5):
            cancellation.cancel()
    if not by_deadline:
        threading.Thread(target=stop, daemon=True).start()
    try:
        report, server = run(responder, cancellation, measured_requests=10, concurrency=2,
                             max_run_seconds=.3 if by_deadline else 30)
    finally:
        release.set()
    assert report.status == ("run_deadline" if by_deadline else "cancelled")
    assert {r.outcome for r in report.requests} == {"cancelled"} and len(server.bodies) <= 2
    assert report.summary.offered + report.summary.not_started == 10 and report.summary.offered <= 2


def test_connection_failures_are_classified(monkeypatch):
    def attempt():
        return client.execute_request(endpoint, workload(), "measured", 0, client.time.monotonic_ns, Cancellation())
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        endpoint = Endpoint(f"http://127.0.0.1:{closed.getsockname()[1]}")
    refused = attempt()
    assert (refused.outcome, refused.detail) == ("connection_error", "ConnectionRefusedError")
    assert refused.connected_ns is None
    # The OS connect timeout and Python's socket timeout are different exceptions on Python 3.9.
    for error in (TimeoutError(60, "Operation timed out"), socket.timeout("timed out")):
        def fail(*_, **__):
            raise error
        monkeypatch.setattr(client.socket, "create_connection", fail)
        assert attempt().outcome == "timeout"


# Endpoint approval, schema and labels

@pytest.mark.parametrize("url", ["http://example.com:80", "http://10.0.0.1:8000", "http://0.0.0.0:8000",
                                 "https://127.0.0.1:8000", "http://127.0.0.1", "http://u:p@127.0.0.1:8000",
                                 "http://127.0.0.1:8000/v1", "http://127.0.0.1.example.com:80"])
def test_only_explicit_loopback_endpoints_are_accepted(url):
    with pytest.raises(ValueError):
        Endpoint(url)


def test_name_resolving_off_loopback_is_refused_before_sending(monkeypatch):
    class Remote:
        sent = closed = False
        def getpeername(self): return ("192.0.2.1", 80)
        def sendall(self, _): self.sent = True
        def close(self): self.closed = True
    remote = Remote()
    monkeypatch.setattr(client.socket, "create_connection", lambda *_, **__: remote)
    with pytest.raises(RequestFailure, match="peer_not_loopback"):
        Endpoint("http://localhost:80").preflight(MODEL)
    assert remote.closed and not remote.sent


def test_unmarked_server_is_refused_before_any_prompt(monkeypatch):
    monkeypatch.setattr("tensorramp_ml.inference_fake_server.MARKER", "something-else")
    with serve(MODEL) as server:
        with pytest.raises(ValueError, match="needs manual GPU mode with provenance"):
            client.run_benchmark(workload(), server.url)
    assert server.bodies == []


def test_report_is_labeled_synthetic_and_tampering_is_detected():
    report, _ = run(lambda *_: stream(["a", "b"], tokens=2), measured_requests=2)
    saved = report.model_dump(mode="json")
    assert set(saved) == {"schema_version", "kind", "evidence_class", "evidence_notice", "run_id", "started_utc",
                          "status", "workload", "workload_sha256", "prompt_set_sha256", "endpoint",
                          "client_environment", "methodology", "unavailable", "warmup", "summary", "requests",
                          "client_cpu"}
    assert (saved["schema_version"], saved["evidence_class"]) == ("1", "synthetic")
    assert "not vLLM" in saved["evidence_notice"] and {"gpu_memory", "server_side_timing"} <= set(saved["unavailable"])
    for path, value in ((("evidence_class",), "measured_vllm"), (("evidence_notice",), "vLLM on T4"),
                        (("schema_version",), "2"), (("gpu_memory_bytes",), 1)):
        with pytest.raises(ValidationError):
            Report.model_validate({**saved, path[0]: value})
    for section, key, value, message in (("summary", "succeeded", 3, "Summary"), ("workload", "seed", 9, "hash"),
                                         ("requests", 0, saved["requests"][1], "records")):
        changed = json.loads(json.dumps(saved))
        changed[section][key] = value
        with pytest.raises(ValueError, match=message):
            validate_report(json.dumps(changed))


def test_script_writes_validated_synthetic_report_without_overwriting(tmp_path):
    output = tmp_path / "report.json"
    command = [sys.executable, str(ROOT / "scripts/benchmark_inference.py"), "--fake", "--requests", "6",
               "--warmup", "2", "--concurrency", "2", "--output", str(output)]
    env = {"PYTHONPATH": f"{ROOT / 'backend'}:{ROOT / 'ml'}"}
    first = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["evidence_class"] == "synthetic"
    data = output.read_bytes()
    report = validate_report(data)
    assert report.summary.succeeded == 6 and report.workload.concurrency == 2
    assert report.summary.latency_ms.p99.value is None
    assert subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=60).returncode != 0
    assert output.read_bytes() == data

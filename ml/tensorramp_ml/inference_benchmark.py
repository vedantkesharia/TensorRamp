"""Bounded closed-loop streaming benchmark client, restricted to loopback endpoints."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import socket
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .inference_spec import (GPU_METHODOLOGY, GPU_NOTICE, GPU_UNAVAILABLE, MARKER, METHODOLOGY, NOTICE, UNAVAILABLE,
                             ClientCPU, Report, RequestRecord, summarize, summarize_warmup)
from .spec import canonical_json

MARKER_HEADER = "X-TensorRamp-Synthetic"
MAX_EVENT_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class RequestFailure(Exception):
    def __init__(self, outcome, detail):
        super().__init__(f"{outcome}: {detail}")
        self.outcome, self.detail = outcome, detail


class EventParser:
    """Incremental server-sent-event parser returning completed data payloads."""

    def __init__(self):
        self._buffer, self._data, self._data_bytes = b"", [], 0
        self._skip_lf = False
        self.empty_events = 0

    def feed(self, chunk):
        if chunk and self._skip_lf:
            chunk = chunk[1:] if chunk[:1] == b"\n" else chunk
            self._skip_lf = False
        self._buffer += chunk
        # A CR ends its line at once, so its event is not delayed until the next read.
        self._skip_lf = self._skip_lf or self._buffer.endswith(b"\r")
        *lines, self._buffer = re.split(rb"\r\n|\n|\r", self._buffer)
        events = []
        for line in lines:
            if line.startswith(b":"):
                self.empty_events += 1
            elif line:
                name, _, value = line.partition(b":")
                if name == b"data":
                    self._data.append(value[1:] if value[:1] == b" " else value)
                    self._data_bytes += len(value)
            elif self._data:
                payload = b"\n".join(self._data)
                self._data, self._data_bytes = [], 0
                if payload.strip():
                    events.append(payload)
                else:
                    self.empty_events += 1
        if len(self._buffer) + self._data_bytes > MAX_EVENT_BYTES:
            raise RequestFailure("malformed_stream", "event_too_large")
        return events


class StreamRecorder:
    """Turn (bytes, arrival time) pairs into content, usage and timing evidence."""

    def __init__(self, max_tokens):
        self._parser, self._max_tokens = EventParser(), max_tokens
        self._usage, self._hash = None, hashlib.sha256()
        self.arrivals, self.content_events, self.content_chars = [], 0, 0
        self.blank_chunks, self.finish_reason, self.done = 0, None, False

    def feed(self, chunk, now):
        for payload in self._parser.feed(chunk):
            if payload == b"[DONE]":
                self.done = True
                return
            self._chunk(payload, now)

    def _chunk(self, payload, now):
        try:
            value = json.loads(payload)
        except ValueError:
            raise RequestFailure("malformed_stream", "invalid_json") from None
        if not isinstance(value, dict):
            raise RequestFailure("malformed_stream", "invalid_chunk")
        if value.get("error") is not None:
            raise RequestFailure("server_error", "error_event")
        choices = value.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            raise RequestFailure("malformed_stream", "invalid_choices")
        if value.get("usage") is not None:
            self._usage = value["usage"]
        content = None
        if choices:
            choice = choices[0]
            delta = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(delta, dict):
                raise RequestFailure("malformed_stream", "invalid_delta")
            if any(delta.get(key) for key in ("tool_calls", "reasoning_content", "reasoning")):
                # Their tokens would enter usage but not visible content timing.
                raise RequestFailure("malformed_stream", "unsupported_delta")
            content = delta.get("content")
            if content is not None and not isinstance(content, str):
                raise RequestFailure("malformed_stream", "invalid_content")
            if choice.get("finish_reason") is not None:
                self.finish_reason = str(choice["finish_reason"])[:32]
        if content:
            self.content_events += 1
            self.content_chars += len(content)
            self._hash.update(content.encode("utf-8", "surrogatepass"))
            if not self.arrivals or now > self.arrivals[-1]:
                self.arrivals.append(now)
        else:
            self.blank_chunks += 1

    def check_success(self):
        if self.finish_reason is None:
            raise RequestFailure("malformed_stream", "missing_finish_reason")
        if self.finish_reason not in ("stop", "length"):
            raise RequestFailure("server_error", "unexpected_finish_reason")
        if not self.content_events:
            raise RequestFailure("empty_output", "no_content")

    def evidence(self):
        prompt = completion = None
        reason = "not_reported_by_server"
        if self._usage is not None:
            usage = self._usage if isinstance(self._usage, dict) else {}
            prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
            prompt = prompt if type(prompt) is int and prompt >= 0 else None
            reason = None
            if type(completion) is not int or not 1 <= completion <= self._max_tokens:
                completion, reason = None, "invalid_server_usage"
        if reason is None and not self.done:
            # Usage seen before a failure may be a running count, not the total.
            completion, reason = None, "stream_incomplete"
        return dict(content_arrivals_ns=self.arrivals, content_events=self.content_events,
                    empty_events=self._parser.empty_events + self.blank_chunks,
                    content_chars=self.content_chars, content_sha256=self._hash.hexdigest(),
                    finish_reason=self.finish_reason, prompt_tokens=prompt,
                    completion_tokens=completion, tokens_unavailable_reason=reason)


class Cancellation:
    """Thread-safe stop signal which also interrupts sockets blocked in a read."""

    def __init__(self):
        self._lock, self._watches, self.reason = threading.Lock(), set(), None

    def cancel(self, reason="cancelled"):
        with self._lock:
            self.reason = self.reason or reason
            watches = list(self._watches)
        for watch in watches:
            watch.abort("cancelled")

    def add(self, watch):
        with self._lock:
            self._watches.add(watch)
            cancelled = self.reason is not None
        if cancelled:
            watch.abort("cancelled")

    def discard(self, watch):
        with self._lock:
            self._watches.discard(watch)


class _Watch:
    """Shut one request's socket down at its total deadline or on cancellation."""

    def __init__(self, cancellation, seconds):
        self._lock, self._sock, self.reason = threading.Lock(), None, None
        self._cancellation = cancellation
        self._timer = threading.Timer(seconds, self.abort, args=("timeout",))
        self._timer.daemon = True

    def __enter__(self):
        self._timer.start()
        self._cancellation.add(self)
        return self

    def __exit__(self, *_):
        self._timer.cancel()
        self._cancellation.discard(self)

    def attach(self, sock):
        with self._lock:
            self._sock = sock
            reason = self.reason
        if reason:
            raise RequestFailure(reason, "before_send")

    def abort(self, reason):
        with self._lock:
            self.reason = self.reason or reason
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Endpoint:
    """An explicit http://<loopback>:<port> base. Proxies and redirects are never used.

    Without provenance the server must carry the fake marker; with it, the marker is refused.
    """

    def __init__(self, url, provenance=None):
        self.provenance = provenance
        parsed = urlsplit(url)
        if (parsed.scheme != "http" or not parsed.hostname or parsed.port is None
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("Endpoint must be http://<loopback host>:<port> without path, credentials or query")
        self.host, self.port = parsed.hostname.lower(), parsed.port
        if self.host != "localhost":
            try:
                allowed = ipaddress.ip_address(self.host).is_loopback
            except ValueError:
                allowed = False
            if not allowed:
                raise ValueError("Endpoint must be a loopback address")
        self.url = f"http://{f'[{self.host}]' if ':' in self.host else self.host}:{self.port}"

    def connect(self, timeout):
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        try:
            # Checked before any bytes are sent, in case localhost resolves elsewhere.
            if not ipaddress.ip_address(sock.getpeername()[0]).is_loopback:
                raise RequestFailure("unapproved_endpoint", "peer_not_loopback")
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except BaseException:
            sock.close()
            raise
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        connection.sock = sock
        return connection, sock

    def class_problem(self, response):
        marker = response.getheader(MARKER_HEADER)
        if self.provenance is None:
            return None if marker == MARKER else "missing_synthetic_marker"
        return None if marker is None else "synthetic_marker_present"

    def _get(self, path, timeout):
        connection, _ = self.connect(timeout)
        try:
            connection.request("GET", path, headers={"Connection": "close"})
            response = connection.getresponse()
            problem = self.class_problem(response)
            if problem == "missing_synthetic_marker":
                raise ValueError("Endpoint is not TensorRamp's marked fake server; "
                                 "a real server needs manual GPU mode with provenance")
            if problem:
                raise ValueError("Endpoint is TensorRamp's fake server; refusing to record it as GPU evidence")
            if response.status != 200:
                raise ValueError(f"Endpoint returned status {response.status} for {path}")
            return json.loads(response.read(MAX_EVENT_BYTES))
        finally:
            connection.close()

    def preflight(self, model, timeout=5):
        served = [item["id"] for item in self._get("/v1/models", timeout)["data"]]
        source = self.provenance
        if source is not None and source.adapter_name is None and set(served) != {source.base_model}:
            raise ValueError("Server without LoRA must list only the base model")
        if source is not None and not {source.base_model, source.adapter_name or source.base_model} <= set(served):
            raise ValueError("Server does not list both the base model and the adapter")
        if model not in served:
            raise ValueError("Endpoint does not serve the workload model")
        if source is not None and self._get("/version", timeout)["version"] != source.vllm_version:
            raise ValueError("Server version differs from the declared vLLM version")


def request_body(workload, prompt):
    return {"model": workload.model, "messages": workload.messages(prompt),
            "max_tokens": prompt.max_tokens, "temperature": workload.temperature, "seed": workload.seed,
            "ignore_eos": workload.ignore_eos, "n": 1, "stream": True,
            "stream_options": {"include_usage": True}}


def _receive(endpoint, connection, recorder, body, now, seen):
    connection.request("POST", "/v1/chat/completions", body=body, headers={
        "Content-Type": "application/json", "Accept": "text/event-stream", "Connection": "close"})
    response = connection.getresponse()
    seen["http_status"] = response.status
    problem = endpoint.class_problem(response)
    if problem:
        raise RequestFailure("unapproved_endpoint", problem)
    if response.status != 200:
        raise RequestFailure("http_error", f"status_{response.status}")
    if response.getheader("Content-Type", "").split(";")[0].strip().lower() != "text/event-stream":
        raise RequestFailure("malformed_stream", "wrong_content_type")
    received = 0
    while not recorder.done:
        # read1 returns as soon as any bytes are available, so arrival is not delayed by batching.
        chunk = response.read1(65536)
        arrived = now()
        if not chunk:
            raise RequestFailure("interrupted_stream", "eof_before_done")
        received += len(chunk)
        if received > MAX_RESPONSE_BYTES:
            raise RequestFailure("malformed_stream", "response_too_large")
        recorder.feed(chunk, arrived)
    recorder.check_success()
    return arrived


def execute_request(endpoint, workload, phase, index, now, cancellation):
    prompt = workload.prompt_for(phase, index)
    recorder = StreamRecorder(prompt.max_tokens)
    body = canonical_json(request_body(workload, prompt))
    timeout, connection, seen = workload.request_timeout_seconds, None, {}
    start, end, outcome, detail = now(), None, "success", None
    with _Watch(cancellation, timeout) as watch:
        try:
            connection, sock = endpoint.connect(timeout)
            seen["connected_ns"] = now()
            watch.attach(sock)
            end = _receive(endpoint, connection, recorder, body, now, seen)
        except RequestFailure as failure:
            outcome, detail = failure.outcome, failure.detail
        except (socket.timeout, TimeoutError):  # distinct types before Python 3.10
            outcome, detail = "timeout", "socket_timeout"
        except (http.client.HTTPException, OSError) as error:
            outcome = "interrupted_stream" if "http_status" in seen else "connection_error"
            detail = type(error).__name__[:64]
        finally:
            if connection is not None:
                connection.close()
        # A deliberate shutdown surfaces as EOF or a socket error; report its real cause.
        if watch.reason and outcome in ("interrupted_stream", "connection_error"):
            outcome, detail = watch.reason, "request_deadline" if watch.reason == "timeout" else "run_stopped"
    return RequestRecord(phase=phase, index=index, prompt_id=prompt.id, start_ns=start,
                         end_ns=now() if end is None else end, outcome=outcome, detail=detail,
                         **seen, **recorder.evidence())


def _run_phase(phase, count, workload, endpoint, now, cancellation):
    records, lock, indices = [], threading.Lock(), iter(range(count))

    def worker():
        try:
            while True:
                with lock:
                    index = next(indices, None) if cancellation.reason is None else None
                if index is None:
                    return
                record = execute_request(endpoint, workload, phase, index, now, cancellation)
                with lock:
                    records.append(record)
        except BaseException:
            cancellation.cancel("client_error")
            raise

    with ThreadPoolExecutor(max_workers=workload.concurrency) as executor:
        futures = [executor.submit(worker) for _ in range(min(workload.concurrency, count))]
        try:
            for future in futures:
                future.result()
        except KeyboardInterrupt:
            cancellation.cancel()
            for future in futures:
                future.result()
    return sorted(records, key=lambda record: record.index)


def client_environment(clock_name="monotonic"):
    info = time.get_clock_info(clock_name)
    sources = {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
               for name in ("inference_spec.py", "inference_benchmark.py", "inference_fake_server.py")}
    return {"python": platform.python_version(), "os": platform.platform(), "machine": platform.machine(),
            "cpu_count": os.cpu_count(), "clock": info.implementation, "clock_resolution_seconds": info.resolution,
            "http_client": "http.client, one new connection per request, one thread per in-flight request",
            "source_sha256": sources}


def run_benchmark(workload, endpoint_url, *, provenance=None, server_in_process=False, cancellation=None,
                  clock=time.monotonic_ns, cpu_clock=time.process_time_ns):
    """Passing provenance selects manual GPU evidence; otherwise only the marked fake server is accepted."""
    endpoint = Endpoint(endpoint_url, provenance)
    if provenance is not None and (server_in_process or workload.model not in
                                   (provenance.base_model, provenance.adapter_name)):
        raise ValueError("Workload model must be the declared base model or adapter on an external server")
    endpoint.preflight(workload.model)
    cancellation = cancellation or Cancellation()
    started_utc, origin = datetime.now(timezone.utc).isoformat(), clock()

    def now():
        return clock() - origin

    deadline = threading.Timer(workload.max_run_seconds, cancellation.cancel, args=("run_deadline",))
    deadline.daemon = True
    deadline.start()
    try:
        records = _run_phase("warmup", workload.warmup_requests, workload, endpoint, now, cancellation)
        cpu, wall = cpu_clock(), clock()
        records += _run_phase("measured", workload.measured_requests, workload, endpoint, now, cancellation)
        cpu, wall = (cpu_clock() - cpu) / 1e9, max(clock() - wall, 1) / 1e9
    finally:
        deadline.cancel()
    # A stop signal that arrived after the last request changed nothing.
    finished = (len(records) == workload.warmup_requests + workload.measured_requests
                and not any(record.outcome == "cancelled" for record in records))
    gpu = provenance is not None
    return Report(
        schema_version="1", kind="inference_benchmark", evidence_class="manual_gpu" if gpu else "synthetic",
        evidence_notice=GPU_NOTICE if gpu else NOTICE, provenance=provenance,
        run_id=uuid4(), started_utc=started_utc, status="completed" if finished else cancellation.reason,
        workload=workload, workload_sha256=workload.sha256(),
        prompt_set_sha256=workload.prompt_set_sha256(),
        endpoint={"url": endpoint.url, "api": "/v1/chat/completions", **({} if gpu else {"synthetic_marker": MARKER})},
        client_environment=client_environment(), methodology=GPU_METHODOLOGY if gpu else METHODOLOGY,
        unavailable=GPU_UNAVAILABLE if gpu else UNAVAILABLE,
        client_cpu=ClientCPU(scope="client_and_fake_server" if server_in_process else "client_process",
                             cpu_seconds=cpu, wall_seconds=wall, mean_cores=cpu / wall),
        warmup=summarize_warmup(workload, records), summary=summarize(workload, records), requests=records)

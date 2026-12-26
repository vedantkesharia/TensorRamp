"""Record GPU memory and utilization, or vLLM's own gauges, once a second to JSON Lines, separate from benchmark reports.

vLLM preallocates memory up to --gpu-memory-utilization, so used memory mostly shows that setting, not what the
workload needs. nvidia-smi utilization is the share of time any kernel ran, not how much of the GPU was used.
"""
import argparse
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import re
import signal
import subprocess
import threading
import time

# Names at vLLM 0.23.0. A name the server does not expose is recorded as null, never as zero.
GAUGES = {"vllm:num_requests_running": "running", "vllm:num_requests_waiting": "waiting",
          "vllm:kv_cache_usage_perc": "kv_cache_usage"}
COUNTERS = {"vllm:num_preemptions_total": "preemptions", "vllm:prompt_tokens_total": "prompt_tokens",
            "vllm:generation_tokens_total": "generation_tokens", "vllm:prefix_cache_hits_total": "prefix_cache_hits"}
SERIES = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{.*\})?\s+(\S+)(?:\s+\d+)?$")


def parse_metrics(text):
    found = {}
    for line in text.splitlines():
        match = SERIES.match(line)
        if match and match[1] in {**GAUGES, **COUNTERS}:
            found.setdefault(match[1], []).append(float(match[2]))
    if not found:
        raise ValueError("no_known_metrics")
    # One engine is served, so each gauge has one series; several would have no single meaning.
    return {**{key: found[name][0] if len(found.get(name, ())) == 1 else None for name, key in GAUGES.items()},
            **{key: sum(found[name]) if name in found else None for name, key in COUNTERS.items()}}


class Sampler:
    """Calls `read` on a schedule. A failed read is recorded as an error row without values."""

    def __init__(self, output, interval, timeout):
        self._output, self._interval, self._timeout = Path(output), interval, timeout
        self._stop, self._thread, self._stream = threading.Event(), None, None
        self.samples, self.errors = 0, 0

    def _sample(self):
        row = {"utc": datetime.now(timezone.utc).isoformat(), "monotonic_ns": time.monotonic_ns()}
        try:
            row.update(self.read())
            self.samples += 1
        except (subprocess.TimeoutExpired, TimeoutError):
            row["error"] = "timeout"
        except (OSError, http.client.HTTPException) as error:
            row["error"] = type(error).__name__
        except ValueError as error:
            row["error"] = str(error)
        self.errors += "error" in row
        self._stream.write(json.dumps(row) + "\n")
        self._stream.flush()
        return row

    def _run(self):
        due = time.monotonic() + self._interval
        while not self._stop.wait(max(0, due - time.monotonic())):
            self._sample()
            # Skip missed slots instead of sampling in a burst after a slow command.
            due = max(due + self._interval, time.monotonic())

    def start(self):
        """Fails immediately if the first sample does not work."""
        self._stream = self._output.open("x")
        first = self._sample()
        if "error" in first:
            self._stream.close()
            raise RuntimeError(f"Sampling failed: {first['error']}")
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(self._timeout + 1)
            self._thread = None
            self._stream.close()
        return {"samples": self.samples, "errors": self.errors}

    __enter__ = start

    def __exit__(self, *_):
        self.stop()


class GpuSampler(Sampler):
    def __init__(self, output, gpu_uuid, *, command=("nvidia-smi",), interval=1.0, timeout=5.0):
        super().__init__(output, interval, timeout)
        self._command = [*command, f"--id={gpu_uuid}", "--query-gpu=uuid,memory.used,memory.total,utilization.gpu",
                         "--format=csv,noheader,nounits"]
        self._uuid, self.peak_mib = gpu_uuid, None

    def read(self):
        result = subprocess.run(self._command, capture_output=True, text=True, timeout=self._timeout)
        if result.returncode:
            raise ValueError(f"exit_{result.returncode}")
        lines = result.stdout.strip().splitlines()
        if len(lines) != 1:
            raise ValueError("unexpected_output")
        uuid, *numbers = [part.strip() for part in lines[0].split(",")]
        try:
            used, total = map(int, numbers[:2])
            busy, = numbers[2:]
            busy = int(busy) if busy.isdigit() else None        # a driver may answer "[N/A]"
        except ValueError:
            raise ValueError("unexpected_output") from None
        if uuid != self._uuid or not 0 <= used <= total or not 0 <= (busy or 0) <= 100:
            raise ValueError("unexpected_output")
        self.peak_mib = max(used, self.peak_mib or 0)
        return {"used_mib": used, "total_mib": total, "utilization_percent": busy}

    def stop(self):
        return {**super().stop(), "peak_used_mib": self.peak_mib}


class MetricsSampler(Sampler):
    def __init__(self, output, port, *, interval=1.0, timeout=5.0):
        super().__init__(output, interval, timeout)
        self._port = port

    def read(self):
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=self._timeout)
        try:
            connection.request("GET", "/metrics", headers={"Connection": "close"})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f"status_{response.status}")
            return parse_metrics(response.read(4 * 1024 * 1024).decode("utf-8", "replace"))
        finally:
            connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--gpu-uuid")
    target.add_argument("--metrics-port", type=int, help="sample a loopback vLLM server's /metrics instead of the GPU")
    parser.add_argument("--command", default="nvidia-smi")
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    sampler = (GpuSampler(args.output, args.gpu_uuid, command=(args.command,), interval=args.interval) if args.gpu_uuid
               else MetricsSampler(args.output, args.metrics_port, interval=args.interval)).start()
    print("sampling", flush=True)
    stop.wait()
    print(json.dumps(sampler.stop()), flush=True)


if __name__ == "__main__":
    main()

"""Counters of one worker-server process, in Prometheus text format. Labels come from fixed lists only."""
import threading
from bisect import bisect_left

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)
REASONS = ("credential_missing", "credential_invalid", "credential_revoked", "credential_expired",
           "certificate_required", "certificate_unknown", "certificate_mismatch", "certificate_revoked",
           "certificate_expired", "identity_revoked", "identity_unconfirmed")
OPERATIONS = ("heartbeat", "inventory", "discover", "claim", "acknowledge", "renew", "upload_checkpoint",
              "download_checkpoint", "confirm", "certificate", "credential", "reclamations", "workload", "container",
              "ready", "gpus", "pause", "exited", "failure", "termination", "result_metrics", "result_bundle", "enroll")
RESULTS = ("ok", "unauthenticated", "refused", "conflict", "invalid", "error")
_metrics = []
_lock = threading.Lock()


class _Metric:
    def __init__(self, name, text, label=None, values=()):
        self.name, self.text, self.label = name, text, label
        self.values = tuple(values) + ("other",) if label else ("",)
        self.reset()
        _metrics.append(self)

    def _key(self, value):
        return value if value in self.values else self.values[-1]


class Counter(_Metric):
    kind = "counter"

    def reset(self):
        self.data = dict.fromkeys(self.values, 0)

    def add(self, value="", *, amount=1):
        with _lock:
            self.data[self._key(value)] += amount

    def lines(self):
        for value, count in self.data.items():
            yield f'{self.name}{{{self.label}="{value}"}} {count}' if self.label else f"{self.name} {count}"


class Histogram(_Metric):
    kind = "histogram"

    def reset(self):
        self.data = {value: [[0] * (len(BUCKETS) + 1), 0.0] for value in self.values}

    def observe(self, seconds, value=""):
        with _lock:
            entry = self.data[self._key(value)]
            entry[0][bisect_left(BUCKETS, seconds)] += 1
            entry[1] += seconds

    def lines(self):
        for value, (counts, total) in self.data.items():
            if self.label and not sum(counts):
                continue
            label, running = f'{self.label}="{value}",' if self.label else "", 0
            for bound, count in zip(BUCKETS + ("+Inf",), counts):
                running += count
                yield f'{self.name}_bucket{{{label}le="{bound}"}} {running}'
            suffix = f"{{{label[:-1]}}}" if label else ""
            yield f"{self.name}_sum{suffix} {total:.6f}"
            yield f"{self.name}_count{suffix} {running}"


P = "tensorramp_worker_server_"
handshakes = Counter(P + "tls_handshakes_started_total", "TLS handshakes started by clients.")
connections = Counter(P + "tls_connections_total", "Completed TLS connections with a verified client certificate.")
authentication_failures = Counter(P + "authentication_failures_total", "Refused requests after the TLS handshake.",
                                  "reason", REASONS)
enrollments = Counter(P + "enrollments_total", "Enrollment requests.", "outcome", ("issued", "refused"))
certificates_issued = Counter(P + "certificates_issued_total", "Issued client certificates.", "kind", ("enrollment", "rotation"))
requests = Counter(P + "requests_total", "Finished requests by result.", "result", RESULTS)
request_seconds = Histogram(P + "request_seconds", "Server time per request.", "operation", OPERATIONS)
transfer_bytes = Counter(P + "transfer_bytes_total", "Checkpoint and result archive bytes.", "direction",
                         ("upload", "download"))
transfers_refused = Counter(P + "transfers_refused_total", "Transfers that had to wait, by the limit they met.", "outcome",
                            ("transfers", "worker_storage", "storage"))
acknowledgement_seconds = Histogram(P + "acknowledgement_seconds", "Dispatch creation until acknowledgement.")
readiness_seconds = Histogram(P + "readiness_seconds", "Dispatch creation until the workload is ready.", "resource", ("cpu", "gpu"))
initialization_seconds = Histogram(P + "initialization_seconds", "Model and data preparation, measured by the workload.", "resource", ("cpu", "gpu"))
restore_seconds = Histogram(P + "restore_seconds", "Checkpoint restore, measured by the workload.", "resource", ("cpu", "gpu"))
reclamation_seconds = Histogram(P + "reclamation_seconds", "Loss of authority until the capacity is free again.", "resource", ("cpu", "gpu"))
termination_seconds = Histogram(P + "gpu_termination_seconds", "Loss of authority until the GPU container is proven gone.")
gpu_admissions = Counter(P + "gpu_admissions_total", "Attempts to reserve a physical GPU.", "outcome",
                         ("admitted", "no_compatible_capacity", "quota", "estimated_budget"))
terminations = Counter(P + "terminations_total", "Termination reports by agents.", "outcome",
                       ("confirmed", "unconfirmed", "device_unconfirmed", "repeated"))


def render(extra=()):
    lines = []
    with _lock:
        for metric in _metrics:
            lines += [f"# HELP {metric.name} {metric.text}", f"# TYPE {metric.name} {metric.kind}", *metric.lines()]
    return "\n".join([*lines, *extra]) + "\n"

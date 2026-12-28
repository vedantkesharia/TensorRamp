"""Measurements on the GPU worker of the AWS experiment, with this worker's own identity. Prints JSON without addresses.

network  TCP, TLS and authenticated request times to the control plane
stale    repeats operations of an ended attempt; every one must be refused
sample   GPU memory and utilization at a fixed interval, for a bounded time
"""
import argparse
import io
import json
import socket
import statistics
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
QUIET = "/worker/reclamations"  # reads; changes nothing
FIELDS = ("owner_id", "epoch", "reservation_id", "launch_id", "attempt_id", "fencing_token")


def spread(seconds):
    ordered = sorted(seconds)
    return {"samples": len(ordered), "median_ms": round(statistics.median(ordered) * 1000, 3), "min_ms": round(ordered[0] * 1000, 3),
            "max_ms": round(ordered[-1] * 1000, 3), "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000, 3)}


def network(identity, url, count):
    from tensorramp.worker_client import Client, server_address
    address, (_, context, _) = server_address(url), identity.snapshot()
    tcp, tls, version, first, kept = [], [], None, [], []
    for _ in range(count):
        began = time.perf_counter()
        with socket.create_connection(address, 5) as raw:
            tcp.append(time.perf_counter() - began)
            with context.wrap_socket(raw, server_hostname=address[0]) as stream:
                tls.append(time.perf_counter() - began)
                version = stream.version()
        client = Client(identity, url)
        began = time.perf_counter()
        client.call("GET", QUIET)
        first.append(time.perf_counter() - began)
        client.close()
    client = Client(identity, url)
    client.call("GET", QUIET)
    for _ in range(count * 4):
        began = time.perf_counter()
        client.call("GET", QUIET)
        kept.append(time.perf_counter() - began)
    client.close()
    return {"tls_version": version, "tcp_connect": spread(tcp), "tcp_and_tls_client_side": spread(tls),
            "new_connection_and_authenticated_request": spread(first), "authenticated_request_open_connection": spread(kept)}


def stale(identity, url, names):
    """`names`: what `control.py authority` printed for the ended attempt."""
    from tensorramp.worker_client import Client, Refused
    client, base, body = Client(identity, url), f"/worker/dispatches/{names['dispatch_id']}/", {k: names[k] for k in FIELDS}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as target:
        target.writestr("checkpoint.json", "{}")

    def upload(path, **query):
        file = Path(f"/tmp/stale-{uuid4()}.zip")
        file.write_bytes(archive.getvalue())
        try:
            with file.open("rb") as stream:
                client.call("PUT", base + path, query={**body, **query}, file=stream)
        finally:
            file.unlink()
    attempts = {"renew": lambda: client.post(base + "renew", {k: body[k] for k in ("owner_id", "epoch", "fencing_token")}),
                "checkpoint": lambda: upload(f"checkpoints/{uuid4()}"), "result": lambda: upload("result", checkpoint_id=str(uuid4()))}
    seen = {}
    for name, action in attempts.items():
        try:
            action()
            seen[name] = "accepted"
        except Refused as error:
            seen[name] = error.status
    client.close()
    return {"passed": all(status in (404, 409) for status in seen.values()), "answers": seen, "fencing_token": names["fencing_token"]}


def sample(seconds, interval_ms):
    command = ["/usr/bin/nvidia-smi", "--query-gpu=timestamp,memory.used,utilization.gpu,utilization.memory,power.draw,temperature.gpu",
               "--format=csv,noheader,nounits", f"--loop-ms={interval_ms}"]
    try:
        output = subprocess.run(command, capture_output=True, text=True, timeout=seconds).stdout
    except subprocess.TimeoutExpired as done:
        output = (done.stdout or b"").decode() if isinstance(done.stdout, bytes) else done.stdout or ""
    rows = [[item.strip() for item in line.split(",")] for line in output.splitlines() if line.count(",") == 5]
    used, busy = [int(row[1]) for row in rows], [int(row[2]) for row in rows]
    return {"samples": len(rows), "interval_ms": interval_ms, "peak_memory_used_mib": max(used), "idle_memory_used_mib": min(used),
            "peak_duty_cycle_percent": max(busy), "samples_with_activity": sum(value > 0 for value in busy), "rows": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("network", "stale", "sample"))
    parser.add_argument("--identity", type=Path, default=Path("/srv/tensorramp/identity"))
    parser.add_argument("--server")
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--authority", help="JSON printed by control.py authority")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--interval-ms", type=int, default=200)
    o = parser.parse_args(argv)
    if o.command == "sample":
        value = sample(o.seconds, o.interval_ms)
    else:
        from tensorramp.worker_client import Identity
        identity = Identity(o.identity)
        value = network(identity, o.server, o.count) if o.command == "network" else stale(identity, o.server, json.loads(o.authority))
    print(json.dumps(value))
    return 0 if value.get("passed", True) else 1


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
    sys.exit(main())

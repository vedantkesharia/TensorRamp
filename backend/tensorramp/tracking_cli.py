"""Drain TensorRamp's durable outbox to a loopback MLflow server."""
import argparse
import json
import os
import signal
import threading
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from sqlalchemy import create_engine

from . import oplog
from .config import Settings
from .tracking import drain_outbox, requeue_dead_event


def reachable(uri):
    try:
        with build_opener(ProxyHandler({})).open(uri.rstrip("/") + "/health", timeout=3):
            return True
    except (URLError, OSError, ValueError):
        return False


def watch(engine, uri, seconds, limit):
    """Deliver until told to stop. While MLflow is down nothing is claimed, so an outage uses up no delivery attempt.

    Only queued results are sent. Older results that nobody queued stay untracked until an operator runs `drain`."""
    stop, before = threading.Event(), None
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    while not stop.is_set():
        up = reachable(uri)
        if up:
            try:
                result = drain_outbox(engine, uri, limit=limit, backfill=False)
                if result["delivered"] or result["retried"] or result["dead"]:
                    print(json.dumps(result, sort_keys=True), flush=True)
            except Exception as error:  # the next round tries again; the message could contain an address
                print(json.dumps({"error": type(error).__name__}), flush=True)
        if up != before:
            print(json.dumps({"mlflow": "reachable" if up else "not reachable, results wait"}), flush=True)
        before = up
        stop.wait(seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    drain = commands.add_parser("drain", help="backfill registered results and deliver pending events")
    drain.add_argument("--limit", type=int, default=25)
    keep = commands.add_parser("watch", help="deliver queued results until stopped, without backfill")
    keep.add_argument("--limit", type=int, default=25)
    keep.add_argument("--interval-seconds", type=float, default=5)
    retry = commands.add_parser("requeue", help="requeue one explicitly selected dead event")
    retry.add_argument("event_id")
    args = parser.parse_args()
    oplog.configure("tracking")

    engine = create_engine(
        Settings.from_env().database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )
    try:
        uri = os.environ.get("TENSORRAMP_MLFLOW_TRACKING_URI")
        if args.command != "requeue" and not uri:
            raise ValueError("TENSORRAMP_MLFLOW_TRACKING_URI must name a loopback MLflow server")
        if args.command == "watch":
            watch(engine, uri, max(1.0, min(args.interval_seconds, 3600)), args.limit)
        elif args.command == "drain":
            result = drain_outbox(engine, uri, limit=args.limit)
            print(json.dumps(result, sort_keys=True))
        else:
            requeue_dead_event(engine, args.event_id)
            print("Requeued selected tracking event")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

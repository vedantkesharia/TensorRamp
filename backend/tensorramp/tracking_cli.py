"""Drain TensorRamp's durable outbox to a loopback MLflow server."""
import argparse
import json
import os

from sqlalchemy import create_engine

from . import oplog
from .config import Settings
from .tracking import drain_outbox, requeue_dead_event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    drain = commands.add_parser("drain", help="backfill registered results and deliver pending events")
    drain.add_argument("--limit", type=int, default=25)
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
        if args.command == "drain":
            uri = os.environ.get("TENSORRAMP_MLFLOW_TRACKING_URI")
            if not uri:
                raise ValueError("TENSORRAMP_MLFLOW_TRACKING_URI must name a loopback MLflow server")
            result = drain_outbox(engine, uri, limit=args.limit)
            print(json.dumps(result, sort_keys=True))
        else:
            requeue_dead_event(engine, args.event_id)
            print("Requeued selected tracking event")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

"""Validate one downloaded inference benchmark archive and register it."""
import argparse
import json
from pathlib import Path
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from . import oplog
from .config import Settings
from .inference_registry import ConflictingEvidence, RejectedEvidence, read_evidence, register


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--allow-partial", action="store_true", help="register a valid partial run, labelled as partial")
    args = parser.parse_args(argv)
    oplog.configure("import")
    try:
        evidence = read_evidence(args.archive, allow_partial=args.allow_partial)
        engine = create_engine(Settings.from_env().database_url, pool_pre_ping=True, connect_args={"connect_timeout": 3})
        try:
            with Session(engine) as session, session.begin():
                benchmark_id, created = register(session, evidence)
        finally:
            engine.dispose()
    except (RejectedEvidence, ConflictingEvidence) as exc:
        print(f"Not registered: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"benchmark_id": benchmark_id, "created": created,
                      "completeness": evidence.benchmark["completeness"],
                      "archive_sha256": evidence.benchmark["archive_sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

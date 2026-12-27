"""Time the inference registry on the dedicated test database. Local figures for one machine, not a performance claim.

Every import uses the same real measurements under new random identities. Registered rows cannot be deleted, so each run
leaves its benchmarks (30 plus one per concurrent round) in the test database.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from statistics import median
import sys
import time

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

sys.path[:0] = [str(Path(__file__).parents[1] / folder) for folder in ("tests", "backend", "ml")]
from tensorramp import inference_registry as registry  # noqa: E402
from test_inference_registry import add_training, fresh  # noqa: E402


def timed(function, *args):
    start = time.perf_counter()
    value = function(*args)
    return value, (time.perf_counter() - start) * 1000


def summary(values):
    ordered = sorted(values)
    return {"n": len(ordered), "median_ms": round(median(ordered), 2), "min_ms": round(ordered[0], 2),
            "max_ms": round(ordered[-1], 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    url = make_url(os.environ["TENSORRAMP_TEST_DATABASE_URL"])
    if url.database != "tensorramp_test" or url.host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit("Refusing non-dedicated TensorRamp test database")
    engine = create_engine(url, pool_size=8)

    def register(evidence):
        with Session(engine) as session, session.begin():
            return registry.register(session, evidence)

    def read(function, identity):
        with Session(engine) as session:
            return function(session, identity)

    evidence, first = timed(registry.read_evidence, args.archive)
    times = {"archive_validation": [first] + [timed(registry.read_evidence, args.archive)[1] for _ in range(9)]}
    items = [fresh(evidence) for _ in range(args.samples)]
    contested = [fresh(evidence) for _ in range(args.rounds)]
    with Session(engine) as session, session.begin():
        for item in items + contested:
            add_training(session, item.benchmark["adapter_model_sha256"])
    outcomes = [timed(register, item) for item in items]
    times["import_transaction"] = [ms for _, ms in outcomes]
    again = [timed(register, item) for item in items]
    times["duplicate_import_transaction"] = [ms for _, ms in again]
    correct = all(created for (_, created), _ in outcomes) and not any(created for (_, created), _ in again)
    with ThreadPoolExecutor(8) as pool:
        for item in contested:
            results = list(pool.map(register, [item] * 8))
            correct &= sum(created for _, created in results) == 1 and len({identity for identity, _ in results}) == 1
    identities = [item.benchmark["id"] for item in items]
    times["comparison_query"] = [timed(read, registry.comparison, identity)[1] for identity in identities]
    with Session(engine) as session:
        rows = len(registry.history(session))
    times["history_query"] = [timed(read, lambda session, _: registry.history(session), None)[1] for _ in items]
    engine.dispose()
    print(json.dumps({**{name: summary(values) for name, values in times.items()},
                      "history_rows": rows, "concurrent_rounds": args.rounds, "clients_per_round": 8, "all_outcomes_correct": correct}, indent=1))


if __name__ == "__main__":
    main()

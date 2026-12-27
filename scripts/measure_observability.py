"""Measure the exporter's cost on disposable PostgreSQL databases of three sizes. Local images only; about a minute.

    PYTHONPATH=backend:ml .venv/bin/python scripts/measure_observability.py > result.json
"""
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "backend"), str(ROOT / "ml")]

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from observability_support import disposable_postgres, exporter_process, parse
from tensorramp import leases, oplog, resources
from tensorramp.exporter import QUERIES
from tensorramp.local_supervision import configure_simulated_group, enroll, reserve_next_simulated
from tensorramp.models import Job
from tensorramp.resource_contracts import HardwareInventory

SCRAPES, TRANSACTIONS, BLOCKS, GIB = 100, 40, 6, 1024**3
# Finished history on 20 workers: one job with reservation, attempt, checkpoint, seven events, and one outbox event per job.
FILL = """
SET session_replication_role = replica;
INSERT INTO workers SELECT 'w'||g, 0, true, now() FROM generate_series(1, 20) g;
INSERT INTO worker_inventories (worker_id, report, reported_at) SELECT 'w'||g, '{{"cpu_millicores":4000,"ram_bytes":8589934592,"health":"healthy","classification":"simulated","devices":[{{"id":"d","allocatable_vram_bytes":8589934592}}]}}', now() - interval '1 day' FROM generate_series(1, 20) g;
INSERT INTO training_jobs (id, idempotency_key, request_hash, state, specification, lease_token) SELECT 'j'||g, 'k'||g, repeat('0', 64), 'succeeded', json_build_object('training_config', repeat('x', 900)), 1 FROM generate_series(1, {n}) g;
INSERT INTO supervised_jobs (job_id, group_id, retry_base_seconds) SELECT 'j'||g, 'g', 1 FROM generate_series(1, {n}) g;
INSERT INTO execution_attempts (id, job_id, state, fencing_token, worker_id, ended_at) SELECT 'a'||g, 'j'||g, 'succeeded', 1, 'w1', now() FROM generate_series(1, {n}) g;
INSERT INTO resource_reservations (id, job_id, worker_id, launch_id, cpu_millicores, ram_bytes, vram_bytes, state, reserved_at, released_at) SELECT 'r'||g, 'j'||g, 'w1', 'l'||g, 1000, 1, 0, 'released', now(), now() FROM generate_series(1, {n}) g;
INSERT INTO managed_checkpoints (id, job_id, attempt_id, worker_id, fencing_token, step, format_version, metadata_sha256, artifact_manifest, uri) SELECT 'c'||g, 'j'||g, 'a'||g, 'w1', 1, 1, '1', repeat('0', 64), '[]', 'file:///x' FROM generate_series(1, {n}) g;
INSERT INTO scheduling_events (job_id, kind, details) SELECT 'j'||g, k, CASE k WHEN 'resource_admitted' THEN '{{"queue_wait_seconds":1.5}}' WHEN 'admission_rejected' THEN '{{"reason":"quota_jobs"}}' WHEN 'worker_ready' THEN '{{"restore_step":4,"restore_seconds":0.1}}' ELSE '{{}}' END::json FROM generate_series(1, {n}) g, unnest(ARRAY['job_enrolled','admission_rejected','resource_admitted','attempt_expired','attempt_claimed','worker_ready','resource_released']) k;
INSERT INTO tracking_outbox (id, event_key, job_id, result_kind, result_id, payload, payload_sha256, state, delivered_at, remote_run_id) SELECT 'o'||g, 'e'||g, 'j'||g, 'managed', 'x', json_build_object('p', repeat('x', 2000)), repeat('0', 64), 'delivered', now(), 'r' FROM generate_series(1, {n}) g;
"""


def spread(samples):
    ordered = sorted(samples)
    pick = lambda q: round(ordered[math.ceil(q * len(ordered)) - 1] * 1000, 2)
    return {"samples": len(ordered), "p50_ms": pick(0.5), "p95_ms": pick(0.95), "p99_ms": pick(0.99), "max_ms": pick(1)}


def scrape(port):
    started = time.perf_counter()
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=10) as response:
        page = response.read().decode()
    elapsed = time.perf_counter() - started
    if "tensorramp_exporter_collection_success 1" not in page:
        raise RuntimeError("Collection failed")
    return elapsed, page


def process_usage(pid):
    seconds, memory = subprocess.run(["ps", "-o", "time=,rss=", "-p", str(pid)], capture_output=True, text=True,
                                     check=True).stdout.split()
    total = 0.0
    for part in seconds.split(":"):
        total = total * 60 + float(part)
    return total, int(memory) * 1024


def manifest():
    return {"schema_version": "1", "model_reference": "local/tiny", "model_revision": "1", "dataset_reference": "local/d",
            "dataset_fingerprint": "0" * 64, "training_method": "full", "training_config": {}, "seed": 1,
            "required_capabilities": [], "expected_artifacts": [], "checkpoint_config": {}, "environment": {},
            "resources": {"cpu_millicores": 1000, "ram_bytes": GIB, "gpu_count": 0, "min_vram_bytes": 0}}


def scheduling(engine, group, count):
    """Admission plus claim, then finish: the ordinary control-plane functions on one simulated worker."""
    timings = []
    for _ in range(count):
        with Session(engine) as session, session.begin():
            job = Job(id=str(uuid.uuid4()), idempotency_key=str(uuid.uuid4()), request_hash="0" * 64, state="queued",
                      specification=manifest())
            session.add(job)
            session.flush()
            job_id = job.id
            enroll(session, job_id, group, retry_base_seconds=0)
        started = time.perf_counter()
        launch = reserve_next_simulated(engine, group)
        with Session(engine) as session, session.begin():
            token = leases.claim(session, job_id, launch["worker_id"], 60, launch_id=launch["launch_id"])
        timings.append(time.perf_counter() - started)
        with Session(engine) as session, session.begin():
            leases.finish(session, job_id, launch["worker_id"], token)
    return timings


def main():
    results = {"machine": f"{platform.machine()} macOS {platform.mac_ver()[0]}, {os.cpu_count()} CPUs", "sizes": [],
               "scrapes_shared_within_seconds": 1.0, "statements_per_collection": len(QUERIES) + 3,
               "method": "closed loop, one client, no pause; the 1 s result sharing is switched off for the measurement"}
    bootstrap = ["-c", "import sys, tensorramp.exporter as e; e.Collector.collect.__defaults__ = (0.0,); sys.exit(e.main(sys.argv[1:]))"]
    with disposable_postgres() as server:
        names = {}
        for jobs in (1000, 10000, 50000):
            names[jobs] = server.database()
            server.sql(FILL.format(n=jobs), names[jobs])
            server.sql("VACUUM ANALYZE", names[jobs])
        for jobs, name in names.items():
            scrapes = SCRAPES if jobs < 50000 else SCRAPES // 2
            process = subprocess.Popen([sys.executable, *bootstrap, "--port", "0"], cwd=ROOT, text=True, stderr=subprocess.PIPE,
                                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": "backend",
                                            "TENSORRAMP_EXPORTER_DATABASE_URL": server.url(name, "tensorramp_monitor")})
            try:
                port = int(process.stderr.readline().rsplit(":", 1)[1])
                scrape(port)
                cpu, _ = process_usage(process.pid)
                pages = [scrape(port) for _ in range(scrapes)]
                cpu_after, memory = process_usage(process.pid)
            finally:
                process.terminate()
                process.wait(timeout=10)
                process.stderr.close()
            values, _ = parse(pages[-1][1])
            queries = {query: [] for query in QUERIES}
            for _, page in pages:
                for (metric, labels), seconds in parse(page)[0].items():
                    if metric == "tensorramp_exporter_query_duration_seconds":
                        queries[dict(labels)["query"]].append(seconds)
            medians = {query: round(statistics.median(found) * 1000, 2) for query, found in queries.items()}
            results["sizes"].append({
                "jobs": jobs, "scheduling_events": jobs * 7, "scrape": spread([elapsed for elapsed, _ in pages]),
                "all_queries_p50_ms": round(sum(medians.values()), 2),
                "slowest_queries_p50_ms": dict(sorted(medians.items(), key=lambda item: -item[1])[:5]),
                "series": len(values), "payload_bytes": len(pages[-1][1].encode()),
                "exporter_cpu_ms_per_scrape": round((cpu_after - cpu) / scrapes * 1000, 2), "exporter_rss_bytes": memory})

        starts = []
        for _ in range(5):
            started = time.perf_counter()
            with exporter_process(server.url(names[10000], "tensorramp_monitor")) as (_, port):
                scrape(port)
                starts.append(time.perf_counter() - started)
        results["start_to_first_successful_scrape_10000_jobs"] = spread(starts)

        engine = create_engine(server.url(names[10000]))
        worker, group = str(uuid.uuid4()), str(uuid.uuid4())
        with Session(engine) as session, session.begin():
            resources.report_inventory(session, HardwareInventory(
                worker_id=worker, execution_environment="simulation", architecture="arm64", cpu_millicores=8000,
                ram_bytes=16 * GIB, classification="simulated", health="healthy", generation=1))
        configure_simulated_group(engine, group, 1)
        scheduling(engine, group, 20)
        without, during, count = [], [], [0]
        with exporter_process(server.url(names[10000], "tensorramp_monitor")) as (_, port):
            # Alternating blocks, so drift affects both conditions equally.
            for _ in range(BLOCKS):
                without += scheduling(engine, group, TRANSACTIONS)
                stop = threading.Event()

                def load():
                    while not stop.is_set():
                        scrape(port)
                        count[0] += 1
                        stop.wait(1.0)
                thread = threading.Thread(target=load)
                thread.start()
                during += scheduling(engine, group, TRANSACTIONS)
                stop.set()
                thread.join()
        results["admission_and_claim_without_scrapes"] = spread(without)
        results["admission_and_claim_with_scrapes_every_second"] = {**spread(during), "scrapes": count[0]}
        logged = []
        os.environ["TENSORRAMP_LOG_LEVEL"], sys.stderr = "INFO", open(os.devnull, "w")
        oplog.configure("measurement")
        plain = []
        for _ in range(BLOCKS):
            oplog.LOGGER.disabled = True
            plain += scheduling(engine, group, TRANSACTIONS)
            oplog.LOGGER.disabled = False
            logged += scheduling(engine, group, TRANSACTIONS)
        results["admission_and_claim_logging_off"] = spread(plain)
        results["admission_and_claim_logging_on"] = spread(logged)
        engine.dispose()
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()

"""Compare local CPU reservation and durable dispatch contention on test PostgreSQL."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import platform
from threading import Barrier
import time
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from tensorramp.app import create_app
from tensorramp.dispatch import claim_next
from tensorramp.local_supervision import _ensure_group, enroll
from tensorramp.models import Dispatch, Job, LocalCPUPool, ResourceReservation, SchedulingPool, SupervisorGroup
from tensorramp.physical_cpu import refresh_pool
from tensorramp.resources import ACTIVE, cancel_pending
from tensorramp.scheduling import configure_pool, reserve_next
from tensorramp_ml.training import make_manifest
from tensorramp_ml.spec import CheckpointConfig, TrainingConfig


def distribution(samples):
    values = sorted(samples)
    return {"count": len(values), **{f"p{int(p * 100)}": values[math.ceil(p * len(values)) - 1]
                                     for p in (.5, .95, .99)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    raw = os.environ['TENSORRAMP_TEST_DATABASE_URL']
    url = make_url(raw)
    if (url.drivername != 'postgresql+psycopg' or url.host not in ('localhost', '127.0.0.1', '::1')
            or url.port != 55439 or url.database != 'tensorramp_test' or url.query):
        raise ValueError('Benchmark requires the dedicated local test database')
    manifest = make_manifest(TrainingConfig(steps=4), checkpoint=CheckpointConfig(every_steps=4)).model_dump(mode='json')
    samples = []
    with TestClient(create_app(raw, trusted=True)) as client:
        engine = client.app.state.engine
        with Session(engine) as session:
            pools = session.scalars(select(LocalCPUPool.worker_id)).all()
            if len(pools) != 1:
                raise ValueError('Expected exactly one explicitly enrolled test CPU pool')
            worker = pools[0]
            if session.get(SchedulingPool, worker) is not None or session.scalar(select(func.count()).select_from(
                    ResourceReservation).where(ResourceReservation.worker_id == worker, ResourceReservation.state.in_(ACTIVE))):
                raise ValueError('Test CPU pool must have no policy or active reservations')
            version = session.scalar(text('SHOW server_version'))
        refresh_pool(engine, worker)
        configure_pool(engine, worker)
        group = str(uuid4())
        _ensure_group(engine, group, '', '', '', 'resource-cpu', os.environ['TENSORRAMP_TEST_WORKER_IMAGE_ID'], 1, worker, worker)
        job_ids = []
        try:
            for mode in ('reservation', 'dispatch'):
                for repeat in range(12):
                    response = client.post('/jobs', json=manifest)
                    response.raise_for_status()
                    job_id = response.json()['id']
                    job_ids.append(job_id)
                    with Session(engine) as session, session.begin():
                        enroll(session, job_id, group, cpu_request={'cpu_millicores': 1000, 'ram_bytes': 1024**3})
                    barrier = Barrier(8)
                    def poll(_):
                        timings = {}
                        barrier.wait(timeout=10)
                        started = time.perf_counter_ns()
                        result = reserve_next(engine, group, 60, timings=timings, durable_dispatch=(mode == 'dispatch'))
                        return {'admitted': result is not None, 'transaction_ms': (time.perf_counter_ns() - started) / 1e6,
                                **{key: value / 1000 for key, value in timings.items()}}
                    with ThreadPoolExecutor(max_workers=8) as executor:
                        calls = list(executor.map(poll, range(8)))
                    assert sum(call['admitted'] for call in calls) == 1
                    with Session(engine) as session:
                        reservation = session.scalar(select(ResourceReservation).where(ResourceReservation.job_id == job_id,
                            ResourceReservation.state.in_(ACTIVE)))
                        launch_id = reservation.launch_id
                        dispatch = session.scalar(select(Dispatch).where(Dispatch.launch_id == launch_id))
                    claims = []
                    if mode == 'dispatch':
                        assert dispatch is not None
                        barrier = Barrier(8)
                        def acquire(_):
                            barrier.wait(timeout=10)
                            started = time.perf_counter_ns()
                            result = claim_next(engine, group, str(uuid4()), 60)
                            return {'claimed': result is not None, 'transaction_ms': (time.perf_counter_ns()-started)/1e6}
                        with ThreadPoolExecutor(max_workers=8) as executor:
                            claims = list(executor.map(acquire, range(8)))
                        assert sum(call['claimed'] for call in claims) == 1
                    with Session(engine) as session, session.begin():
                        assert cancel_pending(session, job_id, launch_id)
                    with Session(engine) as session:
                        assert session.scalar(select(func.count()).select_from(ResourceReservation).where(
                            ResourceReservation.worker_id == worker, ResourceReservation.state.in_(ACTIVE))) == 0
                    samples.append({'mode': mode, 'repeat': repeat, 'job_id': job_id, 'launch_id': launch_id,
                                    'reservation_calls': calls, 'ownership_calls': claims})
        finally:
            with Session(engine) as session, session.begin():
                for job_id in job_ids:
                    row = session.scalar(select(ResourceReservation).where(
                        ResourceReservation.job_id == job_id, ResourceReservation.state.in_(ACTIVE)))
                    if row is not None:
                        assert row.state == 'reserved' and cancel_pending(session, job_id, row.launch_id)
                group_row = session.get(SupervisorGroup, group, with_for_update=True)
                group_row.scheduler_pool_id = None
                session.flush()
                session.delete(session.get(SchedulingPool, worker))
    result = {'classification': 'postgresql_local_cpu_reservations_no_worker_execution',
              'host': {'os': platform.platform(), 'machine': platform.machine(), 'python': platform.python_version(),
                       'cpu_count': os.cpu_count(), 'postgresql': version},
              'concurrency': 8, 'repeats_per_mode': 12, 'reservation_leaks': 0, 'overcommit_violations': 0,
              'samples': samples}
    for mode in ('reservation', 'dispatch'):
        calls = [call for sample in samples if sample['mode'] == mode for call in sample['reservation_calls']]
        claims = [call for sample in samples if sample['mode'] == mode for call in sample['ownership_calls']]
        result[mode] = {'successful_admissions': sum(call['admitted'] for call in calls),
                        'polls_per_admission': len(calls) / sum(call['admitted'] for call in calls),
                        'scheduling_ms': distribution([call['transaction_ms'] for call in calls]),
                        'pool_lock_query_ms': distribution([call['pool_lock_us'] for call in calls])}
        if claims:
            result[mode]['ownership_ms'] = distribution([call['transaction_ms'] for call in claims])
            result[mode]['ownership_polls_per_claim'] = len(claims) / sum(call['claimed'] for call in claims)
    with args.output.open('x') as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps({key: result[key] for key in ('reservation', 'dispatch', 'reservation_leaks', 'overcommit_violations')}, indent=2))


if __name__ == '__main__':
    main()

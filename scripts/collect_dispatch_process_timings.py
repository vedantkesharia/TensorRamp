"""Export observed dispatch-to-ready timings from test-owned process runs."""
import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from tensorramp.models import Dispatch, ResourceReservation, SchedulingEvent


def summarize(values):
    values = sorted(values)
    return {"count": len(values), **{f"p{int(p * 100)}": values[math.ceil(p * len(values)) - 1]
                                     for p in (.5, .95, .99)}, "min": values[0], "max": values[-1]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--since', required=True, help='UTC start timestamp for one controlled test run')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cross-group-only', action='store_true',
                        help='Include only dispatches delivered to a different equivalent pool group')
    args = parser.parse_args()
    since = datetime.fromisoformat(args.since.replace('Z', '+00:00'))
    if since.utcoffset() is None:
        raise ValueError('Expected timezone-aware timestamp')
    url = make_url(os.environ['TENSORRAMP_TEST_DATABASE_URL'])
    if (url.drivername != 'postgresql+psycopg' or url.host not in ('localhost', '127.0.0.1', '::1')
            or url.port != 55439 or url.database != 'tensorramp_test' or url.query):
        raise ValueError('Collector requires the dedicated local test database')
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            query = (
                select(Dispatch, ResourceReservation, SchedulingEvent.occurred_at)
                .join(ResourceReservation, ResourceReservation.id == Dispatch.reservation_id)
                .join(SchedulingEvent, SchedulingEvent.reservation_id == ResourceReservation.id)
                .where(Dispatch.created_at >= since, Dispatch.state == 'acknowledged', Dispatch.epoch == 1,
                       SchedulingEvent.kind == 'worker_ready')
            )
            if args.cross_group_only:
                query = query.where(Dispatch.receiver_group_id.is_not(None),
                                    Dispatch.receiver_group_id != Dispatch.group_id)
            rows = session.execute(query).all()
            samples = []
            for dispatch, reservation, ready in rows:
                if reservation.state != 'released':
                    raise ValueError('Expected released process-test reservation')
                samples.append({'job_id': dispatch.job_id, 'launch_id': dispatch.launch_id,
                    'epoch': dispatch.epoch, 'fencing_token': dispatch.fencing_token,
                    'dispatch_created_at': dispatch.created_at.isoformat(),
                    'acknowledged_at': dispatch.acknowledged_at.isoformat(), 'worker_ready_at': ready.isoformat(),
                    'dispatch_to_ack_seconds': (dispatch.acknowledged_at - dispatch.created_at).total_seconds(),
                    'dispatch_to_ready_seconds': (ready - dispatch.created_at).total_seconds(),
                    'reservation_state': reservation.state})
    finally:
        engine.dispose()
    if not samples:
        raise ValueError('No matching actual process samples')
    result = {'classification': 'actual_local_cpu_process_test_observations', 'since': args.since,
              'receiver_scope': 'cross_group_only' if args.cross_group_only else 'all_authorized_groups',
              'method': 'epoch-one acknowledged dispatches with worker-ready event and released reservation',
              'samples': samples, 'dispatch_to_ack_seconds': summarize([row['dispatch_to_ack_seconds'] for row in samples]),
              'dispatch_to_ready_seconds': summarize([row['dispatch_to_ready_seconds'] for row in samples])}
    with args.output.open('x') as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps({key: result[key] for key in ('dispatch_to_ack_seconds', 'dispatch_to_ready_seconds')}, indent=2))


if __name__ == '__main__':
    main()

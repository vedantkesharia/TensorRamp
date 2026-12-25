"""Collect printed CPU comparison samples and verify their test-only DB lineage."""
import argparse
import json
import os
from pathlib import Path
import platform

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from tensorramp.models import Job, ManagedResult, PreemptionRequest, ResourceReservation, SchedulingEvent


def enrich(session, sample):
    victim, urgent = sample["victim"], sample["urgent"]
    final_job = sample.get("final_job", victim)
    ids = {victim, urgent, final_job}
    rows = session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_(ids))
        .order_by(ResourceReservation.reserved_at)).all()
    if not rows or any(row.state != "released" for row in rows):
        raise ValueError("Expected fully released test comparison reservations")
    if any(a.released_at > b.reserved_at for a,b in zip(rows,rows[1:])):
        raise ValueError("Overlapping exclusive CPU comparison reservations")
    if session.get(Job, urgent).state != "succeeded" or session.get(Job, final_job).state != "succeeded":
        raise ValueError("Expected successful comparison jobs")
    result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == final_job))
    urgent_row = next(row for row in rows if row.job_id == urgent)
    end = next(row for row in reversed(rows) if row.job_id == final_job)
    sample["victim_completion_seconds"] = (end.released_at-rows[0].reserved_at).total_seconds()
    sample["urgent_completion_seconds"] = (urgent_row.released_at-session.get(Job,urgent).created_at).total_seconds()
    sample["urgent_deadline_met"] = sample["urgent_completion_seconds"]<=8
    sample["validation"] = result.result_metadata["validation"]
    sample["reservations"] = [dict(job_id=row.job_id,launch_id=row.launch_id,fencing_token=row.fencing_token,
        reserved_at=row.reserved_at.isoformat(),released_at=row.released_at.isoformat(),cpu_millicores=row.cpu_millicores,
        ram_bytes=row.ram_bytes,reserved_seconds=(row.released_at-row.reserved_at).total_seconds(),release_reason=row.release_reason) for row in rows]
    if sample["mode"] == "cooperative":
        request = session.get(PreemptionRequest,sample["request_id"])
        if request is None or request.state != "completed" or request.victim_job_id != victim:
            raise ValueError("Expected completed cooperative request")
        ready = session.scalar(select(SchedulingEvent).where(SchedulingEvent.reservation_id==end.id,
            SchedulingEvent.kind=="worker_ready").order_by(SchedulingEvent.id.desc()).limit(1))
        sample["resume_allocation_to_ready_seconds"]=(ready.occurred_at-end.reserved_at).total_seconds()
        sample["request_state"]=request.state
        sample["termination_proof_at"]=request.termination_confirmed_at.isoformat()
        sample["checkpoint_id"]=request.checkpoint_id
        sample["decision"]=request.decision
    return sample


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log",type=Path,required=True)
    parser.add_argument("--focused",type=Path,help="Optional earlier printed samples")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    url=make_url(os.environ["TENSORRAMP_TEST_DATABASE_URL"])
    if url.drivername!="postgresql+psycopg" or url.host not in ("localhost","127.0.0.1","::1") or url.port!=55439 or url.database!="tensorramp_test" or url.query:
        raise ValueError("Collector requires dedicated local test database")
    samples=json.loads(args.focused.read_text()) if args.focused else []
    for line in args.log.read_text().splitlines():
        if "PREEMPTION_METRICS=" in line:
            sample=json.loads(line.split("PREEMPTION_METRICS=",1)[1])
            sample["stage"]="final_regression"
            samples.append(sample)
    if not any(row.get("stage")=="final_regression" for row in samples):
        raise ValueError("No actual regression comparison samples")
    engine=create_engine(url)
    try:
        with Session(engine) as session:
            samples=[enrich(session,row) for row in samples]
    finally:
        engine.dispose()
    with args.output.open("x") as stream:
        json.dump(dict(classification="actual_local_cpu_controlled",host=dict(os=platform.platform(),python=platform.python_version()),
            image_id="sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6",victim_updates=32,urgent_updates=4,
            checkpoint_every=4,checkpoint_ack_pause_seconds=1.5,lease_seconds=6,urgent_deadline_seconds=8,samples=samples),stream,indent=2)
    print("verified CPU comparison samples:",len(samples))


if __name__=="__main__":
    main()

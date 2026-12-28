"""Bounded real PostgreSQL admission benchmark with isolated simulated pools."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
import platform
from threading import Barrier
import time
from uuid import uuid4

import psycopg
import sqlalchemy
from sqlalchemy import select, func, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from tensorramp.app import create_app
from tensorramp.admission import configure_tenant
from tensorramp.models import Job, ResourceReservation, SchedulingEvent, SupervisorGroup
from tensorramp.local_supervision import configure_simulated_group, enroll
from tensorramp.resources import report_inventory, cancel_pending, ACTIVE
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.scheduling import configure_pool, reserve_next
from benchmark_scheduler_policies import distribution

GIB = 1024**3
POLICIES = (("fifo","first_fit"),("fair_share","compatibility"))
SCENARIOS = ("uncontended", "device_contention", "tenant_contention")
CONCURRENCY = (1,4,8)
REQUESTS = 12
REPEATS = 2


def run_case(client, scenario, ordering, placement, concurrency, repeat, poll_mode):
    engine = client.app.state.engine
    worker, model = str(uuid4()), str(uuid4())
    count = 2 if scenario == "device_contention" else 12
    tenants = [str(uuid4()) for _ in range(2)]
    with Session(engine) as session, session.begin():
        report_inventory(session, HardwareInventory(worker_id=worker, execution_environment="postgres-policy-benchmark",
            architecture="arm64", classification="simulated", health="healthy", generation=1,
            cpu_millicores=12000, ram_bytes=12*GIB, devices=[dict(id=f"{worker}-{i:02}",vendor="nvidia",model=model,
                total_vram_bytes=8*GIB,allocatable_vram_bytes=8*GIB,precisions=["fp16"]) for i in range(count)]))
        for index,tenant in enumerate(tenants):
            configure_tenant(session,tenant,max_jobs=2 if scenario=="tenant_contention" else REQUESTS,
                max_cpu_millicores=12000,max_ram_bytes=12*GIB,max_gpus=12,max_vram_bytes=96*GIB,weight=index+1)
    configure_pool(engine,worker,ordering=ordering,placement=placement)
    pairs=[]
    for i in range(REQUESTS):
        group = configure_simulated_group(engine,str(uuid4()),1,worker)
        response = client.post("/jobs",json=dict(model_reference="benchmark/simulated",model_revision="fixed",
            dataset_reference="synthetic",dataset_fingerprint="scheduler-benchmark-v1",training_method="lora",seed=42,
            resources=dict(gpu_count=1,min_vram_bytes=8*GIB,gpu_model=model,cpu_millicores=1000,ram_bytes=GIB)))
        response.raise_for_status()
        job_id=response.json()["id"]
        with Session(engine) as session, session.begin():
            enroll(session,job_id,group,tenant_id=tenants[0 if scenario=="tenant_contention" else i%2],base_priority=0)
        pairs.append((group,job_id))
    with Session(engine) as session, session.begin():
        deadline=session.scalar(select(func.clock_timestamp()))+timedelta(seconds=60)
        for group,_ in pairs:
            session.get(SupervisorGroup,group).scheduler_poll_until=deadline
    samples=[]
    try:
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            run_start=time.perf_counter_ns()
            remaining=list(pairs)
            for round_index in range(1 if poll_mode == "one_shot" else REQUESTS+1):
                admitted_groups=set()
                for offset in range(0,len(remaining),concurrency):
                    batch=remaining[offset:offset+concurrency]
                    gate=Barrier(len(batch))
                    def poll(pair):
                        group,jid=pair
                        timing={}
                        gate.wait(timeout=10)
                        started=time.perf_counter_ns()
                        launch=reserve_next(engine,group,60,poll_seconds=60,timings=timing)
                        elapsed=(time.perf_counter_ns()-started)/1000
                        return dict(group_id=group,job_id=jid,admitted=launch is not None,transaction_us=elapsed,poll_round=round_index,**timing)
                    burst=list(executor.map(poll,batch))
                    samples.extend(burst)
                    admitted_groups.update(row["group_id"] for row in burst if row["admitted"])
                remaining=[pair for pair in remaining if pair[0] not in admitted_groups]
                if not remaining or not admitted_groups:
                    break
            elapsed=(time.perf_counter_ns()-run_start)/1e9
        with Session(engine) as session:
            held=list(session.scalars(select(ResourceReservation).where(ResourceReservation.worker_id==worker,ResourceReservation.state.in_(ACTIVE))))
            assert len(held)==len({row.device_id for row in held})
            assert len(held)<=count and sum(row.cpu_millicores for row in held)<=12000 and sum(row.ram_bytes for row in held)<=12*GIB
            if scenario=="tenant_contention":
                assert len(held)<=2
            for sample in samples:
                event=session.scalar(select(SchedulingEvent).where(SchedulingEvent.job_id==sample["job_id"],SchedulingEvent.kind=="admission_rejected").order_by(SchedulingEvent.id.desc()).limit(1))
                sample["rejection_reason"]=event.details["reason"] if event is not None else None
    finally:
        with Session(engine) as session, session.begin():
            # Only benchmark-owned queued jobs/reservations; never clear other records.
            for _,jid in pairs:
                row=session.scalar(select(ResourceReservation).where(ResourceReservation.job_id==jid,ResourceReservation.state.in_(ACTIVE)))
                if row is not None:
                    assert cancel_pending(session,jid,row.launch_id)
                else:
                    job=session.get(Job,jid,with_for_update=True)
                    if job.state=="queued": job.state="cancelled"
            session.flush()
            leaks=session.scalar(select(func.count()).select_from(ResourceReservation).where(ResourceReservation.worker_id==worker,ResourceReservation.state.in_(ACTIVE)))
            assert leaks==0
    admitted=sum(row["admitted"] for row in samples)
    return dict(scenario=scenario,ordering=ordering,placement=placement,concurrency=concurrency,repeat=repeat,poll_mode=poll_mode,
        worker_id=worker,sample_count=len(samples),admitted=admitted,rejected=len(samples)-admitted,
        elapsed_seconds=elapsed,requests_per_second=len(samples)/elapsed,transaction_us=distribution([s["transaction_us"] for s in samples]),
        pool_lock_us=distribution([s["pool_lock_us"] for s in samples]),evaluation_us=distribution([s["evaluation_us"] for s in samples if "evaluation_us" in s]),
        admission_us=distribution([s["admission_us"] for s in samples if "admission_us" in s]),reservation_leaks=leaks,overcommit_violations=0,samples=samples)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--poll-mode",choices=("one_shot","until_stalled"),default="one_shot")
    args=parser.parse_args()
    raw=os.environ["TENSORRAMP_TEST_DATABASE_URL"]
    url=make_url(raw)
    if url.drivername!="postgresql+psycopg" or url.host not in ("localhost","127.0.0.1","::1") or url.port!=55439 or url.database!="tensorramp_test" or url.query:
        raise ValueError("Benchmark requires dedicated local test database")
    if args.output.exists():
        raise FileExistsError(args.output)
    with TestClient(create_app(raw, trusted=True)) as client:
        with client.app.state.engine.connect() as connection:
            version=connection.scalar(text("SHOW server_version"))
            revision=connection.scalar(text("SELECT version_num FROM alembic_version"))
        result=dict(classification="real_postgresql_simulated_inventory",postgresql=version,migration=revision,
            host=dict(os=platform.platform(),machine=platform.machine(),cpu_count=os.cpu_count(),python=platform.python_version(),sqlalchemy=sqlalchemy.__version__,psycopg=psycopg.__version__),
            scenarios=SCENARIOS,policies=POLICIES,concurrency_levels=CONCURRENCY,requests_per_case=REQUESTS,repeats=REPEATS,poll_mode=args.poll_mode,runs=[])
        for scenario in SCENARIOS:
            for ordering,placement in POLICIES:
                for concurrency in CONCURRENCY:
                    for repeat in range(REPEATS):
                        result["runs"].append(run_case(client,scenario,ordering,placement,concurrency,repeat,args.poll_mode))
    with args.output.open("x") as stream:
        json.dump(result,stream,indent=2)
    print("cases",len(result["runs"]),"samples",sum(r["sample_count"] for r in result["runs"]),"leaks",sum(r["reservation_leaks"] for r in result["runs"]))


if __name__=="__main__":
    main()

"""Actual isolated CPU cooperative preemption through the existing supervisor."""
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from tensorramp import physical_cpu, resources
from tensorramp.local_supervision import enroll
from tensorramp.models import (Job, ExecutionAttempt, ManagedCheckpoint, LatestCheckpoint, ManagedResult,
    PreemptionRequest, ResourceReservation, SchedulingEvent, SchedulingPool, SupervisedJob, SupervisorGroup)
from tensorramp.scheduling import configure_pool, reserve_next
from tensorramp.preemption import accept_checkpoint, abort_attempt
from test_postgres_integration import client, local_supervisor_process, _linux_worker_manifest, pytestmark as database_mark

IMAGE = os.getenv("TENSORRAMP_TEST_PREEMPTION_IMAGE_ID")
pytestmark = [database_mark, pytest.mark.skipif(not IMAGE, reason="preemption CPU worker image not configured")]
GIB = 1024**3
REQUEST = {"cpu_millicores":1000,"ram_bytes":GIB}


@pytest.fixture
def policy_cpu(client, local_supervisor_process):
    engine = client.app.state.engine
    worker_id = physical_cpu.enroll_pool(engine,1000,GIB)
    _,start,wait,events,store,staging,logs,group = local_supervisor_process
    with Session(engine) as session:
        assert session.get(SchedulingPool,worker_id) is None
    configure_pool(engine,worker_id,ordering="priority",preemption_enabled=True)
    jobs=[]
    services=[]
    manifests={}
    def submit(steps, priority, *, max_attempts=3, tenant=None, enroll_now=True):
        if steps not in manifests:
            manifests[steps] = _linux_worker_manifest(IMAGE, steps=steps, checkpoint_every=4)
        manifest = manifests[steps]
        response = client.post("/jobs",json=manifest.model_dump(mode="json"))
        assert response.status_code==201,response.text
        jid=response.json()["id"]
        with Session(engine) as session,session.begin():
            session.get(Job,jid).max_attempts=max_attempts
            if enroll_now:
                enroll(session,jid,group,cpu_request=REQUEST,base_priority=priority,tenant_id=tenant,retry_base_seconds=0)
        jobs.append(jid)
        return jid
    def service():
        proc=start(image_id=IMAGE,cpu_worker_id=worker_id,scheduler_pool_id=worker_id,concurrency=2,pause=1.5)
        services.append(proc)
        return proc
    yield engine,worker_id,group,submit,service,wait,events,store
    for proc in services:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)
    for jid in jobs:
        with Session(engine) as session,session.begin():
            job=session.get(Job,jid,with_for_update=True)
            row=resources.active_for_job(session,jid)
            launch=None
            if row is not None and row.state=="reserved":
                resources.cancel_pending(session,jid,row.launch_id)
            elif row is not None and job.state=="running":
                launch=(row.launch_id,row.fencing_token)
                resources.cancel_running(session,jid,*launch)
            elif row is not None:
                launch=(row.launch_id,row.fencing_token)
        if launch:
            physical_cpu.reclaim(engine,jid,*launch)
    with Session(engine) as session,session.begin():
        active=session.scalars(select(ResourceReservation).where(ResourceReservation.worker_id==worker_id,
            ResourceReservation.state.in_(resources.ACTIVE))).all()
        assert not active,"Physical test resources remain held"
        group_row=session.get(SupervisorGroup,group)
        if group_row is not None:
            group_row.scheduler_pool_id=None
            session.flush()
        session.delete(session.get(SchedulingPool,worker_id))


def _await(predicate,timeout=40):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        result=predicate()
        if result: return result
        time.sleep(.05)
    pytest.fail("Timed out waiting for durable preemption state")


def _reference(path,steps):
    import torch
    path.mkdir()
    code=f"""import json,torch
from tensorramp_ml.spec import CheckpointConfig,TrainingConfig
from tensorramp_ml.training import Trainer,make_manifest
m=make_manifest(TrainingConfig(steps={steps}),checkpoint=CheckpointConfig(every_steps=4))
t=Trainer(m)
for _ in range({steps}): t.train_step()
torch.save(t.state_dict(),'/work/reference.pt')
print(json.dumps(t.evaluate()))
"""
    run=subprocess.run(["docker","run","--rm","--pull=never","--network=none","--read-only","--user",f"{os.getuid()}:{os.getgid()}",
        "--cap-drop=ALL","--security-opt=no-new-privileges","--pids-limit=128","--memory=1g","--cpus=1",
        "--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=64m","--mount",f"type=bind,src={path},dst=/work",IMAGE,"python","-c",code],
        capture_output=True,text=True,timeout=45,check=True)
    return torch.load(path/"reference.pt",map_location="cpu",weights_only=True),json.loads(run.stdout)


@pytest.mark.parametrize("restart_supervisor", [False, True])
def test_cooperative_preemption_exact_cpu_resume(policy_cpu,tmp_path,restart_supervisor):
    import torch
    from tensorramp_ml.compare import assert_equal
    from tensorramp.admission import configure_tenant
    engine,worker,group,submit,service,wait,events,_=policy_cpu
    tenant=str(uuid4())
    with Session(engine) as session,session.begin():
        configure_tenant(session,tenant,max_jobs=2,max_cpu_millicores=2000,max_ram_bytes=2*GIB,max_gpus=0,max_vram_bytes=0)
    victim=submit(32,0,max_attempts=1,tenant=tenant)
    proc=service()
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==8)
    urgent=submit(4,100,tenant=tenant)
    def get_request():
        with Session(engine) as session:
            return session.scalar(select(PreemptionRequest).where(PreemptionRequest.victim_job_id==victim))
    requested=_await(get_request)
    assert requested.requester_job_id==urgent
    with Session(engine) as session:
        hold=session.get(ResourceReservation,requested.reservation_id)
        assert hold.state == "claimed" and hold.runtime_state == "running"
        from tensorramp.admission import usage
        assert usage(session,tenant)["jobs"]==1
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(lambda _: reserve_next(engine,group),range(2)))==[None,None]
    if restart_supervisor:
        proc.kill()
        assert proc.wait(timeout=10)==-9
        service()
    wait("worker_preempted",job_id=victim,timeout=30)
    wait("worker_completed",job_id=urgent,timeout=40)
    wait("worker_ready",job_id=victim,predicate=lambda e:e["fencing_token"]==2,timeout=40)
    wait("worker_completed",job_id=victim,timeout=60)
    def released():
        with Session(engine) as session:
            return session.scalar(select(func.count()).select_from(ResourceReservation).where(
                ResourceReservation.worker_id==worker,ResourceReservation.state.in_(resources.ACTIVE)))==0
    _await(released)
    with Session(engine) as session:
        row=session.get(PreemptionRequest,requested.id)
        assert row.state=="completed" and row.requested_at<=row.checkpoint_accepted_at<=row.termination_confirmed_at<=row.completed_at
        assert session.scalar(select(func.count()).select_from(PreemptionRequest).where(PreemptionRequest.victim_job_id==victim))==1
        checkpoint=session.get(ManagedCheckpoint,row.checkpoint_id)
        assert checkpoint.fencing_token==1 and checkpoint.step>=12 and checkpoint.step<32
        victim_job=session.get(Job,victim)
        enrollment=session.get(SupervisedJob,victim)
        assert victim_job.state=="succeeded" and victim_job.execution_failures==0 and victim_job.lease_token==2
        assert enrollment.preemptions_completed==1 and enrollment.launch_count==2
        attempts=session.scalars(select(ExecutionAttempt).where(ExecutionAttempt.job_id==victim).order_by(ExecutionAttempt.fencing_token)).all()
        assert [attempt.state for attempt in attempts]==["preempted","succeeded"]
        reservations=session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_([victim,urgent])).order_by(ResourceReservation.reserved_at)).all()
        assert [r.job_id for r in reservations]==[victim,urgent,victim]
        assert all(r.state=="released" for r in reservations)
        assert all(a.released_at<=b.reserved_at for a,b in zip(reservations,reservations[1:]))
        final=session.get(ManagedCheckpoint,session.get(LatestCheckpoint,victim).checkpoint_id)
        result=session.scalar(select(ManagedResult).where(ManagedResult.job_id==victim))
        final_path=Path(unquote(urlsplit(final.uri).path))
        metrics=dict(mode="cooperative",supervisor_restart=restart_supervisor,victim=victim,urgent=urgent,request_id=row.id,preserved_updates=checkpoint.step,
            request_to_checkpoint_seconds=(row.checkpoint_accepted_at-row.requested_at).total_seconds(),
            request_to_termination_seconds=(row.termination_confirmed_at-row.requested_at).total_seconds(),
            termination_to_allocation_seconds=(reservations[1].reserved_at-row.termination_confirmed_at).total_seconds(),
            urgent_queue_seconds=(reservations[1].reserved_at-session.get(Job,urgent).created_at).total_seconds(),
            urgent_completion_seconds=(reservations[1].released_at-session.get(Job,urgent).created_at).total_seconds(),
            urgent_deadline_met=(reservations[1].released_at-session.get(Job,urgent).created_at).total_seconds()<=8,
            recomputed_updates=0,preemptions=1,resumptions=1,
            resource_seconds=sum((r.released_at-r.reserved_at).total_seconds() for r in reservations),
            victim_completion_seconds=(reservations[-1].released_at-reservations[0].reserved_at).total_seconds(),
            decision_seconds=row.decision["decision_seconds"],makespan_seconds=(reservations[-1].released_at-reservations[0].reserved_at).total_seconds())
        validation=result.result_metadata["validation"]
    reference,reference_validation=_reference(tmp_path/"reference",32)
    assert_equal(reference,torch.load(final_path/"state.pt",map_location="cpu",weights_only=True))
    assert validation==reference_validation
    with Session(engine) as session,session.begin():
        assert accept_checkpoint(session,victim,worker,1,requested.checkpoint_id or "missing") is None
        assert not abort_attempt(session,victim,1,"late_ack")
    resumed=next(e for e in events() if e["type"]=="worker_ready" and e.get("job_id")==victim and e.get("fencing_token")==2)
    metrics["restore_seconds"]=resumed["restore_seconds"]
    metrics["resume_step"]=resumed["step"]
    metrics["checkpoint_publication_seconds"]=next(e["publication_seconds"] for e in events() if e["type"]=="checkpoint_published" and e.get("checkpoint_id")==checkpoint.id)
    print("PREEMPTION_METRICS="+json.dumps(metrics,sort_keys=True))


@pytest.mark.parametrize("mode", ["nonpreemptive", "restart_zero"])
def test_preemption_matched_cpu_controls(policy_cpu,mode,tmp_path):
    """Same workload/arrival boundary. Restart-zero uses a new job, retaining evidence."""
    import torch
    from tensorramp_ml.compare import assert_equal
    from tensorramp.admission import configure_tenant
    engine,worker,group,submit,service,wait,events,_=policy_cpu
    configure_pool(engine,worker,ordering="priority",preemption_enabled=False)
    tenant=str(uuid4())
    with Session(engine) as session,session.begin():
        configure_tenant(session,tenant,max_jobs=2,max_cpu_millicores=2000,max_ram_bytes=2*GIB,max_gpus=0,max_vram_bytes=0)
    victim=submit(32,0,tenant=tenant)
    service()
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==8)
    urgent=submit(4,100,tenant=tenant)
    final_job=victim
    recomputed=0
    if mode=="restart_zero":
        wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==12)
        with Session(engine) as session,session.begin():
            row=session.scalar(select(ResourceReservation).where(ResourceReservation.job_id==victim,ResourceReservation.state=="claimed"))
            checkpoint=session.get(ManagedCheckpoint,session.get(LatestCheckpoint,victim).checkpoint_id)
            recomputed=checkpoint.step
            assert resources.cancel_running(session,victim,row.launch_id,row.fencing_token)
        final_job=submit(32,0,tenant=tenant)
    wait("worker_completed",job_id=urgent,timeout=60)
    wait("worker_completed",job_id=final_job,timeout=60)
    _await(lambda: _no_active(engine,worker))
    with Session(engine) as session:
        rows=session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_(set((victim,urgent,final_job)))).order_by(ResourceReservation.reserved_at)).all()
        assert all(r.state=="released" for r in rows)
        assert all(a.released_at<=b.reserved_at for a,b in zip(rows,rows[1:]))
        assert not session.scalar(select(func.count()).select_from(PreemptionRequest).where(PreemptionRequest.victim_job_id.in_([victim,urgent,final_job])))
        urgent_row=next(r for r in rows if r.job_id==urgent)
        created=session.get(Job,urgent).created_at
        final=session.get(ManagedCheckpoint,session.get(LatestCheckpoint,final_job).checkpoint_id)
        path=Path(unquote(urlsplit(final.uri).path))
        validation=session.scalar(select(ManagedResult).where(ManagedResult.job_id==final_job)).result_metadata["validation"]
        metrics=dict(mode=mode,victim=victim,urgent=urgent,final_job=final_job,urgent_queue_seconds=(urgent_row.reserved_at-created).total_seconds(),
            urgent_completion_seconds=(urgent_row.released_at-created).total_seconds(),urgent_deadline_met=(urgent_row.released_at-created).total_seconds()<=8,
            resource_seconds=sum((r.released_at-r.reserved_at).total_seconds() for r in rows),
            victim_completion_seconds=(next(r for r in reversed(rows) if r.job_id==final_job).released_at-rows[0].reserved_at).total_seconds(),
            makespan_seconds=(rows[-1].released_at-rows[0].reserved_at).total_seconds(),preserved_updates=0,recomputed_updates=recomputed,
            preemptions=0,resumptions=0)
    reference,reference_validation=_reference(tmp_path/"reference",32)
    assert_equal(reference,torch.load(path/"state.pt",map_location="cpu",weights_only=True))
    assert validation==reference_validation
    print("PREEMPTION_METRICS="+json.dumps(metrics,sort_keys=True))


def _no_active(engine,worker):
    with Session(engine) as session:
        return not session.scalar(select(func.count()).select_from(ResourceReservation).where(ResourceReservation.worker_id==worker,ResourceReservation.state.in_(resources.ACTIVE)))


def _inject_request(engine,worker,group,victim,urgent,seconds):
    """A controlled race fixture bypasses economic selection only, not DB fencing."""
    from datetime import timedelta
    with Session(engine) as session,session.begin():
        job=session.get(Job,victim,with_for_update=True)
        row=resources.active_for_job(session,victim)
        now=session.scalar(select(func.clock_timestamp()))
        assert job.state=="running" and row.runtime_state=="running"
        enroll(session,urgent,group,cpu_request=REQUEST,base_priority=100,retry_base_seconds=0)
        request=PreemptionRequest(id=str(uuid4()),victim_job_id=victim,requester_job_id=urgent,
            attempt_id=row.attempt_id,reservation_id=row.id,worker_id=worker,launch_id=row.launch_id,
            fencing_token=row.fencing_token,policy_version=session.get(SchedulingPool,worker).version,
            state="requested",requested_at=now,deadline_at=now+timedelta(seconds=seconds),decision={"controlled_race_fixture":True})
        session.add(request)
        session.flush()
        return request.id


@pytest.mark.parametrize("race", ["normal_completion", "timeout", "cancellation"])
def test_preemption_request_races(policy_cpu,race):
    engine,worker,group,submit,service,wait,_,_=policy_cpu
    victim=submit(8 if race=="normal_completion" else 12,0)
    urgent=submit(4,100,enroll_now=False)
    service()
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==4)
    request_id=_inject_request(engine,worker,group,victim,urgent,.3 if race=="timeout" else 15)
    if race=="cancellation":
        with Session(engine) as session,session.begin():
            request=session.get(PreemptionRequest,request_id)
            assert resources.cancel_running(session,victim,request.launch_id,request.fencing_token)
            reservation=session.get(ResourceReservation,request.reservation_id)
            assert reservation.state=="claimed" and reservation.runtime_state=="reclaiming"
    else:
        wait("worker_completed",job_id=victim,timeout=40)
    wait("worker_completed",job_id=urgent,timeout=40)
    _await(lambda:_no_active(engine,worker))
    with Session(engine) as session:
        request=session.get(PreemptionRequest,request_id)
        assert request.state==("failed" if race=="timeout" else "cancelled")
        assert request.checkpoint_id is None
        assert session.get(SupervisedJob,victim).preemptions_completed==0
        assert session.get(Job,victim).execution_failures==0
        assert session.get(ResourceReservation,request.reservation_id).state=="released"


def test_broker_death_during_request_is_failure_not_voluntary_pause(policy_cpu):
    import signal
    engine,worker,group,submit,service,wait,_,_=policy_cpu
    victim=submit(32,0)
    urgent=submit(4,100,enroll_now=False)
    service()
    broker=wait("broker_started",job_id=victim)
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==8)
    request_id=_inject_request(engine,worker,group,victim,urgent,15)
    os.kill(broker["pid"],signal.SIGKILL)
    wait("worker_completed",job_id=urgent,timeout=40)
    replacement=wait("worker_spawned",job_id=victim,predicate=lambda e:e["fencing_token"]==2,timeout=40)
    assert replacement["start_step"]>=8
    wait("worker_completed",job_id=victim,timeout=60)
    _await(lambda:_no_active(engine,worker))
    with Session(engine) as session:
        request=session.get(PreemptionRequest,request_id)
        assert request.state=="failed" and request.reason=="lease_expired"
        assert session.get(Job,victim).execution_failures==1
        assert session.get(SupervisedJob,victim).preemptions_completed==0
        attempts=session.scalars(select(ExecutionAttempt).where(ExecutionAttempt.job_id==victim).order_by(ExecutionAttempt.fencing_token)).all()
        assert [a.state for a in attempts]==["expired","succeeded"]


def test_failed_checkpoint_publication_preserves_authoritative_progress(policy_cpu,monkeypatch):
    from threading import Event
    from tensorramp import local_execution
    from tensorramp.local_supervision import _ensure_group
    engine,worker,group,submit,_,_,_,store=policy_cpu
    victim=submit(32,0)
    urgent=submit(4,100,enroll_now=False)
    staging=store.parent/"supervisor-staging"
    logs=store.parent/"supervisor-logs"
    _ensure_group(engine,group,store,staging,logs,"resource-cpu",IMAGE,2,worker,worker,True)
    launch=reserve_next(engine,group)
    worker_process=local_execution.start_local_worker(engine,job_id=victim,worker_id=worker,store=store,
        staging_root=staging,runtime_name="resource-cpu",runtime_image_id=IMAGE,supervised_launch_id=launch["launch_id"],lease_seconds=6,heartbeat_seconds=.1)
    at_boundary,proceed=Event(),Event()
    original=local_execution.publish
    def fail_after_publish(session,**kwargs):
        result=original(session,**kwargs)
        if kwargs["source"].name=="step-000012":
            raise RuntimeError("injected checkpoint transaction failure")
        return result
    monkeypatch.setattr(local_execution,"publish",fail_after_publish)
    def checkpoint(_worker,_id,step):
        if step==8:
            at_boundary.set()
            assert proceed.wait(6)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future=executor.submit(worker_process.run,on_checkpoint=checkpoint)
        try:
            assert at_boundary.wait(20)
            request_id=_inject_request(engine,worker,group,victim,urgent,15)
            # Already-published earlier checkpoint must not serve as a fresh ack.
            with Session(engine) as session,session.begin():
                prior=session.get(LatestCheckpoint,victim).checkpoint_id
                assert accept_checkpoint(session,victim,worker,1,prior) is None
        finally:
            proceed.set()
        with pytest.raises(RuntimeError,match="injected checkpoint transaction failure"):
            future.result(timeout=20)
    with Session(engine) as session:
        req=session.get(PreemptionRequest,request_id)
        assert req.state=="failed" and req.checkpoint_id is None
        assert session.get(LatestCheckpoint,victim).checkpoint_id==prior
        assert session.get(ManagedCheckpoint,prior).step==8
        hold=resources.active_for_job(session,victim)
        assert hold.state=="claimed" and hold.runtime_state=="terminated"
    def reconcile():
        physical_cpu.reconcile_containers(engine,worker)
        with Session(engine) as session:
            return session.get(Job,victim).state=="queued"
    _await(reconcile,timeout=20)
    with Session(engine) as session:
        assert session.get(Job,victim).execution_failures==1
        assert session.get(SupervisedJob,victim).preemptions_completed==0
        assert session.get(LatestCheckpoint,victim).checkpoint_id==prior
    assert _no_active(engine,worker)


def test_quota_precedence_and_preemption_disabled_for_simulation(policy_cpu):
    from tensorramp.admission import configure_tenant
    from tensorramp.resource_contracts import HardwareInventory
    engine,worker,group,submit,service,wait,_,_=policy_cpu
    fake=str(uuid4())
    with Session(engine) as session,session.begin():
        resources.report_inventory(session,HardwareInventory(worker_id=fake,execution_environment="preemption-fixture",
            architecture="arm64",classification="simulated",health="healthy",generation=1,cpu_millicores=1000,ram_bytes=GIB))
        tenant=str(uuid4())
        configure_tenant(session,tenant,max_jobs=1,max_cpu_millicores=1000,max_ram_bytes=GIB,max_gpus=0,max_vram_bytes=0)
    with pytest.raises(ValueError,match="physical local CPU"):
        configure_pool(engine,fake,ordering="priority",preemption_enabled=True)
    victim=submit(20,0,tenant=tenant)
    service()
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==8)
    urgent=submit(4,100,tenant=tenant)
    wait("worker_completed",job_id=victim,timeout=40)
    wait("worker_completed",job_id=urgent,timeout=40)
    _await(lambda:_no_active(engine,worker))
    with Session(engine) as session:
        assert not session.scalar(select(func.count()).select_from(PreemptionRequest).where(PreemptionRequest.victim_job_id==victim))
        reasons = [event.details["reason"] for event in session.scalars(select(SchedulingEvent).where(
            SchedulingEvent.job_id == urgent, SchedulingEvent.kind == "admission_rejected"))]
        assert "quota_jobs" in reasons


def test_preemption_commit_guard_rejects_expired_authority(policy_cpu):
    from datetime import timedelta
    from sqlalchemy.exc import IntegrityError
    engine,worker,group,submit,service,wait,_,_=policy_cpu
    victim=submit(8,0)
    urgent=submit(4,100,enroll_now=False)
    service()
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==4)
    request_id=str(uuid4())
    with pytest.raises(IntegrityError,match="preemption lease is not current at commit"):
        with Session(engine) as session,session.begin():
            job=session.get(Job,victim,with_for_update=True)
            row=resources.active_for_job(session,victim)
            now=session.scalar(select(func.clock_timestamp()))
            session.add(PreemptionRequest(id=request_id,victim_job_id=victim,requester_job_id=urgent,attempt_id=row.attempt_id,
                reservation_id=row.id,worker_id=worker,launch_id=row.launch_id,fencing_token=row.fencing_token,
                policy_version=session.get(SchedulingPool,worker).version,state="requested",requested_at=now,
                deadline_at=now+timedelta(seconds=15),decision={"commit_guard_fixture":True}))
            session.flush()
            job.lease_expires_at=now-timedelta(seconds=1)
    with Session(engine) as session:
        assert session.get(PreemptionRequest,request_id) is None
        assert session.get(Job,victim).lease_expires_at>session.scalar(select(func.clock_timestamp()))
    wait("worker_completed",job_id=victim,timeout=30)
    _await(lambda:_no_active(engine,worker))


def test_completed_preemption_limit_blocks_repeated_interruption(policy_cpu):
    engine,worker,group,submit,service,wait,_,_=policy_cpu
    victim=submit(32,0)
    service()
    wait("checkpoint_published",job_id=victim,predicate=lambda e:e["step"]==8)
    first=submit(4,100)
    wait("worker_preempted",job_id=victim,timeout=30)
    wait("worker_completed",job_id=first,timeout=40)
    wait("worker_ready",job_id=victim,predicate=lambda e:e["fencing_token"]==2,timeout=40)
    second=submit(4,100)
    wait("worker_completed",job_id=victim,timeout=60)
    wait("worker_completed",job_id=second,timeout=40)
    _await(lambda:_no_active(engine,worker))
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(PreemptionRequest).where(PreemptionRequest.victim_job_id==victim))==1
        assert session.get(SupervisedJob,victim).preemptions_completed==1
        assert session.get(Job,victim).lease_token==2
        rows=session.scalars(select(ResourceReservation).where(ResourceReservation.job_id.in_([victim,first,second])).order_by(ResourceReservation.reserved_at)).all()
        assert [r.job_id for r in rows]==[victim,first,victim,second]


def test_independent_reconciler_recovers_exit_proof_and_duplicate_ack(policy_cpu,monkeypatch):
    """Real worker exits; a fresh control-plane connection recovers proof before broker ack."""
    from threading import Event, current_thread, main_thread
    from sqlalchemy import create_engine
    from tensorramp.local_execution import start_local_worker
    from tensorramp.local_supervision import _ensure_group
    engine,worker,group,submit,_,_,_,store=policy_cpu
    victim=submit(32,0)
    urgent=submit(4,100,enroll_now=False)
    staging=store.parent/"supervisor-staging"
    _ensure_group(engine,group,store,staging,store.parent/"supervisor-logs","resource-cpu",IMAGE,2,worker,worker,True)
    launch=reserve_next(engine,group)
    local=start_local_worker(engine,job_id=victim,worker_id=worker,store=store,staging_root=staging,
        runtime_name="resource-cpu",runtime_image_id=IMAGE,supervised_launch_id=launch["launch_id"],lease_seconds=6,heartbeat_seconds=.1)
    at_eight,proceed,exited,confirm=Event(),Event(),Event(),Event()
    real_confirm=physical_cpu.confirm_voluntary_exit
    def defer_broker_confirmation(*args):
        if current_thread() is not main_thread():
            exited.set()
            assert confirm.wait(5)
        return real_confirm(*args)
    monkeypatch.setattr(physical_cpu,"confirm_voluntary_exit",defer_broker_confirmation)
    def checkpoint(_worker,checkpoint_id,step):
        if step==8:
            at_eight.set()
            assert proceed.wait(5)
        elif step==12:
            with Session(engine) as session,session.begin():
                first=accept_checkpoint(session,victim,worker,1,checkpoint_id)
                assert first and accept_checkpoint(session,victim,worker,1,checkpoint_id)==first
    with ThreadPoolExecutor(max_workers=1) as executor:
        future=executor.submit(local.run,on_checkpoint=checkpoint)
        try:
            assert at_eight.wait(20)
            request_id=_inject_request(engine,worker,group,victim,urgent,15)
            proceed.set()
            assert exited.wait(20)
            with Session(engine) as session:
                request=session.get(PreemptionRequest,request_id)
                assert request.state=="stopping" and request.checkpoint_id
                assert session.get(ResourceReservation,request.reservation_id).state=="claimed"
                assert session.get(Job,victim).state=="running"
            assert reserve_next(engine,group) is None
            restarted=create_engine(engine.url)
            try:
                physical_cpu.reconcile_containers(restarted,worker)
            finally:
                restarted.dispose()
            with Session(engine) as session:
                request=session.get(PreemptionRequest,request_id)
                assert request.state=="completed"
                assert session.get(ResourceReservation,request.reservation_id).state=="released"
                assert session.get(Job,victim).state=="queued"
                assert session.get(SupervisedJob,victim).preemptions_completed==1
                assert session.get(Job,victim).execution_failures==0
        finally:
            proceed.set()
            confirm.set()
        assert future.result(timeout=15)["type"]=="paused"

"""Authenticated resource-backed LLM execution in the local CPU container."""
import json
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from tensorramp.app import create_app
from tensorramp.local_supervision import _ensure_group, enroll
from tensorramp.models import (
    Dispatch, ExecutionAttempt, LatestCheckpoint, ManagedCheckpoint, ManagedResult,
    ResourceReservation, SchedulingPool, SchedulingPoolMember, SupervisorGroup, TrackingOutbox,
)
from tensorramp.worker_api import create_worker_app
from tensorramp.worker_auth import enroll as enroll_worker, revoke
from tensorramp.worker_dispatch import bind_inventory

pytestmark = [
    pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_DATABASE_URL"),
                       reason="dedicated PostgreSQL test URL not configured"),
    pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_LLM_WORKER_IMAGE_ID"),
                       reason="managed LLM worker image not configured"),
]

GIB = 1024**3


def _image_command(image_id, command, *, mount=None):
    args = [
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=1g",
        "--cpus=1", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
    ]
    if mount is not None:
        args.extend(["--mount", f"type=bind,src={mount},dst=/work"])
    args.extend([image_id, "python", "-c", command])
    return subprocess.run(args, capture_output=True, text=True, timeout=180, check=True)


def _resource_manifest(image_id):
    code = (
        "import json;"
        "from tensorramp_ml.llm_fixture import create_fixture;"
        "from tensorramp_ml.llm_spec import LLMConfig,FIXTURE,make_llm_manifest;"
        "c=LLMConfig(tokenizer_revision='0'*40,dataset_revision='0'*40,device='cpu',precision='fp32',"
        "rank=2,alpha=4,dropout=0.1,steps=3,accumulation=2,max_sequence_length=128,"
        "max_new_tokens=4,train_examples=4,validation_examples=2,test_examples=2,"
        "unseen_examples=2,gradient_checkpointing=False);"
        "_,_,d,_=create_fixture(c);"
        "m=make_llm_manifest(c,d.fingerprint,model=FIXTURE,every_steps=2).model_dump(mode='json');"
        "m['resources']={'cpu_millicores':1000,'ram_bytes':1073741824,'gpu_count':0,"
        "'min_vram_bytes':0,'precisions':[],'gpu_vendor':None,'gpu_model':None,"
        "'estimated_runtime_seconds':300,'priority':0,'workload_type':'training'};"
        "print(json.dumps(m,separators=(',',':')))"
    )
    return json.loads(_image_command(image_id, code).stdout)


def _uninterrupted_reference(image_id, root, manifest):
    (root / "manifest.json").write_text(json.dumps(manifest, separators=(",", ":")))
    code = (
        "import json;"
        "from pathlib import Path;"
        "from tensorramp.domain import Manifest;"
        "from tensorramp_ml.llm_fixture import create_fixture;"
        "from tensorramp_ml.llm_runner import run_workload;"
        "from tensorramp_ml.llm_spec import LLMConfig;"
        "m=Manifest.model_validate_json(Path('/work/manifest.json').read_bytes());"
        "c=LLMConfig.model_validate(m.training_config);"
        "t,_,d,f=create_fixture(c);"
        "r=run_workload(m,d,t,f(),Path('/work/reference'));"
        "print(json.dumps({'final_step':r.final_step,'fingerprint':d.fingerprint}))"
    )
    result = _image_command(image_id, code, mount=root)
    return json.loads(result.stdout)


def _seconds(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def test_authenticated_resource_admitted_managed_llm_completes_and_matches_reference():
    from safetensors.torch import load_file
    from tensorramp import physical_cpu, resources
    from tensorramp.admission import configure_tenant, usage
    from tensorramp.local_execution import start_local_worker
    from tensorramp.models import Job
    from tensorramp.scheduling import configure_pool, reserve_next
    from tensorramp_ml.compare import assert_equal

    url = os.environ["TENSORRAMP_TEST_DATABASE_URL"]
    parsed = make_url(url)
    if (parsed.drivername != "postgresql+psycopg" or parsed.database != "tensorramp_test"
            or parsed.host not in ("127.0.0.1", "localhost", "::1") or parsed.query):
        pytest.fail("Refusing non-dedicated test database")
    image_id = os.environ["TENSORRAMP_TEST_LLM_WORKER_IMAGE_ID"]
    if not image_id.startswith("sha256:") or len(image_id) != 71:
        pytest.fail("Managed LLM image must be addressed by immutable digest")

    root = Path(__file__).resolve().parents[1] / ".local" / ("managed-llm-dispatch-" + uuid4().hex)
    paths = {name: root / name for name in ("store", "staging", "logs", "reference")}
    for path in paths.values():
        path.mkdir(parents=True)

    worker = None
    engine = None
    worker_id = group_id = job_id = agent_id = credential = None
    pool_created = False
    try:
        manifest = _resource_manifest(image_id)
        reference = _uninterrupted_reference(image_id, paths["reference"], manifest)
        assert reference["final_step"] == 3

        with TestClient(create_app(url)) as client:
            engine = client.app.state.engine
            worker_id = physical_cpu.enroll_pool(engine, 1000, GIB)
            with Session(engine) as session:
                pool_created = session.get(SchedulingPool, worker_id) is None
            if pool_created:
                configure_pool(engine, worker_id, ordering="fifo")

            group_id = str(uuid4())
            _ensure_group(
                engine, group_id, paths["store"], paths["staging"], paths["logs"],
                "resource-cpu", image_id, 1, worker_id, worker_id,
            )
            response = client.post("/jobs", json=manifest)
            assert response.status_code == 201, response.text
            job_id = response.json()["id"]
            tenant_id = str(uuid4())
            with Session(engine) as session, session.begin():
                configure_tenant(
                    session, tenant_id, max_jobs=1, max_cpu_millicores=1000,
                    max_ram_bytes=GIB, max_gpus=0, max_vram_bytes=0, budget_microusd=0,
                )
                enroll(session, job_id, group_id, tenant_id=tenant_id, retry_base_seconds=0)

            launch = reserve_next(engine, group_id, startup_seconds=120, durable_dispatch=True)
            assert launch is not None and not launch.get("exhausted")
            with Session(engine) as session:
                dispatch = session.scalar(select(Dispatch).where(Dispatch.launch_id == launch["launch_id"]))
                reservation = session.scalar(select(ResourceReservation).where(
                    ResourceReservation.launch_id == launch["launch_id"]))
                assert dispatch is not None and dispatch.state == "pending"
                assert reservation is not None and reservation.state == "reserved"
                assert reservation.runtime_state == "pending" and reservation.tenant_id == tenant_id
                assert (reservation.cpu_millicores, reservation.ram_bytes) == (1000, GIB)
                dispatch_id = dispatch.id

            with Session(engine) as session, session.begin():
                agent_id, credential = enroll_worker(session, 300)
                bind_inventory(session, agent_id, worker_id)
            events = []
            with TestClient(create_worker_app(url), client=("127.0.0.1", 50000)) as worker_client:
                headers = {"Authorization": f"Bearer {credential}"}
                def claim_and_ack(dispatch_id):
                    owner_id = str(uuid4())
                    claim_response = worker_client.post(
                        f"/worker/dispatches/{dispatch_id}/claim", headers=headers,
                        json={"owner_id": owner_id},
                    )
                    assert claim_response.status_code == 200, claim_response.text
                    claimed = claim_response.json()
                    assert claimed["receiver_group_id"] == group_id
                    ack_body = {
                        key: claimed[key]
                        for key in ("owner_id", "epoch", "reservation_id", "launch_id")
                    }
                    ack_response = worker_client.post(
                        f"/worker/dispatches/{dispatch_id}/acknowledge", headers=headers,
                        json=ack_body,
                    )
                    assert ack_response.status_code == 200, ack_response.text
                    return owner_id, claimed, ack_response.json()

                discovered = worker_client.get("/worker/dispatches", headers=headers)
                assert discovered.status_code == 200
                assert discovered.json()["dispatches"] == [
                    {"dispatch_id": dispatch_id, "state": "pending"}
                ]
                owner_id, claim, acknowledgement = claim_and_ack(dispatch_id)
                first_acknowledged_dispatch = {
                    "agent_id": agent_id, "dispatch_id": dispatch_id, "owner_id": owner_id,
                    "epoch": claim["epoch"], "reservation_id": claim["reservation_id"],
                    "launch_id": claim["launch_id"], "receiver_group_id": claim["receiver_group_id"],
                    "attempt_id": acknowledgement["attempt_id"],
                    "fencing_token": acknowledgement["fencing_token"],
                }

                worker = start_local_worker(
                    engine, job_id=job_id, worker_id=worker_id, store=paths["store"],
                    staging_root=paths["staging"], runtime_name="resource-cpu",
                    runtime_image_id=image_id, supervised_launch_id=launch["launch_id"],
                    lease_seconds=30, heartbeat_seconds=0.2, on_event=events.append,
                    acknowledged_dispatch=first_acknowledged_dispatch,
                    worker_authorization=headers["Authorization"],
                )
                def fail_after_checkpoint(active_worker, _checkpoint_id, step):
                    assert step == 2
                    subprocess.run(
                        ["docker", "--host", active_worker.runtime.pool.socket,
                         "container", "kill", "--signal", "KILL", active_worker.runtime.container_id],
                        capture_output=True, text=True, timeout=15, check=True,
                    )

                with pytest.raises((RuntimeError, BrokenPipeError, OSError)):
                    worker.run(on_checkpoint=fail_after_checkpoint)

                with Session(engine) as session:
                    job = session.get(Job, job_id)
                    interrupted_checkpoint = session.scalar(select(ManagedCheckpoint).where(
                        ManagedCheckpoint.job_id == job_id, ManagedCheckpoint.step == 2,
                    ))
                    interrupted_reservation = session.scalar(select(ResourceReservation).where(
                        ResourceReservation.launch_id == launch["launch_id"]))
                    assert job.state == "running" and job.lease_token == 1
                    assert interrupted_checkpoint is not None
                    assert interrupted_reservation.runtime_state == "terminated"

                with Session(engine) as session, session.begin():
                    job = session.get(Job, job_id, with_for_update=True)
                    job.lease_expires_at = session.scalar(
                        select(func.clock_timestamp() - text("interval '1 second'"))
                    )
                    from tensorramp.leases import reconcile_expired
                    assert reconcile_expired(session, job_id) == "queued"

                retry_launch = reserve_next(engine, group_id, startup_seconds=120, durable_dispatch=True)
                assert retry_launch is not None and not retry_launch.get("exhausted")
                with Session(engine) as session:
                    retry_dispatch = session.scalar(select(Dispatch).where(
                        Dispatch.launch_id == retry_launch["launch_id"]))
                    assert retry_dispatch is not None and retry_dispatch.state == "pending"
                    retry_dispatch_id = retry_dispatch.id
                listed = worker_client.get("/worker/dispatches", headers=headers)
                assert listed.status_code == 200
                assert [item["dispatch_id"] for item in listed.json()["dispatches"]] == [retry_dispatch_id]
                retry_owner, retry_claim, retry_ack = claim_and_ack(retry_dispatch_id)
                acknowledged_dispatch = {
                    "agent_id": agent_id, "dispatch_id": retry_dispatch_id,
                    "owner_id": retry_owner, "epoch": retry_claim["epoch"],
                    "reservation_id": retry_claim["reservation_id"], "launch_id": retry_claim["launch_id"],
                    "receiver_group_id": retry_claim["receiver_group_id"],
                    "attempt_id": retry_ack["attempt_id"], "fencing_token": retry_ack["fencing_token"],
                }
                assert retry_ack["fencing_token"] == 2
                stale_renewal = worker_client.post(
                    f"/worker/dispatches/{dispatch_id}/renew", headers=headers,
                    json={"owner_id": owner_id, "epoch": claim["epoch"],
                          "fencing_token": acknowledgement["fencing_token"]},
                )
                assert stale_renewal.status_code == 404
                with Session(engine) as session, session.begin():
                    from tensorramp.worker_dispatch import attach_acknowledged
                    assert attach_acknowledged(
                        session, agent_id, dispatch_id, owner_id, claim["epoch"],
                        claim["reservation_id"], claim["launch_id"], claim["receiver_group_id"],
                        acknowledgement["attempt_id"], acknowledgement["fencing_token"],
                        headers["Authorization"],
                    ) is None

                recovery_started = time.monotonic()
                worker = start_local_worker(
                    engine, job_id=job_id, worker_id=worker_id, store=paths["store"],
                    staging_root=paths["staging"], runtime_name="resource-cpu",
                    runtime_image_id=image_id, supervised_launch_id=retry_launch["launch_id"],
                    lease_seconds=30, heartbeat_seconds=0.2, on_event=events.append,
                    acknowledged_dispatch=acknowledged_dispatch,
                    worker_authorization=headers["Authorization"],
                )
                try:
                    worker.run()
                except (RuntimeError, BrokenPipeError, OSError) as error:
                    details = (worker.staging / "worker.stderr").read_text(errors="replace")[-6000:]
                    raise AssertionError(f"Resumed managed worker failed:\n{details}") from error
                recovery_seconds = time.monotonic() - recovery_started

            with Session(engine) as session:
                job = session.get(Job, job_id)
                attempts = list(session.scalars(select(ExecutionAttempt).where(
                    ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
                checkpoint = session.get(
                    ManagedCheckpoint, session.get(LatestCheckpoint, job_id).checkpoint_id,
                )
                interrupted_checkpoint = session.get(ManagedCheckpoint, interrupted_checkpoint.id)
                result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id))
                tracking_event = session.scalar(select(TrackingOutbox).where(
                    TrackingOutbox.result_id == result.id,
                    TrackingOutbox.result_kind == "managed",
                ))
                reservation = session.scalar(select(ResourceReservation).where(
                    ResourceReservation.launch_id == retry_launch["launch_id"]))
                first_reservation = session.scalar(select(ResourceReservation).where(
                    ResourceReservation.launch_id == launch["launch_id"]))
                assert job.state == "succeeded" and job.managed_result_required
                assert [attempt.state for attempt in attempts] == ["expired", "succeeded"]
                assert [attempt.fencing_token for attempt in attempts] == [1, 2]
                assert interrupted_checkpoint.step == 2 and interrupted_checkpoint.fencing_token == 1
                assert checkpoint.step == 3 and checkpoint.parent_id == interrupted_checkpoint.id
                assert result.fencing_token == 2
                assert tracking_event is not None
                assert tracking_event.payload["execution_mode"] == "managed"
                assert tracking_event.payload["attempt_id"] == result.attempt_id
                assert tracking_event.payload["fencing_token"] == 2
                assert reservation.state == "released" and reservation.runtime_state == "terminated"
                assert reservation.released_at is not None and reservation.container_id
                assert first_reservation.state == "released" and first_reservation.runtime_state == "terminated"
                assert session.scalar(select(ResourceReservation).where(
                    ResourceReservation.job_id == job_id,
                    ResourceReservation.state.in_(resources.ACTIVE),
                )) is None
                assert usage(session, tenant_id)["jobs"] == 0
                assert usage(session, tenant_id)["remaining_authorized_microusd"] == 0
                metadata = result.result_metadata["result"]
                assert metadata["starting_step"] == 2 and metadata["final_step"] == 3
                assert metadata["parameters"]["adapter_changed"]
                assert metadata["parameters"]["frozen_versions_unchanged"]
                assert [step["step"] for step in metadata["history"]] == [1, 2, 3]
                checkpoint_path = Path(unquote(urlsplit(checkpoint.uri).path))

            reference_adapter = paths["reference"] / "reference/checkpoints/step-000003/adapter_model.safetensors"
            managed_adapter = checkpoint_path / "adapter_model.safetensors"
            assert_equal(load_file(managed_adapter), load_file(reference_adapter))
            import torch
            reference_state = torch.load(
                paths["reference"] / "reference/checkpoints/step-000003/state.pt",
                map_location="cpu", weights_only=True,
            )
            managed_state = torch.load(checkpoint_path / "state.pt", map_location="cpu", weights_only=True)
            for key in ("optimizer", "scheduler", "scaler", "rng", "cursor", "step"):
                assert_equal(reference_state[key], managed_state[key])

            container_check = subprocess.run(
                ["docker", "container", "inspect", reservation.container_id],
                capture_output=True, text=True, timeout=15,
            )
            assert container_check.returncode != 0 and (
                "No such container" in container_check.stderr or "No such object" in container_check.stderr
            )
            if os.getenv("TENSORRAMP_MANAGED_METRICS") == "1":
                ready = next(event for event in events
                             if event["type"] == "worker_ready" and event["fencing_token"] == 2)
                spawned = next(event for event in events
                               if event["type"] == "worker_spawned" and event["fencing_token"] == 2)
                completed = next(event for event in events
                                 if event["type"] == "worker_completed" and event["fencing_token"] == 2)
                checkpoints = [event for event in events if event["type"] == "checkpoint_published"]
                print("MANAGED_LLM_DISPATCH_METRICS=" + json.dumps({
                    "submission_to_reservation_seconds": (
                        reservation.reserved_at - job.created_at
                    ).total_seconds(),
                    "reservation_to_dispatch_seconds": (
                        retry_dispatch.created_at - reservation.reserved_at
                    ).total_seconds(),
                    "dispatch_to_worker_ready_seconds": _seconds(retry_dispatch.created_at.isoformat(), ready["time"]),
                    "worker_initialization_seconds": ready["initialization_seconds"],
                    "training_seconds": metadata["performance"]["training_seconds"],
                    "input_tokens_per_second": metadata["performance"]["input_tokens_per_second"],
                    "checkpoint_save_seconds": sum(item["checkpoint_save_seconds"] for item in checkpoints),
                    "checkpoint_publication_seconds": sum(item["publication_seconds"] for item in checkpoints),
                    "checkpoint_payload_bytes": sum(item["size"] for item in checkpoint.artifact_manifest),
                    "checkpoint_recovery_copy_seconds": spawned["recovery_copy_seconds"],
                    "checkpoint_restore_seconds": ready["restore_seconds"],
                    "managed_recovery_wall_seconds": recovery_seconds,
                    "completion_to_reclamation_seconds": _seconds(
                        completed["time"], reservation.released_at.isoformat(),
                    ),
                    "optimizer_updates_preserved": metadata["starting_step"],
                    "updates_completed": metadata["final_step"],
                    "updates_recomputed": 0,
                    "gpu_metrics": None,
                }, sort_keys=True))

    finally:
        if worker is not None:
            worker.close()
        if engine is not None and job_id is not None:
            from tensorramp.models import WorkerAgentBinding

            launch_to_reclaim = None
            with Session(engine) as session, session.begin():
                job = session.get(Job, job_id, with_for_update=True)
                reservation = session.scalar(select(ResourceReservation).where(
                    ResourceReservation.job_id == job_id,
                    ResourceReservation.state.in_(("reserved", "claimed")),
                ).with_for_update())
                if reservation is not None:
                    launch_to_reclaim = (
                        reservation.launch_id, reservation.fencing_token,
                    )
                    if reservation.state == "reserved":
                        resources.cancel_pending(session, job_id, reservation.launch_id)
                    elif job.state == "running":
                        resources.cancel_running(
                            session, job_id, reservation.launch_id, reservation.fencing_token,
                        )
                if agent_id is not None:
                    if session.get(WorkerAgentBinding, agent_id) is not None:
                        session.delete(session.get(WorkerAgentBinding, agent_id))
                    from tensorramp.models import WorkerAgent
                    if session.get(WorkerAgent, agent_id) is not None:
                        revoke(session, agent_id)
            if launch_to_reclaim is not None:
                physical_cpu.reclaim(engine, job_id, *launch_to_reclaim)
            with Session(engine) as session, session.begin():
                active = session.scalar(select(ResourceReservation).where(
                    ResourceReservation.job_id == job_id,
                    ResourceReservation.state.in_(("reserved", "claimed")),
                ))
                if active is not None:
                    raise RuntimeError("Managed LLM fixture left an active physical reservation")
                if group_id is not None:
                    group = session.get(SupervisorGroup, group_id)
                    if group is not None:
                        group.scheduler_pool_id = None
                if pool_created and worker_id is not None:
                    session.delete(session.get(SchedulingPoolMember, worker_id))
                    session.delete(session.get(SchedulingPool, worker_id))
        if root.exists():
            shutil.rmtree(root)

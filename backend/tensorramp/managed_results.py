"""Fenced final-result publication for CPU and LLM training contracts."""
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tensorramp.domain import Manifest
from tensorramp_ml.artifacts import ValidationMetrics
from tensorramp_ml.llm_artifacts import read_json_bytes, validate_evaluation
from tensorramp_ml.llm_data import strict_json
from tensorramp_ml.llm_contract import validate_llm_bundle, validate_llm_manifest
from tensorramp_ml.spec import digest, validate_manifest

from . import oplog
from .checkpoints import latest_for_recovery, publish
from .models import ExecutionAttempt, Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult


def _authority(session, job, worker_id, token, checkpoint_id, final_step, *, require_physical_cpu=False):
    job_id = job.id
    existing = session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id).with_for_update())
    if existing is not None:
        if (existing.worker_id, existing.fencing_token, existing.checkpoint_id) != (worker_id, token, checkpoint_id):
            raise ValueError("Conflicting managed result")
        attempt = session.get(ExecutionAttempt, existing.attempt_id)
        checkpoint = latest_for_recovery(session, job_id)
        if (job.state != "succeeded" or job.lease_token != token or attempt is None
                or attempt.state != "succeeded" or checkpoint is None or checkpoint.id != checkpoint_id):
            raise ValueError("Committed managed result lineage is inconsistent")
    else:
        now = session.scalar(select(func.clock_timestamp()))
        if (job.state != "running" or job.lease_worker_id != worker_id or job.lease_token != token
                or job.lease_expires_at is None or job.lease_expires_at <= now):
            raise ValueError("Current execution lease required")
        attempt = session.scalar(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id, ExecutionAttempt.worker_id == worker_id,
            ExecutionAttempt.fencing_token == token, ExecutionAttempt.state == "running",
        ).with_for_update().execution_options(populate_existing=True))
        if attempt is None:
            raise ValueError("Current execution attempt required")
        from .resources import require_runtime_authority
        require_runtime_authority(session, job_id, worker_id, token,
                                  require_physical_cpu=require_physical_cpu)
        checkpoint = latest_for_recovery(session, job_id)
        if (checkpoint is None or checkpoint.id != checkpoint_id or checkpoint.step != final_step
                or checkpoint.fencing_token > token):
            raise ValueError("Final authoritative checkpoint required")
    return existing, attempt, checkpoint


def _finish(session, job, attempt, checkpoint, existing, metadata, result_type):
    result_hash = digest(metadata)
    if existing is not None:
        if existing.result_sha256 != result_hash or existing.result_metadata != metadata:
            raise ValueError("Conflicting managed result")
        return existing.id
    result_id = str(uuid5(UUID(job.id), f"tensorramp-managed-{result_type}-result-v1"))
    session.add(ManagedResult(
        id=result_id, job_id=job.id, attempt_id=attempt.id, worker_id=metadata["worker_id"],
        fencing_token=metadata["fencing_token"], checkpoint_id=checkpoint.id,
        result_sha256=result_hash, result_metadata=metadata, lease_expires_at=job.lease_expires_at,
    ))
    session.flush()
    registered = session.get(ManagedResult, result_id)
    from .tracking import enqueue_result
    enqueue_result(
        session,
        job_id=job.id,
        result_id=result_id,
        result_kind="managed",
        result_metadata=metadata,
        created_at=registered.created_at,
        attempt_id=attempt.id,
        fencing_token=attempt.fencing_token,
    )
    now = session.scalar(select(func.clock_timestamp()))
    from .preemption import abort_attempt
    abort_attempt(session, job.id, attempt.fencing_token, "normal_completion")
    job.state, job.lease_worker_id, job.lease_expires_at = "succeeded", None, None
    attempt.state, attempt.ended_at = "succeeded", now
    from .resources import release, active_for_job
    from .admission import transition
    reservation = active_for_job(session, job.id)
    transition(session, job.id, "attempt_completed", reservation, attempt_id=attempt.id, result_id=result_id,
               **({} if reservation is not None else
                  {"worker_id": attempt.worker_id, "fencing_token": attempt.fencing_token}))
    oplog.stage(session, "result_registered", job_id=job.id, attempt_id=attempt.id, worker_id=attempt.worker_id,
                fencing_token=attempt.fencing_token, checkpoint_id=checkpoint.id, result_id=result_id,
                result_kind="managed")
    release(session, job.id, reason="completed", token=attempt.fencing_token)
    session.flush()
    return result_id


def _arguments(job_id, worker_id, token, checkpoint_id):
    job_id, worker_id, checkpoint_id = (str(UUID(value)) for value in (job_id, worker_id, checkpoint_id))
    if type(token) is not int or token < 1:
        raise ValueError("Invalid fencing token")
    return job_id, worker_id, checkpoint_id


def _job(session, job_id):
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise ValueError("Unknown job")
    return job, Manifest.model_validate(job.specification)


def publish_final_result(session: Session, *, job_id: str, worker_id: str, token: int,
                         checkpoint_id: str, validation):
    """Atomically register a CPU result and complete its current attempt."""
    job_id, worker_id, checkpoint_id = _arguments(job_id, worker_id, token, checkpoint_id)
    metrics = ValidationMetrics.model_validate(validation)
    job, manifest = _job(session, job_id)
    if manifest.training_method != "full":
        raise ValueError("Managed results currently support the CPU training contract only")
    if manifest.resources is not None:
        raise ValueError("Resource-backed generic results are not enabled")
    config, _ = validate_manifest(manifest)
    if metrics.examples != config.validation_size:
        raise ValueError("Validation example count does not match the manifest")
    existing, attempt, checkpoint = _authority(session, job, worker_id, token, checkpoint_id, config.steps)
    metadata = {
        "schema_version": "1", "job_id": job_id, "attempt_id": attempt.id,
        "worker_id": worker_id, "fencing_token": token,
        "manifest_sha256": digest(manifest.model_dump(mode="json")),
        "checkpoint_id": checkpoint.id, "checkpoint_step": checkpoint.step,
        "checkpoint_metadata_sha256": checkpoint.metadata_sha256,
        "validation": metrics.model_dump(mode="json"),
    }
    return _finish(session, job, attempt, checkpoint, existing, metadata, "cpu")


def publish_llm_completion(session: Session, *, job_id: str, worker_id: str, token: int, checkpoint_id: str,
                           parent_id, bundle: Path, store: Path):
    """Publish the last checkpoint out of a finished bundle together with its result: both or neither.

    A program that has its last step behind it cannot be resumed there. A last checkpoint without its result would
    therefore end the job for good; without it, the next attempt repeats the part after the checkpoint before.
    """
    job_id, worker_id, checkpoint_id = _arguments(job_id, worker_id, token, checkpoint_id)
    parent_id = str(UUID(parent_id)) if parent_id is not None else None
    bundle = Path(bundle)
    # Before anything of it is copied into the store.
    bundle_manifest, bundle_result = validate_llm_bundle(bundle)
    if bundle_result.status != "completed":
        raise ValueError("Completed LLM result required")
    latest = session.get(LatestCheckpoint, job_id, populate_existing=True)
    if latest is None or latest.checkpoint_id != checkpoint_id:
        job = session.get(Job, job_id)
        if job is None:
            raise ValueError("Unknown job")
        if Manifest.model_validate(job.specification) != bundle_manifest:
            raise ValueError("LLM result does not match the job manifest")
        final_step = job.specification["training_config"]["steps"]
        publish(session, job_id=job_id, worker_id=worker_id, token=token, checkpoint_id=checkpoint_id, parent_id=parent_id,
                source=bundle / "checkpoints" / f"step-{final_step:06d}", store=store, with_result=True)
        # The database's own check of the checkpoint wants a running job. It runs here, under the locks of this transaction,
        # because the job ends below. The check of the result repeats lease and token at commit.
        session.execute(text("SET CONSTRAINTS checkpoint_commit_lease_guard IMMEDIATE"))
        session.execute(text("SET CONSTRAINTS checkpoint_commit_lease_guard DEFERRED"))
    # An agent from before this function published the checkpoint first and names no parent here. If the control plane was replaced
    # in between, its result is still welcome: lease, token and every byte of the checkpoint are compared below.
    elif parent_id is not None and session.get(ManagedCheckpoint, checkpoint_id).parent_id != parent_id:
        raise ValueError("Conflicting checkpoint publication")
    return publish_final_llm_result(session, job_id=job_id, worker_id=worker_id, token=token,
                                    checkpoint_id=checkpoint_id, bundle=bundle)


def publish_final_llm_result(session: Session, *, job_id: str, worker_id: str, token: int,
                             checkpoint_id: str, bundle: Path):
    """Validate a completed LLM bundle and atomically publish its result metadata."""
    job_id, worker_id, checkpoint_id = _arguments(job_id, worker_id, token, checkpoint_id)
    bundle = Path(bundle)
    bundle_manifest, result = validate_llm_bundle(bundle)
    config, _ = validate_llm_manifest(bundle_manifest)
    if result.status != "completed":
        raise ValueError("Completed LLM result required")
    selection = strict_json(read_json_bytes(bundle, "selection.json").decode())
    if digest(selection) != bundle_manifest.dataset_fingerprint:
        raise ValueError("LLM selection mismatch")
    validate_evaluation(result.baseline, selection, config)
    validate_evaluation(result.evaluation, selection, config)
    job, manifest = _job(session, job_id)
    if manifest != bundle_manifest:
        raise ValueError("LLM result does not match the job manifest")
    if manifest.resources is not None:
        from .managed_workloads import classify, reserved_runtime
        if classify(manifest, runtime_name=reserved_runtime(manifest)) != "llm-fixture":
            raise ValueError("Resource-backed results require a managed LLM fixture")
        if manifest.resources.gpu_count:
            from .gpu_pools import require_device
            require_device(session, job_id, token, result.hardware)
    existing, attempt, checkpoint = _authority(
        session, job, worker_id, token, checkpoint_id, config.steps,
        require_physical_cpu=manifest.resources is not None,
    )
    prefix = f"checkpoints/step-{checkpoint.step:06d}/"
    records = sorted(
        ({"path": item.path[len(prefix):], "sha256": item.sha256, "size": item.size}
         for item in result.artifacts if item.path.startswith(prefix)),
        key=lambda item: item["path"],
    )
    if records != checkpoint.artifact_manifest:
        raise ValueError("LLM result final checkpoint does not match the authoritative snapshot")
    metadata = {
        "schema_version": "2", "job_id": job_id, "attempt_id": attempt.id,
        "worker_id": worker_id, "fencing_token": token,
        "manifest_sha256": digest(manifest.model_dump(mode="json")),
        "manifest": manifest.model_dump(mode="json"),
        "checkpoint_id": checkpoint.id, "checkpoint_step": checkpoint.step,
        "checkpoint_metadata_sha256": checkpoint.metadata_sha256,
        "selection": selection, "result": result.model_dump(mode="json"),
    }
    return _finish(session, job, attempt, checkpoint, existing, metadata, "llm")

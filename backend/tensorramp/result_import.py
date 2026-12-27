"""Local directory import; validate hashes without loading serialized tensors."""
from pathlib import Path
from uuid import uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from tensorramp_ml.artifacts import validate_bundle
from tensorramp_ml.spec import digest
from tensorramp_ml.llm_artifacts import validate_llm_bundle
from tensorramp_ml.artifacts import file_bytes
from tensorramp.domain import Manifest

from . import oplog
from .models import Artifact, ExperimentResult, Job


def import_result(session: Session, job_id: str, directory: Path, *, defer_tracking=False):
    candidate = Manifest.model_validate_json(file_bytes(directory, "manifest.json"))
    if candidate.training_method in ("lora", "qlora"):
        manifest, result = validate_llm_bundle(directory)
    else:
        manifest, result = validate_bundle(directory)
    metadata = result.model_dump(mode="json")
    result_hash = digest(metadata)
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
    if job is None:
        raise ValueError("Unknown job")
    if job.lease_token != 0:
        raise ValueError("Manual result imports are not permitted for execution-managed jobs")
    if job.specification != manifest.model_dump(mode="json"):
        raise ValueError("Result does not match the registered job manifest")
    result_id = str(result.experiment_id)
    statement = insert(ExperimentResult).values(
        id=result_id, job_id=job_id, result_sha256=result_hash, result_metadata=metadata
    ).on_conflict_do_nothing(index_elements=["id"]).returning(ExperimentResult.id)
    created = session.scalar(statement)
    if created is None:
        existing = session.get(ExperimentResult, result_id)
        if existing.job_id != job_id or existing.result_sha256 != result_hash:
            raise ValueError("Conflicting experiment identifier")
        return result_id
    for artifact in result.artifacts:
        session.add(Artifact(
            id=str(uuid5(result.experiment_id, artifact.path)), job_id=job_id,
            uri=(directory.resolve() / artifact.path).as_uri(), sha256=artifact.sha256,
        ))
    # Caller owns the transaction, including every artifact row.
    session.flush()
    oplog.stage(session, "result_registered", job_id=job_id, result_id=result_id, result_kind="manual")
    if not defer_tracking:
        registered = session.get(ExperimentResult, result_id)
        from .tracking import enqueue_result
        enqueue_result(
            session,
            job_id=job_id,
            result_id=result_id,
            result_kind="manual",
            result_metadata=metadata,
            created_at=registered.created_at,
        )
    return result_id

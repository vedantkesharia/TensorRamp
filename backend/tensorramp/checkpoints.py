"""Local, lease-fenced checkpoint snapshots. The caller owns the database transaction."""
import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tensorramp.domain import Manifest
from tensorramp_ml.artifacts import MAX_FILE_BYTES, verify_checkpoint
from tensorramp_ml.llm_artifacts import FILES, MAX_FILE
from tensorramp_ml.llm_contract import validate_checkpoint
from . import oplog
from .models import ExecutionAttempt, Job, LatestCheckpoint, ManagedCheckpoint
from .snapshot_lifecycle import mark_ready, reserve


def _validate_snapshot(path: Path, manifest: Manifest):
    if manifest.training_method == "full":
        metadata, _ = verify_checkpoint(path, manifest)
        names = {"checkpoint.json", "state.pt"}
    else:
        metadata = validate_checkpoint(path, manifest)
        names = FILES | {"checkpoint.json"}
    if {entry.name for entry in path.iterdir()} != names:
        raise ValueError("Unexpected checkpoint files")
    records = []
    for name in sorted(names):
        digest = hashlib.sha256()
        size = 0
        with (path / name).open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                digest.update(chunk)
        records.append({"path": name, "size": size, "sha256": digest.hexdigest()})
    return metadata, records


def _snapshot(source: Path, root: Path, manifest: Manifest, reservation_id=None):
    """Copy into a private control-plane store; never publish files in place."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Checkpoint store must be an existing private directory")
    names = {"checkpoint.json", "state.pt"}
    if manifest.training_method != "full":
        names |= FILES
    limit = MAX_FILE_BYTES if manifest.training_method == "full" else MAX_FILE
    source_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    staging = None
    try:
        if reservation_id is None:
            staging = Path(tempfile.mkdtemp(prefix=".checkpoint-staging-", dir=root))
        else:
            staging = root / (".checkpoint-staging-" + reservation_id)
            staging.mkdir(mode=0o700)
        if set(os.listdir(source_fd)) != names:
            raise ValueError("Unexpected or missing checkpoint files")
        for name in sorted(names):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_fd)
            with os.fdopen(fd, "rb") as incoming, (staging / name).open("xb") as outgoing:
                info = os.fstat(incoming.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
                    raise ValueError("Missing or invalid checkpoint artifact")
                size = 0
                while chunk := incoming.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("Checkpoint artifact exceeds size limit")
                    outgoing.write(chunk)
                outgoing.flush()
                os.fsync(outgoing.fileno())
        metadata, records = _validate_snapshot(staging, manifest)
        directory_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        destination = root / ("checkpoint-" + (reservation_id or str(uuid4())))
        staging.rename(destination)
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return destination.resolve(), metadata, records
    finally:
        os.close(source_fd)
        if staging is not None and staging.exists():
            shutil.rmtree(staging)


class LastCheckpointAlone(ValueError):
    """Final: this checkpoint is never accepted in this form."""


def _refuse_last(metadata, manifest):
    if metadata.step >= manifest.training_config["steps"]:
        raise LastCheckpointAlone("The last checkpoint is accepted only together with its result; the worker agent must be updated")


def publish(session: Session, *, job_id: str, worker_id: str, token: int,
            checkpoint_id: str, parent_id: Optional[str], source: Path, store: Path, with_result=False):
    """Snapshot first, then atomically check the lease and publish metadata.

    The private store must not be writable by workers. Failures or transaction
    rollbacks may leave unreferenced snapshots; they are not authority.
    The last checkpoint of an LLM job is refused, whoever sends it, unless `with_result` promises that the
    caller registers the result in this same transaction: only managed_results.publish_llm_completion does.
    """
    checkpoint_id = str(UUID(checkpoint_id))
    if parent_id is not None:
        parent_id = str(UUID(parent_id))
    if type(token) is not int or token < 1:
        raise ValueError("Invalid fencing token")
    job = session.get(Job, job_id)
    if job is None:
        raise ValueError("Unknown job")
    manifest = Manifest.model_validate(job.specification)
    if manifest.resources is not None:
        from .managed_workloads import classify, reserved_runtime
        if classify(manifest, runtime_name=reserved_runtime(manifest)) != "llm-fixture":
            raise ValueError("Resource-backed checkpoints require a managed LLM fixture")
    alone = manifest.training_method != "full" and not with_result
    if alone:
        _refuse_last(validate_checkpoint(source, manifest), manifest)
    reservation_id = reserve(session, store)
    snapshot, metadata, records = _snapshot(source, store, manifest, reservation_id)
    if alone:
        _refuse_last(metadata, manifest)  # the source belongs to somebody else and may have changed
    mark_ready(session, reservation_id)
    metadata_sha256 = next(item["sha256"] for item in records if item["path"] == "checkpoint.json")

    # Refresh the identity-map instance after waiting for a competing transaction.
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update().execution_options(populate_existing=True))
    now = session.scalar(select(func.clock_timestamp()))
    if (job is None or job.specification != manifest.model_dump(mode="json") or
            job.state != "running" or job.lease_worker_id != worker_id or
            job.lease_token != token or job.lease_expires_at is None or job.lease_expires_at <= now):
        raise ValueError("Current execution lease required")
    attempt = session.scalar(select(ExecutionAttempt).where(
        ExecutionAttempt.job_id == job_id, ExecutionAttempt.fencing_token == token,
        ExecutionAttempt.worker_id == worker_id, ExecutionAttempt.state == "running",
    ).with_for_update())
    if attempt is None:
        raise ValueError("Current execution attempt required")
    from .resources import require_runtime_authority
    require_runtime_authority(session, job_id, worker_id, token,
                              require_physical_cpu=manifest.resources is not None)
    existing = session.get(ManagedCheckpoint, checkpoint_id)
    if existing is not None:
        if (existing.job_id, existing.attempt_id, existing.worker_id, existing.fencing_token,
            existing.parent_id, existing.step, existing.format_version, existing.metadata_sha256,
            existing.artifact_manifest) != (job_id, attempt.id, worker_id, token, parent_id,
                                           metadata.step, metadata.schema_version, metadata_sha256, records):
            raise ValueError("Conflicting checkpoint identifier")
        _verify_record(existing, manifest)
        return existing.id
    latest = session.get(LatestCheckpoint, job_id, populate_existing=True)
    previous = session.get(ManagedCheckpoint, latest.checkpoint_id, populate_existing=True) if latest else None
    if parent_id != (previous.id if previous else None):
        raise ValueError("Checkpoint parent must be the current authoritative checkpoint")
    if previous is not None and metadata.step <= previous.step:
        raise ValueError("Checkpoint step must advance")
    checkpoint = ManagedCheckpoint(
        id=checkpoint_id, job_id=job_id, attempt_id=attempt.id, worker_id=worker_id,
        fencing_token=token, parent_id=parent_id, step=metadata.step,
        format_version=metadata.schema_version, metadata_sha256=metadata_sha256,
        artifact_manifest=records, uri=snapshot.as_uri(),
    )
    session.add(checkpoint)
    session.flush()
    if latest is None:
        session.add(LatestCheckpoint(job_id=job_id, checkpoint_id=checkpoint_id))
    else:
        latest.checkpoint_id = checkpoint_id
    session.flush()
    oplog.stage(session, "checkpoint_published", job_id=job_id, attempt_id=attempt.id, worker_id=worker_id,
                fencing_token=token, checkpoint_id=checkpoint_id, step=metadata.step)
    return checkpoint_id


def _record_path(checkpoint: ManagedCheckpoint):
    uri = urlsplit(checkpoint.uri)
    if uri.scheme != "file" or uri.netloc or uri.query or uri.fragment:
        raise ValueError("Invalid checkpoint URI")
    return Path(unquote(uri.path))


def _verify_record(checkpoint: ManagedCheckpoint, manifest: Manifest):
    path = _record_path(checkpoint)
    metadata, records = _validate_snapshot(path, manifest)
    if (metadata.step != checkpoint.step or metadata.schema_version != checkpoint.format_version or
            records != checkpoint.artifact_manifest or
            next(item["sha256"] for item in records if item["path"] == "checkpoint.json") != checkpoint.metadata_sha256):
        raise ValueError("Published checkpoint integrity mismatch")


def copy_for_recovery(checkpoint: ManagedCheckpoint, manifest: Manifest, destination: Path, store: Path):
    """Copy the authoritative snapshot into a worker's staging directory."""
    source = _record_path(checkpoint)
    if not source.resolve().is_relative_to(store.resolve()):
        raise ValueError("Checkpoint is outside the configured private store")
    snapshot, metadata, records = _snapshot(source, destination, manifest)
    if (metadata.step != checkpoint.step or metadata.schema_version != checkpoint.format_version or
            records != checkpoint.artifact_manifest or
            next(item["sha256"] for item in records if item["path"] == "checkpoint.json") != checkpoint.metadata_sha256):
        raise ValueError("Recovery copy does not match published checkpoint")
    return snapshot


def latest_for_recovery(session: Session, job_id: str):
    """Return the authoritative record only if its snapshot still validates."""
    latest = session.get(LatestCheckpoint, job_id, populate_existing=True)
    if latest is None:
        return None
    checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id, populate_existing=True)
    job = session.get(Job, job_id, populate_existing=True)
    _verify_record(checkpoint, Manifest.model_validate(job.specification))
    return checkpoint

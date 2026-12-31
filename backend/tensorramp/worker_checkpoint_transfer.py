"""Attempt-scoped, bounded checkpoint transfer for loopback worker agents."""
import hashlib
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tensorramp.domain import Manifest
from tensorramp_ml.artifacts import MAX_FILE_BYTES
from tensorramp_ml.llm_artifacts import FILES, MAX_BUNDLE, MAX_FILE

from . import checkpoints, worker_dispatch
from .models import (
    ExecutionAttempt,
    Job,
    LatestCheckpoint,
    ManagedCheckpoint,
    SnapshotStore,
    WorkerAgent,
)

MAX_TRANSFER_BYTES = MAX_BUNDLE
MAX_ARCHIVE_ENTRIES = 4
MAX_RESULT_ENTRIES = 403  # three documents and up to 100 checkpoints
_RESULT_FILE = re.compile(r"(?:manifest|selection|result)\.json|checkpoints/step-[0-9]{6}/"
                          r"(?:checkpoint\.json|state\.pt|adapter_model\.safetensors|adapter_config\.json)")

MAX_TRANSFERS = 8  # at once, of all workers
MAX_AGENT_TRANSFERS = 2
MAX_AGENT_STAGED = 2 * MAX_BUNDLE  # what may wait in staging for one attempt, with the transfer that asks
FREE_BYTES = 1024**3  # what transfers leave free on the disk of the store
COPIES = 3  # the archive, its unpacked files and the snapshot exist at the same moment

STAGED_NAME = re.compile(r"attempt-([0-9a-f-]{36})-fence-[0-9]+-checkpoint-[0-9a-f-]{36}")


class Busy(Exception):
    """No room for this transfer now. The worker asks again until its lease ends."""


class Transfers:
    """Bounds what transfers of checkpoints and results may use at once, in total and for each worker."""

    def __init__(self):
        self._lock, self._active = threading.Lock(), {}

    @contextmanager
    def admitted(self, agent_id, root, size, attempt_id=None):
        size, key = MAX_TRANSFER_BYTES if size is None else size, object()
        waiting = 0
        for path in root.glob(f"attempt-{attempt_id}-*") if attempt_id else ():
            try:
                waiting += sum(item.stat().st_size for item in path.iterdir())
            except FileNotFoundError:
                continue  # published or discarded at this moment
        with self._lock:
            mine = [amount for owner, amount in self._active.values() if owner == agent_id]
            if len(self._active) >= MAX_TRANSFERS or len(mine) >= MAX_AGENT_TRANSFERS:
                raise Busy("transfers")
            if waiting + sum(mine) + size > MAX_AGENT_STAGED:
                raise Busy("worker_storage")
            expected = COPIES * (size + sum(amount for _, amount in self._active.values()))
            if shutil.disk_usage(root).free - expected < FREE_BYTES:
                raise Busy("storage")
            self._active[key] = agent_id, size
        try:
            yield
        finally:
            with self._lock:
                del self._active[key]


def _checkpoint_files(manifest):
    if manifest.training_method == "full":
        return {"checkpoint.json", "state.pt"}, MAX_FILE_BYTES
    return FILES | {"checkpoint.json"}, MAX_FILE


def _stage_name(attempt_id, token, checkpoint_id):
    return f"attempt-{attempt_id}-fence-{token}-checkpoint-{checkpoint_id}"


def staged_path(store, attempt_id, token, checkpoint_id):
    return stage_root(store) / _stage_name(
        str(UUID(str(attempt_id))), token, str(UUID(str(checkpoint_id)))
    )


def _ensure_store(store):
    store = Path(store)
    if store.is_symlink() or not store.is_absolute() or store.resolve() != store or not store.is_dir():
        raise ValueError("Checkpoint store must be an existing canonical directory")
    return store


def stage_root(store):
    store = _ensure_store(store)
    path = store / ".worker-staging"
    if path.is_symlink():
        raise ValueError("Unsafe worker staging directory")
    if not path.exists():
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        directory_fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    if not path.is_dir():
        raise ValueError("Worker staging path is not a directory")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Worker staging directory must be private")
    return path


def _records(path, manifest):
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Checkpoint staging must be a regular directory")
    return checkpoints._validate_snapshot(path, manifest)[1]


def _unpack(archive_path, destination, names_allowed, file_limit, max_entries, *, create_directory=True):
    """Extract only regular files with accepted names; sizes are enforced while writing, not only as declared."""
    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError("Checkpoint archive must be a regular file")
    size = archive_path.stat().st_size
    if not 0 < size <= MAX_TRANSFER_BYTES:
        raise ValueError("Checkpoint archive exceeds transfer limit")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if (not 0 < len(entries) <= max_entries
                    or len(names) != len(set(names)) or not names_allowed(set(names))
                    or sum(entry.file_size for entry in entries) > MAX_BUNDLE):
                raise ValueError("Checkpoint archive contents do not match the manifest")
            for entry in entries:
                mode = entry.external_attr >> 16
                if (entry.is_dir() or entry.flag_bits & 1
                        or stat.S_ISLNK(mode) or (mode and not stat.S_ISREG(mode))
                        or not 0 < entry.file_size <= file_limit):
                    raise ValueError("Unsafe or oversized checkpoint archive entry")
            if create_directory:
                destination.mkdir(mode=0o700)
            elif not destination.is_dir() or any(destination.iterdir()):
                raise ValueError("Checkpoint staging directory is not empty")
            for entry in entries:
                target = destination / entry.filename
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                written = 0
                with archive.open(entry) as source, target.open("xb") as output:
                    while chunk := source.read(min(1024 * 1024, entry.file_size - written + 1)):
                        written += len(chunk)
                        if written > entry.file_size or written > file_limit:
                            raise ValueError("Checkpoint archive expanded beyond its declared size")
                        output.write(chunk)
                    if written != entry.file_size:
                        raise ValueError("Incomplete checkpoint archive entry")
                    output.flush()
                    os.fsync(output.fileno())
                target.chmod(0o400)
    except zipfile.BadZipFile as error:
        raise ValueError("Invalid checkpoint ZIP") from error


def _extract_archive(archive_path, destination, manifest, *, create_directory=True):
    expected, file_limit = _checkpoint_files(manifest)
    _unpack(archive_path, destination, expected.__eq__, file_limit, MAX_ARCHIVE_ENTRIES,
            create_directory=create_directory)
    if set(item.name for item in destination.iterdir()) != expected:
        raise ValueError("Checkpoint archive is incomplete")
    _records(destination, manifest)
    destination.chmod(0o500)
    directory_fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def extract_result(archive_path, destination):
    """Unpack a completed LLM result. Its content is validated by managed_results, without loading any state."""
    _unpack(archive_path, destination, lambda names: all(_RESULT_FILE.fullmatch(name) for name in names), MAX_FILE,
            MAX_RESULT_ENTRIES)


def pack(files, output):
    """Write (name, open binary file) pairs into an uncompressed archive."""
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED) as archive:
        for name, source in files:
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (stat.S_IFREG | 0o600) << 16
            with archive.open(entry, "w", force_zip64=True) as target:
                shutil.copyfileobj(source, target, 1024 * 1024)


def stage_archive(archive_path, store, attempt_id, token, checkpoint_id, manifest):
    """Durably stage a validated archive; a repeated upload must have identical files."""
    root = stage_root(store)
    attempt_id = str(UUID(str(attempt_id)))
    checkpoint_id = str(UUID(str(checkpoint_id)))
    if type(token) is not int or token < 1:
        raise ValueError("Invalid fencing token")
    destination = root / _stage_name(attempt_id, token, checkpoint_id)
    with tempfile.TemporaryDirectory(prefix=".worker-upload-", dir=root) as temporary:
        unpacked = Path(temporary)
        _extract_archive(
            Path(archive_path), unpacked, manifest, create_directory=False
        )
        incoming = _records(unpacked, manifest)
        if destination.is_symlink():
            raise ValueError("Unsafe staged checkpoint path")
        if destination.exists():
            if _records(destination, manifest) != incoming:
                raise ValueError("Conflicting staged checkpoint content")
            return destination
        try:
            unpacked.rename(destination)
        except OSError:
            if not destination.exists():
                raise
            if (destination.is_symlink()
                    or _records(destination, manifest) != incoming):
                raise ValueError("Conflicting concurrent checkpoint upload")
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    return destination


def _authorized_attempt(session, agent_id, dispatch_id, owner_id, epoch,
                        reservation_id, launch_id, attempt_id, token, *, require_runtime=True):
    agent_id, dispatch_id, owner_id, reservation_id, launch_id, attempt_id = (
        str(UUID(value)) for value in
        (agent_id, dispatch_id, owner_id, reservation_id, launch_id, attempt_id)
    )
    if type(epoch) is not int or epoch < 1 or type(token) is not int or token < 1:
        raise PermissionError("Dispatch unavailable")
    worker_id = worker_dispatch.inventory_id(session, agent_id)
    locked = worker_dispatch._lock_dispatch(session, dispatch_id, worker_id) if worker_id else None
    if locked is None:
        raise PermissionError("Dispatch unavailable")
    job, _, dispatch, reservation = locked
    now = session.scalar(select(func.clock_timestamp()))
    attempt = session.scalar(select(ExecutionAttempt).where(
        ExecutionAttempt.id == attempt_id,
        ExecutionAttempt.job_id == dispatch.job_id,
    ).with_for_update().execution_options(populate_existing=True))
    if (dispatch.state != "acknowledged" or dispatch.agent_id != agent_id
            or dispatch.owner_id != owner_id or dispatch.epoch != epoch
            or dispatch.reservation_id != reservation_id or dispatch.launch_id != launch_id
            or dispatch.worker_id != worker_id or dispatch.attempt_id != attempt_id
            or dispatch.fencing_token != token or job.state != "running"
            or job.lease_worker_id != worker_id or job.lease_token != token
            or job.lease_expires_at is None or job.lease_expires_at <= now
            or reservation.state != "claimed" or reservation.job_id != job.id
            or reservation.worker_id != worker_id or reservation.launch_id != launch_id
            or reservation.attempt_id != attempt_id or reservation.fencing_token != token
            or (reservation.device_id is not None and reservation.runtime_state is None) or attempt is None
            or attempt.worker_id != worker_id or attempt.fencing_token != token
            or attempt.state != "running"):
        raise PermissionError("Dispatch unavailable")
    if require_runtime:
        from .resources import require_runtime_authority
        require_runtime_authority(session, job.id, worker_id, token,
                                  require_physical_cpu=job.specification.get("resources") is not None)
    return job, attempt, reservation


def _store_is_registered(session, store):
    store = _ensure_store(store)
    record = session.scalar(select(SnapshotStore).where(SnapshotStore.root == str(store)))
    if record is None:
        raise ValueError("Checkpoint store must be explicitly registered")
    info = store.stat()
    if (record.device, record.inode) != (info.st_dev, info.st_ino):
        raise ValueError("Checkpoint store identity changed")
    return store


def validate_request(session, agent, store, *, dispatch_id, owner_id, epoch,
                     reservation_id, launch_id, attempt_id, token, require_runtime=True):
    """Authorize this agent against the current dispatch and filesystem authority."""
    if not isinstance(agent, WorkerAgent):
        raise PermissionError("Worker unavailable")
    _store_is_registered(session, store)
    job, attempt, _ = _authorized_attempt(
        session, agent.id, dispatch_id, owner_id, epoch, reservation_id,
        launch_id, attempt_id, token, require_runtime=require_runtime,
    )
    return Manifest.model_validate(job.specification), attempt.id


def _existing_checkpoint(session, agent, store, *, dispatch_id, owner_id, epoch,
                         reservation_id, launch_id, attempt_id, token,
                         checkpoint_id, parent_id, source):
    manifest, _ = validate_request(
        session, agent, store, dispatch_id=dispatch_id, owner_id=owner_id,
        epoch=epoch, reservation_id=reservation_id, launch_id=launch_id,
        attempt_id=attempt_id, token=token,
    )
    checkpoint_id = str(UUID(checkpoint_id))
    parent_id = str(UUID(parent_id)) if parent_id is not None else None
    metadata, records = checkpoints._validate_snapshot(source, manifest)
    existing = session.scalar(select(ManagedCheckpoint).where(
        ManagedCheckpoint.id == checkpoint_id
    ).with_for_update())
    if existing is None:
        return None
    job, attempt, _ = _authorized_attempt(
        session, agent.id, dispatch_id, owner_id, epoch, reservation_id,
        launch_id, attempt_id, token,
    )
    expected_metadata_sha256 = next(item["sha256"] for item in records
                                    if item["path"] == "checkpoint.json")
    if (existing.job_id != job.id or existing.attempt_id != attempt.id
            or existing.worker_id != attempt.worker_id or existing.fencing_token != token
            or existing.parent_id != parent_id or existing.step != metadata.step
            or existing.format_version != metadata.schema_version
            or existing.metadata_sha256 != expected_metadata_sha256
            or existing.artifact_manifest != records):
        raise ValueError("Conflicting checkpoint publication")
    checkpoints._verify_record(existing, manifest)
    return existing


def publish_staged(session, agent, store, *, dispatch_id, owner_id, epoch,
                   reservation_id, launch_id, attempt_id, token, checkpoint_id,
                   parent_id, source):
    """Publish a staged checkpoint through the existing authoritative pointer."""
    existing = _existing_checkpoint(
        session, agent, store, dispatch_id=dispatch_id, owner_id=owner_id,
        epoch=epoch, reservation_id=reservation_id, launch_id=launch_id,
        attempt_id=attempt_id, token=token, checkpoint_id=checkpoint_id,
        parent_id=parent_id, source=source,
    )
    if existing is not None:
        return existing.id, existing.step, existing.parent_id
    manifest, _ = validate_request(
        session, agent, store, dispatch_id=dispatch_id, owner_id=owner_id,
        epoch=epoch, reservation_id=reservation_id, launch_id=launch_id,
        attempt_id=attempt_id, token=token,
    )
    job, attempt, _ = _authorized_attempt(
        session, agent.id, dispatch_id, owner_id, epoch, reservation_id,
        launch_id, attempt_id, token,
    )
    checkpoint_id = str(UUID(checkpoint_id))
    parent_id = str(UUID(parent_id)) if parent_id is not None else None
    published_id = checkpoints.publish(
        session, job_id=job.id, worker_id=attempt.worker_id,
        token=token, checkpoint_id=checkpoint_id, parent_id=parent_id,
        source=source, store=store,
    )
    checkpoint = session.get(ManagedCheckpoint, published_id)
    return checkpoint.id, checkpoint.step, checkpoint.parent_id


def existing_publication(session, agent, store, *, dispatch_id, owner_id, epoch,
                         reservation_id, launch_id, attempt_id, token,
                         checkpoint_id, parent_id):
    """Resolve an idempotent retry after commit but before the worker got its response."""
    manifest, _ = validate_request(
        session, agent, store, dispatch_id=dispatch_id, owner_id=owner_id,
        epoch=epoch, reservation_id=reservation_id, launch_id=launch_id,
        attempt_id=attempt_id, token=token,
    )
    checkpoint_id = str(UUID(checkpoint_id))
    parent_id = str(UUID(parent_id)) if parent_id is not None else None
    existing = session.scalar(select(ManagedCheckpoint).where(
        ManagedCheckpoint.id == checkpoint_id
    ).with_for_update())
    if existing is None:
        raise FileNotFoundError("No complete staged checkpoint is available")
    job, attempt, _ = _authorized_attempt(
        session, agent.id, dispatch_id, owner_id, epoch, reservation_id,
        launch_id, attempt_id, token,
    )
    if (existing.job_id != job.id or existing.attempt_id != attempt.id
            or existing.worker_id != attempt.worker_id or existing.fencing_token != token
            or existing.parent_id != parent_id):
        raise ValueError("Conflicting checkpoint publication")
    checkpoints._verify_record(existing, manifest)
    return existing


def retrieve_latest(session, agent, store, *, dispatch_id, owner_id, epoch,
                    reservation_id, launch_id, attempt_id, token, checkpoint_id):
    """The record of the latest checkpoint for the worker that may read it. Reads no file: this runs under the locks that renewals need.

    export_checkpoint compares the files with this record. A resuming worker reads its checkpoint before its container exists,
    so a live lease is enough for reading.
    """
    job, _, _ = _authorized_attempt(
        session, agent.id, dispatch_id, owner_id, epoch, reservation_id,
        launch_id, attempt_id, token, require_runtime=False,
    )
    latest = session.get(LatestCheckpoint, job.id, populate_existing=True)
    if latest is None or latest.checkpoint_id != str(UUID(checkpoint_id)):
        raise PermissionError("Checkpoint unavailable")
    checkpoint = session.get(ManagedCheckpoint, latest.checkpoint_id, populate_existing=True)
    if checkpoint is None or checkpoint.job_id != job.id or checkpoint.fencing_token > token:
        raise PermissionError("Checkpoint unavailable")
    snapshot_path = checkpoints._record_path(checkpoint)
    if not snapshot_path.resolve().is_relative_to(_ensure_store(store).resolve()):
        raise PermissionError("Checkpoint unavailable")
    return checkpoint


def export_checkpoint(checkpoint, manifest, output):
    """Compare every file with the published record, then create a bounded ZIP of exactly these. Slow: needs a place, holds no lock."""
    path = checkpoints._record_path(checkpoint)
    checkpoints._verify_record(checkpoint, manifest)
    if output.exists():
        raise FileExistsError(output)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED) as archive:
        for item in checkpoint.artifact_manifest:
            archive.write(path / item["path"], item["path"])
    if output.stat().st_size > MAX_TRANSFER_BYTES:
        output.unlink()
        raise ValueError("Checkpoint download exceeds transfer limit")
    digest = hashlib.sha256()
    with output.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def remove_staged(path):
    """Remove only a private, validated flat checkpoint directory."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Unsafe staged checkpoint path")
    if not path.exists():
        return
    if not path.is_dir():
        raise ValueError("Unsafe staged checkpoint path")
    for item in path.iterdir():
        if item.is_symlink() or not item.is_file():
            raise ValueError("Unexpected staged checkpoint entry")
    path.chmod(0o700)
    for item in path.iterdir():
        item.chmod(0o600)
        item.unlink()
    path.rmdir()


def discard_staged(path):
    """Remove a staged copy that is no longer needed. The sweep below may do the same at the same moment."""
    try:
        remove_staged(path)
    except FileNotFoundError:
        pass


def remove_work(path):
    """Remove a temporary folder of this module, also when its unpacked folders are read-only."""
    for folder, _, _ in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


def sweep_staging(engine, store, *, stale_seconds=3600):
    """Remove what a crashed control plane left in staging. Copies of running attempts stay: their worker may retry."""
    removed = 0
    for path in list(stage_root(store).iterdir()):
        match = STAGED_NAME.fullmatch(path.name)
        try:
            if match:
                with Session(engine) as session:
                    attempt = session.get(ExecutionAttempt, match.group(1))
                if attempt is not None and attempt.state != "running":
                    discard_staged(path)
                    removed += 1
            elif time.time() - path.lstat().st_mtime > stale_seconds:
                if path.name.startswith(".upload-") and path.is_file() and not path.is_symlink():
                    path.unlink()
                    removed += 1
                elif (path.name.startswith((".worker-upload-", ".result-", ".checkpoint-download-"))
                      and path.is_dir() and not path.is_symlink()):
                    remove_work(path)
                    removed += 1
        except FileNotFoundError:
            continue
    return removed

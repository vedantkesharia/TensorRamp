"""PostgreSQL-coordinated lifecycle for explicitly enrolled local snapshot stores."""
import os
import stat
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from .models import (Artifact, ManagedCheckpoint, SnapshotCleanupEvent, SnapshotCleanupRun,
                     SnapshotReservation, SnapshotStore)

_WORKSPACE = Path(__file__).resolve().parents[2]
_PROTECTED = (_WORKSPACE / "output_phase3", _WORKSPACE / "artifacts" / "phase3-kaggle-verified")
_FILES = {"checkpoint.json", "state.pt", "adapter_model.safetensors", "adapter_config.json"}
_REGISTRY_LOCK = "tensorramp.snapshot-store-registry.v1"


def _root(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path.resolve(strict=True) != path:
        raise ValueError("Snapshot root must be an absolute, canonical path without symlinks")
    if not path.is_dir() or any(path == p or path in p.parents or p in path.parents for p in _PROTECTED):
        raise ValueError("Invalid or protected snapshot root")
    return path


def _lock(session, root, *, exclusive=False, wait=True):
    name = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    if not wait:
        name = "pg_try_advisory_xact_lock" if exclusive else "pg_try_advisory_xact_lock_shared"
    return session.scalar(text(f"SELECT {name}(hashtextextended(:root, 0))"), {"root": str(root)})


def _check_store(store, root):
    info = root.stat()
    if (store.root, store.device, store.inode) != (str(root), info.st_dev, info.st_ino):
        raise ValueError("Snapshot root identity changed")


def _registry_lock(session, exclusive):
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    session.execute(text(f"SELECT {function}(hashtextextended(:name, 0))"), {"name": _REGISTRY_LOCK})


def _reject_overlaps(session, root):
    for existing in session.scalars(select(SnapshotStore.root)):
        other = Path(existing)
        if other != root and (other in root.parents or root in other.parents):
            raise ValueError("Snapshot stores must not overlap")


def register_store(engine, root):
    """Explicitly enroll a root; pre-existing files remain untracked and undeletable."""
    root = _root(root)
    with Session(engine) as session, session.begin():
        _registry_lock(session, exclusive=True)
        _lock(session, root, exclusive=True)
        _reject_overlaps(session, root)
        store = session.scalar(select(SnapshotStore).where(SnapshotStore.root == str(root)))
        if store:
            _check_store(store, root)
            return store.id
        info = root.stat()
        store = SnapshotStore(id=str(uuid4()), root=str(root), device=info.st_dev, inode=info.st_ino)
        session.add(store)
        return store.id


def reserve(session, root):
    """Keep the caller's root lock until commit; persist reservation independently."""
    root = _root(root)
    _registry_lock(session, exclusive=False)
    _lock(session, root)
    engine = session.get_bind()
    if hasattr(engine, "engine"):
        engine = engine.engine
    with Session(engine) as separate, separate.begin():
        _reject_overlaps(separate, root)
        store = separate.scalar(select(SnapshotStore).where(SnapshotStore.root == str(root)))
        if store is None:
            return None
        _check_store(store, root)
        reservation_id = str(uuid4())
        separate.add(SnapshotReservation(
            id=reservation_id, store_id=store.id,
            uri=(root / ("checkpoint-" + reservation_id)).as_uri(), state="staging",
        ))
    return reservation_id


def mark_ready(session, reservation_id):
    if reservation_id is None:
        return
    engine = session.get_bind()
    if hasattr(engine, "engine"):
        engine = engine.engine
    with Session(engine) as separate, separate.begin():
        record = separate.get(SnapshotReservation, reservation_id, with_for_update=True)
        if record is None or record.state != "staging":
            raise RuntimeError("Snapshot reservation is not staging")
        record.state = "ready"
        record.updated_at = func.clock_timestamp()


def _referenced(session, uri):
    prefix = uri + "/"
    return bool(session.scalar(select(func.count()).select_from(ManagedCheckpoint).where(
        ManagedCheckpoint.uri == uri
    )) or session.scalar(select(func.count()).select_from(Artifact).where(or_(
        Artifact.uri == uri, func.left(Artifact.uri, len(prefix)) == prefix
    ))))


def _remove_snapshot(root_fd, name):
    """Remove only flat regular files under a reserved name, without following links."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
    except FileNotFoundError:
        return 0
    try:
        names = os.listdir(fd)
        if not set(names) <= _FILES:
            raise ValueError("Unexpected snapshot entry")
        total = 0
        for item in names:
            info = os.stat(item, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unsafe snapshot entry")
            total += info.st_size
        for item in names:
            os.unlink(item, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=root_fd)
    os.fsync(root_fd)
    return total


def collect(engine, root, *, dry_run=True, grace_seconds=86400, batch_size=100):
    """Collect reserved orphans only; no database/filesystem atomicity is assumed."""
    if type(dry_run) is not bool or type(grace_seconds) is not int or grace_seconds < 60:
        raise ValueError("Dry run must be boolean and grace period at least 60 seconds")
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Invalid cleanup batch size")
    started = perf_counter()
    root = _root(root)
    report = {"run_id": str(uuid4()), "root": str(root), "dry_run": dry_run, "busy": False,
              "grace_seconds": grace_seconds, "batch_size": batch_size, "items": [], "bytes_reclaimed": 0}
    with engine.connect().execution_options(isolation_level="READ COMMITTED") as connection:
        acquired = connection.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:root, 0))"), {"root": str(root)}
        )
        connection.commit()
        if not acquired:
            report["busy"] = True
            report["duration_seconds"] = perf_counter() - started
            return report
        try:
            with Session(bind=connection) as session:
                with session.begin():
                    store = session.scalar(select(SnapshotStore).where(SnapshotStore.root == str(root)))
                    if store is None:
                        raise ValueError("Snapshot root is not explicitly registered")
                    _check_store(store, root)
                    store_id, device, inode = store.id, store.device, store.inode
                    session.add(SnapshotCleanupRun(
                        id=report["run_id"], store_id=store_id, dry_run=dry_run,
                        grace_seconds=grace_seconds, batch_size=batch_size,
                    ))
                    rows = session.scalars(select(SnapshotReservation).where(
                        SnapshotReservation.store_id == store_id,
                        SnapshotReservation.state.in_(("staging", "ready", "deleting", "failed")),
                        SnapshotReservation.created_at <= func.clock_timestamp() - text("(:seconds * interval '1 second')"),
                        ~select(ManagedCheckpoint.id).where(ManagedCheckpoint.uri == SnapshotReservation.uri).exists(),
                        ~select(Artifact.id).where(or_(
                            Artifact.uri == SnapshotReservation.uri,
                            func.left(Artifact.uri, func.length(SnapshotReservation.uri) + 1)
                            == SnapshotReservation.uri + "/",
                        )).exists(),
                    ).order_by(SnapshotReservation.created_at, SnapshotReservation.id).limit(batch_size)
                        .with_for_update(), {"seconds": grace_seconds}).all()
                    ids = []
                    for row in rows:
                        try:
                            valid_id = str(UUID(row.id)) == row.id
                        except ValueError:
                            valid_id = False
                        if not valid_id or row.uri != (root / ("checkpoint-" + row.id)).as_uri():
                            raise ValueError("Invalid snapshot reservation path")
                        if _referenced(session, row.uri):
                            continue
                        ids.append(row.id)
                        report["items"].append({"id": row.id, "status": "eligible"})
                        session.add(SnapshotCleanupEvent(
                            id=str(uuid4()), run_id=report["run_id"], reservation_id=row.id,
                            action="eligible" if dry_run else "deleting",
                        ))
                        if not dry_run:
                            row.state = "deleting"
                            row.updated_at = func.clock_timestamp()
                if not dry_run:
                    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        info = os.fstat(root_fd)
                        if (info.st_dev, info.st_ino) != (device, inode):
                            raise ValueError("Snapshot root identity changed")
                        for item, reservation_id in zip(report["items"], ids):
                            try:
                                reclaimed = _remove_snapshot(root_fd, ".checkpoint-staging-" + reservation_id)
                                reclaimed += _remove_snapshot(root_fd, "checkpoint-" + reservation_id)
                            except (OSError, ValueError) as error:
                                status = "failed"
                                error_message = f"{type(error).__name__}: {error}"[:256]
                                item.update(status=status, error=error_message)
                            else:
                                status = "deleted"
                                error_message = None
                                report["bytes_reclaimed"] += reclaimed
                                item.update(status=status, bytes_reclaimed=reclaimed)
                            with session.begin():
                                row = session.get(SnapshotReservation, reservation_id, with_for_update=True)
                                if row is None or row.state != "deleting":
                                    raise RuntimeError("Snapshot deletion reservation changed")
                                row.state = status
                                row.last_error = error_message
                                if status == "deleted":
                                    row.bytes_reclaimed += reclaimed
                                row.updated_at = func.clock_timestamp()
                                session.add(SnapshotCleanupEvent(
                                    id=str(uuid4()), run_id=report["run_id"], reservation_id=row.id,
                                    action=status, bytes_reclaimed=reclaimed if status == "deleted" else 0,
                                    error=error_message,
                                ))
                    finally:
                        os.close(root_fd)
                with session.begin():
                    run = session.get(SnapshotCleanupRun, report["run_id"])
                    run.completed_at = func.clock_timestamp()
        finally:
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(hashtextextended(:root, 0))"), {"root": str(root)})
            connection.commit()
    report["duration_seconds"] = perf_counter() - started
    return report

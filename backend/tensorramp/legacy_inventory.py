"""Read-only, conservative inventory of an explicitly selected local snapshot root."""
import os
import stat
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Artifact, LatestCheckpoint, ManagedCheckpoint, ManagedResult, SnapshotReservation, SnapshotStore
from .snapshot_lifecycle import _check_store, _lock, _root


def inventory(engine, root, *, max_entries=10000):
    if type(max_entries) is not int or not 1 <= max_entries <= 10000:
        raise ValueError("Invalid inventory limit")
    root = Path(root)
    if not root.is_absolute() or ".." in root.parts or not root.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("Inventory root must be within the workspace")
    root = _root(root)
    prefix = root.as_uri() + "/"
    with Session(engine) as session, session.begin():
        if not _lock(session, root, exclusive=True, wait=False):
            raise RuntimeError("Snapshot root is busy")
        store = session.scalar(select(SnapshotStore).where(SnapshotStore.root == str(root)))
        if store is not None:
            _check_store(store, root)
        checkpoints = session.execute(select(
            ManagedCheckpoint.id, ManagedCheckpoint.uri, LatestCheckpoint.checkpoint_id,
            ManagedResult.id,
        ).outerjoin(LatestCheckpoint, LatestCheckpoint.checkpoint_id == ManagedCheckpoint.id)
            .outerjoin(ManagedResult, ManagedResult.checkpoint_id == ManagedCheckpoint.id)
            .where(func.left(ManagedCheckpoint.uri, len(prefix)) == prefix)).all()
        artifacts = list(session.scalars(select(Artifact.uri).where(
            func.left(Artifact.uri, len(prefix)) == prefix)))
        reservations = session.scalars(select(SnapshotReservation).join(
            SnapshotStore, SnapshotReservation.store_id == SnapshotStore.id).where(
            SnapshotStore.root == str(root))).all()
        by_uri = {}
        for checkpoint_id, uri, latest_id, result_id in checkpoints:
            by_uri.setdefault(uri, []).append({"checkpoint_id": checkpoint_id,
                                               "authoritative": latest_id is not None,
                                               "managed_result": result_id is not None})
        reserved = {row.uri: row.state for row in reservations}
        staging = {".checkpoint-staging-" + row.id: row.state for row in reservations}
        artifact_roots = {prefix + uri[len(prefix):].split("/", 1)[0] for uri in artifacts}
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(root_fd)
            if store is not None and (info.st_dev, info.st_ino) != (store.device, store.inode):
                raise ValueError("Snapshot root identity changed")
            names = []
            with os.scandir(root_fd) as directory:
                for entry in directory:
                    if len(names) >= max_entries:
                        raise ValueError("Inventory exceeds entry limit")
                    names.append(entry.name)
            names.sort()
            entries = []
            seen = set()
            for name in names:
                entry_uri = (root / name).as_uri()
                seen.add(entry_uri)
                item_info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                refs = by_uri.get(entry_uri, [])
                artifact_reference = entry_uri in artifact_roots
                unsafe = not stat.S_ISDIR(item_info.st_mode)
                if unsafe:
                    classification = "unsafe_or_unknown"
                elif refs or artifact_reference:
                    classification = "referenced"
                elif entry_uri in reserved or name in staging:
                    classification = "reserved_unreferenced"
                elif name.startswith("checkpoint-"):
                    try:
                        canonical = str(UUID(name[len("checkpoint-"):])) == name[len("checkpoint-"):]
                    except ValueError:
                        canonical = False
                    classification = "untracked_candidate" if canonical else "unknown"
                else:
                    classification = "unknown"
                entries.append({"name": name, "classification": classification,
                                "checkpoint_references": refs, "artifact_reference": artifact_reference,
                                "reservation_state": reserved.get(entry_uri, staging.get(name)),
                                "eligible_for_cleanup": False})
            missing = [{"uri": uri, "checkpoint_references": refs} for uri, refs in by_uri.items() if uri not in seen]
        finally:
            os.close(root_fd)
        return {"inventory_id": str(uuid4()), "root": str(root), "device": info.st_dev, "inode": info.st_ino,
                "registered": store is not None, "database_time": session.scalar(select(func.clock_timestamp())).isoformat(),
                "entries": entries, "missing_checkpoint_references": missing}

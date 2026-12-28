"""Requires an explicitly supplied, migrated, dedicated tensorramp_test database.

No tables or databases are dropped. Each test uses fresh random keys.
"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.engine import make_url
from tensorramp.app import create_app
from tensorramp.models import Job, ExperimentSpecification

URL = os.getenv('TENSORRAMP_TEST_DATABASE_URL')
pytestmark = pytest.mark.skipif(not URL, reason='TENSORRAMP_TEST_DATABASE_URL not configured')

@pytest.fixture
def client():
    url = make_url(URL)
    if url.drivername != 'postgresql+psycopg' or url.database != 'tensorramp_test' or url.host not in ('localhost', '127.0.0.1', '::1') or url.query:
        pytest.fail('Refusing test database: use local postgresql+psycopg and database tensorramp_test')
    with TestClient(create_app(URL)) as c:
        yield c

@pytest.fixture
def manifest():
    return {'model_reference': 'test/model', 'model_revision': 'test-revision', 'dataset_reference': 'test/data', 'dataset_fingerprint': 'test-fingerprint', 'training_method': 'lora', 'seed': 42}

def test_api_and_restart(client, manifest):
    key = str(uuid.uuid4())
    assert client.get('/health').status_code == 200
    assert client.get('/ready').status_code == 200
    first = client.post('/jobs', json=manifest, headers={'Idempotency-Key': key})
    assert first.status_code == 201, first.text
    job = first.json()
    assert client.get('/jobs/' + job['id']).json()['id'] == job['id']
    assert any(item['id'] == job['id'] for item in client.get('/jobs').json())
    assert client.get('/jobs/' + job['id'] + '/manifest').json()['schema_version'] == '1'
    assert client.post('/jobs', json={}, headers={'Idempotency-Key': str(uuid.uuid4())}).status_code == 422
    with TestClient(create_app(URL)) as restarted:
        retry = restarted.post('/jobs', json=manifest, headers={'Idempotency-Key': key})
        assert retry.status_code == 200
        assert retry.json()['id'] == job['id']
        conflict = restarted.post('/jobs', json={**manifest, 'seed': 43}, headers={'Idempotency-Key': key})
        assert conflict.status_code == 409

@pytest.mark.parametrize('conflicting', [False, True])
def test_concurrent_submissions(client, manifest, conflicting):
    key = str(uuid.uuid4())
    gate = Barrier(8)
    def submit(i):
        gate.wait(timeout=10)
        payload = {**manifest, 'seed': 43 if conflicting and i % 2 else 42}
        return client.post('/jobs', json=payload, headers={'Idempotency-Key': key})
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(submit, range(8)))
    assert sum(r.status_code == 201 for r in responses) == 1
    assert all(r.status_code in ({200, 201, 409} if conflicting else {200, 201}) for r in responses)
    if conflicting:
        assert sum(r.status_code == 409 for r in responses) == 4
    winner = next(r.json() for r in responses if r.status_code == 201)
    for i, response in enumerate(responses):
        expected_seed = 43 if conflicting and i % 2 else 42
        if response.status_code == 409:
            assert expected_seed != winner['manifest']['seed']
        else:
            assert response.json()['id'] == winner['id']
            assert response.json()['manifest']['seed'] == expected_seed
    engine = create_engine(URL)
    try:
        with engine.connect() as conn:
            job_ids = conn.execute(select(Job.id).where(Job.idempotency_key == key)).scalars().all()
            assert len(job_ids) == 1
            assert conn.scalar(select(func.count()).select_from(ExperimentSpecification).where(ExperimentSpecification.job_id == job_ids[0])) == 1
    finally:
        engine.dispose()


def test_transaction_rollback(client, manifest):
    from sqlalchemy import event

    key = str(uuid.uuid4())

    # Force a real NOT NULL violation during the child INSERT, after the
    # parent job has already been flushed to PostgreSQL.
    def break_child_insert(mapper, connection, target):
        target.job_id = None

    event.listen(ExperimentSpecification, 'before_insert', break_child_insert)
    try:
        failed = client.post('/jobs', json=manifest, headers={'Idempotency-Key': key})
        assert failed.status_code == 500
    finally:
        event.remove(ExperimentSpecification, 'before_insert', break_child_insert)

    engine = create_engine(URL)
    try:
        with engine.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(Job).where(Job.idempotency_key == key)) == 0
    finally:
        engine.dispose()

    retry = client.post('/jobs', json=manifest, headers={'Idempotency-Key': key})
    assert retry.status_code == 201
    with client.app.state.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(ExperimentSpecification).where(ExperimentSpecification.job_id == retry.json()['id'])) == 1


def test_unavailable_database_readiness(client):
    # Same dedicated PostgreSQL container, but a random nonexistent database.
    # No database is created, dropped or modified for this check.
    unavailable = make_url(URL).set(database='tensorramp_missing_' + uuid.uuid4().hex)
    with TestClient(create_app(unavailable)) as unavailable_client:
        assert unavailable_client.get('/health').status_code == 200
        response = unavailable_client.get('/ready')
        assert response.status_code == 503
        assert response.json() == {'detail': 'Database unavailable'}


def test_result_import_is_atomic_and_idempotent(client, tmp_path):
    pytest.importorskip("torch")
    import json
    from sqlalchemy.orm import Session
    from tensorramp.models import Artifact, ExperimentResult
    from tensorramp.result_import import import_result
    from tensorramp_ml.runner import run
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import make_manifest

    specification = make_manifest(TrainingConfig(steps=4))
    response = client.post('/jobs', json=specification.model_dump(mode='json'))
    assert response.status_code == 201
    job_id = response.json()['id']
    bundle = tmp_path / 'result'
    result = run(specification, bundle)
    engine = client.app.state.engine

    for _ in range(2):
        with Session(engine) as session, session.begin():
            assert import_result(session, job_id, bundle) == str(result.experiment_id)
    with Session(engine) as session:
        record = session.get(ExperimentResult, str(result.experiment_id))
        assert record.job_id == job_id
        assert record.result_metadata['final_step'] == 4
        assert session.scalar(select(func.count()).select_from(Artifact).where(Artifact.job_id == job_id)) == len(result.artifacts)

    path = bundle / 'result.json'
    metadata = json.loads(path.read_text())
    metadata['duration_seconds'] += 1
    path.write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match='Conflicting experiment identifier'):
        with Session(engine) as session, session.begin():
            import_result(session, job_id, bundle)
    with Session(engine) as session:
        assert session.get(ExperimentResult, str(result.experiment_id)).result_metadata['duration_seconds'] == result.duration_seconds
        assert session.scalar(select(func.count()).select_from(Artifact).where(Artifact.job_id == job_id)) == len(result.artifacts)


def test_concurrent_claim_and_stale_fencing(client, manifest):
    from sqlalchemy.orm import Session
    from tensorramp.leases import register_worker, claim, finish
    key = str(uuid.uuid4())
    job_id = client.post('/jobs', json=manifest, headers={'Idempotency-Key': key}).json()['id']
    worker_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    with Session(client.app.state.engine) as session, session.begin():
        for worker in worker_ids:
            register_worker(session, worker, 16000, simulated=True)
    gate = Barrier(2)
    def competing(worker):
        gate.wait(timeout=10)
        with Session(client.app.state.engine) as session, session.begin():
            return worker, claim(session, job_id, worker, 60)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(competing, worker_ids))
    assert sorted(token for _, token in outcomes if token is not None) == [1]
    first_worker = next(worker for worker, token in outcomes if token == 1)
    next_worker = next(worker for worker, token in outcomes if token is None)
    with Session(client.app.state.engine) as session, session.begin():
        job = session.get(Job, job_id)
        from sqlalchemy import text
        job.lease_expires_at = session.scalar(select(func.clock_timestamp() - text("interval '1 second'")))
    with Session(client.app.state.engine) as session, session.begin():
        token = claim(session, job_id, next_worker, 60)
        assert token == 2
    with Session(client.app.state.engine) as session, session.begin():
        assert not finish(session, job_id, first_worker, 1)
        assert finish(session, job_id, next_worker, 2)
        assert not finish(session, job_id, next_worker, 2)


@pytest.fixture
def checkpoint_context(client, tmp_path):
    pytest.importorskip("torch")
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, register_worker
    from tensorramp_ml.checkpoint import save_checkpoint
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest

    specification = make_manifest(TrainingConfig(steps=4))
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    workers = [str(uuid.uuid4()), str(uuid.uuid4())]
    engine = client.app.state.engine
    with Session(engine) as session, session.begin():
        for worker in workers:
            register_worker(session, worker, 0, simulated=True)
        assert claim(session, job_id, workers[0], 300) == 1
    trainer = Trainer(specification)
    sources = []
    for _ in range(3):
        trainer.train_step()
        sources.append(save_checkpoint(trainer, tmp_path / "source")[0])
    store = tmp_path / "private-store"
    store.mkdir()
    return engine, job_id, workers, sources, store


def _publish(session, context, checkpoint_id, index=0, worker=0, token=1, parent=None):
    from tensorramp.checkpoints import publish
    _, job_id, workers, sources, store = context
    return publish(session, job_id=job_id, worker_id=workers[worker], token=token,
                   checkpoint_id=checkpoint_id, parent_id=parent, source=sources[index], store=store)


def _expire(session, job_id):
    from sqlalchemy import text
    job = session.get(Job, job_id)
    job.lease_expires_at = session.scalar(select(func.clock_timestamp() - text("interval '1 second'")))
    session.flush()


def _age_snapshots(engine, store):
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from tensorramp.models import SnapshotReservation, SnapshotStore
    with Session(engine) as session, session.begin():
        store_id = session.scalar(select(SnapshotStore.id).where(SnapshotStore.root == str(store)))
        session.execute(
            SnapshotReservation.__table__.update().where(SnapshotReservation.store_id == store_id)
            .values(created_at=func.clock_timestamp() - text("interval '2 hours'"))
        )


def test_snapshot_cleanup_dry_run_rollback_history_and_idempotence(checkpoint_context, monkeypatch):
    import json
    from pathlib import Path
    from time import perf_counter
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp import checkpoints
    from tensorramp.models import ManagedCheckpoint, SnapshotReservation, SnapshotStore
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, job_id, _, _, store = checkpoint_context
    register_store(engine, store)
    staging_seconds = []
    original = checkpoints._snapshot
    def measured(*args, **kwargs):
        started = perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            staging_seconds.append(perf_counter() - started)
    monkeypatch.setattr(checkpoints, "_snapshot", measured)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    publication_start = perf_counter()
    with Session(engine) as session, session.begin():
        _publish(session, checkpoint_context, first)
    publication_seconds = perf_counter() - publication_start
    with Session(engine) as session, session.begin():
        _publish(session, checkpoint_context, second, index=1, parent=first)
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()), index=2, parent=second)
            raise RuntimeError("rollback fixture")
    with Session(engine) as session:
        paths = [Path(unquote(urlsplit(c.uri).path)) for c in session.scalars(
            select(ManagedCheckpoint).where(ManagedCheckpoint.job_id == job_id)).all()]
        reservations = session.scalars(select(SnapshotReservation).where(
            SnapshotReservation.store_id == session.scalar(
                select(SnapshotStore.id).where(SnapshotStore.root == str(store))
            ))).all()
        assert len(reservations) == 3
    orphan = next(p for p in store.iterdir() if p not in paths)
    referenced_bytes = sum(item.stat().st_size for path in paths for item in path.iterdir())
    orphan_bytes_before = sum(item.stat().st_size for item in orphan.iterdir())
    assert collect(engine, store, grace_seconds=60)["items"] == []
    _age_snapshots(engine, store)
    report = collect(engine, store, grace_seconds=60)
    assert len(report["items"]) == 1 and orphan.exists() and all(p.exists() for p in paths)
    dry_run_seconds = report["duration_seconds"]
    report = collect(engine, store, dry_run=False, grace_seconds=60)
    assert report["items"][0]["status"] == "deleted"
    assert report["bytes_reclaimed"] > 0 and not orphan.exists() and all(p.exists() for p in paths)
    print("CLEANUP_SAMPLE " + json.dumps({
        "first_staging_seconds": staging_seconds[0], "first_publication_seconds": publication_seconds,
        "gc_seconds": report["duration_seconds"], "orphan_bytes": report["bytes_reclaimed"],
        "dry_run_seconds": dry_run_seconds, "referenced_bytes": referenced_bytes,
        "orphan_bytes_before": orphan_bytes_before, "orphan_count": len(report["items"]),
    }, sort_keys=True))
    assert collect(engine, store, dry_run=False, grace_seconds=60)["items"] == []


def test_snapshot_cleanup_serializes_publication(checkpoint_context):
    from threading import Event
    from sqlalchemy.orm import Session
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, _, _, _, store = checkpoint_context
    register_store(engine, store)
    staged, release = Event(), Event()
    def publisher():
        with Session(engine) as session, session.begin():
            value = _publish(session, checkpoint_context, str(uuid.uuid4()))
            staged.set()
            assert release.wait(10)
            return value
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(publisher)
        try:
            assert staged.wait(10)
            assert collect(engine, store, dry_run=False, grace_seconds=60)["busy"]
        finally:
            release.set()
        assert future.result(timeout=10)
    assert collect(engine, store, dry_run=False, grace_seconds=60)["items"] == []


def test_snapshot_cleanup_symlink_failure_and_unavailable_database(checkpoint_context, tmp_path):
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, job_id, _, _, store = checkpoint_context
    register_store(engine, store)
    with Session(engine) as session, session.begin():
        checkpoint_id = _publish(session, checkpoint_context, str(uuid.uuid4()))
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()), index=1, parent=checkpoint_id)
            raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    with Session(engine) as session:
        authoritative = Path(unquote(urlsplit(latest_for_recovery(session, job_id).uri).path))
    orphan = next(p for p in store.iterdir() if p != authoritative)
    (orphan / "state.pt").unlink()
    (orphan / "state.pt").symlink_to(tmp_path / "outside")
    result = collect(engine, store, dry_run=False, grace_seconds=60)
    assert result["items"][0]["status"] == "failed"
    assert orphan.exists() and (orphan / "checkpoint.json").exists()
    with Session(engine) as session:
        assert latest_for_recovery(session, job_id).id == checkpoint_id
    with pytest.raises(ValueError):
        collect(engine, store / ".." / store.name, dry_run=False, grace_seconds=60)
    alias = tmp_path / "store-link"
    alias.symlink_to(store, target_is_directory=True)
    with pytest.raises(ValueError):
        collect(engine, alias, dry_run=False, grace_seconds=60)
    nested = store / "nested-store"
    nested.mkdir()
    with pytest.raises(ValueError, match="must not overlap"):
        register_store(engine, nested)
    unavailable = create_engine(make_url(URL).set(database="tensorramp_missing_" + uuid.uuid4().hex))
    try:
        with pytest.raises(OperationalError):
            collect(unavailable, store, dry_run=False, grace_seconds=60)
    finally:
        unavailable.dispose()
    assert orphan.exists()


def test_snapshot_cleanup_bounded_batches_and_audit(checkpoint_context):
    from sqlalchemy.orm import Session
    from tensorramp.models import SnapshotCleanupEvent, SnapshotCleanupRun
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, _, _, _, store = checkpoint_context
    register_store(engine, store)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="rollback fixture"):
            with Session(engine) as session, session.begin():
                _publish(session, checkpoint_context, str(uuid.uuid4()))
                raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    first = collect(engine, store, dry_run=False, grace_seconds=60, batch_size=1)
    assert len(first["items"]) == 1 and len(list(store.iterdir())) == 1
    with Session(engine) as session:
        run = session.get(SnapshotCleanupRun, first["run_id"])
        events = session.scalars(select(SnapshotCleanupEvent).where(
            SnapshotCleanupEvent.run_id == run.id).order_by(SnapshotCleanupEvent.created_at)).all()
        assert run.completed_at is not None
        assert [event.action for event in events] == ["deleting", "deleted"]
        assert events[-1].bytes_reclaimed == first["bytes_reclaimed"] > 0
    assert len(collect(engine, store, dry_run=False, grace_seconds=60, batch_size=1)["items"]) == 1


def test_snapshot_cleanup_rejects_late_references_and_checkpoint_deletion(checkpoint_context):
    from sqlalchemy import delete
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.models import Artifact, ManagedCheckpoint, SnapshotReservation
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, job_id, _, _, store = checkpoint_context
    register_store(engine, store)
    with Session(engine) as session, session.begin():
        checkpoint_id = _publish(session, checkpoint_context, str(uuid.uuid4()))
    with pytest.raises(IntegrityError, match="immutable"):
        with Session(engine) as session, session.begin():
            session.execute(delete(ManagedCheckpoint).where(ManagedCheckpoint.id == checkpoint_id))
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()), index=1, parent=checkpoint_id)
            raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    report = collect(engine, store, dry_run=False, grace_seconds=60)
    reservation_id = report["items"][0]["id"]
    with Session(engine) as session:
        uri = session.get(SnapshotReservation, reservation_id).uri
    with pytest.raises(IntegrityError, match="not available"):
        with Session(engine) as session, session.begin():
            session.add(Artifact(id=str(uuid.uuid4()), job_id=job_id, uri=uri + "/state.pt", sha256="0" * 64))
            session.flush()


def test_snapshot_cleanup_protects_evidence_and_untracked_files(client, tmp_path):
    from pathlib import Path
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine = client.app.state.engine
    workspace = Path(__file__).resolve().parents[1]
    for protected in (workspace / "output_phase3", workspace / "artifacts" / "phase3-kaggle-verified"):
        assert protected.exists()
        with pytest.raises(ValueError, match="protected"):
            register_store(engine, protected)
    store = tmp_path / "store"
    store.mkdir()
    untracked = store / ("checkpoint-" + str(uuid.uuid4()))
    untracked.mkdir()
    (untracked / "state.pt").write_bytes(b"preserve")
    register_store(engine, store)
    assert collect(engine, store, dry_run=False, grace_seconds=60)["items"] == []
    assert (untracked / "state.pt").read_bytes() == b"preserve"
    moved = tmp_path / "store-unavailable"
    store.rename(moved)
    with pytest.raises(OSError):
        collect(engine, store, dry_run=False, grace_seconds=60)
    assert (moved / untracked.name / "state.pt").read_bytes() == b"preserve"


def test_snapshot_cleanup_enrollment_with_old_transaction_snapshot(checkpoint_context):
    from sqlalchemy.orm import Session
    from tensorramp.snapshot_lifecycle import register_store

    engine, job_id, workers, sources, store = checkpoint_context
    nested = store / "nested"
    nested.mkdir()
    context = (engine, job_id, workers, sources, nested)
    repeatable = engine.execution_options(isolation_level="REPEATABLE READ")
    with Session(repeatable) as session, session.begin():
        assert session.get(Job, job_id) is not None
        register_store(engine, store)
        with pytest.raises(ValueError, match="must not overlap"):
            _publish(session, context, str(uuid.uuid4()))
    assert list(nested.iterdir()) == []


def test_legacy_inventory_classifies_without_adoption_or_deletion(checkpoint_context, tmp_path):
    from sqlalchemy.orm import Session
    from tensorramp.legacy_inventory import inventory
    from tensorramp.managed_results import publish_final_result
    from tensorramp.models import Artifact, SnapshotReservation
    from tensorramp.snapshot_lifecycle import _lock
    from tensorramp.domain import Manifest
    from tensorramp_ml.checkpoint import save_checkpoint
    from tensorramp_ml.training import Trainer

    engine, job_id, workers, _, store = checkpoint_context
    with Session(engine) as session, session.begin():
        first = _publish(session, checkpoint_context, str(uuid.uuid4()))
    with Session(engine) as session, session.begin():
        second = _publish(session, checkpoint_context, str(uuid.uuid4()), index=1, parent=first)
    with Session(engine) as session:
        manifest = Manifest.model_validate(session.get(Job, job_id).specification)
    trainer = Trainer(manifest)
    for _ in range(4):
        trainer.train_step()
    final_source, _ = save_checkpoint(trainer, tmp_path / "legacy-final")
    final_context = (engine, job_id, workers, [final_source], store)
    with Session(engine) as session, session.begin():
        final = _publish(session, final_context, str(uuid.uuid4()), parent=second)
    with Session(engine) as session, session.begin():
        publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                             checkpoint_id=final, validation=trainer.evaluate())
    candidate = store / ("checkpoint-" + str(uuid.uuid4()))
    candidate.mkdir()
    (candidate / "state.pt").write_bytes(b"unknown ownership")
    uncertain = store / "unrecognized"
    uncertain.write_bytes(b"preserve")
    link = store / "unsafe-link"
    link.symlink_to(candidate)
    artifact_dir = store / "artifact-dependency"
    artifact_dir.mkdir()
    (artifact_dir / "state.pt").write_bytes(b"referenced")
    with Session(engine) as session, session.begin():
        session.add(Artifact(id=str(uuid.uuid4()), job_id=job_id,
                             uri=(artifact_dir / "state.pt").as_uri(), sha256="0" * 64))
    before = sorted(path.name for path in store.iterdir())
    with pytest.raises(ValueError, match="within the workspace"):
        inventory(engine, "/outside-tensorramp-workspace")
    report = inventory(engine, store)
    assert not report["registered"] and report["missing_checkpoint_references"] == []
    items = {item["name"]: item for item in report["entries"]}
    assert items[candidate.name]["classification"] == "untracked_candidate"
    assert items[uncertain.name]["classification"] == "unsafe_or_unknown"
    assert items[link.name]["classification"] == "unsafe_or_unknown"
    assert items[artifact_dir.name]["classification"] == "referenced"
    refs = [ref for item in items.values() for ref in item["checkpoint_references"]]
    assert {ref["checkpoint_id"] for ref in refs} == {first, second, final}
    assert next(ref for ref in refs if ref["checkpoint_id"] == final)["managed_result"]
    assert next(ref for ref in refs if ref["checkpoint_id"] == final)["authoritative"]
    assert not any(item["eligible_for_cleanup"] for item in items.values())
    assert sorted(path.name for path in store.iterdir()) == before
    with Session(engine) as session, session.begin():
        assert session.scalar(select(func.count()).select_from(SnapshotReservation).where(
            SnapshotReservation.uri.like(store.as_uri() + "/%"))) == 0
        _lock(session, store)
        with pytest.raises(RuntimeError, match="busy"):
            inventory(engine, store)


def test_snapshot_cleanup_killed_publisher(checkpoint_context):
    import os
    import signal
    import subprocess
    import sys
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, job_id, workers, sources, store = checkpoint_context
    register_store(engine, store)
    script = """
import os, sys, time, uuid
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from tensorramp.checkpoints import publish
engine = create_engine(os.environ['TENSORRAMP_TEST_DATABASE_URL'])
with Session(engine) as session, session.begin():
    publish(session, job_id=sys.argv[1], worker_id=sys.argv[2], token=1,
            checkpoint_id=str(uuid.uuid4()), parent_id=None,
            source=Path(sys.argv[3]), store=Path(sys.argv[4]))
    print('ready', flush=True)
    time.sleep(60)
"""
    process = subprocess.Popen([sys.executable, "-c", script, job_id, workers[0], str(sources[0]), str(store)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert process.stdout.readline().strip() == "ready"
        assert collect(engine, store, dry_run=False, grace_seconds=60)["busy"]
        os.kill(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        process.stdout.close()
        process.stderr.close()
    _age_snapshots(engine, store)
    assert collect(engine, store, dry_run=False, grace_seconds=60)["items"][0]["status"] == "deleted"


def test_snapshot_cleanup_concurrent_collectors(checkpoint_context, monkeypatch):
    from threading import Event
    from sqlalchemy.orm import Session
    from tensorramp import snapshot_lifecycle

    engine, _, _, _, store = checkpoint_context
    snapshot_lifecycle.register_store(engine, store)
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()))
            raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    entered, release = Event(), Event()
    original = snapshot_lifecycle._remove_snapshot
    def wait_then_remove(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)
    monkeypatch.setattr(snapshot_lifecycle, "_remove_snapshot", wait_then_remove)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(snapshot_lifecycle.collect, engine, store, dry_run=False, grace_seconds=60)
        try:
            assert entered.wait(10)
            assert snapshot_lifecycle.collect(engine, store, dry_run=False, grace_seconds=60)["busy"]
        finally:
            release.set()
        assert future.result(timeout=10)["items"][0]["status"] == "deleted"


def test_snapshot_cleanup_concurrent_artifact_reference(checkpoint_context):
    from threading import Event
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from tensorramp.models import Artifact
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, job_id, _, _, store = checkpoint_context
    register_store(engine, store)
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()))
            raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    orphan = next(store.iterdir())
    query_started = Event()
    def observe(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "FROM snapshot_reservations" in statement and "FOR UPDATE" in statement:
            query_started.set()
    with Session(engine) as session:
        session.add(Artifact(id=str(uuid.uuid4()), job_id=job_id,
                             uri=(orphan / "state.pt").as_uri(), sha256="0" * 64))
        session.flush()
        event.listen(engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(collect, engine.execution_options(isolation_level="REPEATABLE READ"),
                                     store, dry_run=False, grace_seconds=60)
                assert query_started.wait(10)
                assert not future.done()
                session.commit()
                assert future.result(timeout=10)["items"] == []
        finally:
            event.remove(engine, "before_cursor_execute", observe)
    assert orphan.exists()


def test_snapshot_cleanup_preserves_active_recovery_reader(checkpoint_context, tmp_path, monkeypatch):
    from threading import Event
    from sqlalchemy.orm import Session
    from tensorramp import checkpoints
    from tensorramp.domain import Manifest
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, job_id, _, _, store = checkpoint_context
    register_store(engine, store)
    with Session(engine) as session, session.begin():
        first = _publish(session, checkpoint_context, str(uuid.uuid4()))
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()), index=1,
                     parent=first)
            raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    with Session(engine, expire_on_commit=False) as session:
        checkpoint = checkpoints.latest_for_recovery(session, job_id)
        manifest = Manifest.model_validate(session.get(Job, job_id).specification)
    destination = tmp_path / "recovery"
    destination.mkdir()
    entered, release = Event(), Event()
    original = checkpoints._snapshot
    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)
    monkeypatch.setattr(checkpoints, "_snapshot", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(checkpoints.copy_for_recovery, checkpoint, manifest, destination, store)
        try:
            assert entered.wait(10)
            result = collect(engine, store, dry_run=False, grace_seconds=60)
            assert len(result["items"]) == 1 and result["items"][0]["status"] == "deleted"
        finally:
            release.set()
        assert future.result(timeout=10).is_dir()


def test_snapshot_cleanup_recovers_killed_collector(checkpoint_context):
    import os
    import signal
    import subprocess
    import sys
    from sqlalchemy.orm import Session
    from tensorramp.models import SnapshotReservation
    from tensorramp.snapshot_lifecycle import collect, register_store

    engine, _, _, _, store = checkpoint_context
    register_store(engine, store)
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()))
            raise RuntimeError("rollback fixture")
    _age_snapshots(engine, store)
    script = """
import os, sys, time
from sqlalchemy import create_engine
from tensorramp import snapshot_lifecycle as gc
original = gc._remove_snapshot
def pause(*args):
    result = original(*args)
    if args[1].startswith('checkpoint-'):
        print('ready', flush=True)
        time.sleep(60)
    return result
gc._remove_snapshot = pause
gc.collect(create_engine(os.environ['TENSORRAMP_TEST_DATABASE_URL']), sys.argv[1],
           dry_run=False, grace_seconds=60)
"""
    process = subprocess.Popen([sys.executable, "-c", script, str(store)], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert process.stdout.readline().strip() == "ready"
        with Session(engine) as session:
            assert session.scalar(select(SnapshotReservation).where(
                SnapshotReservation.uri.like(store.as_uri() + "/%"))).state == "deleting"
        os.kill(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        process.stdout.close()
        process.stderr.close()
    assert collect(engine, store, dry_run=False, grace_seconds=60)["items"][0]["status"] == "deleted"


@pytest.fixture
def final_result_context(checkpoint_context, tmp_path):
    from sqlalchemy.orm import Session
    from tensorramp.domain import Manifest
    from tensorramp_ml.checkpoint import save_checkpoint
    from tensorramp_ml.training import Trainer

    engine, job_id, workers, _, store = checkpoint_context
    with Session(engine) as session:
        manifest = Manifest.model_validate(session.get(Job, job_id).specification)
    trainer = Trainer(manifest)
    for _ in range(4):
        trainer.train_step()
    source, _ = save_checkpoint(trainer, tmp_path / "final-result-source")
    context = (engine, job_id, workers, [source], store)
    with Session(engine) as session, session.begin():
        checkpoint_id = _publish(session, context, str(uuid.uuid4()))
    return context, checkpoint_id, trainer.evaluate()


@pytest.mark.parametrize("conflicting", [False, True])
def test_managed_result_concurrent_retry_and_immutability(final_result_context, conflicting):
    from sqlalchemy import delete, update
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.managed_results import publish_final_result
    from tensorramp.models import ExecutionAttempt, ManagedResult

    context, checkpoint_id, validation = final_result_context
    engine, job_id, workers, _, _ = context
    gate = Barrier(2)
    def publish(i):
        alternate = 1.0 if validation["accuracy"] != 1.0 else 0.0
        payload = {**validation, "accuracy": alternate if i and conflicting else validation["accuracy"]}
        gate.wait(timeout=10)
        try:
            with Session(engine) as session, session.begin():
                return publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                            checkpoint_id=checkpoint_id, validation=payload)
        except ValueError as error:
            assert conflicting and "Conflicting managed result" in str(error)
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, range(2)))
    assert len({value for value in results if value is not None}) == 1
    assert sum(value is None for value in results) == int(conflicting)
    result_id = next(value for value in results if value is not None)
    with Session(engine) as session:
        record = session.get(ManagedResult, result_id)
        assert record.job_id == job_id and record.checkpoint_id == checkpoint_id and record.fencing_token == 1
        assert session.get(Job, job_id).state == "succeeded"
        assert session.get(ExecutionAttempt, record.attempt_id).state == "succeeded"
    for statement in (
        update(ManagedResult).where(ManagedResult.id == result_id).values(result_sha256="0" * 64),
        delete(ManagedResult).where(ManagedResult.id == result_id),
    ):
        with pytest.raises(IntegrityError, match="immutable"):
            with Session(engine) as session, session.begin():
                session.execute(statement)


def test_managed_result_rejects_missing_checkpoint(checkpoint_context):
    from sqlalchemy.orm import Session
    from tensorramp.managed_results import publish_final_result
    engine, job_id, workers, _, _ = checkpoint_context
    with pytest.raises(ValueError, match="Final authoritative checkpoint"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                 checkpoint_id=str(uuid.uuid4()),
                                 validation={"loss": 1.0, "accuracy": 0.5, "examples": 128})


def test_managed_result_rejects_invalid_and_corrupt_checkpoint(final_result_context):
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.managed_results import publish_final_result
    from tensorramp.models import ManagedResult

    context, checkpoint_id, validation = final_result_context
    engine, job_id, workers, _, _ = context
    for payload in ({**validation, "examples": 1}, {**validation, "accuracy": float("nan")}):
        with pytest.raises(ValueError):
            with Session(engine) as session, session.begin():
                publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                     checkpoint_id=checkpoint_id, validation=payload)
    with Session(engine) as session:
        checkpoint = latest_for_recovery(session, job_id)
        path = Path(unquote(urlsplit(checkpoint.uri).path))
    (path / "state.pt").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="integrity"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                 checkpoint_id=checkpoint_id, validation=validation)
    with Session(engine) as session:
        assert session.get(Job, job_id).state == "running"
        assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is None


def test_managed_result_stale_reassignment_and_final_checkpoint_recovery(final_result_context):
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, reconcile_expired
    from tensorramp.managed_results import publish_final_result
    from tensorramp.models import ManagedResult

    context, checkpoint_id, validation = final_result_context
    engine, job_id, workers, _, _ = context
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
        assert reconcile_expired(session, job_id) == "queued"
        assert claim(session, job_id, workers[1], 60) == 2
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                 checkpoint_id=checkpoint_id, validation=validation)
    with Session(engine) as session, session.begin():
        result_id = publish_final_result(session, job_id=job_id, worker_id=workers[1], token=2,
                                         checkpoint_id=checkpoint_id, validation=validation)
    with Session(engine) as session, session.begin():
        assert publish_final_result(session, job_id=job_id, worker_id=workers[1], token=2,
                                    checkpoint_id=checkpoint_id, validation=validation) == result_id
    with pytest.raises(ValueError, match="Conflicting"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                 checkpoint_id=checkpoint_id, validation=validation)
    with Session(engine) as session:
        result = session.get(ManagedResult, result_id)
        assert result.fencing_token == 2 and result.checkpoint_id == checkpoint_id


def test_managed_result_rollback_and_expiry_at_commit(final_result_context):
    import time
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.managed_results import publish_final_result
    from tensorramp.models import ExecutionAttempt, ManagedResult

    context, checkpoint_id, validation = final_result_context
    engine, job_id, workers, _, _ = context
    with pytest.raises(RuntimeError, match="rollback fixture"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                 checkpoint_id=checkpoint_id, validation=validation)
            raise RuntimeError("rollback fixture")
    with Session(engine) as session, session.begin():
        job = session.get(Job, job_id)
        assert job.state == "running"
        assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is None
        job.lease_expires_at = session.scalar(select(func.clock_timestamp() + text("interval '2 seconds'")))
    with pytest.raises(IntegrityError, match="lease is not current at commit"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                 checkpoint_id=checkpoint_id, validation=validation)
            time.sleep(2.2)
    with Session(engine) as session:
        assert session.get(Job, job_id).state == "running"
        assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is None
        assert session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id)).state == "running"


def test_managed_job_cannot_finish_without_result(final_result_context):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.leases import finish

    context, _, _ = final_result_context
    engine, job_id, workers, _, _ = context
    with Session(engine) as session, session.begin():
        session.get(Job, job_id).managed_result_required = True
    with Session(engine) as session, session.begin():
        assert not finish(session, job_id, workers[0], 1)
    with pytest.raises(IntegrityError, match="requires a managed result"):
        with Session(engine) as session, session.begin():
            session.get(Job, job_id).state = "succeeded"
    with pytest.raises(IntegrityError, match="policy cannot be removed"):
        with Session(engine) as session, session.begin():
            session.get(Job, job_id).managed_result_required = False


def test_managed_result_serializes_with_reassignment(final_result_context):
    from threading import Event
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim
    from tensorramp.managed_results import publish_final_result

    context, checkpoint_id, validation = final_result_context
    engine, job_id, workers, _, _ = context
    inserted, release, contender_started = Event(), Event(), Event()
    def publish():
        with Session(engine) as session, session.begin():
            result_id = publish_final_result(session, job_id=job_id, worker_id=workers[0], token=1,
                                             checkpoint_id=checkpoint_id, validation=validation)
            inserted.set()
            assert release.wait(10)
            return result_id
    def reassign():
        with Session(engine) as session, session.begin():
            return claim(session, job_id, workers[1], 60)
    def observe(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "FROM training_jobs" in statement and "FOR UPDATE" in statement:
            contender_started.set()
    listening = False
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(publish)
            try:
                assert inserted.wait(10)
                event.listen(engine, "before_cursor_execute", observe)
                listening = True
                second = pool.submit(reassign)
                assert contender_started.wait(10)
                assert not second.done()
            finally:
                release.set()
            assert first.result(timeout=10)
            assert second.result(timeout=10) is None
    finally:
        if listening:
            event.remove(engine, "before_cursor_execute", observe)


def test_managed_result_database_rejects_forged_lease(final_result_context):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.models import ExecutionAttempt, ManagedResult

    context, checkpoint_id, _ = final_result_context
    engine, job_id, workers, _, _ = context
    with pytest.raises(IntegrityError, match="current execution lease required"):
        with Session(engine) as session, session.begin():
            attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id))
            session.add(ManagedResult(
                id=str(uuid.uuid4()), job_id=job_id, attempt_id=attempt.id,
                worker_id=workers[1], fencing_token=2, checkpoint_id=checkpoint_id,
                result_sha256="0" * 64, result_metadata={}, lease_expires_at=session.get(Job, job_id).lease_expires_at,
            ))
            session.flush()


def test_fenced_checkpoint_retry_order_recovery_and_corruption(checkpoint_context, tmp_path):
    import shutil
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import claim
    from tensorramp.models import ManagedCheckpoint
    from tensorramp_ml.checkpoint import restore_checkpoint
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest

    context = checkpoint_context
    engine, job_id, workers, sources, store = context
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    with Session(engine) as session, session.begin():
        assert _publish(session, context, first) == first
    with Session(engine) as session, session.begin():
        assert _publish(session, context, first) == first
        assert session.get(ManagedCheckpoint, first).step == 1
    with pytest.raises(ValueError, match="Conflicting"):
        with Session(engine) as session, session.begin():
            _publish(session, context, first, index=1)
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            _publish(session, context, second, worker=1, parent=first)
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            _publish(session, context, second, token=2, parent=first)
    with Session(engine) as session, session.begin():
        assert _publish(session, context, second, index=1, parent=first) == second
    with pytest.raises(ValueError, match="advance"):
        with Session(engine) as session, session.begin():
            _publish(session, context, str(uuid.uuid4()), parent=second)
    with pytest.raises(ValueError, match="parent"):
        with Session(engine) as session, session.begin():
            _publish(session, context, str(uuid.uuid4()), index=2, parent=first)
    with Session(engine) as session:
        latest = latest_for_recovery(session, job_id)
        assert latest.id == second and latest.parent_id == first and latest.fencing_token == 1
        snapshot = Path(unquote(urlsplit(latest.uri).path))
    restored = Trainer(make_manifest(TrainingConfig(steps=4)))
    restore_checkpoint(restored, snapshot, trusted=True)
    assert restored.step == 2
    # Published snapshots do not depend on subsequent changes to worker files.
    retry_source = tmp_path / "retry-source"
    shutil.copytree(sources[1], retry_source)
    (sources[1] / "state.pt").write_bytes(b"worker mutation")
    with Session(engine) as session:
        assert latest_for_recovery(session, job_id).id == second
    (snapshot / "state.pt").write_bytes(b"corrupted private snapshot")
    with Session(engine) as session, pytest.raises(ValueError, match="integrity"):
        latest_for_recovery(session, job_id)
    with pytest.raises(ValueError, match="integrity"):
        with Session(engine) as session, session.begin():
            _publish(session, (*context[:3], [retry_source], store), second, parent=first)
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            _publish(session, context, str(uuid.uuid4()), index=2, parent=second)
    with Session(engine) as session, session.begin():
        assert claim(session, job_id, workers[1], 300) == 2
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            _publish(session, context, str(uuid.uuid4()), index=2, parent=second)
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            _publish(session, context, first)


@pytest.mark.parametrize("problem", ["missing", "corrupted", "symlink"])
def test_fenced_checkpoint_rejects_bad_artifacts(checkpoint_context, tmp_path, problem):
    import shutil
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    context = checkpoint_context
    broken = tmp_path / "broken"
    shutil.copytree(context[3][0], broken)
    state = broken / "state.pt"
    if problem == "missing":
        state.unlink()
    elif problem == "corrupted":
        state.write_bytes(b"corrupt")
    else:
        state.unlink()
        state.symlink_to(context[3][0] / "state.pt")
    modified = (*context[:3], [broken], context[4])
    with pytest.raises((ValueError, OSError)):
        with Session(context[0]) as session, session.begin():
            _publish(session, modified, str(uuid.uuid4()))
    with Session(context[0]) as session:
        assert latest_for_recovery(session, context[1]) is None


def test_checkpoint_rollback_after_metadata_flush(checkpoint_context):
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.models import LatestCheckpoint, ManagedCheckpoint
    context = checkpoint_context
    checkpoint_id = str(uuid.uuid4())
    def break_pointer(mapper, connection, target):
        target.checkpoint_id = None
    event.listen(LatestCheckpoint, "before_insert", break_pointer)
    try:
        with pytest.raises(IntegrityError):
            with Session(context[0]) as session, session.begin():
                _publish(session, context, checkpoint_id)
    finally:
        event.remove(LatestCheckpoint, "before_insert", break_pointer)
    with Session(context[0]) as session:
        assert session.get(ManagedCheckpoint, checkpoint_id) is None
        assert session.get(LatestCheckpoint, context[1]) is None
    assert list(context[4].glob("checkpoint-*"))  # rollback leaves a non-authoritative orphan
    with Session(context[0]) as session, session.begin():
        assert _publish(session, context, checkpoint_id) == checkpoint_id


@pytest.mark.parametrize("invalid", ["job", "attempt"])
def test_checkpoint_requires_running_job_and_attempt(checkpoint_context, invalid):
    from sqlalchemy.orm import Session
    from tensorramp.models import ExecutionAttempt
    engine, job_id, _, _, _ = checkpoint_context
    with Session(engine) as session, session.begin():
        if invalid == "job":
            session.get(Job, job_id).state = "succeeded"
        else:
            attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id))
            attempt.state = "expired"
    with pytest.raises(ValueError, match="lease|attempt"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, str(uuid.uuid4()))


def test_reassignment_serializes_with_publication(checkpoint_context):
    from threading import Event
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import claim
    context = checkpoint_context
    engine, job_id, workers, _, _ = context
    waiting = Event()
    def on_query(conn, cursor, statement, parameters, execution_context, executemany):
        if "FOR UPDATE" in statement and "training_jobs" in statement:
            waiting.set()
    def stale_publisher():
        with Session(engine) as session, session.begin():
            return _publish(session, context, str(uuid.uuid4()))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as owner, owner.begin():
            owner.scalar(select(Job).where(Job.id == job_id).with_for_update())
            _expire(owner, job_id)
            event.listen(engine, "before_cursor_execute", on_query)
            try:
                future = pool.submit(stale_publisher)
                assert waiting.wait(10)
                assert not future.done()
                assert claim(owner, job_id, workers[1], 300) == 2
            finally:
                event.remove(engine, "before_cursor_execute", on_query)
        with pytest.raises(ValueError, match="lease"):
            future.result(timeout=10)
    with Session(engine) as session:
        assert latest_for_recovery(session, job_id) is None
    with Session(engine) as session, session.begin():
        assert _publish(session, context, str(uuid.uuid4()), worker=1, token=2)


def test_published_checkpoint_is_recoverable_after_reassignment(checkpoint_context):
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import claim
    context = checkpoint_context
    engine, job_id, workers, _, _ = context
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    with Session(engine) as session, session.begin():
        _publish(session, context, first)
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
    with Session(engine) as session, session.begin():
        assert claim(session, job_id, workers[1], 300) == 2
        assert latest_for_recovery(session, job_id).id == first
        assert _publish(session, context, second, index=1, worker=1, token=2, parent=first) == second
    with Session(engine) as session:
        latest = latest_for_recovery(session, job_id)
        assert latest.id == second and latest.parent_id == first and latest.fencing_token == 2


def test_publication_lock_precedes_reassignment(checkpoint_context):
    from threading import Event
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import claim
    context = checkpoint_context
    engine, job_id, workers, _, _ = context
    checkpoint_id = str(uuid.uuid4())
    waiting = Event()
    def on_query(conn, cursor, statement, parameters, execution_context, executemany):
        if "FOR UPDATE" in statement and "training_jobs" in statement:
            waiting.set()
    def reassignment():
        with Session(engine) as session, session.begin():
            return claim(session, job_id, workers[1], 300)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as publisher, publisher.begin():
            _publish(publisher, context, checkpoint_id)
            event.listen(engine, "before_cursor_execute", on_query)
            try:
                future = pool.submit(reassignment)
                assert waiting.wait(10)
                assert not future.done()
            finally:
                event.remove(engine, "before_cursor_execute", on_query)
        assert future.result(timeout=10) is None
    with Session(engine) as session:
        assert latest_for_recovery(session, job_id).id == checkpoint_id
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
        assert claim(session, job_id, workers[1], 300) == 2


def test_commit_after_expiry_rolls_back_publication(checkpoint_context):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.models import LatestCheckpoint, ManagedCheckpoint
    engine, job_id, _, _, _ = checkpoint_context
    checkpoint_id = str(uuid.uuid4())
    with pytest.raises(IntegrityError, match="lease is not current at commit"):
        with Session(engine) as session, session.begin():
            _publish(session, checkpoint_context, checkpoint_id)
            _expire(session, job_id)
    with Session(engine) as session:
        assert session.get(ManagedCheckpoint, checkpoint_id) is None
        assert session.get(LatestCheckpoint, job_id) is None


def test_published_checkpoint_metadata_is_immutable(checkpoint_context):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from tensorramp.models import ManagedCheckpoint
    engine, _, _, _, _ = checkpoint_context
    checkpoint_id = str(uuid.uuid4())
    with Session(engine) as session, session.begin():
        _publish(session, checkpoint_context, checkpoint_id)
    with pytest.raises(IntegrityError, match="checkpoint metadata is immutable"):
        with Session(engine) as session, session.begin():
            session.get(ManagedCheckpoint, checkpoint_id).uri = "file:///altered"


def test_managed_job_rejects_manual_result_publication(checkpoint_context, tmp_path):
    from sqlalchemy.orm import Session
    from tensorramp.result_import import import_result
    from tensorramp_ml.runner import run
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import make_manifest
    context = checkpoint_context
    bundle = tmp_path / "manual-result"
    run(make_manifest(TrainingConfig(steps=4)), bundle)
    with pytest.raises(ValueError, match="Manual result imports"):
        with Session(context[0]) as session, session.begin():
            import_result(session, context[1], bundle)


def test_heartbeat_renews_only_live_current_attempt(checkpoint_context):
    from datetime import timedelta
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, renew
    from tensorramp.models import Worker
    engine, job_id, workers, _, _ = checkpoint_context
    with Session(engine) as session, session.begin():
        job = session.get(Job, job_id)
        now = session.scalar(select(func.clock_timestamp()))
        job.lease_expires_at = now + timedelta(seconds=5)
        old_heartbeat = session.get(Worker, workers[0]).heartbeat_at
    with Session(engine) as session, session.begin():
        assert not renew(session, job_id, workers[1], 1, 300)
        assert not renew(session, job_id, workers[0], 2, 300)
        assert renew(session, job_id, workers[0], 1, 300)
        job = session.get(Job, job_id)
        assert job.lease_expires_at > now + timedelta(seconds=299)
        assert session.get(Worker, workers[0]).heartbeat_at >= old_heartbeat
        longer_expiry = job.lease_expires_at
        assert renew(session, job_id, workers[0], 1, 1)
        assert job.lease_expires_at == longer_expiry
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
    with Session(engine) as session, session.begin():
        assert not renew(session, job_id, workers[0], 1, 300)
        assert claim(session, job_id, workers[1], 300) == 2
    with Session(engine) as session, session.begin():
        assert not renew(session, job_id, workers[0], 1, 300)
        assert renew(session, job_id, workers[1], 2, 300)
    with pytest.raises(ValueError):
        with Session(engine) as session, session.begin():
            renew(session, job_id, workers[1], True, 300)


def test_renewal_waiting_for_reassignment_is_fenced(checkpoint_context):
    from threading import Event
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, renew
    engine, job_id, workers, _, _ = checkpoint_context
    waiting = Event()
    def on_query(conn, cursor, statement, parameters, execution_context, executemany):
        if "FOR UPDATE" in statement and "training_jobs" in statement:
            waiting.set()
    def stale_renewal():
        with Session(engine) as session, session.begin():
            return renew(session, job_id, workers[0], 1, 300)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as owner, owner.begin():
            owner.scalar(select(Job).where(Job.id == job_id).with_for_update())
            _expire(owner, job_id)
            event.listen(engine, "before_cursor_execute", on_query)
            try:
                future = pool.submit(stale_renewal)
                assert waiting.wait(10)
                assert not future.done()
                assert claim(owner, job_id, workers[1], 300) == 2
            finally:
                event.remove(engine, "before_cursor_execute", on_query)
        assert future.result(timeout=10) is False


def test_retry_limit_and_idempotent_reconciliation(client, manifest):
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, reconcile_expired, register_worker
    from tensorramp.models import ExecutionAttempt
    engine = client.app.state.engine
    job_id = client.post("/jobs", json=manifest).json()["id"]
    worker = str(uuid.uuid4())
    with Session(engine) as session, session.begin():
        session.get(Job, job_id).max_attempts = 2
        register_worker(session, worker, 0, simulated=True)
    for token, expected in ((1, "queued"), (2, "failed")):
        with Session(engine) as session, session.begin():
            assert claim(session, job_id, worker, 60) == token
            _expire(session, job_id)
        with Session(engine) as session, session.begin():
            assert reconcile_expired(session, job_id) == expected
            assert reconcile_expired(session, job_id) is None
    with Session(engine) as session, session.begin():
        assert claim(session, job_id, worker, 60) is None
        attempts = list(session.scalars(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
        assert [(a.state, a.failure_reason) for a in attempts] == [
            ("expired", "lease_expired"), ("expired", "lease_expired")]
        assert all(a.ended_at is not None for a in attempts)


@pytest.mark.parametrize("expired", [False, True])
def test_reconciliation_races_heartbeat(checkpoint_context, expired):
    from sqlalchemy.orm import Session
    from tensorramp.leases import reconcile_expired, renew
    engine, job_id, workers, _, _ = checkpoint_context
    if expired:
        with Session(engine) as session, session.begin():
            _expire(session, job_id)
    gate = Barrier(2)
    def competing(kind):
        gate.wait(timeout=10)
        with Session(engine) as session, session.begin():
            if kind == "heartbeat":
                return renew(session, job_id, workers[0], 1, 60)
            return reconcile_expired(session, job_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(competing, ("heartbeat", "reconcile")))
    assert results == ([False, "queued"] if expired else [True, None])


def test_claim_cannot_bypass_retry_limit(client, manifest):
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, register_worker
    from tensorramp.models import ExecutionAttempt
    engine = client.app.state.engine
    job_id = client.post("/jobs", json=manifest).json()["id"]
    worker = str(uuid.uuid4())
    with Session(engine) as session, session.begin():
        session.get(Job, job_id).max_attempts = 1
        register_worker(session, worker, 0, simulated=True)
        assert claim(session, job_id, worker, 60) == 1
        _expire(session, job_id)
    with Session(engine) as session, session.begin():
        assert claim(session, job_id, worker, 60) is None
        assert session.get(Job, job_id).state == "failed"
        attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id))
        assert attempt.state == "expired" and attempt.failure_reason == "lease_expired"


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_worker_sandbox_denies_store_credentials_and_network(tmp_path):
    import os
    import subprocess
    from pathlib import Path
    from tensorramp.local_execution import _sandbox_profile
    workspace = Path(__file__).resolve().parents[1]
    staging, store = tmp_path / "stage", tmp_path / "store"
    staging.mkdir()
    store.mkdir()
    (store / "secret").write_text("fixture, not credentials")
    (staging / "link").symlink_to(store, target_is_directory=True)
    code = """
import os, socket, subprocess, sys
from pathlib import Path
assert 'TENSORRAMP_DATABASE_URL' not in os.environ
for operation in (lambda: Path(sys.argv[1]).read_text(),
                  lambda: (Path(sys.argv[1]).parent / 'write').write_text('x'),
                  lambda: (Path(sys.argv[2]) / 'link' / 'write').write_text('x'),
                  lambda: Path(sys.argv[1]).chmod(0o600),
                  lambda: Path(sys.argv[1]).unlink(),
                  lambda: os.link(sys.argv[1], Path(sys.argv[2]) / 'hardlink')):
    try:
        operation()
    except PermissionError:
        pass
    else:
        raise AssertionError('store access unexpectedly allowed')
try:
    socket.create_connection(('127.0.0.1', 55439), timeout=1)
except PermissionError:
    pass
else:
    raise AssertionError('database network unexpectedly allowed')
try:
    subprocess.run(['/usr/bin/true'], check=True)
except PermissionError:
    pass
else:
    raise AssertionError('child process unexpectedly allowed')
(Path(sys.argv[2]) / 'allowed').write_text('ok')
"""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(staging), "TMPDIR": str(staging),
           "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", _sandbox_profile(workspace, staging.resolve(), store.resolve()),
         str(workspace / ".venv/bin/python"), "-c", code, str(store / "secret"), str(staging)],
        cwd=staging, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert (staging / "allowed").read_text() == "ok"
    assert not (store / "write").exists()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_local_worker_normal_execution_and_heartbeat(client, tmp_path):
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.local_execution import start_local_worker
    from tensorramp.leases import finish
    from tensorramp.models import ManagedResult, Worker
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest
    manifest = make_manifest(TrainingConfig(steps=4), checkpoint=CheckpointConfig(every_steps=2))
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    worker_id = str(uuid.uuid4())
    engine = client.app.state.engine
    worker = start_local_worker(engine, job_id=job_id, worker_id=worker_id, store=store,
                                staging_root=staging, lease_seconds=60, heartbeat_seconds=0.1)
    assert worker.start_step == 0 and worker.parent_id is None
    with Session(engine) as session, session.begin():
        old = session.scalar(select(func.clock_timestamp() - text("interval '1 minute'")))
        session.get(Worker, worker_id).heartbeat_at = old
    def reject_unmanaged_finish(_worker, _checkpoint_id, _step):
        with Session(engine) as session, session.begin():
            assert not finish(session, job_id, worker_id, worker.token)
    try:
        result = worker.run(on_checkpoint=reject_unmanaged_finish)
    finally:
        worker.close()
    assert result["step"] == 4
    with Session(engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
        assert session.get(Job, job_id).managed_result_required
        assert session.get(ManagedResult, result["result_id"]).job_id == job_id
        assert session.get(Worker, worker_id).heartbeat_at > old
        assert latest_for_recovery(session, job_id).step == 4


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_corrupt_authoritative_snapshot_blocks_worker_recovery(checkpoint_context):
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import reconcile_expired
    from tensorramp.local_execution import start_local_worker
    engine, job_id, workers, _, store = checkpoint_context
    with Session(engine) as session, session.begin():
        _publish(session, checkpoint_context, str(uuid.uuid4()))
    with Session(engine) as session:
        snapshot = Path(unquote(urlsplit(latest_for_recovery(session, job_id).uri).path))
    (snapshot / "state.pt").write_bytes(b"corrupted")
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
        assert reconcile_expired(session, job_id) == "queued"
    staging = store.parent / "staging"
    staging.mkdir()
    with pytest.raises(ValueError, match="integrity"):
        start_local_worker(engine, job_id=job_id, worker_id=workers[1], store=store, staging_root=staging)
    with Session(engine) as session:
        assert session.get(Job, job_id).state == "queued"
        assert session.get(Job, job_id).lease_token == 1


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_sandboxed_worker_resumes_existing_native_checkpoint(checkpoint_context):
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import reconcile_expired
    from tensorramp.local_execution import start_local_worker
    engine, job_id, workers, _, store = checkpoint_context
    with Session(engine) as session, session.begin():
        checkpoint_id = _publish(session, checkpoint_context, str(uuid.uuid4()))
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
        assert reconcile_expired(session, job_id) == "queued"
    staging = store.parent / "staging"
    staging.mkdir()
    worker = start_local_worker(engine, job_id=job_id, worker_id=workers[1], store=store, staging_root=staging)
    try:
        assert worker.start_step == 1 and worker.parent_id == checkpoint_id
        assert worker.run()["step"] == 4
    finally:
        worker.close()
    with Session(engine) as session:
        assert latest_for_recovery(session, job_id).step == 4


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_recovery_after_final_checkpoint_before_completion(checkpoint_context, tmp_path):
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import reconcile_expired
    from tensorramp.local_execution import start_local_worker
    from tensorramp.models import ManagedResult
    from tensorramp_ml.checkpoint import save_checkpoint
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest
    engine, job_id, workers, _, store = checkpoint_context
    trainer = Trainer(make_manifest(TrainingConfig(steps=4)))
    for _ in range(4):
        trainer.train_step()
    final = save_checkpoint(trainer, tmp_path / "final-source")[0]
    context = (*checkpoint_context[:3], [final], store)
    with Session(engine) as session, session.begin():
        checkpoint_id = _publish(session, context, str(uuid.uuid4()))
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
        assert reconcile_expired(session, job_id) == "queued"
    staging = tmp_path / "staging"
    staging.mkdir()
    worker = start_local_worker(engine, job_id=job_id, worker_id=workers[1], store=store, staging_root=staging)
    try:
        assert worker.start_step == 4 and worker.parent_id == checkpoint_id
        outcome = worker.run()
        assert outcome["step"] == 4
    finally:
        worker.close()
    with Session(engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
        assert latest_for_recovery(session, job_id).id == checkpoint_id
        result = session.get(ManagedResult, outcome["result_id"])
        assert result.fencing_token == 2 and result.checkpoint_id == checkpoint_id


def test_autonomous_reconciler_records_failure(checkpoint_context):
    from threading import Event
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from tensorramp.reconciliation import run_reconciler
    engine, job_id, _, _, _ = checkpoint_context
    with Session(engine) as session, session.begin():
        _expire(session, job_id)
    stop = Event()
    def observe_update(conn, cursor, statement, parameters, execution_context, executemany):
        if statement.startswith("UPDATE training_jobs"):
            stop.set()
    event.listen(engine, "after_cursor_execute", observe_update)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_reconciler, engine, stop, interval_seconds=0.1, job_id=job_id)
            future.result(timeout=10)
    finally:
        stop.set()
        event.remove(engine, "after_cursor_execute", observe_update)
    with Session(engine) as session:
        assert session.get(Job, job_id).state == "queued"


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_separate_process_crash_and_exact_checkpoint_recovery(client, tmp_path):
    import signal
    from pathlib import Path
    from threading import Event
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery, publish
    from tensorramp.leases import finish, reconcile_expired
    from tensorramp.local_execution import start_local_worker
    from tensorramp.models import ExecutionAttempt
    from tensorramp.reconciliation import reconcile_once
    from tensorramp_ml.checkpoint import restore_checkpoint
    from tensorramp_ml.compare import assert_equal
    from tensorramp_ml.runner import run
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest

    specification = make_manifest(TrainingConfig(steps=12), checkpoint=CheckpointConfig(every_steps=4))
    reference = run(specification, tmp_path / "reference")
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    engine = client.app.state.engine
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    first_worker, second_worker = str(uuid.uuid4()), str(uuid.uuid4())
    first = start_local_worker(engine, job_id=job_id, worker_id=first_worker, store=store,
                               staging_root=staging, lease_seconds=60, heartbeat_seconds=0.1)
    assert first.start_step == 0 and first.token == 1
    published, release = Event(), Event()
    def pause(worker, checkpoint_id, step):
        assert step == 4
        published.set()
        assert release.wait(20)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first.run, on_checkpoint=pause)
        try:
            assert published.wait(20)
            first.process.kill()
            first.process.wait(timeout=10)
            assert first.process.returncode == -signal.SIGKILL
        finally:
            release.set()
        with pytest.raises((RuntimeError, BrokenPipeError)):
            future.result(timeout=20)
    with Session(engine) as session, session.begin():
        assert reconcile_expired(session, job_id) is None
        latest = latest_for_recovery(session, job_id)
        checkpoint_id = latest.id
        assert latest.step == 4
        _expire(session, job_id)
    gate = Barrier(2)
    def reconcile(_):
        gate.wait(timeout=10)
        return reconcile_once(engine, job_id=job_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reconcile, range(2)))
    assert sum(result.get(job_id) == "queued" for result in results) == 1
    # A new engine represents a restarted local control plane.
    restarted = create_engine(URL)
    second = None
    try:
        second = start_local_worker(restarted, job_id=job_id, worker_id=second_worker, store=store,
                                    staging_root=staging, lease_seconds=60, heartbeat_seconds=0.1)
        assert second.token == 2 and second.start_step == 4 and second.parent_id == checkpoint_id
        with Session(restarted) as session, session.begin():
            assert not finish(session, job_id, first_worker, 1)
        with pytest.raises(ValueError, match="lease"):
            with Session(restarted) as session, session.begin():
                publish(session, job_id=job_id, worker_id=first_worker, token=1,
                        checkpoint_id=str(uuid.uuid4()), parent_id=checkpoint_id,
                        source=first.staging / "checkpoints/step-000004", store=store)
        outcome = second.run()
        assert outcome["step"] == 12 and outcome["validation"] == reference.validation.model_dump()
        with Session(restarted) as session:
            latest = latest_for_recovery(session, job_id)
            assert latest.step == 12 and latest.fencing_token == 2
            final = Path(unquote(urlsplit(latest.uri).path))
            attempts = list(session.scalars(select(ExecutionAttempt).where(
                ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
            assert [a.state for a in attempts] == ["expired", "succeeded"]
            assert attempts[0].failure_reason == "lease_expired" and attempts[0].ended_at is not None
        reference_trainer = Trainer(specification)
        restore_checkpoint(reference_trainer, tmp_path / "reference/checkpoints/step-000012", trusted=True)
        first_state = reference_trainer.state_dict()
        recovered_trainer = Trainer(specification)
        restore_checkpoint(recovered_trainer, final, trusted=True)
        assert_equal(first_state, recovered_trainer.state_dict())
    finally:
        if second is not None:
            second.close()
        restarted.dispose()


def test_unavailable_runtime_does_not_claim_job(client, tmp_path):
    from sqlalchemy.orm import Session
    from tensorramp.local_execution import start_local_worker
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import make_manifest

    specification = make_manifest(TrainingConfig(steps=4))
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    with pytest.raises(ValueError, match="immutable local worker image"):
        start_local_worker(client.app.state.engine, job_id=job_id, worker_id=str(uuid.uuid4()),
                           store=store, staging_root=staging, runtime_name="linux-container")
    for runtime in ("nvidia-container", "kubernetes"):
        with pytest.raises(RuntimeError, match="not configured or verified"):
            start_local_worker(client.app.state.engine, job_id=job_id, worker_id=str(uuid.uuid4()),
                               store=store, staging_root=staging, runtime_name=runtime)
    with Session(client.app.state.engine) as session:
        job = session.get(Job, job_id)
        assert job.state == "queued" and job.lease_token == 0


def test_reconciler_reports_bounded_transient_errors(monkeypatch):
    from threading import Event
    from sqlalchemy.exc import OperationalError
    from tensorramp import reconciliation

    events, stop, calls = [], Event(), []
    def intermittent(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("fixture", {}, Exception("fixture"))
        stop.set()
        return {"job": "queued"}
    monkeypatch.setattr(reconciliation, "reconcile_once", intermittent)
    reconciliation.run_reconciler(None, stop, interval_seconds=0.01, on_event=events.append)
    assert [event["type"] for event in events] == [
        "reconciler_started", "reconciler_error", "attempt_reconciled", "reconciler_stopped"]

    def unavailable(*args, **kwargs):
        raise OperationalError("fixture", {}, Exception("fixture"))
    monkeypatch.setattr(reconciliation, "reconcile_once", unavailable)
    events.clear()
    with pytest.raises(OperationalError):
        reconciliation.run_reconciler(None, Event(), interval_seconds=0.01,
                                      max_consecutive_errors=2, on_event=events.append)
    assert [event["type"] for event in events] == [
        "reconciler_started", "reconciler_error", "reconciler_error", "reconciler_stopped"]


@pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID"), reason="local CPU worker image not configured")
def test_linux_container_worker_boundary_and_execution(client, tmp_path):
    import json
    import subprocess
    from threading import Event
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.local_execution import start_local_worker

    image_id = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    specification = _linux_worker_manifest(image_id, steps=4, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    (store / "secret").write_text("fixture, not credentials")
    with pytest.raises(RuntimeError, match="image is unavailable"):
        start_local_worker(client.app.state.engine, job_id=job_id, worker_id=str(uuid.uuid4()),
                           store=store, staging_root=staging, runtime_name="linux-container",
                           runtime_image_id="sha256:" + "0" * 64)
    with Session(client.app.state.engine) as session:
        assert session.get(Job, job_id).state == "queued" and session.get(Job, job_id).lease_token == 0
    worker = start_local_worker(client.app.state.engine, job_id=job_id, worker_id=str(uuid.uuid4()),
                                store=store, staging_root=staging, runtime_name="linux-container",
                                runtime_image_id=image_id, lease_seconds=60, heartbeat_seconds=0.1)
    container_id = worker.runtime.container_id
    (worker.staging / "link").symlink_to(store, target_is_directory=True)
    published, release = Event(), Event()
    def pause(_worker, _checkpoint_id, _step):
        published.set()
        assert release.wait(30)
    probe = """
import errno, os, socket, sys
from pathlib import Path
assert os.geteuid() != 0
assert not any(k.startswith('AWS_') or k in ('TENSORRAMP_DATABASE_URL', 'TENSORRAMP_TEST_DATABASE_URL') for k in os.environ)
assert not Path('/var/run/docker.sock').exists()
for path in (Path(sys.argv[1]) / 'secret', Path('/work/link') / 'secret'):
    try:
        path.read_text()
    except (PermissionError, FileNotFoundError):
        pass
    else:
        raise AssertionError('authoritative store is readable')
for path in (Path(sys.argv[1]) / 'attack', Path('/work/link/attack'), Path('/opt/tensorramp/attack')):
    try:
        path.write_text('x')
    except OSError as error:
        assert error.errno in (errno.EACCES, errno.EPERM, errno.ENOENT, errno.EROFS)
    else:
        raise AssertionError('write outside staging succeeded')
s = socket.socket()
s.settimeout(1)
try:
    s.connect(('192.0.2.1', 80))
except OSError:
    pass
else:
    raise AssertionError('network unexpectedly available')
finally:
    s.close()
Path('/work/allowed').write_text('ok')
"""
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker.run, on_checkpoint=pause)
            try:
                assert published.wait(30)
                inspection = subprocess.run(["docker", "container", "inspect", container_id],
                                            capture_output=True, text=True, timeout=15, check=True)
                container, = json.loads(inspection.stdout)
                config = container["HostConfig"]
                assert container["Config"]["User"] == f"{os.getuid()}:{os.getgid()}"
                assert config["NetworkMode"] == "none" and config["ReadonlyRootfs"] and not config["Privileged"]
                assert "ALL" in config["CapDrop"] and "no-new-privileges" in config["SecurityOpt"]
                assert config["Memory"] == 1024 ** 3 and config["NanoCpus"] == 10 ** 9
                assert config["PidsLimit"] == 128
                assert [(mount["Source"], mount["Destination"]) for mount in container["Mounts"]] == [
                    (str(worker.staging), "/work")]
                result = subprocess.run(["docker", "exec", container_id, "python", "-c", probe, str(store)],
                                        capture_output=True, text=True, timeout=20)
                assert result.returncode == 0, result.stderr
                assert (worker.staging / "allowed").read_text() == "ok"
                assert not (store / "attack").exists()
            finally:
                release.set()
            assert future.result(timeout=30)["step"] == 4
    finally:
        worker.close()
    with Session(client.app.state.engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
        assert latest_for_recovery(session, job_id).step == 4
    absent = subprocess.run(["docker", "container", "inspect", container_id],
                            capture_output=True, text=True, timeout=15)
    assert absent.returncode != 0 and "No such container" in absent.stderr


def _linux_worker_manifest(image_id, *, steps, checkpoint_every):
    import subprocess
    from tensorramp.domain import Manifest
    code = (
        "from tensorramp_ml.training import make_manifest;"
        "from tensorramp_ml.spec import TrainingConfig,CheckpointConfig;"
        f"print(make_manifest(TrainingConfig(steps={steps}),"
        f"checkpoint=CheckpointConfig(every_steps={checkpoint_every})).model_dump_json())"
    )
    result = subprocess.run(
        ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
         "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL", "--security-opt=no-new-privileges",
         "--pids-limit=128", "--memory=1g", "--cpus=1", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
         image_id, "python", "-c", code], capture_output=True, text=True, timeout=30, check=True,
    )
    return Manifest.model_validate_json(result.stdout)


@pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID"), reason="local CPU worker image not configured")
def test_linux_container_natural_expiry_and_exact_recovery(client, tmp_path):
    import json
    import subprocess
    import time
    from pathlib import Path
    from threading import Event
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery, publish
    from tensorramp.leases import finish, renew
    from tensorramp.local_execution import start_local_worker
    from tensorramp.models import ExecutionAttempt
    from tensorramp.reconciliation import reconcile_once
    from tensorramp_ml.compare import assert_equal
    import torch

    image_id = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    specification = _linux_worker_manifest(image_id, steps=12, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    engine = client.app.state.engine
    store, staging, reference = tmp_path / "store", tmp_path / "staging", tmp_path / "reference"
    store.mkdir()
    staging.mkdir()
    reference.mkdir()
    first_events, second_events = [], []
    first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
    first = start_local_worker(engine, job_id=job_id, worker_id=first_id, store=store,
                               staging_root=staging, runtime_name="linux-container",
                               runtime_image_id=image_id, lease_seconds=6, heartbeat_seconds=0.1,
                               on_event=first_events.append)
    published, release = Event(), Event()
    def pause(_worker, _checkpoint_id, step):
        assert step == 4
        published.set()
        assert release.wait(30)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(first.run, on_checkpoint=pause)
            try:
                assert published.wait(30)
                with Session(engine) as session:
                    expiry = session.get(Job, job_id).lease_expires_at
                    assert expiry > session.scalar(select(func.clock_timestamp()))
                    checkpoint_id = latest_for_recovery(session, job_id).id
                # Reproduce a heartbeat committed after the earlier observation.
                # A saved deadline must never be used to decide actual expiry.
                with Session(engine) as session, session.begin():
                    assert renew(session, job_id, first_id, 1, 10)
                    renewed_expiry = session.get(Job, job_id).lease_expires_at
                    assert renewed_expiry > expiry
                assert reconcile_once(engine, job_id=job_id) == {}
                killed_at = time.monotonic()
                subprocess.run(["docker", "container", "kill", first.runtime.container_id],
                               capture_output=True, text=True, timeout=15, check=True)
            finally:
                release.set()
            with pytest.raises((RuntimeError, BrokenPipeError)):
                future.result(timeout=30)
    finally:
        first.close()
    with Session(engine) as session:
        stopped = session.execute(select(Job.state, Job.lease_worker_id, Job.lease_token,
            Job.lease_expires_at, func.clock_timestamp()).where(Job.id == job_id)).one()
        assert stopped.state == "running" and stopped.lease_worker_id == first_id and stopped.lease_token == 1
        assert stopped.lease_expires_at >= renewed_expiry
    # The old observation is deliberately stale. Prove the reconciler keeps
    # the later, live lease after the original deadline has passed.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with Session(engine) as session:
            database_now = session.scalar(select(func.clock_timestamp()))
        if database_now >= expiry:
            break
        time.sleep(0.1)
    else:
        pytest.fail("original lease deadline did not pass")
    assert database_now < stopped.lease_expires_at, (database_now, stopped)
    assert reconcile_once(engine, job_id=job_id) == {}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with Session(engine) as session:
            state, worker, token, actual_expiry, database_now = session.execute(
                select(Job.state, Job.lease_worker_id, Job.lease_token, Job.lease_expires_at,
                       func.clock_timestamp()).where(Job.id == job_id)).one()
            assert (state, worker, token) == ("running", first_id, 1)
            if database_now >= actual_expiry:
                expiry = actual_expiry
                break
        time.sleep(0.1)
    else:
        pytest.fail("database lease did not naturally expire")
    gate = Barrier(2)
    def reconcile(_):
        gate.wait(timeout=10)
        return reconcile_once(engine, job_id=job_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(reconcile, range(2)))
    reconciled_at = time.monotonic()
    assert sum(outcome.get(job_id) == "queued" for outcome in outcomes) == 1, (
        f"outcomes={outcomes!r}, stopped={stopped!r}, "
        f"actual_expiry={actual_expiry!r}, database_now={database_now!r}"
    )
    second = start_local_worker(engine, job_id=job_id, worker_id=second_id, store=store,
                                staging_root=staging, runtime_name="linux-container",
                                runtime_image_id=image_id, lease_seconds=30, heartbeat_seconds=0.1,
                                on_event=second_events.append)
    reassigned_at = time.monotonic()
    try:
        assert second.token == 2 and second.start_step == 4 and second.parent_id == checkpoint_id
        with Session(engine) as session, session.begin():
            assert not finish(session, job_id, first_id, 1)
        with pytest.raises(ValueError, match="lease"):
            with Session(engine) as session, session.begin():
                publish(session, job_id=job_id, worker_id=first_id, token=1,
                        checkpoint_id=str(uuid.uuid4()), parent_id=checkpoint_id,
                        source=first.staging / "checkpoints/step-000004", store=store)
        result = second.run()
        completed_at = time.monotonic()
        assert result["step"] == 12
    finally:
        second.close()
    with Session(engine) as session:
        latest = latest_for_recovery(session, job_id)
        assert latest.step == 12 and latest.fencing_token == 2
        final = Path(unquote(urlsplit(latest.uri).path))
        attempts = list(session.scalars(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
        assert [attempt.state for attempt in attempts] == ["expired", "succeeded"]
        assert attempts[0].ended_at >= expiry and attempts[0].failure_reason == "lease_expired"
    code = """
import json, torch
from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
from tensorramp_ml.training import Trainer, make_manifest
m = make_manifest(TrainingConfig(steps=12), checkpoint=CheckpointConfig(every_steps=4))
t = Trainer(m)
for _ in range(12):
    t.train_step()
torch.save(t.state_dict(), '/work/reference.pt')
print(json.dumps(t.evaluate()))
"""
    run = subprocess.run(
        ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
         "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL", "--security-opt=no-new-privileges",
         "--pids-limit=128", "--memory=1g", "--cpus=1", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
         "--mount", f"type=bind,src={reference},dst=/work", image_id, "python", "-c", code],
        capture_output=True, text=True, timeout=45, check=True,
    )
    assert json.loads(run.stdout) == result["validation"]
    assert_equal(torch.load(reference / "reference.pt", map_location="cpu", weights_only=True),
                 torch.load(final / "state.pt", map_location="cpu", weights_only=True))
    print("LINUX_RECOVERY_METRICS=" + json.dumps({
        "failure_to_reconciliation_seconds": reconciled_at - killed_at,
        "reconciliation_to_reassignment_seconds": reassigned_at - reconciled_at,
        "failure_to_completion_seconds": completed_at - killed_at,
        "preserved_optimizer_updates": 4,
        "first_checkpoint": next(event for event in first_events if event["type"] == "checkpoint_published"),
        "recovery_spawn": next(event for event in second_events if event["type"] == "worker_spawned"),
        "recovery_ready": next(event for event in second_events if event["type"] == "worker_ready"),
        "resumed_final_checkpoint": [event for event in second_events if event["type"] == "checkpoint_published"][-1],
    }, sort_keys=True))


@pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID"), reason="local CPU worker image not configured")
def test_linux_container_broker_death_and_restart(client, tmp_path):
    import json
    import queue
    import shutil
    import subprocess
    import sys
    import threading
    import time
    from pathlib import Path
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.leases import finish
    from tensorramp.models import ExecutionAttempt

    image_id = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    specification = _linux_worker_manifest(image_id, steps=12, checkpoint_every=4)
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    workspace = Path(__file__).resolve().parents[1]
    processes, containers = [], []

    def spawn(*args):
        env = {"PATH": os.pathsep.join((str(Path(shutil.which("docker")).parent), "/usr/bin", "/bin")),
               "HOME": os.environ["HOME"], "TMPDIR": str(tmp_path),
               "PYTHONPATH": os.pathsep.join((str(workspace / "backend"), str(workspace / "ml"))),
               "TENSORRAMP_DATABASE_URL": URL, "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        stderr = (tmp_path / f"broker-{len(processes)}.stderr").open("w+")
        process = subprocess.Popen([sys.executable, "-m", "tensorramp.supervisor", *args],
                                   cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=stderr, text=True, bufsize=1, close_fds=True)
        events = queue.Queue()
        def read_events():
            for line in process.stdout:
                events.put(json.loads(line))
            events.put(None)
        threading.Thread(target=read_events, daemon=True).start()
        processes.append((process, stderr))
        return process, events

    def wait_event(events, kind, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                item = events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            assert item is not None, f"process exited before {kind}"
            if item["type"] == kind:
                return item
        pytest.fail(f"timed out waiting for {kind}")

    def container_live(container_id):
        inspection = subprocess.run(["docker", "container", "inspect", container_id],
                                    capture_output=True, text=True, timeout=15)
        if inspection.returncode:
            assert "No such container" in inspection.stderr
            return False
        container, = json.loads(inspection.stdout)
        return container["State"]["Running"]

    worker_args = ("--store", str(store), "--staging-root", str(staging), "--runtime", "linux-container",
                   "--image-id", image_id, "--heartbeat-seconds", "0.1", "--checkpoint-ack")
    try:
        first, first_events = spawn("worker", "--job-id", job_id, "--worker-id", first_id,
                                    "--lease-seconds", "6", *worker_args)
        first_spawn = wait_event(first_events, "worker_spawned")
        containers.append(first_spawn["container_id"])
        checkpoint = wait_event(first_events, "checkpoint_published")
        assert checkpoint["step"] == 4 and first_spawn["fencing_token"] == 1
        with Session(client.app.state.engine) as session:
            expiry = session.get(Job, job_id).lease_expires_at
            assert expiry > session.scalar(select(func.clock_timestamp()))
        first.kill()
        assert first.wait(timeout=10) == -9
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and container_live(containers[0]):
            time.sleep(0.1)
        assert not container_live(containers[0]), "test container survived broker pipe closure"
        def client_live():
            status = subprocess.run(["/bin/ps", "-p", str(first_spawn["pid"]), "-o", "stat="],
                                    capture_output=True, text=True, timeout=5)
            return status.returncode == 0 and not status.stdout.strip().startswith("Z")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and client_live():
            time.sleep(0.1)
        assert not client_live(), "test-owned Docker client survived broker pipe closure"

        reconciler, reconcile_events = spawn("reconcile", "--job-id", job_id, "--interval-seconds", "0.1")
        wait_event(reconcile_events, "reconciler_started")
        assert wait_event(reconcile_events, "attempt_reconciled", timeout=15)["state"] == "queued"
        reconciler.terminate()
        assert reconciler.wait(timeout=10) == 0
        second, second_events = spawn("worker", "--job-id", job_id, "--worker-id", second_id,
                                      "--lease-seconds", "30", *worker_args)
        second_spawn = wait_event(second_events, "worker_spawned")
        containers.append(second_spawn["container_id"])
        ready = wait_event(second_events, "worker_ready")
        assert second_spawn["fencing_token"] == 2 and ready["step"] == 4
        assert second_spawn["checkpoint_id"] == checkpoint["checkpoint_id"]
        assert wait_event(second_events, "checkpoint_published")["step"] == 8
        with Session(client.app.state.engine) as session, session.begin():
            assert not finish(session, job_id, first_id, 1)
        second.stdin.write("continue\n")
        second.stdin.flush()
        assert wait_event(second_events, "checkpoint_published")["step"] == 12
        second.stdin.write("continue\n")
        second.stdin.flush()
        assert wait_event(second_events, "worker_result")["result"]["step"] == 12
        assert second.wait(timeout=15) == 0
        with Session(client.app.state.engine) as session, session.begin():
            assert not finish(session, job_id, second_id, 2)
            assert latest_for_recovery(session, job_id).step == 12
            attempts = list(session.scalars(select(ExecutionAttempt).where(
                ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
            assert [attempt.state for attempt in attempts] == ["expired", "succeeded"]
            assert attempts[0].ended_at >= expiry
    finally:
        for process, stderr in processes:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            process.stdin.close()
            process.stdout.close()
            stderr.close()
        for container_id in containers:
            if container_live(container_id):
                subprocess.run(["docker", "container", "stop", "--time", "2", container_id],
                               capture_output=True, text=True, timeout=15, check=True)


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_natural_expiry_after_worker_killed(client, tmp_path):
    import time
    from threading import Event
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery
    from tensorramp.local_execution import start_local_worker
    from tensorramp.models import ExecutionAttempt
    from tensorramp.reconciliation import reconcile_once
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    specification = make_manifest(TrainingConfig(steps=8), checkpoint=CheckpointConfig(every_steps=4))
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    engine = client.app.state.engine
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    first = start_local_worker(engine, job_id=job_id, worker_id=str(uuid.uuid4()), store=store,
                               staging_root=staging, lease_seconds=10, heartbeat_seconds=0.1)  # longer than a start on a busy machine
    published, release = Event(), Event()
    def pause(_worker, _checkpoint_id, step):
        assert step == 4
        published.set()
        assert release.wait(20)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first.run, on_checkpoint=pause)
        try:
            assert published.wait(20)
            first.process.kill()
            first.process.wait(timeout=10)
        finally:
            release.set()
        with pytest.raises((RuntimeError, BrokenPipeError)):
            future.result(timeout=20)
    with Session(engine) as session:
        expiry = session.get(Job, job_id).lease_expires_at
        assert expiry > session.scalar(select(func.clock_timestamp()))
        assert latest_for_recovery(session, job_id).step == 4
    deadline = time.monotonic() + 18
    outcome = {}
    while time.monotonic() < deadline and not outcome:
        outcome = reconcile_once(engine, job_id=job_id)
        if not outcome:
            time.sleep(0.1)
    assert outcome == {job_id: "queued"}
    with Session(engine) as session:
        first_attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id))
        assert first_attempt.ended_at >= expiry and first_attempt.failure_reason == "lease_expired"
    second = start_local_worker(engine, job_id=job_id, worker_id=str(uuid.uuid4()), store=store,
                                staging_root=staging, lease_seconds=30, heartbeat_seconds=0.1)
    try:
        assert second.token == 2 and second.start_step == 4
        assert second.run()["step"] == 8
    finally:
        second.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_recovery_without_checkpoint_starts_from_zero(client, tmp_path):
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, reconcile_expired, register_worker
    from tensorramp.local_execution import start_local_worker
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import make_manifest

    specification = make_manifest(TrainingConfig(steps=4))
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    engine = client.app.state.engine
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    with Session(engine) as session, session.begin():
        worker_id = str(uuid.uuid4())
        register_worker(session, worker_id, 0, simulated=True)
        assert claim(session, job_id, worker_id, 60) == 1
        _expire(session, job_id)
        assert reconcile_expired(session, job_id) == "queued"
    replacement = start_local_worker(engine, job_id=job_id, worker_id=str(uuid.uuid4()),
                                     store=store, staging_root=staging)
    try:
        assert replacement.token == 2 and replacement.start_step == 0 and replacement.parent_id is None
        assert replacement.run()["step"] == 4
    finally:
        replacement.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_broker_process_death_restart_and_measured_recovery(client, tmp_path):
    import json
    import queue
    import subprocess
    import sys
    import threading
    import time
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery, publish
    from tensorramp.leases import finish
    from tensorramp.models import ExecutionAttempt
    from tensorramp_ml.checkpoint import restore_checkpoint
    from tensorramp_ml.compare import assert_equal
    from tensorramp_ml.runner import run
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest

    workspace = Path(__file__).resolve().parents[1]
    specification = make_manifest(TrainingConfig(steps=12), checkpoint=CheckpointConfig(every_steps=4))
    reference = run(specification, tmp_path / "reference")
    job_id = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
    engine = client.app.state.engine
    store, staging = tmp_path / "store", tmp_path / "staging"
    store.mkdir()
    staging.mkdir()
    first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
    processes = []

    def spawn(*args):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path),
               "PYTHONPATH": os.pathsep.join((str(workspace / "backend"), str(workspace / "ml"))),
               "TENSORRAMP_DATABASE_URL": URL, "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        stderr = (tmp_path / f"process-{len(processes)}.stderr").open("w+")
        process = subprocess.Popen([sys.executable, "-m", "tensorramp.supervisor", *args],
                                   cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=stderr, text=True, bufsize=1, close_fds=True)
        events = queue.Queue()
        def read_events():
            for line in process.stdout:
                events.put(json.loads(line))
            events.put(None)
        threading.Thread(target=read_events, daemon=True).start()
        processes.append((process, stderr))
        return process, events

    def event(events, kind, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                item = events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            assert item is not None, f"process exited before {kind}"
            if item["type"] == kind:
                return item
        pytest.fail(f"timed out waiting for {kind}")

    def no_live_child(pid):
        status = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "stat="],
                                capture_output=True, text=True, timeout=5)
        return status.returncode != 0 or status.stdout.strip().startswith("Z")

    try:
        first, first_events = spawn("worker", "--job-id", job_id, "--worker-id", first_id,
                                    "--store", str(store), "--staging-root", str(staging),
                                    "--lease-seconds", "6", "--heartbeat-seconds", "0.1", "--checkpoint-ack")
        first_spawn = event(first_events, "worker_spawned")
        first_checkpoint = event(first_events, "checkpoint_published")
        assert first_spawn["fencing_token"] == 1 and first_checkpoint["step"] == 4
        first_staging, = staging.iterdir()
        with Session(engine) as session:
            expiry = session.get(Job, job_id).lease_expires_at
            assert expiry > session.scalar(select(func.clock_timestamp()))
            assert latest_for_recovery(session, job_id).id == first_checkpoint["checkpoint_id"]
        killed_at = time.monotonic()
        first.kill()
        first.wait(timeout=10)
        assert first.returncode == -9
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not no_live_child(first_spawn["pid"]):
            time.sleep(0.05)
        assert no_live_child(first_spawn["pid"]), "worker survived broker pipe closure"

        reconciler, reconcile_events = spawn("reconcile", "--job-id", job_id, "--interval-seconds", "0.1")
        event(reconcile_events, "reconciler_started")
        reconciled = event(reconcile_events, "attempt_reconciled", timeout=15)
        detected_at = time.monotonic()
        assert reconciled["job_id"] == job_id and reconciled["state"] == "queued"
        reconciler.terminate()
        assert reconciler.wait(timeout=10) == 0
        with Session(engine) as session:
            attempt = session.scalar(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id))
            assert attempt.state == "expired" and attempt.ended_at >= expiry
            assert session.get(Job, job_id).lease_token == 1

        second, second_events = spawn("worker", "--job-id", job_id, "--worker-id", second_id,
                                      "--store", str(store), "--staging-root", str(staging),
                                      "--lease-seconds", "30", "--heartbeat-seconds", "0.1", "--checkpoint-ack")
        second_spawn = event(second_events, "worker_spawned")
        reassigned_at = time.monotonic()
        ready = event(second_events, "worker_ready")
        checkpoint8 = event(second_events, "checkpoint_published")
        assert second_spawn["fencing_token"] == 2 and second_spawn["start_step"] == 4
        assert second_spawn["checkpoint_id"] == first_checkpoint["checkpoint_id"]
        assert ready["step"] == 4 and checkpoint8["step"] == 8
        with Session(engine) as session, session.begin():
            assert not finish(session, job_id, first_id, 1)
        source = first_staging / "checkpoints" / "step-000004"
        with pytest.raises(ValueError, match="lease"):
            with Session(engine) as session, session.begin():
                publish(session, job_id=job_id, worker_id=first_id, token=1,
                        checkpoint_id=str(uuid.uuid4()), parent_id=first_checkpoint["checkpoint_id"],
                        source=source, store=store)
        second.stdin.write("continue\n")
        second.stdin.flush()
        checkpoint12 = event(second_events, "checkpoint_published")
        assert checkpoint12["step"] == 12
        second.stdin.write("continue\n")
        second.stdin.flush()
        result = event(second_events, "worker_result")
        completed_at = time.monotonic()
        assert second.wait(timeout=10) == 0
        assert result["result"]["validation"] == reference.validation.model_dump()
        with Session(engine) as session, session.begin():
            assert not finish(session, job_id, second_id, 2)
            latest = latest_for_recovery(session, job_id)
            assert latest.step == 12 and latest.fencing_token == 2
            final = Path(unquote(urlsplit(latest.uri).path))
            attempts = list(session.scalars(select(ExecutionAttempt).where(
                ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
            assert [attempt.state for attempt in attempts] == ["expired", "succeeded"]
            assert session.get(Job, job_id).lease_token == 2
        original, recovered = Trainer(specification), Trainer(specification)
        restore_checkpoint(original, tmp_path / "reference/checkpoints/step-000012", trusted=True)
        restore_checkpoint(recovered, final, trusted=True)
        assert_equal(original.state_dict(), recovered.state_dict())
        restarted_reconciler, restarted_events = spawn("reconcile", "--job-id", job_id, "--interval-seconds", "0.1")
        event(restarted_events, "reconciler_started")
        time.sleep(0.3)
        restarted_reconciler.terminate()
        assert event(restarted_events, "reconciler_stopped")["job_id"] == job_id
        assert restarted_reconciler.wait(timeout=10) == 0
        with Session(engine) as session:
            assert session.get(Job, job_id).state == "succeeded"
            assert session.scalar(select(func.count()).select_from(ExecutionAttempt).where(
                ExecutionAttempt.job_id == job_id)) == 2
        stop_job = client.post("/jobs", json=specification.model_dump(mode="json")).json()["id"]
        graceful, graceful_events = spawn("worker", "--job-id", stop_job, "--worker-id", str(uuid.uuid4()),
                                          "--store", str(store), "--staging-root", str(staging),
                                          "--lease-seconds", "30", "--heartbeat-seconds", "0.1", "--checkpoint-ack")
        graceful_spawn = event(graceful_events, "worker_spawned")
        event(graceful_events, "checkpoint_published")
        graceful.terminate()
        assert event(graceful_events, "broker_stopped")["job_id"] == stop_job
        assert graceful.wait(timeout=10) == 0
        assert no_live_child(graceful_spawn["pid"])
        metrics = {"failure_to_reconciliation_seconds": detected_at - killed_at,
                   "reconciliation_to_reassignment_seconds": reassigned_at - detected_at,
                   "failure_to_completion_seconds": completed_at - killed_at,
                   "preserved_optimizer_updates": 4,
                   "first_checkpoint": first_checkpoint,
                   "recovery_copy_seconds": second_spawn["recovery_copy_seconds"],
                   "restore_seconds": ready["restore_seconds"],
                   "resumed_final_checkpoint": checkpoint12}
        print("RECOVERY_METRICS=" + json.dumps(metrics, sort_keys=True))
    finally:
        for process, stderr in processes:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            process.stdin.close()
            process.stdout.close()
            stderr.close()


@pytest.fixture
def local_supervisor_process(client, tmp_path):
    import json
    import subprocess
    import sys
    import time
    from pathlib import Path
    from sqlalchemy.orm import Session
    from tensorramp.local_supervision import enroll

    workspace = Path(__file__).resolve().parents[1]
    store, staging, logs = (tmp_path / name for name in ("supervisor-store", "supervisor-staging", "supervisor-logs"))
    for path in (store, staging, logs):
        path.mkdir()
    group_id = str(uuid.uuid4())
    processes = []
    def register(job_id, backoff=1, cpu_request=None):
        with Session(client.app.state.engine) as session, session.begin():
            enroll(session, job_id, group_id, retry_base_seconds=backoff, cpu_request=cpu_request)
    def start(*, concurrency=1, pause=1.5, watch=False, image_id=None, cpu_worker_id=None,
             scheduler_pool_id=None, group_id_override=None, store_override=None,
             staging_override=None, logs_override=None):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ["HOME"],
               "TMPDIR": str(tmp_path), "PYTHONPATH": os.pathsep.join((str(workspace / "backend"), str(workspace / "ml"))),
               "TENSORRAMP_DATABASE_URL": URL, "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        stderr = (tmp_path / f"service-{len(processes)}.stderr").open("w+")
        command = [sys.executable, "-m", "tensorramp.supervisor", "watch" if watch else "service",
             "--group-id", group_id_override or group_id,
             "--store", str(store_override or store), "--staging-root", str(staging_override or staging),
             "--log-root", str(logs_override or logs),
             "--lease-seconds", "6", "--heartbeat-seconds", "0.1", "--interval-seconds", "0.1",
             "--startup-seconds", "10", "--concurrency", str(concurrency),
             "--checkpoint-pause-seconds", str(pause)]
        if image_id is not None:
            command.extend(["--runtime", "resource-cpu" if cpu_worker_id else "linux-container", "--image-id", image_id])
        if cpu_worker_id:
            command.extend(["--cpu-worker-id", cpu_worker_id])
        if scheduler_pool_id:
            command.extend(["--scheduler-pool-id", scheduler_pool_id])
        process = subprocess.Popen(command, cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=stderr)
        processes.append((process, stderr))
        return process
    def events():
        result = []
        for path in logs.glob("*.jsonl"):
            for line in path.read_text().splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                result.append(item)
        return result
    def wait(kind, *, job_id=None, predicate=None, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for item in events():
                if (item.get("type") == kind and (job_id is None or item.get("job_id") == job_id)
                        and (predicate is None or predicate(item))):
                    return item
            time.sleep(0.05)
        details = []
        for process, stream in processes:
            if process.poll() is not None:
                stream.seek(0)
                details.append(stream.read())
        pytest.fail(f"Timed out waiting for {kind}; exited supervisor errors: {details}")
    yield register, start, wait, events, store, staging, logs, group_id
    for process, stderr in processes:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        stderr.close()


def test_supervisor_admission_is_transactionally_bounded(client, tmp_path):
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, reconcile_expired, register_worker
    from tensorramp.local_supervision import _ensure_group, _reserve, enroll
    from tensorramp.models import SupervisedJob

    engine, group_id = client.app.state.engine, str(uuid.uuid4())
    paths = [tmp_path / name for name in ("store", "staging", "logs")]
    for path in paths:
        path.mkdir()
    _ensure_group(engine, group_id, *paths, "macos-sandbox", None, 1)
    with pytest.raises(ValueError, match="configuration differs"):
        _ensure_group(engine, group_id, *paths, "macos-sandbox", None, 2)
    ids = []
    for _ in range(2):
        response = client.post("/jobs", json={
            "model_reference": "test/model", "model_revision": "revision",
            "dataset_reference": "test/data", "dataset_fingerprint": "fingerprint",
            "training_method": "lora", "seed": 42,
        })
        job_id = response.json()["id"]
        with Session(engine) as session, session.begin():
            enroll(session, job_id, group_id)
        ids.append(job_id)
    barrier = Barrier(2)
    def reserve(job_id):
        barrier.wait(timeout=10)
        return _reserve(engine, job_id, group_id, 10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        launches = list(pool.map(reserve, ids))
    launch, = [value for value in launches if value is not None]
    assert sum(value is None for value in launches) == 1
    with Session(engine) as session, session.begin():
        register_worker(session, launch["worker_id"], 0, simulated=True)
        assert claim(session, launch["job_id"], launch["worker_id"], 30, launch_id=str(uuid.uuid4())) is None
        session.get(SupervisedJob, launch["job_id"]).launch_expires_at = session.scalar(
            select(func.clock_timestamp() - text("interval '2 seconds'")))
    replacement = _reserve(engine, launch["job_id"], group_id, 10)
    assert replacement and replacement["launch_id"] != launch["launch_id"]
    with Session(engine) as session, session.begin():
        register_worker(session, replacement["worker_id"], 0, simulated=True)
        assert claim(session, launch["job_id"], launch["worker_id"], 30, launch_id=launch["launch_id"]) is None
        assert claim(session, launch["job_id"], replacement["worker_id"], 30,
                     launch_id=replacement["launch_id"]) == 1
        assert claim(session, launch["job_id"], replacement["worker_id"], 30,
                     launch_id=replacement["launch_id"]) is None
    with Session(engine) as session, session.begin():
        _expire(session, launch["job_id"])
        assert reconcile_expired(session, launch["job_id"]) == "queued"
        assert session.get(SupervisedJob, launch["job_id"]).next_attempt_at > session.scalar(
            select(func.clock_timestamp()))
    assert _reserve(engine, launch["job_id"], group_id, 10) is None


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_unattended_supervisor_worker_failure_and_competing_leader(client, tmp_path, local_supervisor_process):
    import os
    import signal
    import time
    from pathlib import Path
    from urllib.parse import unquote, urlsplit
    from sqlalchemy.orm import Session
    from tensorramp.checkpoints import latest_for_recovery, publish
    from tensorramp.leases import finish
    from tensorramp.managed_results import publish_final_result
    from tensorramp.models import ExecutionAttempt
    from tensorramp_ml.checkpoint import restore_checkpoint
    from tensorramp_ml.compare import assert_equal
    from tensorramp_ml.runner import run
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest

    register, start, wait, _, store, staging, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=12), checkpoint=CheckpointConfig(every_steps=4))
    reference_result = run(manifest, tmp_path / "supervisor-reference")
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    register(job_id)
    leader = start()
    wait("supervisor_started")
    first = wait("worker_spawned", job_id=job_id)
    checkpoint = wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
    competitor = start()
    wait("supervisor_busy")
    assert competitor.wait(timeout=10) == 0
    killed_at = time.monotonic()
    os.kill(first["pid"], signal.SIGKILL)
    reconciled = wait("attempt_reconciled", job_id=job_id, timeout=20)
    reconciled_at = time.monotonic()
    assert reconciled["state"] == "queued"
    second = wait("worker_spawned", job_id=job_id, predicate=lambda e: e["fencing_token"] == 2, timeout=20)
    reassigned_at = time.monotonic()
    assert second["start_step"] == 4 and second["checkpoint_id"] == checkpoint["checkpoint_id"]
    wait("worker_completed", job_id=job_id, timeout=30)
    completed_at = time.monotonic()
    engine = client.app.state.engine
    with Session(engine) as session:
        job = session.get(Job, job_id)
        assert job.state == "succeeded"
        latest = latest_for_recovery(session, job_id)
        path = Path(unquote(urlsplit(latest.uri).path))
        attempts = list(session.scalars(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
        assert [attempt.state for attempt in attempts] == ["expired", "succeeded"]
    reference, recovered = Trainer(manifest), Trainer(manifest)
    restore_checkpoint(reference, tmp_path / "supervisor-reference/checkpoints/step-000012", trusted=True)
    restore_checkpoint(recovered, path, trusted=True)
    assert_equal(reference.state_dict(), recovered.state_dict())
    with Session(engine) as session, session.begin():
        assert not finish(session, job_id, first["worker_id"], 1)
    source = next(p for p in staging.iterdir() if (p / "checkpoints/step-000004").is_dir())
    with pytest.raises(ValueError, match="lease"):
        with Session(engine) as session, session.begin():
            publish(session, job_id=job_id, worker_id=first["worker_id"], token=1,
                    checkpoint_id=str(uuid.uuid4()), parent_id=checkpoint["checkpoint_id"],
                    source=source / "checkpoints/step-000004", store=store)
    with pytest.raises(ValueError, match="Conflicting managed result"):
        with Session(engine) as session, session.begin():
            publish_final_result(session, job_id=job_id, worker_id=first["worker_id"], token=1,
                                 checkpoint_id=latest.id, validation=reference_result.validation.model_dump(mode="json"))
    print("SUPERVISION_SAMPLE", {"failure_to_reconciliation_seconds": reconciled_at - killed_at,
                                  "reconciliation_to_reassignment_seconds": reassigned_at - reconciled_at,
                                  "failure_to_completion_seconds": completed_at - killed_at,
                                  "preserved_optimizer_updates": 4})
    leader.terminate()
    assert leader.wait(timeout=15) == 0


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_unattended_supervisor_restarts_after_broker_and_supervisor_death(client, local_supervisor_process):
    import os
    import signal
    from sqlalchemy.orm import Session
    from tensorramp.models import ExecutionAttempt
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    register, start, wait, _, _, _, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=12), checkpoint=CheckpointConfig(every_steps=4))
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    register(job_id)
    first_service = start()
    broker = wait("broker_started", job_id=job_id)
    wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
    os.kill(broker["pid"], signal.SIGKILL)
    first_service.kill()
    assert first_service.wait(timeout=10) == -9
    second_service = start()
    replacement = wait("worker_spawned", job_id=job_id, predicate=lambda e: e["fencing_token"] == 2, timeout=25)
    assert replacement["start_step"] == 4
    wait("worker_completed", job_id=job_id, timeout=30)
    with Session(client.app.state.engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
        attempts = list(session.scalars(select(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id).order_by(ExecutionAttempt.fencing_token)))
        assert [a.state for a in attempts] == ["expired", "succeeded"]
    second_service.terminate()
    assert second_service.wait(timeout=15) == 0


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_project_local_watcher_restarts_supervisor_without_duplicate_execution(client, local_supervisor_process):
    import os
    import signal
    from sqlalchemy.orm import Session
    from tensorramp.models import ExecutionAttempt
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    register, start, wait, _, _, _, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=12), checkpoint=CheckpointConfig(every_steps=4))
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    register(job_id)
    watcher = start(watch=True)
    first = wait("supervisor_process_started", predicate=lambda e: e["restart_count"] == 0)
    wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
    os.kill(first["pid"], signal.SIGKILL)
    restarted = wait("supervisor_process_started", predicate=lambda e: e["restart_count"] == 1, timeout=15)
    assert restarted["pid"] != first["pid"]
    wait("worker_completed", job_id=job_id, timeout=30)
    with Session(client.app.state.engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
        assert session.scalar(select(func.count()).select_from(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id)) == 1
    watcher.terminate()
    assert watcher.wait(timeout=20) == 0


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_supervisor_failure_isolation_and_persistent_retry_backoff(client, local_supervisor_process):
    import time
    from sqlalchemy.orm import Session
    from tensorramp.leases import claim, register_worker
    from tensorramp.models import SupervisedJob
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    register, start, wait, _, _, _, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=4), checkpoint=CheckpointConfig(every_steps=4))
    payload = manifest.model_dump(mode="json")
    bad = client.post("/jobs", json={**payload, "model_reference": "unsupported/model"}).json()["id"]
    good = client.post("/jobs", json=payload).json()["id"]
    register(bad, backoff=4)
    register(good)
    engine = client.app.state.engine
    with Session(engine) as session, session.begin():
        session.get(Job, bad).max_attempts = 2
        worker = str(uuid.uuid4())
        register_worker(session, worker, 0, simulated=True)
        assert claim(session, bad, worker, 6) is None
    service = start(concurrency=2, pause=0)
    wait("broker_exited", job_id=bad)
    service.terminate()
    assert service.wait(timeout=15) == 0
    with Session(engine) as session:
        item = session.get(SupervisedJob, bad)
        assert item.launch_count == 1
        assert item.next_attempt_at > session.scalar(select(func.clock_timestamp()))
    restarted = start(concurrency=2, pause=0)
    time.sleep(0.3)
    with Session(engine) as session:
        assert session.get(SupervisedJob, bad).launch_count == 1
    wait("broker_started", job_id=bad, predicate=lambda e: e["launch_count"] == 2, timeout=12)
    wait("worker_completed", job_id=good, timeout=20)
    wait("attempts_exhausted", job_id=bad, timeout=20)
    with Session(engine) as session:
        assert session.get(Job, bad).state == "failed"
        assert session.get(SupervisedJob, bad).launch_count == 2
        assert session.get(Job, good).state == "succeeded"
    restarted.terminate()
    assert restarted.wait(timeout=15) == 0


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_supervisor_graceful_shutdown_is_recoverable(client, local_supervisor_process):
    from sqlalchemy.orm import Session
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    register, start, wait, _, _, _, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=8), checkpoint=CheckpointConfig(every_steps=4))
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    register(job_id)
    service = start()
    wait("checkpoint_published", job_id=job_id, predicate=lambda e: e["step"] == 4)
    service.terminate()
    assert service.wait(timeout=15) == 0
    wait("broker_stopped", job_id=job_id)
    restarted = start()
    worker = wait("worker_spawned", job_id=job_id, predicate=lambda e: e["fencing_token"] == 2, timeout=20)
    assert worker["start_step"] == 4
    wait("worker_completed", job_id=job_id, timeout=25)
    with Session(client.app.state.engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
    restarted.terminate()
    assert restarted.wait(timeout=15) == 0


@pytest.mark.skipif(not os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID"), reason="local CPU worker image not configured")
def test_unattended_supervisor_runs_isolated_linux_container(client, local_supervisor_process):
    from sqlalchemy.orm import Session
    from tensorramp.models import ManagedResult

    register, start, wait, _, _, _, _, _ = local_supervisor_process
    image = os.environ["TENSORRAMP_TEST_WORKER_IMAGE_ID"]
    manifest = _linux_worker_manifest(image, steps=4, checkpoint_every=4)
    job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
    register(job_id)
    service = start(image_id=image, pause=0)
    spawned = wait("worker_spawned", job_id=job_id, timeout=30)
    assert spawned["container_id"]
    wait("worker_completed", job_id=job_id, timeout=45)
    with Session(client.app.state.engine) as session:
        assert session.get(Job, job_id).state == "succeeded"
        assert session.scalar(select(ManagedResult).where(ManagedResult.job_id == job_id)) is not None
    service.terminate()
    assert service.wait(timeout=15) == 0


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_supervisor_runs_multiple_jobs_with_bounded_concurrency(client, local_supervisor_process):
    import time
    from sqlalchemy.orm import Session
    from tensorramp.models import ExecutionAttempt
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    register, start, wait, events, _, _, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=8), checkpoint=CheckpointConfig(every_steps=4))
    ids = []
    for _ in range(3):
        job_id = client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"]
        register(job_id)
        ids.append(job_id)
    service = start(concurrency=2)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        launched = [item for item in events() if item.get("type") == "broker_started"]
        if len(launched) >= 2:
            break
        time.sleep(0.05)
    assert len(launched) == 2
    for job_id in ids:
        wait("worker_completed", job_id=job_id, timeout=30)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len([e for e in events() if e.get("type") == "broker_exited"]) < 3:
        time.sleep(0.05)
    active = set()
    for event in events():
        if event.get("type") == "broker_started":
            active.add(event["launch_id"])
            assert len(active) <= 2
        elif event.get("type") == "broker_exited":
            active.discard(event["launch_id"])
    with Session(client.app.state.engine) as session:
        assert all(session.get(Job, job_id).state == "succeeded" for job_id in ids)
        assert session.scalar(select(func.count()).select_from(ExecutionAttempt).where(
            ExecutionAttempt.job_id.in_(ids))) == 3
    service.terminate()
    assert service.wait(timeout=15) == 0


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS sandbox required")
def test_supervisor_recovers_one_job_while_another_completes(client, local_supervisor_process):
    import os
    import signal
    import time
    from sqlalchemy.orm import Session
    from tensorramp.models import ExecutionAttempt
    from tensorramp_ml.spec import CheckpointConfig, TrainingConfig
    from tensorramp_ml.training import make_manifest

    register, start, wait, _, _, _, _, _ = local_supervisor_process
    manifest = make_manifest(TrainingConfig(steps=8), checkpoint=CheckpointConfig(every_steps=4))
    ids = [client.post("/jobs", json=manifest.model_dump(mode="json")).json()["id"] for _ in range(2)]
    for job_id in ids:
        register(job_id)
    service = start(concurrency=2)
    worker = wait("worker_spawned", job_id=ids[0])
    wait("checkpoint_published", job_id=ids[0], predicate=lambda e: e["step"] == 4)
    killed_at = time.monotonic()
    os.kill(worker["pid"], signal.SIGKILL)
    wait("worker_completed", job_id=ids[1], timeout=30)
    other_completed_at = time.monotonic()
    replacement = wait("worker_spawned", job_id=ids[0], predicate=lambda e: e["fencing_token"] == 2, timeout=20)
    assert replacement["start_step"] == 4
    wait("worker_completed", job_id=ids[0], timeout=25)
    recovered_at = time.monotonic()
    with Session(client.app.state.engine) as session:
        assert [session.get(Job, job_id).state for job_id in ids] == ["succeeded", "succeeded"]
        assert session.scalar(select(func.count()).select_from(ExecutionAttempt).where(
            ExecutionAttempt.job_id.in_(ids))) == 3
    print("CONCURRENT_SUPERVISION_SAMPLE", {"other_job_completion_after_failure_seconds": other_completed_at - killed_at,
                                             "failed_job_recovery_seconds": recovered_at - killed_at,
                                             "completed_jobs": 2, "preserved_optimizer_updates": 4})
    service.terminate()
    assert service.wait(timeout=15) == 0

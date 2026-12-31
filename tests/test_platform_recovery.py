"""Backup and restore into a second, empty PostgreSQL server. The whole way with a lost platform and real jobs: scripts/recovery_drill.py."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import comparison_support
from console_support import make_account, open_for, request, key, start, target, tenant, Person
from observability_support import ROOT, disposable_postgres
from tensorramp.snapshot_lifecycle import register_store

sys.path.insert(0, str(ROOT / "scripts"))
import platform_recovery as recovery  # noqa: E402
from platform_recovery import RecoveryError  # noqa: E402

HEAD = "0035"
WORD = "a passphrase for this test"
KEY = b"k" * 64


@pytest.fixture(scope="module")
def servers():
    with disposable_postgres() as first, disposable_postgres(monitoring=False) as second:
        yield first, second


@pytest.fixture
def original(servers, tmp_path):
    """A small platform: one checkpoint in its store, one evidence file, one MLflow run, one signed-in person, one remote worker."""
    server = servers[0]
    database = server.database()
    engine = create_engine(server.url(database))
    home, root = tmp_path / "platform/development", tmp_path
    (home / "store").mkdir(parents=True)
    register_store(engine, home / "store")
    worker, group = target(engine)
    ours = tenant(engine)
    from fastapi.testclient import TestClient
    from tensorramp.console_api import create_console
    with TestClient(create_console(server.url(database))) as client:
        job = Person(client, engine, "operator", [ours]).post("jobs", request(ours, group), key()).json()["job_id"]
    _, token = start(engine, group, worker)
    checkpoint = home / "store" / f"checkpoint-{uuid.uuid4()}"
    checkpoint.mkdir()
    (checkpoint / "state.pt").write_bytes(os.urandom(5000))
    evidence = root / "evidence folder/result one.json"
    evidence.parent.mkdir()
    evidence.write_text('{"a": 1}')
    records = [{"path": "state.pt", "sha256": recovery.digest(checkpoint / "state.pt"), "bytes": 5000}]
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        attempt = connection.scalar(text("SELECT id FROM execution_attempts WHERE job_id = :job"), {"job": job})
        connection.execute(text("""INSERT INTO managed_checkpoints (id, job_id, attempt_id, worker_id, fencing_token, step, format_version, metadata_sha256, artifact_manifest, uri)
            VALUES (:id, :job, :attempt, :worker, :token, 4, '1', repeat('0', 64), CAST(:records AS json), :uri)"""),
                           {"id": str(uuid.uuid4()), "job": job, "attempt": attempt, "worker": worker, "token": token, "records": json.dumps(records), "uri": checkpoint.as_uri()})
        connection.execute(text("INSERT INTO artifacts (id, job_id, uri, sha256) VALUES (:id, :job, :uri, :hash)"),
                           {"id": str(uuid.uuid4()), "job": job, "uri": evidence.as_uri(), "hash": recovery.digest(evidence)})
        connection.execute(text("UPDATE supervisor_groups SET store = :store"), {"store": str(home / "store")})
    with Session(engine) as session, session.begin():
        from tensorramp import worker_identity
        worker_identity.invite(session, 600)
    account, _ = make_account(engine)
    open_for(engine, account)
    tracking = root / "mlflow"
    (tracking / "artifacts/1").mkdir(parents=True)
    (tracking / "artifacts/1/model.txt").write_text("m")
    with sqlite3.connect(tracking / "mlflow.db") as mlflow:
        mlflow.execute("CREATE TABLE runs (run_uuid TEXT, artifact_uri TEXT)")
        mlflow.execute("CREATE TABLE experiments (artifact_location TEXT)")
        mlflow.execute("INSERT INTO runs VALUES ('r', ?)", (f"{(tracking / 'artifacts').as_uri()}/1",))
        mlflow.execute("INSERT INTO runs VALUES ('raw', ?)", (f"file://{tracking}/artifacts/1",))
        mlflow.execute("INSERT INTO experiments VALUES (?)", (f"{tracking}/artifacts",))
    engine.dispose()

    def save(name="backup", **changes):
        secret = root / "env"
        secret.write_text("PASSWORD=very-secret-value\n")
        return recovery.back_up(**{**dict(url=server.url(database), container=server.container, owner="tensorramp", target=root / name, root=root, tracking=tracking,
                                          secret_files=[("env", secret)], passphrase=WORD, environment="development", mlflow_version="1", key=KEY), **changes}), root / name
    return save, server, database, job, checkpoint, evidence, tracking


def put_back(server, folder, home, database=None, **changes):
    database = database or "r" + uuid.uuid4().hex[:10]
    return recovery.restore(folder, **{**dict(url=server.url(database), container=server.container, owner="tensorramp", home=home / "platform/restored", tracking=home / "mlflow-restored", head=HEAD,
                                              known_revisions={HEAD}, mlflow_version="1", key=KEY), **changes}), database


def state(server, database):
    engine = create_engine(server.url(database))
    with engine.connect() as connection:
        found = recovery.fingerprints(connection)
    engine.dispose()
    return found


def test_a_platform_comes_back_on_another_server(servers, original, tmp_path):
    save, first, database, job, checkpoint, evidence, tracking = original
    before = state(first, database)
    manifest, folder = save()
    assert state(first, database) == before, "a backup changes nothing"
    # The originals are gone, so nothing can secretly still read them.
    shutil.rmtree(checkpoint)
    evidence.unlink()
    shutil.rmtree(tracking)
    found, restored = put_back(servers[1], folder, tmp_path)
    after = state(servers[1], restored)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"public." + name for name in ("artifacts", "console_audit_events", "console_sessions", "managed_checkpoints", "snapshot_stores", "supervisor_groups", "worker_identities")}
    assert (found["sessions_ended"], found["worker_identities_revoked"], found["migrate"]) == (2, 1, False)
    compared, problems = recovery.verify(servers[1].url(restored))
    assert (compared, problems) == (2, [])
    home = (tmp_path / "platform/restored").resolve()
    sql = lambda statement: servers[1].sql(statement, restored)  # noqa: E731
    assert sql("SELECT uri FROM managed_checkpoints") == (home / "store" / checkpoint.name).as_uri()
    assert (home / "evidence/evidence folder/result one.json").read_text() == '{"a": 1}'
    info = (home / "store").stat()
    assert sql("SELECT root || '|' || device || '|' || inode FROM snapshot_stores") == f"{home / 'store'}|{info.st_dev}|{info.st_ino}"
    assert sql("SELECT count(*) FROM console_sessions WHERE ended_at IS NULL") == "0" and sql("SELECT action FROM console_audit_events ORDER BY id DESC LIMIT 1") == "platform_restored"
    with sqlite3.connect(tmp_path / "mlflow-restored/mlflow.db") as mlflow:
        new = (tmp_path / "mlflow-restored").resolve()
        assert mlflow.execute("SELECT artifact_uri FROM runs").fetchall() == [(f"{new.as_uri()}/artifacts/1",), (f"file://{new}/artifacts/1",)]
        assert mlflow.execute("SELECT artifact_location FROM experiments").fetchall() == [(f"{new}/artifacts",)]
    assert all(path.stat().st_mode & 0o077 == 0 for path in [folder, *folder.rglob("*"), *home.rglob("*")])
    with pytest.raises(AssertionError, match="cannot be changed"):  # the guards of finished records work again
        servers[1].sql("UPDATE console_audit_events SET reason = 'x'", restored)


def test_secrets_are_encrypted_or_left_out(original, tmp_path):
    save, *_ = original
    manifest, folder = save()
    assert manifest["secrets"] == {"names": ["env"], "included": True}
    assert not any(b"very-secret-value" in path.read_bytes() for path in folder.rglob("*") if path.is_file())
    with pytest.raises(RecoveryError, match="passphrase is wrong"):
        recovery.restore_secrets(folder, WORD + "x", tmp_path / "no")
    assert recovery.restore_secrets(folder, WORD, tmp_path / "secrets") == ["env"] and "very-secret-value" in (tmp_path / "secrets/env").read_text()
    with pytest.raises(FileExistsError):
        recovery.restore_secrets(folder, WORD, tmp_path / "secrets")
    assert save("plain", passphrase=None)[0]["secrets"] == {"names": ["env"], "included": False} and not (tmp_path / "plain/secrets.enc").exists()
    with pytest.raises(RecoveryError, match="12 characters"):
        save("weak", passphrase="short")
    assert not (tmp_path / "weak").exists() and not (tmp_path / "weak.partial").exists()
    with pytest.raises(RecoveryError, match="outside"):
        (tmp_path / "evil").mkdir()
        (tmp_path / "evil/secrets.enc").write_bytes(recovery.seal({"../escaped": b"x"}, WORD))
        recovery.restore_secrets(tmp_path / "evil", WORD, tmp_path / "target")
    assert not (tmp_path / "escaped").exists()


@pytest.mark.parametrize("damage", ["changed", "missing", "added", "link", "manifest", "outside", "format"])
def test_a_damaged_or_altered_backup_is_refused_before_anything_is_written(servers, original, tmp_path, damage):
    save, *_ = original
    _, folder = save()
    expected, manifest = recovery.digest(folder / "manifest.json"), folder / "manifest.json"
    content = json.loads(manifest.read_text())
    if damage == "changed":
        with (folder / "database.dump").open("r+b") as stream:
            stream.seek(200)
            stream.write(b"\x00\x01")
    elif damage == "missing":
        (folder / "mlflow/mlflow.db").unlink()
    elif damage == "added":
        (folder / "extra").write_text("x")
    elif damage == "link":
        (folder / "extra").symlink_to("/etc/passwd")
    elif damage == "manifest":
        manifest.write_text(json.dumps({**content, "environment": "x"}))
    elif damage == "outside":
        manifest.write_text(json.dumps({**content, "files": {**content["files"], "../../x": [0, "0"]}}))
    else:
        manifest.write_text(json.dumps({**content, "format": 2}))
    count = servers[1].sql("SELECT count(*) FROM pg_database", "postgres")
    with pytest.raises(RecoveryError):
        put_back(servers[1], folder, tmp_path, expected=expected if damage == "manifest" else None)
    assert servers[1].sql("SELECT count(*) FROM pg_database", "postgres") == count and not (tmp_path / "platform/restored").exists()


def test_a_restore_never_replaces_anything_and_a_failed_one_leaves_nothing(servers, original, tmp_path, monkeypatch):
    save, *_ = original
    _, folder = save()
    _, database = put_back(servers[1], folder, tmp_path)
    kept = state(servers[1], database)
    with pytest.raises(RecoveryError, match="already holds files"):
        put_back(servers[1], folder, tmp_path)
    with pytest.raises(RecoveryError, match="exists already"):
        put_back(servers[1], folder, tmp_path / "other", database)
    assert state(servers[1], database) == kept
    with pytest.raises(RecoveryError, match="newer version"):
        put_back(servers[1], folder, tmp_path / "other", known_revisions={"0001"})
    with pytest.raises(RecoveryError, match="needs MLflow"):
        put_back(servers[1], folder, tmp_path / "other", mlflow_version="2")
    monkeypatch.setattr(recovery, "_rewrite", lambda *_: 1 / 0)
    count = servers[1].sql("SELECT count(*) FROM pg_database", "postgres")
    with pytest.raises(ZeroDivisionError):
        put_back(servers[1], folder, tmp_path / "other")
    assert servers[1].sql("SELECT count(*) FROM pg_database", "postgres") == count and not (tmp_path / "other/platform/restored").exists() and not (tmp_path / "other/mlflow-restored").exists()


def test_a_replaced_backup_is_refused_although_its_own_hashes_fit(servers, original, tmp_path):
    save, *_ = original
    _, folder = save()
    printed = recovery.digest(folder / "manifest.json")
    content = json.loads((folder / "manifest.json").read_text())
    (folder / "database.dump").write_bytes(b"another database")
    content["files"]["database.dump"] = [16, recovery.digest(folder / "database.dump")]
    (folder / "manifest.json").write_text(json.dumps(content))
    assert recovery.check(folder), "the backup agrees with itself"
    for proof in ({}, {"key": b"x" * 64}, {"expected": printed}, {"key": None}):
        with pytest.raises(RecoveryError, match="not made with this key|not the expected one"):
            put_back(servers[1], folder, tmp_path, **proof) if proof != {"key": None} else recovery.prove(folder, key=KEY)
    (folder / "manifest.proof").unlink()
    with pytest.raises(RecoveryError, match="Nothing proves"):
        put_back(servers[1], folder, tmp_path)
    assert not (tmp_path / "platform/restored").exists()


def test_a_killed_restore_opens_nothing_and_can_be_repeated(servers, original, tmp_path):
    save, *_ = original
    _, folder = save()
    database, home = "r" + uuid.uuid4().hex[:10], tmp_path / "platform/restored"
    home.mkdir(parents=True)
    # Killed after the files are there, with all sessions and identities of the backup still valid.
    program = """if True:
        import json, os, sys
        from pathlib import Path
        sys.path.insert(0, "scripts")
        import platform_recovery as recovery
        recovery._rewrite = lambda *_: os._exit(9)
        o = json.load(sys.stdin)
        recovery.restore(Path(o.pop("folder")), home=Path(o.pop("home")), tracking=Path(o.pop("tracking")), known_revisions={o["head"]}, key=o.pop("key").encode(), **o)
    """
    given = {"folder": str(folder), "url": servers[1].url(database), "container": servers[1].container, "owner": "tensorramp", "home": str(home),
             "tracking": str(tmp_path / "mlflow-restored"), "head": HEAD, "mlflow_version": "1", "key": KEY.decode()}
    done = subprocess.run([sys.executable, "-c", program], input=json.dumps(given), text=True, capture_output=True, cwd=ROOT, timeout=60)
    assert done.returncode == 9, done.stderr[-2000:]
    names = servers[1].sql("SELECT string_agg(datname, ' ') FROM pg_database", "postgres").split()
    assert database not in names and database + "_restoring" in names and list(home.rglob("state.pt"))
    assert recovery.unfinished(home, servers[1].url(database))
    found, _ = put_back(servers[1], folder, tmp_path, database)
    assert found["sessions_ended"] == 2 and not recovery.unfinished(home, servers[1].url(database))
    assert recovery.verify(servers[1].url(database)) == (2, []) and not (home / recovery.MARK).exists()
    assert database + "_restoring" not in servers[1].sql("SELECT string_agg(datname, ' ') FROM pg_database", "postgres").split()


def test_a_restore_whose_files_do_not_fit_the_database_leaves_nothing(servers, original, tmp_path, monkeypatch):
    save, *_ = original
    _, folder = save()
    monkeypatch.setattr(recovery, "verify", lambda *_, **__: (2, ["checkpoint x"]))
    count = servers[1].sql("SELECT count(*) FROM pg_database", "postgres")
    with pytest.raises(RecoveryError, match="not as the database records"):
        put_back(servers[1], folder, tmp_path)
    assert servers[1].sql("SELECT count(*) FROM pg_database", "postgres") == count and not (tmp_path / "platform/restored").exists()


@pytest.mark.parametrize("missing", ["artifact of the store", "nothing"])
def test_files_left_out_on_purpose_hide_no_other_missing_file(servers, original, tmp_path, missing):
    """A backup without evidence used to be restored whatever else it lacked. Older backups were not checked when they were made."""
    save, server, database, job, checkpoint, _, _ = original
    report = checkpoint.parent / "report.json"
    report.write_text("{}")
    engine = create_engine(server.url(database))
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO artifacts (id, job_id, uri, sha256) VALUES (:id, :job, :uri, :hash)"),
                           {"id": str(uuid.uuid4()), "job": job, "uri": report.as_uri(), "hash": recovery.digest(report)})
    engine.dispose()
    manifest, folder = save(evidence=False)
    assert len(manifest["left_out"]) == 1
    if missing == "nothing":
        assert put_back(servers[1], folder, tmp_path)[0]["left_out"] == 1
        return
    (folder / "stores/0/report.json").unlink()
    listed = json.loads((folder / "manifest.json").read_text())
    del listed["files"]["stores/0/report.json"]
    (folder / "manifest.json").write_text(json.dumps(listed))
    (folder / "manifest.proof").write_text(recovery.proof(KEY, folder) + "\n")
    count = servers[1].sql("SELECT count(*) FROM pg_database", "postgres")
    with pytest.raises(RecoveryError, match="not as the database records"):
        put_back(servers[1], folder, tmp_path)
    assert servers[1].sql("SELECT count(*) FROM pg_database", "postgres") == count and not (tmp_path / "platform/restored").exists()


@pytest.mark.parametrize("place", ["store", "evidence"])
@pytest.mark.parametrize("name", comparison_support.NAMES)
def test_an_archive_of_a_comparison_must_have_its_recorded_hash(servers, original, tmp_path, name, place):
    """Both comparison tables record a hash, and both ways only looked whether the file is there. Found by Codex."""
    save, server, database, _, checkpoint, evidence, _ = original
    folder = {"store": checkpoint.parent, "evidence": evidence.parent}[place]
    for each in comparison_support.NAMES:
        (folder / each).write_bytes(comparison_support.archive(each))
    engine = create_engine(server.url(database))
    comparison_support.add_pair(engine, {each: (folder / each).as_uri() for each in comparison_support.NAMES})
    engine.dispose()
    _, good = save()
    # A signed backup from before this check, with the damaged archive in it.
    older = shutil.copytree(good, tmp_path / "older")
    copy, = older.rglob(name)
    copy.write_bytes(comparison_support.spoiled(copy.read_bytes()))
    listed = json.loads((older / "manifest.json").read_text())
    listed["files"][copy.relative_to(older).as_posix()] = [copy.stat().st_size, recovery.digest(copy)]
    (older / "manifest.json").write_text(json.dumps(listed))
    (older / "manifest.proof").write_text(recovery.proof(KEY, older) + "\n")
    count = servers[1].sql("SELECT count(*) FROM pg_database", "postgres")
    with pytest.raises(RecoveryError, match="not as the database records"):
        put_back(servers[1], older, tmp_path)
    assert servers[1].sql("SELECT count(*) FROM pg_database", "postgres") == count and not (tmp_path / "platform/restored").exists()
    # No new backup of a platform with such an archive. The valid one from before still restores.
    (folder / name).write_bytes(comparison_support.spoiled((folder / name).read_bytes()))
    with pytest.raises(RecoveryError, match="missing or changed, first: " + name):
        save("second")
    assert not (tmp_path / "second").exists()
    put_back(servers[1], good, tmp_path)


def test_an_incomplete_platform_gives_no_backup(original, tmp_path):
    save, server, database, job, checkpoint, evidence, tracking = original
    evidence.rename(evidence.with_suffix(".away"))
    with pytest.raises(RecoveryError, match="is missing"):
        save()
    assert save("without", evidence=False)[0]["left_out"] == [evidence.as_uri()]
    evidence.with_suffix(".away").rename(evidence)
    (checkpoint / "link").symlink_to("/etc/passwd")
    with pytest.raises(RecoveryError, match="link"):
        save()
    shutil.rmtree(checkpoint)
    with pytest.raises(RecoveryError, match="would be incomplete"):
        save()
    assert not list(tmp_path.glob("*.partial")) and not (tmp_path / "backup").exists()


@pytest.mark.parametrize("damage", ["checkpoint missing", "checkpoint changed", "evidence changed", "evidence of the store missing"])
def test_a_backup_holds_every_file_the_database_names_unchanged(original, tmp_path, damage):
    """Looking only for the folder of a checkpoint let a backup pass that no restore accepts."""
    save, server, database, job, checkpoint, evidence, _ = original
    if damage == "checkpoint missing":
        (checkpoint / "state.pt").unlink()
    elif damage == "checkpoint changed":
        (checkpoint / "state.pt").write_bytes(b"x" * 5000)
    elif damage == "evidence changed":
        evidence.write_text('{"a": 2}')
    else:
        engine = create_engine(server.url(database))
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO artifacts (id, job_id, uri, sha256) VALUES (:id, :job, :uri, repeat('0', 64))"),
                               {"id": str(uuid.uuid4()), "job": job, "uri": (checkpoint.parent / "report.json").as_uri()})
        engine.dispose()
    with pytest.raises(RecoveryError, match="would be incomplete"):
        save()
    assert not list(tmp_path.glob("*.partial")) and not (tmp_path / "backup").exists()


@pytest.mark.parametrize("made_with, installed, fits", [("2.22.1", "2.22.1", True), ("2.22.1", "2.22.5", True), ("2.22.5", "2.22.1", False), ("2.22.1", "2.23.0", False),
                                                        ("2.22.1", "3.22.1", False), ("1", "2", False), ("1", "1", True), ("2.22.1", "2.22.5rc1", False), (None, "2.22.5", False)])
def test_a_backup_fits_the_same_mlflow_or_a_newer_patch_of_it(made_with, installed, fits):
    """Security updates must not make older backups useless. MLflow changes its database only with a new minor version."""
    assert recovery.mlflow_fits(made_with, installed) is fits

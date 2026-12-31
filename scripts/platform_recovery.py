"""Complete backup of a platform and its restoration next to, or instead of, the original. Used by scripts/local_platform.py.

A backup is one private folder: database, checkpoints, registered evidence files, MLflow, settings, and a manifest with the SHA-256 of
every file and a fingerprint of every table. Passwords and keys are left out, or go into one file encrypted with a passphrase.

The order makes a backup of a running platform consistent: the database first, in one snapshot, then the files. A file that is newer
than the database is an unused extra; a file the database names but that is gone or changed ends the backup. MLflow comes last, so at worst the
database does not yet know that a run was delivered, and delivering it again changes nothing.

A restore writes only into an empty environment. It never replaces, merges or deletes anything that existed before.
Guide: docs/BACKUP_AND_RECOVERY.md
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from sqlalchemy import create_engine, text

FORMAT = 1
MAGIC = b"TENSORRAMP-SECRETS-1\n"
SKIPPED_SCHEMAS = ("pg_catalog", "information_schema")
# table: column with the address of one file or checkpoint folder
ADDRESSES = {"artifacts": "uri", "experiment_comparisons": "bundle_uri", "experiment_comparison_pairs": "bundle_uri", "inference_benchmarks": "archive_uri",
             "managed_checkpoints": "uri", "snapshot_reservations": "uri"}
MLFLOW_ADDRESSES = {"experiments": "artifact_location", "runs": "artifact_uri", "model_versions": "source", "logged_models": "artifact_location"}


class RecoveryError(Exception):
    """The backup or restore cannot go on. Nothing that existed before was changed."""


def digest(path):
    found = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1 << 20):
            found.update(block)
    return found.hexdigest()


def file_path(uri):
    parts = urlsplit(uri)
    if parts.scheme != "file" or parts.netloc or parts.query or parts.fragment:
        raise RecoveryError("The database names a file that is not on this machine")
    return Path(unquote(parts.path))


def _copy(source, target):
    """One ordinary file, without following a link, private, and equal to what was read."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as reader, os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as writer:
        shutil.copyfileobj(reader, writer, 1 << 20)
        writer.flush()
        os.fsync(writer.fileno())


def _private(folder):
    for path in (folder, *folder.rglob("*")):
        path.chmod(0o700 if path.is_dir() else 0o600)


def _tree(source, target):
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise RecoveryError(f"A link was found where only files belong: {path.name}")
        if path.is_file():
            _copy(path, target / path.relative_to(source))


def fingerprints(connection):
    """{table: [rows, fingerprint]} of the whole database, independent of the order of rows."""
    connection.execute(text("SET LOCAL timezone = 'UTC'"))
    connection.execute(text("SET LOCAL datestyle = 'ISO, YMD'"))
    names = connection.execute(text("SELECT quote_ident(schemaname) || '.' || quote_ident(tablename) FROM pg_tables WHERE schemaname <> ALL(:skipped) ORDER BY 1"),
                               {"skipped": list(SKIPPED_SCHEMAS)}).scalars().all()
    return {name: [int(rows), str(total)] for name in names for rows, total in connection.execute(text(
        f"SELECT count(*), coalesce(sum(hashtextextended(t::text, 7)::numeric), 0) FROM {name} t")).all()}


# Secrets --------------------------------------------------------------------------------------------------------------

def _key(passphrase, salt):
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    if len(passphrase) < 12:
        raise RecoveryError("The passphrase needs at least 12 characters")
    return Argon2id(salt=salt, length=32, iterations=3, lanes=4, memory_cost=256 * 1024).derive(passphrase.encode())


def seal(files, passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    content = json.dumps({name: base64.b64encode(value).decode() for name, value in files.items()}).encode()
    return MAGIC + salt + nonce + AESGCM(_key(passphrase, salt)).encrypt(nonce, content, MAGIC)


def unseal(sealed, passphrase):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not sealed.startswith(MAGIC):
        raise RecoveryError("This is not a file with encrypted secrets")
    rest = sealed[len(MAGIC):]
    try:
        content = AESGCM(_key(passphrase, rest[:16])).decrypt(rest[16:28], rest[28:], MAGIC)
    except InvalidTag:
        raise RecoveryError("The passphrase is wrong, or the file was changed") from None
    return {name: base64.b64decode(value) for name, value in json.loads(content).items()}


def proof(key, folder):
    """What only the holder of the key can make for this manifest, which in turn names the SHA-256 of every file."""
    return hmac.new(key, b"tensorramp-backup-manifest-1\n" + (folder / "manifest.json").read_bytes(), hashlib.sha256).hexdigest()


def prove(folder, *, expected=None, key=None, unproven=False):
    """Refuse a backup nobody vouches for: a manifest inside a backup cannot show that the whole was not replaced."""
    path = folder / "manifest.proof"
    if expected:
        return  # check() compares it
    if not (folder / "manifest.json").is_file():
        raise RecoveryError("There is no manifest; this is not a complete backup")
    if key and path.is_file() and not path.is_symlink():
        if not hmac.compare_digest(path.read_text().strip(), proof(key, folder)):
            raise RecoveryError("This backup was not made with this key, or it was changed. Nothing was restored")
    elif not unproven:
        raise RecoveryError("Nothing proves where this backup comes from. Give the hash printed with it (--manifest), or the key of the platform that made it (--key)")


def _relative(name):
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or any(part in ("..", ".") for part in path.parts) or "\\" in name or "\0" in name:
        raise RecoveryError("The backup names a file outside its folder")
    return Path(*path.parts)


def restore_secrets(folder, passphrase, target):
    """Into a new private folder. A person moves what is needed; nothing in use is replaced."""
    files = unseal((folder / "secrets.enc").read_bytes(), passphrase)
    target.mkdir(mode=0o700, parents=True)
    for name, value in files.items():
        path = target / _relative(name)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(value)
    return sorted(files)


# Backup ---------------------------------------------------------------------------------------------------------------

def _complete(work, manifest, named, hashes):
    """Every file the database names is in the copy, and equal to the hash recorded for it. Files left out on purpose are listed instead."""
    def place(uri):
        path = file_path(uri)
        for store in manifest["stores"]:
            if Path(store["root"]) in path.parents:
                return work / store["folder"] / path.relative_to(store["root"])
        return work / "evidence" / manifest["evidence"][uri]
    wrong = [file_path(uri).name for uri, sha256 in {**dict.fromkeys(named), **dict(hashes)}.items() if uri not in manifest["left_out"]
             and (not place(uri).is_file() or (sha256 and digest(place(uri)) != sha256))]
    if wrong:
        raise RecoveryError(f"{len(wrong)} files that the database names are missing or changed, first: {wrong[0]}. The backup would be incomplete")


def back_up(*, url, container, owner, target, root, tracking, settings=(), secret_files=(), passphrase=None, evidence=True, environment="", mlflow_version=None, key=None):
    """Writes the folder `target`. It has another name until it is complete and was read back."""
    began = time.monotonic()
    if target.exists():
        raise RecoveryError("The target of the backup exists already")
    work = target.with_name(target.name + ".partial")
    work.mkdir(mode=0o700, parents=True)
    try:
        manifest = {"format": FORMAT, "environment": environment, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "left_out": []}
        engine = create_engine(url)
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            snapshot = connection.scalar(text("SELECT pg_export_snapshot()"))
            with os.fdopen(os.open(work / "database.dump", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                done = subprocess.run(["docker", "exec", container, "pg_dump", "-U", owner, "-Fc", f"--snapshot={snapshot}", connection.engine.url.database],
                                      stdout=stream, stderr=subprocess.PIPE, timeout=3600)
            if done.returncode:
                raise RecoveryError("pg_dump failed: " + done.stderr.decode(errors="replace").strip()[-300:])
            manifest["database"] = {"server": connection.scalar(text("SHOW server_version_num")), "revision": connection.scalar(text("SELECT version_num FROM alembic_version")),
                                    "tables": fingerprints(connection)}
            stores = [dict(row) for row in connection.execute(text("SELECT id, root FROM snapshot_stores ORDER BY root")).mappings()]
            ready = connection.execute(text("SELECT uri, artifact_manifest FROM managed_checkpoints")).all()
            hashes = [tuple(row) for row in connection.execute(text("SELECT uri, sha256 FROM artifacts UNION SELECT archive_uri, archive_sha256 FROM inference_benchmarks"))]
            named = sorted({uri for table, column in ADDRESSES.items() if table not in ("managed_checkpoints", "snapshot_reservations")
                            for uri in connection.execute(text(f"SELECT {column} FROM {table}")).scalars()})
        engine.dispose()

        manifest["stores"] = []
        for number, store in enumerate(stores):
            source = Path(store["root"])
            if source.is_dir():
                (work / f"stores/{number}").mkdir(mode=0o700, parents=True)
                _tree(source, work / f"stores/{number}")
            manifest["stores"].append({**store, "folder": f"stores/{number}", "present": source.is_dir()})
        for uri, records in ready:
            path = file_path(uri)
            hashes += [(f"{uri}/{_relative(record['path']).as_posix()}", record["sha256"]) for record in records]
            store = next((item for item in manifest["stores"] if Path(item["root"]) in path.parents), None)
            if store is None or not (work / store["folder"] / path.relative_to(store["root"])).is_dir():
                raise RecoveryError(f"Checkpoint {path.name} is in the database but not in a registered store. The backup would be incomplete")

        manifest["evidence"] = {}
        for uri in named:
            path = file_path(uri)
            if any(Path(store["root"]) in path.parents for store in stores):
                continue  # is copied with its store
            if not evidence:
                manifest["left_out"].append(uri)
                continue
            place = path.relative_to(root) if root in path.parents else Path("elsewhere") / hashlib.sha256(uri.encode()).hexdigest()[:16] / path.name
            if not path.is_file():
                raise RecoveryError(f"The registered file {path.name} is missing. Restore it, or leave these files out with --without-evidence")
            _copy(path, work / "evidence" / place)
            manifest["evidence"][uri] = place.as_posix()
        _complete(work, manifest, named, hashes)

        manifest["mlflow"] = None
        if (tracking / "mlflow.db").exists():
            (work / "mlflow").mkdir(mode=0o700)
            with closing(sqlite3.connect(f"file:{tracking / 'mlflow.db'}?mode=ro", uri=True)) as source, closing(sqlite3.connect(work / "mlflow/mlflow.db")) as copy:
                source.backup(copy)
                runs = copy.execute("SELECT count(*) FROM runs").fetchone()[0]
            if (tracking / "artifacts").is_dir():
                _tree(tracking / "artifacts", work / "mlflow/artifacts")
            manifest["mlflow"] = {"version": mlflow_version, "root": str(tracking), "runs": runs}

        for path in settings:
            if path.exists():
                _copy(path, work / "settings" / path.name)
        found = {name: path.read_bytes() for name, path in secret_files if path.is_file()}
        manifest["secrets"] = {"names": sorted(found), "included": bool(passphrase)}
        if passphrase:
            (work / "secrets.enc").write_bytes(seal(found, passphrase))
        _private(work)
        manifest["files"] = {path.relative_to(work).as_posix(): [path.stat().st_size, digest(path)] for path in sorted(work.rglob("*")) if path.is_file()}
        manifest["seconds"] = round(time.monotonic() - began, 2)
        (work / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
        (work / "manifest.json").chmod(0o600)
        listed = subprocess.run(["docker", "exec", "-i", container, "pg_restore", "--list"], stdin=open(work / "database.dump", "rb"), capture_output=True, timeout=600)
        if listed.returncode:
            raise RecoveryError("The database copy cannot be read back")
        if key:
            (work / "manifest.proof").write_text(proof(key, work) + "\n")
            (work / "manifest.proof").chmod(0o600)
        check(work)
        work.rename(target)
    except BaseException:
        shutil.rmtree(work)  # incomplete, and made by this very call
        raise
    return manifest


def check(folder, expected=None):
    """The manifest, after every file was compared with it. Nothing may be missing, changed or added."""
    path = folder / "manifest.json"
    if path.is_symlink() or not path.is_file():
        raise RecoveryError("There is no manifest; this is not a complete backup")
    if expected and not secrets.compare_digest(digest(path), expected):
        raise RecoveryError("The manifest is not the expected one")
    manifest = json.loads(path.read_text())
    if manifest.get("format") != FORMAT:
        raise RecoveryError("This version cannot read the format of this backup")
    found = set()
    for item in folder.rglob("*"):
        if item.is_symlink():
            raise RecoveryError("The backup contains a link")
        if item.is_file():
            found.add(item.relative_to(folder).as_posix())
    listed = {_relative(name).as_posix(): value for name, value in manifest["files"].items()}
    if found - {"manifest.json", "manifest.proof"} != set(listed):
        raise RecoveryError("Files are missing from the backup or were added to it")
    for name, (size, sha256) in listed.items():
        if (folder / name).stat().st_size != size or digest(folder / name) != sha256:
            raise RecoveryError(f"{name} was changed or damaged")
    return manifest


# Restore --------------------------------------------------------------------------------------------------------------

MARK = ".restoring"  # in the folder of the platform from the first restored file until the database has its name


def unfinished(home, url):
    """Whether a restore into this platform began and did not end. Its database gets its real name last, so without it nothing is ready."""
    from sqlalchemy.engine import make_url
    if not (home / MARK).exists():
        return False
    server = create_engine(make_url(url).set(database="postgres"))
    with server.connect() as connection:
        present = connection.scalar(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": make_url(url).database})
    server.dispose()
    return not present


def _clear(folder):
    for path in folder.iterdir():
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()


def _moved(uri, stores, evidence, home):
    """The new address of a file, or the old one if the backup left the file out."""
    path = file_path(uri)
    for old, new in stores.items():
        if old == path or old in path.parents:
            return (new / path.relative_to(old)).as_uri()
    return (home / "evidence" / _relative(evidence[uri])).as_uri() if uri in evidence else uri


def _rewrite(connection, manifest, stores, home, keep_workers):
    """Addresses of this machine, and an end to everything a person or worker could still sign in with. One transaction."""
    connection.execute(text("SET LOCAL session_replication_role = replica"))  # the guards of finished records do not know a move
    for table, column in ADDRESSES.items():
        for uri in connection.execute(text(f"SELECT DISTINCT {column} FROM {table}")).scalars().all():
            new = _moved(uri, stores, manifest["evidence"], home)
            if new != uri:
                connection.execute(text(f"UPDATE {table} SET {column} = :new WHERE {column} = :old"), {"new": new, "old": uri})
    for store in manifest["stores"]:
        root = stores[Path(store["root"])]
        info = root.stat()
        connection.execute(text("UPDATE snapshot_stores SET root = :root, device = :device, inode = :inode WHERE id = :id"),
                           {"root": str(root), "device": info.st_dev, "inode": info.st_ino, "id": store["id"]})
        connection.execute(text("UPDATE supervisor_groups SET store = :new, staging = :staging, logs = :logs WHERE store = :old"),
                           {"new": str(root), "old": store["root"], "staging": str(home / "staging"), "logs": str(home / "worker-logs")})
    counts = {"sessions_ended": connection.execute(text("UPDATE console_sessions SET ended_at = clock_timestamp(), end_reason = 'restored' WHERE ended_at IS NULL")).rowcount}
    if not keep_workers:
        for table in ("worker_certificates", "worker_credentials", "worker_identities"):
            counts[f"{table}_revoked"] = connection.execute(text(f"UPDATE {table} SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL")).rowcount
    connection.execute(text("INSERT INTO console_audit_events (origin, action, outcome, reason) VALUES ('command_line', 'platform_restored', 'done', :reason)"),
                       {"reason": "backup of " + manifest["created_at"]})
    return counts


def mlflow_fits(made_with, installed):
    """The same version, or a newer patch of it: MLflow changes the form of its database only with a new minor version."""
    if made_with == installed:
        return True
    old, new = (re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version or "") for version in (made_with, installed))
    return bool(old and new) and old.groups()[:2] == new.groups()[:2] and int(old[3]) <= int(new[3])


def restore(folder, *, url, container, owner, home, tracking, head, known_revisions, mlflow_version=None, keep_workers=False, expected=None, key=None, unproven=False):
    """Into an environment that has no tables and no files yet. Returns what a person must know afterwards."""
    from sqlalchemy.engine import make_url
    began = time.monotonic()
    prove(folder, expected=expected, key=key, unproven=unproven)
    manifest = check(folder, expected)
    checked = time.monotonic()
    if manifest["database"]["revision"] not in known_revisions:
        raise RecoveryError("The backup was made by a newer version. Restore it with that version")
    if manifest["mlflow"] and mlflow_version and not mlflow_fits(manifest["mlflow"]["version"], mlflow_version):
        raise RecoveryError(f"The backup needs MLflow {manifest['mlflow']['version']}, installed is {mlflow_version}")
    if unfinished(home, url):  # everything in both folders came from that attempt; they were empty before it
        for path in (tracking, home):
            if path.exists():
                _clear(path)
    for path in (home, tracking):
        if path.exists() and any(item.is_file() for item in path.rglob("*")):
            raise RecoveryError(f"{path.name} already holds files. A restore needs an empty environment")
    database = make_url(url).database
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", database):
        raise RecoveryError("Unexpected database name")
    server = create_engine(make_url(url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    created, made = False, [path for path in (home, tracking) if not path.exists()]
    waiting = database + "_restoring"  # no service knows this name, so nothing can open an incomplete platform
    engine = create_engine(make_url(url).set(database=waiting))
    try:
        with server.connect() as connection:
            if int(connection.scalar(text("SHOW server_version_num"))) // 10000 < int(manifest["database"]["server"]) // 10000:
                raise RecoveryError("The database server is older than the one of the backup")
            if connection.scalar(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": database}):
                raise RecoveryError(f"The database {database} exists already. A restore never writes into an existing one")
            connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{waiting}"')  # of an attempt that was killed
            connection.exec_driver_sql(f'CREATE DATABASE "{waiting}" OWNER "{owner}"')
            created = True
            connection.exec_driver_sql(f'REVOKE CONNECT ON DATABASE "{waiting}" FROM PUBLIC')
        with open(folder / "database.dump", "rb") as stream:
            done = subprocess.run(["docker", "exec", "-i", container, "pg_restore", "-U", owner, "-d", waiting, "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction"],
                                  stdin=stream, capture_output=True, timeout=3600)
        if done.returncode:
            raise RecoveryError("pg_restore failed: " + done.stderr.decode(errors="replace").strip()[-300:])
        with engine.connect() as connection:
            different = {name for name, value in fingerprints(connection).items() if manifest["database"]["tables"].get(name) != value} | (
                set(manifest["database"]["tables"]) - set(fingerprints(connection)))
        if different:
            raise RecoveryError("These tables differ from the backup: " + ", ".join(sorted(different)))
        in_database = time.monotonic()

        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        (home / MARK).touch(mode=0o600)
        home, tracking = home.resolve(), tracking.resolve()
        own = [store for store in manifest["stores"] if Path(store["root"]).name == "store" and Path(store["root"]).parent.name == manifest["environment"]]
        stores = {Path(store["root"]): home / ("store" if store in own[:1] else f"store-{number + 1}") for number, store in enumerate(manifest["stores"])}
        for store in manifest["stores"]:
            place = stores[Path(store["root"])]
            place.mkdir(mode=0o700, parents=True, exist_ok=True)
            if (folder / store["folder"]).is_dir():
                _tree(folder / store["folder"], place)
        if (folder / "evidence").is_dir():
            _tree(folder / "evidence", home / "evidence")
        if manifest["mlflow"]:
            _tree(folder / "mlflow", tracking)
            with closing(sqlite3.connect(tracking / "mlflow.db")) as copy:
                old, new = manifest["mlflow"]["root"], str(tracking)
                present = {name for name, in copy.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                for table, column in MLFLOW_ADDRESSES.items():
                    if table in present:
                        for before, after in ((old, new), (Path(old).as_uri(), Path(new).as_uri()), ("file://" + old, "file://" + new)):
                            copy.execute(f"UPDATE {table} SET {column} = ? || substr({column}, ?) WHERE substr({column}, 1, ?) = ?", (after + "/", len(before) + 2, len(before) + 1, before + "/"))
                copy.commit()
        for path in (home, tracking):
            if path.exists():
                _private(path)
        with engine.begin() as connection:
            counts = _rewrite(connection, manifest, stores, home, keep_workers)
        with engine.connect() as connection:
            held = connection.execute(text("SELECT container_id FROM resource_reservations WHERE state <> 'released' AND container_id IS NOT NULL")).scalars().all()
            pools = connection.execute(text("SELECT daemon_id FROM local_cpu_pools WHERE agent_id IS NULL")).scalars().all()
        engine.dispose()
        _, problems = verify(make_url(url).set(database=waiting), left_out={_moved(uri, stores, manifest["evidence"], home) for uri in manifest["left_out"]})
        if problems:
            raise RecoveryError("These registered files are not as the database records them: " + ", ".join(problems[:10]))
        with server.connect() as connection:
            connection.exec_driver_sql(f'ALTER DATABASE "{waiting}" RENAME TO "{database}"')
            created = False
        (home / MARK).unlink()
    except BaseException:
        engine.dispose()
        if created:  # by this very call, and never used by anything
            with server.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE "{waiting}"')
        for path in made:
            if path.exists():
                shutil.rmtree(path)
        if home.exists() and (home / MARK).exists():  # the folder was there before, without files
            _clear(home)
            if tracking.exists():
                _clear(tracking)
        raise
    finally:
        engine.dispose()
        server.dispose()
    ended = time.monotonic()
    return {"backup_of": manifest["created_at"], "from_environment": manifest["environment"], "migrate": manifest["database"]["revision"] != head, "held_containers": held, "daemons": pools,
            "left_out": len(manifest["left_out"]), "missing_stores": [store["id"] for store in manifest["stores"] if not store["present"]], **counts,
            "seconds": {"check": round(checked - began, 2), "database": round(in_database - checked, 2), "files": round(ended - in_database, 2)}}


def verify(url, *, left_out=()):
    """Problems of the files a database names, except those of `left_out`: (files compared, problems). Reads checkpoints the way a worker would, without loading a tensor."""
    engine, problems, compared = create_engine(url), [], 0
    with engine.connect() as connection:
        for table, column, wanted in (("artifacts", "uri", "sha256"), ("experiment_comparisons", "bundle_uri", None), ("experiment_comparison_pairs", "bundle_uri", None),
                                      ("inference_benchmarks", "archive_uri", "archive_sha256")):
            for identity, uri, sha256 in connection.execute(text(f"SELECT id, {column}, {wanted or 'NULL'} FROM {table}")):
                if uri in left_out:
                    continue
                path = file_path(uri)
                if not path.is_file() or (sha256 and digest(path) != sha256):
                    problems.append(f"{table} {identity}")
                compared += 1
        for identity, uri, records in connection.execute(text("SELECT id, uri, artifact_manifest FROM managed_checkpoints")):
            for record in records:
                path = file_path(uri) / _relative(record["path"])
                if not path.is_file() or digest(path) != record["sha256"]:
                    problems.append(f"checkpoint {identity}")
                compared += 1
    engine.dispose()
    return compared, problems

"""Identity, authorization, fencing and reclamation of remote workers over real TLS and the test database."""
import hashlib
import http.client
import json
import os
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from remote_support import CPU, RAM, URL, Plane, dispatch_of, free_port, lapse, serve
from tensorramp import oplog, physical_cpu, pki, remote_dispatch, resources, worker_auth, worker_identity, worker_metrics
from tensorramp.models import (ExecutionAttempt, Job, LocalCPUPool, ManagedCheckpoint, ManagedResult, SupervisedJob, WorkerCertificate,
                               WorkerCredential, WorkerIdentity, WorkerInventory)
from tensorramp.worker_agent import Agent, open_inside
from tensorramp.worker_client import Client, Identity, Refused, Unreachable, enroll
from tensorramp.worker_checkpoint_transfer import pack
from test_postgres_integration import client

pytestmark = pytest.mark.skipif(not URL, reason="dedicated PostgreSQL test URL not configured")


@pytest.fixture
def plane(client, tmp_path):
    plane = Plane(client.app.state.engine, tmp_path)
    try:
        yield plane
    finally:
        plane.close()


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    """Real checkpoints of the generated CPU workload: a manifest, its sources by step and the final evaluation."""
    pytest.importorskip("torch")
    from tensorramp_ml.checkpoint import save_checkpoint
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import Trainer, make_manifest
    manifest = make_manifest(TrainingConfig(steps=4))
    trainer, root, sources = Trainer(manifest), tmp_path_factory.mktemp("sources"), {}
    for step in range(1, 5):
        trainer.train_step()
        sources[step] = save_checkpoint(trainer, root)[0]
    return manifest.model_dump(mode="json"), sources, trainer.evaluate()


def status(call):
    with pytest.raises(Refused) as refused:
        call()
    return refused.value.status


def raw(server, context, *, method="POST", path="/worker/heartbeat", headers=None, body=None, host="127.0.0.1"):
    connection = http.client.HTTPSConnection(host, server.port, context=context, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def rejected(server, context, **options):
    """The TLS layer refused, on either side. A refusal by the application would return a status instead."""
    with pytest.raises((ssl.SSLError, ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected)) as caught:
        raw(server, context, **options)
    return caught.value


def archive(source, path, names=("checkpoint.json", "state.pt")):
    streams = [(source / name).open("rb") for name in names]
    try:
        pack(zip(names, streams), path)
    finally:
        for stream in streams:
            stream.close()
    return path


def upload(worker, base, authority, path, checkpoint_id, parent=None):
    with path.open("rb") as file:
        return worker.client.call("PUT", f"{base}checkpoints/{checkpoint_id}", file=file,
                                  query={**authority, **({"parent_id": parent} if parent else {})})


# --- transport

def test_both_sides_verify_each_other_during_the_handshake(plane, tmp_path):
    worker = plane.join(pool=False)
    ca, own = worker.directory / "ca.pem", worker.directory / "identity.pem"
    authorization = {"Authorization": worker.identity.authorization}
    assert raw(plane.server, pki.client_context(ca, own), headers=authorization)[0] == 200
    assert raw(plane.server, pki.client_context(ca, own), headers=authorization, host="localhost")[0] == 200

    other = pki.Authority.create(tmp_path / "other")
    key = pki.new_key()
    foreign = other.issue_worker(pki.signing_request(key), worker.agent_id, 1, 600)
    pki.write_private(tmp_path / "foreign.pem", pki.key_pem(key) + pki.pem(foreign).encode())
    # The client does not trust this server; the server does not trust this client; no client certificate at all.
    assert isinstance(rejected(plane.server, pki.client_context(tmp_path / "other/ca.pem", own)), ssl.SSLCertVerificationError)
    rejected(plane.server, pki.client_context(ca, tmp_path / "foreign.pem"), headers=authorization)
    rejected(plane.server, pki.client_context(ca), headers=authorization)
    # Purposes are not interchangeable: a server certificate cannot act as a worker, nor a worker's as a server.
    rejected(plane.server, pki.client_context(ca, plane.pki / "server.pem"), headers=authorization)
    from fastapi import FastAPI
    impostor = serve(FastAPI(), pki.server_context(ca, own))
    pki.write_private(tmp_path / "elsewhere.pem", plane.authority.issue_server(["control.example"], 1))
    misnamed = serve(FastAPI(), pki.server_context(ca, tmp_path / "elsewhere.pem"))
    try:
        for server in (impostor, misnamed):
            assert isinstance(rejected(server, pki.client_context(ca, own)), ssl.SSLCertVerificationError)
            with pytest.raises(ssl.SSLCertVerificationError):  # the agent does not retry against an impostor
                Client(worker.identity, server.url).call("POST", "/worker/heartbeat", deadline=time.monotonic() + 5)
    finally:
        impostor.stop()
        misnamed.stop()
    # An expired certificate, correctly signed for this worker.
    expired = plane.authority._issue(key.public_key(), "tensorramp-worker",
                                     [pki.x509.UniformResourceIdentifier(pki.worker_uri(worker.agent_id, 1))],
                                     pki.ExtendedKeyUsageOID.CLIENT_AUTH, timedelta(seconds=10),
                                     now=datetime.now(timezone.utc) - timedelta(seconds=60))
    pki.write_private(tmp_path / "expired.pem", pki.key_pem(key) + pki.pem(expired).encode())
    rejected(plane.server, pki.client_context(ca, tmp_path / "expired.pem"), headers=authorization)


def test_old_protocols_plain_http_and_public_binding_are_refused(plane):
    worker = plane.join(pool=False)
    old = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
    old.minimum_version, old.maximum_version = ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1
    rejected(plane.server, old)
    weak = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
    weak.set_ciphers("AES128-SHA")  # no forward secrecy
    rejected(plane.server, weak)
    connection = http.client.HTTPConnection("127.0.0.1", plane.server.port, timeout=5)
    with pytest.raises((http.client.HTTPException, ConnectionError)):
        connection.request("POST", "/worker/heartbeat")
        connection.getresponse()
    connection.close()
    from fastapi import FastAPI
    from tensorramp.remote_server import TlsServer
    for host in ("0.0.0.0", "192.168.1.10", "::"):
        with pytest.raises(ValueError, match="not approved"):
            TlsServer(FastAPI(), pki.server_context(None, plane.pki / "server.pem", client_certificates=False), host, 1)


def test_worker_listener_has_no_public_or_administrative_route(plane):
    worker = plane.join(pool=False)
    context = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
    for method, path in (("GET", "/jobs"), ("POST", "/jobs"), ("GET", "/docs"), ("GET", "/openapi.json"), ("POST", "/enroll"),
                         ("GET", "/metrics"), ("GET", "/health")):
        assert raw(plane.server, context, method=method, path=path,
                   headers={"Authorization": worker.identity.authorization})[0] == 404
    public = pki.client_context(worker.directory / "ca.pem")
    assert raw(plane.enrollment, public, path="/worker/heartbeat", headers={"Content-Length": "0"})[0] == 404
    assert raw(plane.enrollment, public, path="/enroll", body=b"x" * 70000)[0] == 413
    assert raw(plane.server, context, path="/worker/heartbeat", body=b"x" * 70000,
               headers={"Authorization": worker.identity.authorization})[0] == 413


# --- the two factors

def test_neither_factor_works_alone_and_headers_prove_nothing(plane, client):
    first, second = plane.join(pool=False), plane.join(pool=False)
    own = pki.client_context(first.directory / "ca.pem", first.directory / "identity.pem")
    good = first.identity.authorization
    before = dict(worker_metrics.authentication_failures.data)
    assert raw(plane.server, own)[0] == 401
    assert raw(plane.server, own, headers={"Authorization": good[:-1] + ("A" if good[-1] != "A" else "B")})[0] == 401
    # Certificate of one worker with the valid credential of another, in both directions.
    assert raw(plane.server, own, headers={"Authorization": second.identity.authorization})[0] == 401
    assert raw(plane.server, pki.client_context(second.directory / "ca.pem", second.directory / "identity.pem"),
               headers={"Authorization": good})[0] == 401
    forged = {"X-Client-Cert": "x", "X-SSL-Client-Verify": "SUCCESS", "X-Forwarded-Client-Cert": "x",
              "X-Forwarded-For": "127.0.0.1", "tensorramp.peer_certificate": "x"}
    code, body = raw(plane.server, own, headers={**forged, "Authorization": second.identity.authorization})
    assert (code, json.loads(body)) == (401, {"detail": "Invalid worker credential"})  # no reason is given away
    failed = {name: count - before[name] for name, count in worker_metrics.authentication_failures.data.items()
              if count != before[name]}
    assert failed == {"credential_missing": 1, "credential_invalid": 1, "certificate_mismatch": 3}

    # Signed by the right authority for the right worker, but never issued through enrollment.
    key = pki.new_key()
    unknown = plane.authority.issue_worker(pki.signing_request(key), first.agent_id, 1, 600)
    pki.write_private(plane.root / "unknown.pem", pki.key_pem(key) + pki.pem(unknown).encode())
    assert raw(plane.server, pki.client_context(first.directory / "ca.pem", plane.root / "unknown.pem"),
               headers={"Authorization": good})[0] == 401

    # A stolen credential is useless on the plain loopback API, and so is a forged certificate header there.
    from fastapi.testclient import TestClient
    from tensorramp.worker_api import create_worker_app
    with TestClient(create_worker_app(URL), client=("127.0.0.1", 50000)) as loopback:
        assert loopback.post("/worker/heartbeat", headers={"Authorization": good, **forged}).status_code == 401
        with Session(plane.engine) as session, session.begin():
            legacy, token = worker_auth.enroll(session, 60)
        assert loopback.post("/worker/heartbeat", headers={"Authorization": "Bearer " + token}).status_code == 200
        # A credential without a certificate identity cannot be used with somebody's certificate either.
        assert raw(plane.server, own, headers={"Authorization": "Bearer " + token})[0] == 401
        with Session(plane.engine) as session, session.begin():
            worker_auth.revoke(session, legacy)


def test_revocation_and_expiry_end_connections_that_are_already_open(plane):
    worker, survivor = plane.join(pool=False), plane.join(pool=False)
    beat = lambda who=worker: who.client.call("POST", "/worker/heartbeat")
    beat()
    connection = worker.client._local.connection
    with Session(plane.engine) as session, session.begin():
        session.get(WorkerCredential, worker.agent_id).expires_at = func.clock_timestamp()
    assert status(beat) == 401
    with Session(plane.engine) as session, session.begin():
        session.get(WorkerCredential, worker.agent_id).expires_at = func.clock_timestamp() + timedelta(hours=1)
    beat()
    with Session(plane.engine) as session, session.begin():
        worker_identity.revoke(session, worker.agent_id)
    assert status(beat) == 401
    assert worker.client._local.connection is connection  # refused on the same TLS connection, not only on a new one
    beat(survivor)

    with Session(plane.engine) as session, session.begin():
        identity = session.get(WorkerIdentity, worker.agent_id)
        assert identity.revoked_at is not None and session.get(WorkerCredential, worker.agent_id).revoked_at is not None
        # Restoring only the credential does not restore the worker.
        worker_auth.rotate(session, worker.agent_id, 60)
        session.get(WorkerCredential, worker.agent_id).secret_hash = worker_auth._hash(worker.identity.authorization.split(".")[1])
    assert status(beat) == 401

    short = Plane(plane.engine, plane.root / "short" if (plane.root / "short").mkdir() is None else None, certificate_seconds=2)
    try:
        brief = short.join(pool=False)
        beat(brief)
        time.sleep(2.1)
        assert status(lambda: beat(brief)) == 401  # the open connection
        brief.client.close()
        with pytest.raises(Unreachable):  # a new handshake
            beat(brief)
    finally:
        short.close()


# --- enrollment and rotation

def test_invitation_is_single_use_bound_and_expires(plane):
    agent_id, token, directory = plane.invite()
    first, second = pki.new_key(), pki.new_key()
    public = pki.client_context(plane.pki / "ca.pem")

    def ask(key=None, *, csr=None, invitation=token, secret="s" * 43):
        code, body = raw(plane.enrollment, public, path="/enroll", headers={"Content-Type": "application/json"},
                         body=json.dumps({"invitation": invitation, "csr": csr or pki.signing_request(key),
                                          "secret_sha256": hashlib.sha256(secret.encode()).hexdigest()}))
        return code, json.loads(body)
    assert ask(first, invitation=token[:-1] + ("A" if token[-1] != "A" else "B")) == (401, {"detail": "Enrollment refused"})
    # Invalid requests do not use up the invitation.
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import hashes, serialization
    weak = pki.x509.CertificateSigningRequestBuilder().subject_name(pki._name("x")).sign(
        rsa.generate_private_key(65537, 2048), hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()
    assert ask(csr=weak)[0] == ask(csr="not a request")[0] == 401
    # The request asks to be another worker and an authority. Only its key is used.
    greedy = (pki.x509.CertificateSigningRequestBuilder().subject_name(pki._name("tensorramp-control-plane"))
              .add_extension(pki.x509.BasicConstraints(ca=True, path_length=None), critical=True)
              .add_extension(pki.x509.SubjectAlternativeName([pki.x509.DNSName("localhost"),
                             pki.x509.UniformResourceIdentifier(pki.worker_uri(str(uuid4()), 1))]), critical=False)
              .sign(first, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode())
    code, answer = ask(csr=greedy)
    assert code == 200 and answer["agent_id"] == agent_id
    issued = pki.x509.load_pem_x509_certificate(answer["certificate"].encode())
    names = issued.extensions.get_extension_for_class(pki.x509.SubjectAlternativeName).value
    assert [name.value for name in names] == [pki.worker_uri(agent_id, 1)]
    assert not issued.extensions.get_extension_for_class(pki.x509.BasicConstraints).value.ca
    assert list(issued.extensions.get_extension_for_class(pki.x509.ExtendedKeyUsage).value) == [pki.ExtendedKeyUsageOID.CLIENT_AUTH]
    # A lost answer can be fetched again with the same key and secret, and with nothing else.
    assert ask(first) == (200, answer)
    assert ask(second)[0] == ask(first, secret="t" * 43)[0] == 401
    with Session(plane.engine) as session:
        identity = session.get(WorkerIdentity, agent_id)
        assert token.split(".")[1] not in identity.invitation_hash and identity.confirmed_at is None
        stored = session.scalar(select(func.string_agg(WorkerCertificate.certificate, text("''"))).where(
            WorkerCertificate.agent_id == agent_id))
        assert "PRIVATE" not in stored
    # Before the confirmation nothing but the confirmation is allowed; afterwards the invitation is dead.
    pki.write_private(plane.root / "mine.pem", pki.key_pem(first) + answer["certificate"].encode())
    mine, headers = pki.client_context(plane.pki / "ca.pem", plane.root / "mine.pem"), {"Authorization": f"Bearer {agent_id}.{'s' * 43}"}
    assert raw(plane.server, mine, headers=headers)[0] == 401
    assert raw(plane.server, mine, path="/worker/confirm", headers=headers)[0] == 200
    assert raw(plane.server, mine, headers=headers)[0] == 200
    assert ask(first)[0] == 401

    late, late_token, _ = plane.invite(ttl_seconds=1)
    time.sleep(1.1)
    assert ask(second, invitation=late_token)[0] == 401


def test_only_one_of_two_machines_can_use_an_invitation(plane, tmp_path):
    agent_id, _, invitation = plane.invite()
    gate = Barrier(2)

    def attempt(index):
        gate.wait(timeout=10)
        try:
            return enroll(tmp_path / f"machine-{index}", invitation, plane.enrollment.url)
        except Refused as error:
            return error.status
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, range(2)))
    # Both winners would get the same agent ID, so count the refusals. Sorting them as text failed for IDs below "401".
    assert results.count(401) == 1, results
    with Session(plane.engine) as session:
        assert session.scalar(select(func.count()).select_from(WorkerCertificate).where(WorkerCertificate.agent_id == agent_id)) == 1


def test_certificate_and_credential_rotation(plane):
    worker = plane.join(pool=False)
    old = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
    old_credential = worker.identity.authorization
    key = pki.read_private(worker.directory / "identity.pem")
    with pytest.raises(Refused):  # a rotation must bring a new key
        worker.client.call("POST", "/worker/certificate", {"csr": pki.signing_request(pki.load_key(key))})
    worker.client.rotate_certificate()
    assert pki.load_key(pki.read_private(worker.directory / "identity.pem")).private_numbers() != pki.load_key(key).private_numbers()
    worker.client.call("POST", "/worker/heartbeat")
    assert raw(plane.server, old, headers={"Authorization": old_credential})[0] == 401
    worker.client.rotate_credential()
    worker.client.call("POST", "/worker/heartbeat")
    now = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
    assert raw(plane.server, now, headers={"Authorization": old_credential})[0] == 401
    with Session(plane.engine) as session:
        valid = session.scalars(select(WorkerCertificate).where(WorkerCertificate.agent_id == worker.agent_id,
                                                                WorkerCertificate.revoked_at.is_(None))).all()
        assert len(valid) == 1

    # Interrupted after the control plane issued the certificate and after it accepted the new credential.
    pending = pki.new_key()
    issued = worker.client.call("POST", "/worker/certificate", {"csr": pki.signing_request(pending)})
    pki.write_private(worker.directory / "next.pem", pki.key_pem(pending) + issued["certificate"].encode())
    secret = "r" * 43
    pki.write_private(worker.directory / "credential.next", f"{worker.agent_id}.{secret}")
    worker.client.call("POST", "/worker/credential", {"secret_sha256": worker_auth._hash(secret)})
    restarted = Client(Identity(worker.directory), plane.server.url)
    assert status(lambda: restarted.call("POST", "/worker/heartbeat")) == 401
    restarted.finish_rotation()
    restarted.call("POST", "/worker/heartbeat")
    assert not (worker.directory / "next.pem").exists() and not (worker.directory / "credential.next").exists()
    assert {oct(path.stat().st_mode & 0o777) for path in worker.directory.iterdir()} == {"0o600"}

    # Another machine takes over the name: a new generation ends the old one immediately.
    with Session(plane.engine) as session, session.begin():
        token = worker_identity.invite_again(session, worker.agent_id)
    assert status(lambda: restarted.call("POST", "/worker/heartbeat")) == 401
    from tensorramp.remote_admin import write_invitation
    write_invitation(plane.root / "again", plane.pki / "ca.pem", token)
    enroll(plane.root / "replacement", plane.root / "again", plane.enrollment.url)
    fresh = Client(Identity(plane.root / "replacement"), plane.server.url)
    fresh.confirm()
    fresh.call("POST", "/worker/heartbeat")
    assert status(lambda: restarted.call("POST", "/worker/heartbeat")) == 401


def test_rotation_during_requests_in_other_threads(plane):
    worker = plane.join(pool=False)
    stop = time.monotonic() + 2

    def beat(_):
        count = 0
        while time.monotonic() < stop:
            worker.client.call("POST", "/worker/heartbeat")
            count += 1
        worker.client.close()
        return count
    with ThreadPoolExecutor(3) as pool:
        beats = [pool.submit(beat, i) for i in range(2)]
        for _ in range(4):
            worker.client.rotate_credential()
            worker.client.rotate_certificate()
        assert all(item.result() > 5 for item in beats)


def test_key_files_must_be_private_and_authority_is_never_replaced(plane, tmp_path):
    with pytest.raises(FileExistsError):
        pki.Authority.create(plane.pki)
    assert {path.name: oct(path.stat().st_mode & 0o777) for path in plane.pki.iterdir()} == {
        "ca.key": "0o600", "ca.pem": "0o600", "server.pem": "0o600"}
    (tmp_path / "open").mkdir(mode=0o755)
    with pytest.raises(ValueError, match="private"):
        pki.Authority.create(tmp_path / "open")
    worker = plane.join(pool=False)
    (worker.directory / "credential").chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        Identity(worker.directory)


# --- dispatch, fencing and results

def test_every_operation_is_bound_to_worker_epoch_attempt_and_token(plane, client, trained, tmp_path):
    manifest, sources, _ = trained
    owner, other = plane.join(), plane.join()
    job = plane.submit(client, manifest, owner)
    assert len(plane.step()) == 1
    assert other.client.call("GET", "/worker/dispatches") == {"dispatches": []}
    dispatch = dispatch_of(plane.engine, job)
    base = f"/worker/dispatches/{dispatch.id}/"
    assert status(lambda: other.client.post(base + "claim", {"owner_id": str(uuid4())})) == 404
    gate = Barrier(4)

    def claim(_):
        gate.wait(timeout=10)
        try:
            return owner.client.post(base + "claim", {"owner_id": str(uuid4())})
        except Refused as error:
            return error.status
        finally:
            owner.client.close()
    with ThreadPoolExecutor(4) as pool:
        claims = list(pool.map(claim, range(4)))
    claimed, = [c for c in claims if isinstance(c, dict)]
    assert claims.count(404) == 3
    body = {name: claimed[name] for name in ("owner_id", "epoch", "reservation_id", "launch_id")}
    assert status(lambda: other.client.post(base + "acknowledge", body)) == 404
    assert status(lambda: owner.client.post(base + "acknowledge", {**body, "epoch": 7})) == 404
    granted = owner.client.post(base + "acknowledge", body)
    assert owner.client.post(base + "acknowledge", body) == granted  # a repeat creates no second attempt
    authority = {**body, "attempt_id": granted["attempt_id"], "fencing_token": granted["fencing_token"]}
    assert owner.client.post(base + "workload", authority)["checkpoint"] is None

    package, checkpoint = archive(sources[1], tmp_path / "one.zip"), str(uuid4())
    container = uuid4().hex * 2
    calls = {
        "workload": lambda who, a: who.client.post(base + "workload", a),
        "container": lambda who, a: who.client.post(base + "container", {**a, "container_id": container}),
        "ready": lambda who, a: who.client.post(base + "ready", {**a, "restore_step": 0, "restore_seconds": 0.0}),
        "renew": lambda who, a: who.client.post(base + "renew", {k: a[k] for k in ("owner_id", "epoch", "fencing_token")}),
        "upload": lambda who, a: upload(who, base, a, package, checkpoint),
        "download": lambda who, a: who.client.call("GET", f"{base}checkpoints/{checkpoint}", query=a, sink=lambda _: None),
        "pause": lambda who, a: who.client.post(base + "pause", {**a, "checkpoint_id": checkpoint}),
        "exited": lambda who, a: who.client.post(base + "exited", {**a, "container_id": container}),
        "result": lambda who, a: who.client.post(base + "result", {**a, "checkpoint_id": checkpoint, "validation": {}}),
        "archive": lambda who, a: who.client.call("PUT", base + "result", query={**a, "checkpoint_id": checkpoint}, file=package.open("rb")),
        "failure": lambda who, a: who.client.post(base + "failure", {**a, "reason": "workload_failed"}),
        "termination": lambda who, a: who.client.post(base + "termination", {**a, "confirmed": True, "container_id": container}),
    }
    wrong = [{**authority, "epoch": 2}, {**authority, "fencing_token": 2}, {**authority, "owner_id": str(uuid4())},
             {**authority, "attempt_id": str(uuid4())}, {**authority, "reservation_id": str(uuid4())},
             {**authority, "launch_id": str(uuid4())}]
    for name, call in calls.items():
        assert status(lambda: call(other, authority)) == 404, name
        for index, bad in enumerate(wrong):
            if name != "renew" or index < 3:  # a renewal carries owner, epoch and token
                assert status(lambda: call(owner, bad)) == 404, (name, index)
    assert plane.reservation(authority).runtime_state == "pending" and plane.job(job).state == "running"

    # The order is enforced too: nothing is ready or published before the container is recorded.
    assert status(lambda: calls["ready"](owner, authority)) == 409
    assert status(lambda: calls["upload"](owner, authority)) == 409
    assert calls["container"](owner, authority) == calls["container"](owner, authority) == {"recorded": True}
    assert status(lambda: owner.client.post(base + "container", {**authority, "container_id": uuid4().hex * 2})) == 409
    calls["ready"](owner, authority)
    calls["renew"](owner, authority)
    assert owner.client.call("GET", "/worker/reclamations") == {"reclamations": []}


def test_checkpoint_transfer_survives_interruption_and_rejects_corruption(plane, client, trained, tmp_path):
    manifest, sources, _ = trained
    worker, other = plane.join(), plane.join()
    job = plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    good, checkpoint = archive(sources[1], tmp_path / "good.zip"), str(uuid4())

    # The connection breaks in the middle of the body.
    from urllib.parse import urlencode
    context = pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")
    with socket.create_connection(("127.0.0.1", plane.server.port), timeout=5) as plain:
        with context.wrap_socket(plain, server_hostname="127.0.0.1") as sock:
            data = good.read_bytes()
            sock.sendall((f"PUT {base}checkpoints/{checkpoint}?{urlencode(authority)} HTTP/1.1\r\nHost: x\r\n"
                          f"Authorization: {worker.identity.authorization}\r\nContent-Type: application/zip\r\n"
                          f"Content-Length: {len(data)}\r\n\r\n").encode() + data[:len(data) // 2])
            time.sleep(0.3)
    staging = plane.store / ".worker-staging"
    deadline = time.monotonic() + 5
    while list(staging.iterdir()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert list(staging.iterdir()) == []  # no partial file is kept
    with Session(plane.engine) as session:
        assert session.get(ManagedCheckpoint, checkpoint) is None

    corrupt = tmp_path / "corrupt.zip"
    data = bytearray(good.read_bytes())
    data[len(data) // 2] ^= 0xFF
    corrupt.write_bytes(data)
    assert status(lambda: upload(worker, base, authority, corrupt, checkpoint)) == 422
    for names in (("checkpoint.json",), ("checkpoint.json", "state.pt", "../evil")):
        bad = tmp_path / f"{len(names)}.zip"
        import zipfile
        with zipfile.ZipFile(bad, "w") as target:
            for name in names:
                target.writestr(name, (sources[1] / name).read_bytes() if ".." not in name else b"x")
        assert status(lambda: upload(worker, base, authority, bad, checkpoint)) == 422
    answer = upload(worker, base, authority, good, checkpoint)
    assert answer["step"] == 1 and upload(worker, base, authority, good, checkpoint) == answer  # a repeat after a lost answer
    second = archive(sources[2], tmp_path / "second.zip")
    assert status(lambda: upload(worker, base, authority, second, checkpoint)) == 409  # same ID, other content
    assert status(lambda: upload(worker, base, authority, second, str(uuid4()))) == 409  # the parent is missing

    # A replacement attempt with a newer token on another worker. The first one can no longer read or write.
    lapse(plane.engine, job)
    plane.step()
    assert plane.reservation(authority).runtime_state == "reclaiming" and plane.job(job).state == "queued"
    assert status(lambda: upload(worker, base, authority, second, str(uuid4()), checkpoint)) == 404
    with Session(plane.engine) as session, session.begin():
        with pytest.raises(ValueError, match="not confirmed terminated"):
            remote_dispatch.reassign(session, job, other.group_id)
    assert worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container}) == {
        "reservation": "released"}
    with Session(plane.engine) as session, session.begin():
        remote_dispatch.reassign(session, job, other.group_id)
    plane.report(other)
    plane.step()
    new_base, new, _ = plane.begin(other, step=1)
    assert new["fencing_token"] == 2
    received = []
    headers = other.client.call("GET", f"{new_base}checkpoints/{checkpoint}", query=new, sink=received.append)
    digest = {name.lower(): value for name, value in headers.items()}["x-checkpoint-sha256"]
    assert hashlib.sha256(b"".join(received)).hexdigest() == digest
    assert status(lambda: worker.client.call("GET", f"{base}checkpoints/{checkpoint}", query=authority, sink=received.append)) == 404
    assert upload(other, new_base, new, second, str(uuid4()), checkpoint)["parent_id"] == checkpoint
    # The old worker repeats its termination report: the new reservation is not affected.
    worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container})
    assert plane.reservation(new).state == "claimed" and plane.job(job).lease_token == 2


def test_upload_that_loses_authority_leaves_no_staged_copy(plane, client, trained, tmp_path, monkeypatch):
    from tensorramp import worker_checkpoint_transfer as transfer
    manifest, sources, _ = trained
    worker = plane.join()
    job = plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    package, original = archive(sources[1], tmp_path / "one.zip"), transfer.stage_archive
    copies = []

    def stage(*args):
        path = original(*args)
        copies.append((path, sorted(item.name for item in path.iterdir())))
        with Session(plane.engine) as session, session.begin():  # cancelled between staging and publication
            assert resources.cancel_running(session, job, authority["launch_id"], 1)
        return path
    with monkeypatch.context() as patch:
        patch.setattr(transfer, "stage_archive", stage)
        assert status(lambda: upload(worker, base, authority, package, str(uuid4()))) == 404
    (staged, names), = copies
    assert names == ["checkpoint.json", "state.pt"] and not staged.exists()
    with Session(plane.engine) as session:
        assert session.scalar(select(func.count()).select_from(ManagedCheckpoint).where(ManagedCheckpoint.job_id == job)) == 0

    # A control plane that crashed at that point cannot clean up. Its successor does, but only for ended attempts.
    second = plane.join()
    alive = plane.submit(client, manifest, second)
    plane.step()
    _, current, _ = plane.begin(second)
    root = transfer.stage_root(plane.store)
    leftovers = [transfer.staged_path(plane.store, a["attempt_id"], a["fencing_token"], str(uuid4())) for a in (authority, current)]
    for path in leftovers:
        path.mkdir(mode=0o700)
        (path / "state.pt").write_bytes(b"x")
        (path / "state.pt").chmod(0o400)
        path.chmod(0o500)
    fresh, old, foreign = root / ".upload-new.zip", root / ".upload-old.zip", root / "unknown"
    for path in (fresh, old, foreign):
        path.write_bytes(b"x")
    for path in (old, foreign):
        os.utime(path, (1, 1))
    assert transfer.sweep_staging(plane.engine, plane.store) == 2
    assert sorted(root.iterdir()) == sorted([leftovers[1], fresh, foreign])  # running, recent and unrecognised files stay
    transfer.remove_staged(leftovers[1])
    assert plane.job(alive).state == "running"
    worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container})


def test_result_is_published_once(plane, client, trained, tmp_path):
    manifest, sources, validation = trained
    worker = plane.join()
    job = plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    checkpoint = str(uuid4())
    early = {**authority, "checkpoint_id": checkpoint, "validation": validation}
    assert status(lambda: worker.client.post(base + "result", early)) == 409
    upload(worker, base, authority, archive(sources[4], tmp_path / "final.zip"), checkpoint)
    published = worker.client.post(base + "result", early)
    assert worker.client.post(base + "result", early) == published  # the first answer was lost
    changed = {**early, "validation": {**validation, "loss": validation["loss"] + 1}}
    assert status(lambda: worker.client.post(base + "result", changed)) == 409
    with Session(plane.engine) as session:
        assert session.scalar(select(func.count()).select_from(ManagedResult).where(ManagedResult.job_id == job)) == 1
    # Success ends authority, not occupancy: the capacity is free only after the confirmed removal.
    assert plane.job(job).state == "succeeded" and plane.reservation(authority).runtime_state == "reclaiming"
    item, = worker.client.call("GET", "/worker/reclamations")["reclamations"]
    assert item["container_id"] == container and not item["voluntary"]
    finished = {**authority, "confirmed": True, "container_id": container}
    assert status(lambda: worker.client.post(base + "termination", {**finished, "container_id": uuid4().hex * 2})) == 409
    assert worker.client.post(base + "termination", finished) == worker.client.post(base + "termination", finished) == {
        "reservation": "released"}
    assert worker.client.call("GET", "/worker/reclamations") == {"reclamations": []}


# --- failure model

def test_lost_worker_keeps_its_capacity_until_termination_is_confirmed(plane, client, trained):
    manifest, _, _ = trained
    worker = plane.join()
    first, second = plane.submit(client, manifest, worker), plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    running = plane.job(first).state == "running" and first or second
    # Communication lost: the lease ends, the attempt expires, but nothing is known about the container.
    lapse(plane.engine, running)
    assert plane.step() == []
    row = plane.reservation(authority)
    assert (row.state, row.runtime_state) == ("claimed", "reclaiming")
    with Session(plane.engine) as session:
        assert session.get(ExecutionAttempt, authority["attempt_id"]).state == "expired"
    plane.report(worker)  # alive again, with fresh heartbeats, and still nothing is released
    assert plane.step() == [] and plane.step(quarantine_seconds=0) == []
    assert plane.reservation(authority).runtime_state == "quarantined"
    # The control plane's own Docker does not know the container. That must never count as proof.
    assert physical_cpu.reclaim(plane.engine, running, authority["launch_id"], 1) is False
    with pytest.raises(ValueError, match="by its agent"):
        physical_cpu.refresh_pool(plane.engine, worker.worker_id)
    with Session(plane.engine) as session:
        with pytest.raises(RuntimeError, match="not reachable"):
            physical_cpu._docker_for(session.get(LocalCPUPool, worker.worker_id), "info")
    report = {**authority, "container_id": container}
    assert worker.client.post(base + "termination", {**report, "confirmed": False}) == {"reservation": "quarantined"}
    assert plane.step() == []
    assert worker.client.post(base + "termination", {**report, "confirmed": True}) == {"reservation": "released"}
    assert len(plane.step()) == 1  # only now is there room for the next launch


def test_reported_failure_requeues_at_once_and_exhausts_attempts(plane, client, trained):
    manifest, _, _ = trained
    worker = plane.join()
    job = plane.submit(client, manifest, worker, max_attempts=2)
    for token in (1, 2):
        plane.step()
        base, authority, container = plane.begin(worker)
        assert authority["fencing_token"] == token
        assert worker.client.post(base + "failure", {**authority, "reason": "workload_failed"}) == {"ended": True}
        assert worker.client.post(base + "failure", {**authority, "reason": "workload_failed"}) == {"ended": False}
        assert plane.reservation(authority).runtime_state == "reclaiming" and plane.step() == []
        assert status(lambda: worker.client.post(base + "failure", {**authority, "reason": "anything else"})) == 422
        worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container})
    assert plane.job(job).state == "failed" and plane.step() == []
    with Session(plane.engine) as session:
        attempts = session.scalars(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job)).all()
        assert {(a.state, a.failure_reason) for a in attempts} == {("failed", "workload_failed")}


def test_cancellation_is_seen_by_the_worker_and_frees_nothing_early(plane, client, trained):
    manifest, _, _ = trained
    worker = plane.join()
    job = plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    with Session(plane.engine) as session, session.begin():
        assert resources.cancel_running(session, job, authority["launch_id"], 1)
    assert status(lambda: worker.client.post(base + "renew", {k: authority[k] for k in ("owner_id", "epoch", "fencing_token")})) == 404
    assert plane.reservation(authority).state == "claimed"
    worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container})
    assert plane.reservation(authority).state == "released" and plane.job(job).state == "cancelled"


def test_silent_unhealthy_or_oversized_workers_get_no_work(plane, client, trained):
    manifest, _, _ = trained
    worker = plane.join()
    job = plane.submit(client, manifest, worker)
    with Session(plane.engine) as session, session.begin():
        session.execute(text("UPDATE worker_agents SET heartbeat_at = clock_timestamp() - interval '11 seconds' WHERE id = :id"),
                        {"id": worker.agent_id})
    assert plane.step() == [] and dispatch_of(plane.engine, job) is None
    gpu = {"id": "GPU-1", "vendor": "nvidia", "model": "T4", "total_vram_bytes": 10, "allocatable_vram_bytes": 10, "precisions": []}
    for bad in ({"cpu_millicores": CPU - 1}, {"ram_bytes": RAM - 1}, {"health": "unhealthy"}, {"classification": "simulated"},
                {"execution_environment": "local-docker-cpu"}, {"architecture": "x86_64"}):
        plane.report(worker, **bad)
        assert plane.step() == [], bad
    plane.report(worker, cpu_millicores=64000, ram_bytes=64 * RAM, devices=[gpu])
    with Session(plane.engine) as session:
        report = session.get(WorkerInventory, worker.worker_id).report
        # Claims above the approved capacity and GPU claims change nothing that can be scheduled.
        assert (report["cpu_millicores"], report["ram_bytes"], report["devices"]) == (CPU, RAM, [])
    assert status(lambda: worker.client.call("PUT", "/worker/inventory", {**report, "worker_id": str(uuid4())})) == 403
    assert len(plane.step()) == 1


def test_approving_capacity_waits_in_the_same_order_as_a_request(plane):
    """A running agent locks its agent row, then its identity. Approving capacity the other way round ended in a deadlock now and then."""
    worker = plane.join(pool=False)
    with ThreadPoolExecutor(1) as threads, Session(plane.engine) as request:
        request.execute(text("SELECT 1 FROM worker_agents WHERE id = :id FOR UPDATE"), {"id": worker.agent_id})
        approval = threads.submit(remote_dispatch.enroll_pool, plane.engine, worker.agent_id, cpu_millicores=CPU, ram_bytes=RAM, image_id="sha256:" + "a" * 64, store=plane.store)
        try:
            for _ in range(100):
                if ask(plane, "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock' AND query LIKE '%worker_agents%' AND :id <> ''", "x")[0]:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the approval never waited for the agent")
            request.execute(text("SELECT 1 FROM worker_identities WHERE agent_id = :id FOR UPDATE NOWAIT"), {"id": worker.agent_id})
        finally:
            request.rollback()
        worker.worker_id, worker.group_id = approval.result(timeout=10)


def ask(plane, statement, identity):
    with Session(plane.engine) as session:
        return tuple(session.execute(text(statement), {"id": identity}).one())


def test_an_idle_worker_is_seen_as_served_before_the_first_job(plane):
    """The console accepts a job only for a target whose scheduler asks for work, so this must not wait for a job."""
    worker = plane.join()
    until = lambda: ask(plane, "SELECT scheduler_poll_until > now() FROM supervisor_groups WHERE id = :id", worker.group_id)  # noqa: E731
    with Session(plane.engine) as session, session.begin():
        session.execute(text("UPDATE worker_agents SET heartbeat_at = clock_timestamp() - interval '11 seconds' WHERE id = :id"), {"id": worker.agent_id})
    assert plane.step() == [] and until() == (None,), "nobody serves a silent worker"
    plane.report(worker)
    assert plane.step() == [] and until() == (True,)


def test_the_first_report_settles_the_processor(plane):
    """An x86-64 worker is as good as an ARM64 one, but its group has an image for one of them only."""
    worker = plane.join()
    kind = lambda: ask(plane, "SELECT report->>'architecture', report->>'health' FROM worker_inventories WHERE worker_id = :id", worker.worker_id)  # noqa: E731
    known = kind()[0]
    for reported, health in (("riscv64", "unhealthy"), ("x86_64", "unhealthy"), ("aarch64", "healthy")):
        plane.report(worker, architecture=reported)
        assert kind() == (known, health), reported
    with Session(plane.engine) as session, session.begin():
        session.execute(text("UPDATE worker_inventories SET report = jsonb_set(report::jsonb, '{architecture}', '\"unreported\"') WHERE worker_id = :id"), {"id": worker.worker_id})
    plane.report(worker, architecture="riscv64")
    assert kind() == ("unreported", "unhealthy")
    plane.report(worker, architecture="x86_64")
    assert kind() == ("x86_64", "healthy")
    plane.report(worker, architecture="arm64")
    assert kind() == ("x86_64", "unhealthy")


def test_database_refuses_authority_that_ended_before_commit(plane, client, trained):
    manifest, _, _ = trained
    worker = plane.join()
    job = plane.submit(client, manifest, worker)
    plane.step()
    dispatch = dispatch_of(plane.engine, job)
    from tensorramp import dispatch as local_dispatch, worker_dispatch
    # The local supervisor has the same scheduling rights, but the pool belongs to the agent.
    with pytest.raises(IntegrityError, match="remote worker agent"):
        local_dispatch.claim_next(plane.engine, worker.group_id, str(uuid4()), 20)
    with Session(plane.engine) as session:
        certificate = session.scalar(select(WorkerCertificate).where(WorkerCertificate.agent_id == worker.agent_id))
        presented = pki.x509.load_pem_x509_certificate(certificate.certificate.encode()).public_bytes(pki.serialization.Encoding.DER)
        assert worker_auth.authenticate(session, worker.identity.authorization) is None
    with pytest.raises(IntegrityError, match="authority expired"):
        with Session(plane.engine) as session, session.begin():
            assert worker_auth.authenticate(session, worker.identity.authorization, presented).id == worker.agent_id
            assert worker_dispatch.claim(session, worker.agent_id, dispatch.id, str(uuid4()))
            worker_identity._revoke_certificates(session, worker.agent_id)
    base, authority, _ = plane.begin(worker)  # rolled back, so the certificate still works
    with pytest.raises(IntegrityError, match="lease authority expired"):
        with Session(plane.engine) as session, session.begin():
            assert worker_dispatch.renew(session, worker.agent_id, dispatch.id, authority["owner_id"], 1, 1)
            session.get(WorkerIdentity, worker.agent_id).revoked_at = func.clock_timestamp()
    for change in ("certificate = 'x'", "not_after = not_after + interval '1 day'", "agent_id = agent_id, revoked_at = NULL"):
        with pytest.raises(DBAPIError, match="can only be revoked"):
            with plane.engine.begin() as connection:
                connection.execute(text(f"UPDATE worker_certificates SET {change} WHERE agent_id = :id"), {"id": worker.agent_id})
    with pytest.raises(DBAPIError, match="can only be revoked"):
        with plane.engine.begin() as connection:
            connection.execute(text("DELETE FROM worker_certificates WHERE agent_id = :id"), {"id": worker.agent_id})


# --- agent and observability

def test_agent_refuses_database_access_and_workload_links(plane, tmp_path, monkeypatch):
    worker = plane.join(pool=False)
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", "postgresql://x")
    with pytest.raises(ValueError, match="database access"):
        Agent(worker.identity, plane.server.url, tmp_path / "staging", [])
    root = tmp_path / "work"
    (root / "real").mkdir(parents=True)
    (root / "real/state.pt").write_bytes(b"x")
    (root / "file").symlink_to(worker.directory / "identity.pem")
    (root / "folder").symlink_to(worker.directory)
    os.mkfifo(root / "pipe")
    with open_inside(root, "real/state.pt") as stream:
        assert stream.read() == b"x"
    for path in ("file", "folder/identity.pem", "pipe", "real"):
        with pytest.raises((OSError, ValueError)):
            open_inside(root, path)


class OldClient(Client):
    """Speaks like an agent from before the protocol had a number."""

    def _once(self, method, path, body, headers, *rest, **options):
        return super()._once(method, path, body, {**headers, "X-TensorRamp-Agent-Protocol": self.speaks} if self.speaks else
                             {**headers, "X-TensorRamp-Agent-Protocol": ""}, *rest, **options)


@pytest.mark.parametrize("speaks", ["", "1", "x"])
def test_an_outdated_agent_ends_its_work_but_gets_no_new(plane, client, trained, speaks):
    manifest, _, _ = trained
    worker = plane.join()
    running = plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    current, worker.client = worker.client, OldClient(worker.identity, plane.server.url)
    worker.client.speaks = speaks
    try:
        # Whatever it began before the control plane was updated goes on, and its end can be proven.
        assert worker.client.post(base + "renew", {name: authority[name] for name in ("owner_id", "epoch", "fencing_token")}) == {"renewed": True}
        found, = worker.client.call("GET", "/worker/dispatches")["dispatches"]
        assert found["state"] == "acknowledged"
        plane.report(worker)
        assert worker.client.post(base + "renew", {name: authority[name] for name in ("owner_id", "epoch", "fencing_token")}) == {"renewed": True}
        worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container})
        assert plane.reservation(authority).state == "released" and plane.job(running).state == "queued"
        with Session(plane.engine) as session:
            before = session.get(SupervisedJob, running).launch_count
        for _ in range(3):  # it reports as healthy, and nothing is offered to it: a launch it cannot take would cost the job one try
            plane.report(worker)
            worker.client.call("GET", "/worker/dispatches")
            assert plane.step() == []
        with Session(plane.engine) as session:
            assert session.get(SupervisedJob, running).launch_count == before
            assert session.get(WorkerInventory, worker.worker_id).report["health"] == "healthy", "its running work may go on"
        # The same worker with the updated agent.
        worker.client.close()
        worker.client = current
        plane.report(worker)
        assert len(plane.step()) == 1
        _, second, _ = plane.begin(worker)
        assert second["fencing_token"] == 2
    finally:
        worker.client = current


def test_an_outdated_agent_cannot_take_a_launch_that_already_waits(plane, client, trained):
    """Reserved a moment before the control plane saw which agent this is."""
    manifest, _, _ = trained
    worker = plane.join()
    plane.submit(client, manifest, worker)
    assert len(plane.step()) == 1
    old = OldClient(worker.identity, plane.server.url)
    old.speaks = ""
    path = f"/worker/dispatches/{dispatch_of(plane.engine, plane.jobs[-1]).id}/claim"
    assert status(lambda: old.post(path, {"owner_id": str(uuid4())})) == 426
    assert old.call("GET", "/worker/dispatches") == {"dispatches": []}
    old.close()
    assert worker.client.post(path, {"owner_id": str(uuid4())})["epoch"] == 1


def test_an_updated_agent_waits_for_an_updated_control_plane(plane, tmp_path, monkeypatch):
    worker = plane.join(pool=False)
    for name in ("TENSORRAMP_DATABASE_URL", "TENSORRAMP_TEST_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    agent = Agent(worker.identity, plane.server.url, tmp_path / "staging", [], runtime=SimpleNamespace(
        daemon_id="d", info=lambda: {"ID": "d", "OSType": "linux", "CgroupVersion": "2", "MemoryLimit": True, "SwapLimit": True,
                                     "CPUCfsQuota": True, "Architecture": "arm64", "NCPU": 2, "MemTotal": 2**30}))
    sent, answers = [], {"protocol": None}

    def call(method, path, body=None, **_):
        sent.append((method, path, body))
        if path == "/worker/heartbeat":
            return {name: value for name, value in answers.items() if value}
        return {"dispatches": [{"dispatch_id": "one", "state": "pending"}]} if path == "/worker/dispatches" else {"reclamations": []}
    monkeypatch.setattr(agent.client, "call", call)
    started = []
    monkeypatch.setattr(agent, "execute", started.append)
    for protocol, takes in ((None, False), (1, False), (2, True), (None, False)):
        answers["protocol"] = protocol
        started.clear(), agent.work.clear()
        agent.heartbeat()
        agent.report_inventory()
        agent.poll()
        for thread in agent.work.values():
            thread.join()
        assert (started == ["one"], sent[1][2]["health"] == "healthy") == (takes, takes)
        assert ("GET", "/worker/reclamations", None) in sent, "proof of an end is always given"
        sent.clear()


def test_a_reader_that_stops_holds_only_its_own_place_and_not_for_ever(plane, client, trained, tmp_path, monkeypatch):
    """Real connections: a large archive, readers that take nothing, one that goes away, one that stays."""
    from urllib.parse import urlencode
    from tensorramp import worker_api, worker_checkpoint_transfer as transfer
    manifest, sources, _ = trained
    worker, other = plane.join(), plane.join()
    plane.submit(client, manifest, worker)
    plane.step()
    base, authority, _ = plane.begin(worker)
    checkpoint = str(uuid4())
    upload(worker, base, authority, archive(sources[1], tmp_path / "one.zip"), checkpoint)

    def large(checkpoint, manifest, output):
        with output.open("xb") as stream:
            stream.truncate(64 * 1024**2)
        return "0" * 64
    monkeypatch.setattr(transfer, "export_checkpoint", large)
    monkeypatch.setattr(worker_api, "SEND_IDLE_SECONDS", 3)
    staging, context = plane.store / ".worker-staging", pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem")

    def archives():
        return [path for path in staging.iterdir() if path.name.startswith(".checkpoint-download-")]

    def wait(count):
        deadline = time.monotonic() + 10
        while len(archives()) != count:
            assert time.monotonic() < deadline, (count, archives())
            time.sleep(0.02)

    def ask():
        plain = socket.socket()
        plain.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        plain.settimeout(10)
        plain.connect(("127.0.0.1", plane.server.port))
        connection = context.wrap_socket(plain, server_hostname="127.0.0.1", suppress_ragged_eofs=False)
        connection.sendall((f"GET {base}checkpoints/{checkpoint}?{urlencode(authority)} HTTP/1.1\r\nHost: x\r\n"
                            f"Authorization: {worker.identity.authorization}\r\n\r\n").encode())
        assert b" 200 " in connection.recv(1024)
        return connection
    leaves, stays = ask(), ask()
    wait(2)
    path = f"{base}checkpoints/{checkpoint}"
    with pytest.raises(Unreachable, match="503"):
        worker.client.call("GET", path, query=authority, sink=lambda _: None)
    longest = 0
    for _ in range(30):
        began = time.monotonic()
        other.client.call("POST", "/worker/heartbeat")
        longest = max(longest, time.monotonic() - began)
    assert longest < 0.5
    leaves.close()
    wait(1)
    wait(0)  # the other one was given up
    size = []
    worker.client.call("GET", path, query=authority, sink=lambda chunk: size.append(len(chunk)))
    assert sum(size) == 64 * 1024**2
    wait(0)
    time.sleep(4)  # its connection was cut as well, although it never read on: an orderly end would wait for it for ever
    with pytest.raises((ConnectionError, ssl.SSLError)):
        while stays.recv(1024**2):
            pass
    stays.close()


def test_a_paused_check_of_a_download_delays_no_renewal_and_a_refused_download_never_begins_one(plane, client, trained, tmp_path, monkeypatch):
    """The files were hashed before the download had a place, under the locks that every renewal needs. Found by Codex."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from tensorramp import checkpoints
    from tensorramp.worker_client import Client
    manifest, sources, _ = trained
    worker, other = plane.join(), plane.join()
    for one in (worker, other):
        plane.submit(client, manifest, one)
    assert len(plane.step()) == 2
    (base, authority, _), (other_base, other_authority, _) = plane.begin(worker), plane.begin(other)
    checkpoint = str(uuid4())
    upload(worker, base, authority, archive(sources[1], tmp_path / "one.zip"), checkpoint)
    real, began, go = checkpoints._validate_snapshot, [], threading.Event()

    def paused(*arguments):
        began.append(threading.get_ident())
        assert go.wait(30)
        return real(*arguments)
    monkeypatch.setattr(checkpoints, "_validate_snapshot", paused)

    def download():
        size, own = [], Client(worker.identity, plane.server.url)
        try:
            own.call("GET", f"{base}checkpoints/{checkpoint}", query=authority, sink=lambda chunk: size.append(len(chunk)))
        finally:
            own.close()
        return sum(size)

    def renew(one, path, known):
        started = time.monotonic()
        assert one.client.post(path + "renew", {name: known[name] for name in ("owner_id", "epoch", "fencing_token")}) == {"renewed": True}
        return time.monotonic() - started
    with ThreadPoolExecutor(4) as pool:
        try:
            first = pool.submit(download)
            deadline = time.monotonic() + 5
            while not began:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            # The other worker, and the very job whose checkpoint is being read.
            for renewal in (pool.submit(renew, other, other_base, other_authority), pool.submit(renew, worker, base, authority)):
                assert renewal.result(timeout=3) < 1
            second = pool.submit(download)
            while len(began) < 2:
                assert time.monotonic() < deadline + 5, "the second one has a place too"
                time.sleep(0.01)
            with pytest.raises(Unreachable, match="503"):
                pool.submit(download).result(timeout=3)
            assert len(began) == 2, "a refused download reached the check of the files"
            assert renew(other, other_base, other_authority) < 1 and renew(worker, base, authority) < 1
        finally:
            go.set()
        assert first.result(timeout=20) == second.result(timeout=20) > 0
    assert len(began) == 2, "once for each download"


def test_metrics_and_logs_have_bounded_labels_and_no_secrets(plane, client, trained, monkeypatch):
    manifest, _, _ = trained
    lines = []
    monkeypatch.setattr(oplog, "_write", lambda level, record: lines.append(json.dumps(record)))
    monkeypatch.setattr(oplog.LOGGER, "level", 10)
    worker = plane.join()
    job = plane.submit(client, manifest, worker)
    plane.step()
    base, authority, container = plane.begin(worker)
    raw(plane.server, pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem"))
    worker.client.post(base + "termination", {**authority, "confirmed": True, "container_id": container})
    from tensorramp.remote_server import _database_metrics, metrics_server
    server = metrics_server(plane.engine, free_port())
    import threading
    import urllib.request
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        output = urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/metrics", timeout=5).read().decode()
    finally:
        server.shutdown()
        server.server_close()
    for name in ("tls_connections_total", 'authentication_failures_total{reason="credential_missing"}',
                 "acknowledgement_seconds_count", "readiness_seconds_count", "reclamation_seconds_count",
                 'request_seconds_count{operation="acknowledge"}', 'certificates{status="valid"}', 'agents{status="connected"}',
                 'terminations_total{outcome="confirmed"}'):
        line, = [line for line in output.splitlines() if line.startswith("tensorramp_worker_server_" + name)]
        assert float(line.rsplit(" ", 1)[1]) >= 1, line
    import re
    allowed = {"reason", "operation", "result", "direction", "kind", "outcome", "status", "le", "resource", "device", "source", "state"}
    assert set(re.findall(r'[{,](\w+)="', output)) <= allowed
    secret = worker.identity.authorization.split(".")[1]
    with Session(plane.engine) as session:
        certificate = session.scalar(select(WorkerCertificate).where(WorkerCertificate.agent_id == worker.agent_id))
    private = (secret, certificate.serial, certificate.fingerprint, "PRIVATE KEY", "BEGIN CERT", str(plane.root))
    for value in (*private, worker.agent_id, worker.worker_id, job, authority["attempt_id"], container):
        assert value not in output
    logged = "\n".join(lines)
    assert "worker_authentication_failed" in logged and "container_removed" in logged
    assert not any(value in logged for value in private)


def test_running_prometheus_scrapes_the_worker_server(plane, tmp_path):
    """The approved Prometheus image reads the real endpoint. The development stack is not touched."""
    import subprocess
    import threading
    import urllib.parse
    import urllib.request
    from tensorramp.remote_server import metrics_server
    image = "prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c"
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=20).returncode:
        pytest.skip("Prometheus image not available locally")
    worker = plane.join(pool=False)
    raw(plane.server, pki.client_context(worker.directory / "ca.pem", worker.directory / "identity.pem"))
    server = metrics_server(plane.engine, free_port())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = tmp_path / "prometheus.yml"
    config.write_text("global: {scrape_interval: 1s, scrape_timeout: 1s}\nscrape_configs:\n  - job_name: tensorramp-worker-server\n"
                      f"    static_configs: [{{targets: ['host.docker.internal:{server.server_address[1]}']}}]\n")
    config.chmod(0o644)
    name = "tensorramp-remote-prometheus-" + uuid4().hex[:12]
    try:
        subprocess.run(["docker", "run", "-d", "--rm", "--pull=never", "--name", name, "--memory=256m", "--cap-drop=ALL",
                        "--tmpfs", "/prometheus:mode=1777", "-p", "127.0.0.1::9090",
                        "-v", f"{config.resolve()}:/etc/prometheus/prometheus.yml:ro", image],
                       check=True, capture_output=True, timeout=30)
        port = subprocess.run(["docker", "port", name, "9090/tcp"], check=True, capture_output=True, text=True,
                              timeout=10).stdout.strip().rsplit(":", 1)[1]

        def query(expression):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/query?" + urllib.parse.urlencode({"query": expression}),
                                            timeout=2) as response:
                    return json.load(response)["data"]["result"]
            except OSError:
                return []
        deadline = time.monotonic() + 30
        while not query("tensorramp_worker_server_tls_connections_total"):
            assert time.monotonic() < deadline, "Prometheus did not scrape the worker server"
            time.sleep(0.3)
        assert query("up")[0]["value"][1] == "1"
        refused, = query('tensorramp_worker_server_authentication_failures_total{reason="credential_missing"}')
        assert float(refused["value"][1]) >= 1
        assert query("histogram_quantile(0.5, sum by (le) (tensorramp_worker_server_request_seconds_bucket))")
    finally:
        subprocess.run(["docker", "stop", "-t", "1", name], capture_output=True, timeout=30)
        server.shutdown()
        server.server_close()


def test_operator_commands(plane, client, tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "TENSORRAMP_DATABASE_URL": URL, "PYTHONPATH": f"{root / 'backend'}{os.pathsep}{root / 'ml'}"}

    def admin(*arguments, ok=True):
        done = subprocess.run([sys.executable, "-m", "tensorramp.remote_admin", *map(str, arguments)], env=env,
                              capture_output=True, text=True, timeout=30)
        assert (done.returncode == 0) is ok, done.stderr[-1500:]
        assert "PRIVATE KEY" not in done.stdout + done.stderr and URL not in done.stdout + done.stderr
        return done.stdout
    admin("init-ca", "--pki", tmp_path / "authority")
    admin("init-ca", "--pki", tmp_path / "authority", ok=False)  # never replaced
    admin("server-certificate", "--pki", tmp_path / "authority", "--name", "127.0.0.1")
    pki.server_context(tmp_path / "authority/ca.pem", tmp_path / "authority/server.pem")

    output = admin("invite", "--pki", plane.pki, "--output", tmp_path / "join")
    agent_id = output.split()[1]
    plane.workers.append(type("Worker", (), {"agent_id": agent_id, "worker_id": None})())
    assert (tmp_path / "join/invitation").read_text() not in output
    enroll(tmp_path / "identity", tmp_path / "join", plane.enrollment.url)
    connection = Client(Identity(tmp_path / "identity"), plane.server.url)
    connection.confirm()
    pool = admin("add-pool", "--agent-id", agent_id, "--cpu-millicores", CPU, "--ram-bytes", RAM, "--image-id",
                 "sha256:" + "b" * 64, "--store", plane.store, "--priority").split()
    assert pool[0] == "worker" and pool[2] == "group"
    line, = [line for line in admin("list").splitlines() if line.startswith(agent_id)]
    assert "confirmed valid_certificates=1" in line and pool[1] in line
    admin("revoke", "--agent-id", agent_id)
    assert status(lambda: connection.call("POST", "/worker/heartbeat")) == 401
    connection.close()
    line, = [line for line in admin("list").splitlines() if line.startswith(agent_id)]
    assert "revoked valid_certificates=0" in line


def test_agent_replaces_its_certificate_before_it_expires(plane, tmp_path, monkeypatch):
    import threading
    for name in [name for name in os.environ if "DATABASE_URL" in name]:
        monkeypatch.delenv(name)
    (plane.root / "aging").mkdir()
    aging = Plane(plane.engine, plane.root / "aging", certificate_seconds=12)
    try:
        worker = aging.join(pool=False)
        old, secret = worker.identity.not_after, worker.identity.authorization
        time.sleep(8.2)  # two thirds of its life have passed
        agent = Agent(worker.identity, aging.server.url, tmp_path / "agent-staging", [])
        agent.report_inventory = lambda: None  # no pool in this test
        thread = threading.Thread(target=agent.run)
        thread.start()
        deadline = time.monotonic() + 10
        while worker.identity.not_after == old and time.monotonic() < deadline:
            time.sleep(0.05)
        agent.stop.set()
        thread.join(timeout=10)
        assert worker.identity.not_after > old and worker.identity.authorization != secret
        worker.client.close()
        worker.client.call("POST", "/worker/heartbeat")
    finally:
        aging.close()


def test_migration_goes_down_only_without_identities():
    import subprocess
    import sys
    from observability_support import ROOT, disposable_postgres
    with disposable_postgres(monitoring=False) as server:
        def alembic(*arguments):
            return subprocess.run([sys.executable, "-m", "alembic", *arguments], cwd=ROOT, capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "TENSORRAMP_DATABASE_URL": server.url("tensorramp_test"), "PYTHONPATH": "backend:ml"})
        for arguments in (("downgrade", "0031"), ("upgrade", "head"), ("check",)):
            done = alembic(*arguments)
            assert done.returncode == 0, done.stderr[-1500:]
        agent = str(uuid4())
        server.sql(f"INSERT INTO worker_agents (id, created_at) VALUES ('{agent}', now());"
                   "INSERT INTO worker_identities (agent_id, generation, invitation_hash, invitation_expires_at) "
                   f"VALUES ('{agent}', 1, repeat('0', 64), now())")
        refused = alembic("downgrade", "0031")
        assert refused.returncode != 0 and "refusing to drop remote worker identities" in refused.stderr
        assert server.sql("SELECT version_num FROM alembic_version").strip().startswith(("0032", "0033", "0034", "0035"))
        assert alembic("upgrade", "head").returncode == 0
        worker = str(uuid4())
        server.sql(f"INSERT INTO workers (id, gpu_memory_mb, simulated, heartbeat_at) VALUES ('{worker}', 0, false, now());"
                   f"INSERT INTO worker_inventories (worker_id, report, reported_at) VALUES ('{worker}', '{{}}', now());"
                   f"INSERT INTO gpu_devices (id, worker_id) VALUES ('gpu', '{worker}');"
                   "INSERT INTO gpu_observations (device_id, agent_id, source, runtime_generation, status, report, observed_at) "
                   f"VALUES ('gpu', '{agent}', 'simulated', repeat('0', 64), 'ready', '{{}}', now())")
        refused = alembic("downgrade", "0032")
        assert refused.returncode != 0 and "refusing to drop physical GPU records" in refused.stderr

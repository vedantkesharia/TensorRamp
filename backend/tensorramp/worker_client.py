"""A remote worker's identity files and its connection to the control plane. No database access.

The private key and the credential secret are created here and never leave this machine: the control plane receives a
signing request and a hash.
"""
import hashlib
import http.client
import json
import os
import secrets
import ssl
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from cryptography import x509

from . import pki

TIMEOUT_SECONDS = 10
# What agent and control plane must understand of each other. An outdated side gets, or takes, no new work until it is updated.
# 2: the last checkpoint of an LLM job comes only inside its result. Before that the header did not exist.
AGENT_PROTOCOL, PROTOCOL_HEADER = 2, "X-TensorRamp-Agent-Protocol"
MAX_RESPONSE_BYTES = 4 * 1024**2


class Refused(Exception):
    """The control plane answered and said no. Repeating the same request cannot help."""

    def __init__(self, status):
        super().__init__(f"Control plane refused the request ({status})")
        self.status = status


class Unreachable(Exception):
    """No usable answer. The request may or may not have taken effect, so every operation can be repeated safely."""


class Identity:
    """Private files: identity.pem (key and certificate), next.pem, credential, credential.next, ca.pem, agent."""

    def __init__(self, directory):
        self.directory = pki.private_directory(directory)
        self.lock = threading.RLock()
        self.version = 0
        self.load()

    def path(self, name):
        return self.directory / name

    def load(self):
        with self.lock:
            self.agent_id = pki.read_private(self.path("agent")).decode().strip()
            self.authorization = "Bearer " + pki.read_private(self.path("credential")).decode().strip()
            pem = pki.read_private(self.path("identity.pem"))
            certificate = x509.load_pem_x509_certificate(pem)
            self.not_before, self.not_after = certificate.not_valid_before_utc, certificate.not_valid_after_utc
            self.context = pki.client_context(self.path("ca.pem"), self.path("identity.pem"))
            self.version += 1

    def snapshot(self):
        with self.lock:
            return self.version, self.context, self.authorization


def _new_secret(agent_id):
    token = f"{agent_id}.{secrets.token_urlsafe(32)}"
    return token, hashlib.sha256(token.split(".")[1].encode()).hexdigest()


def server_address(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or not parts.port or parts.path not in ("", "/") or parts.username:
        raise ValueError("Expected https://host:port")
    return parts.hostname, parts.port


def _exchange(connection, method, path, body, headers, sink=None):
    try:
        connection.request(method, path, body=body, headers=headers)
    except (BrokenPipeError, ConnectionResetError):
        pass  # the server may have answered before reading the whole body
    response = connection.getresponse()
    if response.status == 200 and sink is not None:
        while chunk := response.read(1024 * 1024):
            sink(chunk)
        return response.status, dict(response.getheaders())
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise Unreachable("Oversized response")
    if response.status < 300:
        return response.status, json.loads(data)
    return response.status, None


def enroll(directory, invitation_directory, enrollment_url):
    """Create a key, exchange the invitation for a certificate and store the identity. Safe to repeat after a failure."""
    directory = pki.private_directory(directory, create=True)
    if (directory / "identity.pem").exists():
        raise FileExistsError("This directory already holds an identity")
    invitation = pki.read_private(Path(invitation_directory) / "invitation").decode().strip()
    agent_id = invitation.split(".")[0]
    if not (directory / "next.pem").exists():
        pki.write_private(directory / "next.pem", pki.key_pem(pki.new_key()))
        pki.write_private(directory / "credential", _new_secret(agent_id)[0])
    pki.write_private(directory / "ca.pem", pki.read_private(Path(invitation_directory) / "ca.pem"))
    key_pem = pki.read_private(directory / "next.pem")
    secret = pki.read_private(directory / "credential").decode().split(".")[1]
    host, port = server_address(enrollment_url)
    connection = http.client.HTTPSConnection(host, port, timeout=TIMEOUT_SECONDS,
                                             context=pki.client_context(directory / "ca.pem"))
    try:
        status, answer = _exchange(connection, "POST", "/enroll", json.dumps({
            "invitation": invitation, "csr": pki.signing_request(pki.load_key(key_pem)),
            "secret_sha256": hashlib.sha256(secret.encode()).hexdigest()}), {"Content-Type": "application/json"})
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise Unreachable(type(error).__name__) from error
    finally:
        connection.close()
    if answer is None:
        raise Refused(status)
    if answer["agent_id"] != agent_id:
        raise ValueError("The control plane answered for another worker")
    pki.write_private(directory / "agent", agent_id)
    pki.write_private(directory / "identity.pem", key_pem + answer["certificate"].encode())
    (directory / "next.pem").unlink()
    return agent_id


class Client:
    def __init__(self, identity, url):
        self.identity, (self.host, self.port) = identity, server_address(url)
        self._local = threading.local()

    def close(self):
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            connection.close()
            self._local.connection = None

    def _once(self, method, path, body, headers, sink, credentials=None, timeout=TIMEOUT_SECONDS):
        version, context, authorization = credentials or self.identity.snapshot()
        headers = {PROTOCOL_HEADER: str(AGENT_PROTOCOL), **headers}
        if getattr(self._local, "connection", None) is None or self._local.version != version:
            self.close()
            self._local.connection = http.client.HTTPSConnection(self.host, self.port, timeout=TIMEOUT_SECONDS,
                                                                 context=context)
            self._local.version = version
        connection = self._local.connection
        connection.timeout = timeout
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        answered = False
        try:
            result = (*_exchange(connection, method, path, body, {**headers, "Authorization": authorization}, sink), version)
            answered = True
            return result
        except ssl.SSLCertVerificationError:
            raise  # not the control plane; never retry against an impostor
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise Unreachable(type(error).__name__) from error
        finally:
            if not answered:
                self.close()  # a half-read answer must not be taken for the next one

    def call(self, method, path, body=None, *, query=None, file=None, sink=None, deadline=None, until=None):
        """Repeat until answered or until the monotonic deadline; without one, try once.

        No single try lasts longer than the deadline, or than `until` for a request that must not be repeated here.
        """
        headers = {}
        if body is not None:
            body, headers = json.dumps(body), {"Content-Type": "application/json"}
        if query:
            path += "?" + urlencode(query)
        delay, version = 0.1, None
        while True:
            try:
                if file is not None:
                    file.seek(0)
                    body = file
                    headers = {"Content-Type": "application/zip", "Content-Length": str(os.fstat(file.fileno()).st_size)}
                limit = deadline if deadline is not None else until
                timeout = TIMEOUT_SECONDS if limit is None else min(TIMEOUT_SECONDS, max(0.2, limit - time.monotonic()))
                status, answer, used = self._once(method, path, body, headers, sink, timeout=timeout)
                if status < 300:
                    return answer
                if status == 401 and version != used:
                    with self.identity.lock:  # waits for a rotation in progress, then uses its result
                        version = used
                        if self.identity.version != used:
                            continue
                if status < 500:
                    raise Refused(status)
                error = Unreachable(f"HTTP {status}")
            except Unreachable as problem:
                error = problem
            if deadline is None or time.monotonic() + delay >= deadline:
                raise error
            time.sleep(delay)
            delay = min(delay * 2, 2.0)

    def post(self, path, body=None, **options):
        return self.call("POST", path, body if body is not None else {}, **options)

    def confirm(self):
        return self.call("POST", "/worker/confirm")

    def rotate_certificate(self):
        """New key, new certificate. A crash at any point leaves files from which finish_rotation can continue."""
        identity = self.identity
        with identity.lock:
            pending = identity.path("next.pem")
            if not pending.exists():
                pki.write_private(pending, pki.key_pem(pki.new_key()))
            key = pki.read_private(pending)
            if b"CERTIFICATE" not in key:
                issued = self.call("POST", "/worker/certificate", {"csr": pki.signing_request(pki.load_key(key))})
                pki.write_private(pending, key + issued["certificate"].encode())
            self._activate_certificate()

    def _activate_certificate(self):
        identity = self.identity
        pending = identity.path("next.pem")
        status, _, _ = self._once("POST", "/worker/confirm", None, {}, None,
                                  (-1, pki.client_context(identity.path("ca.pem"), pending), identity.authorization))
        self.close()
        if status != 200:
            pending.unlink()
            raise Refused(status)
        os.replace(pending, identity.path("identity.pem"))
        identity.load()

    def rotate_credential(self):
        identity = self.identity
        with identity.lock:
            token, digest = _new_secret(identity.agent_id)
            pki.write_private(identity.path("credential.next"), token)
            self.call("POST", "/worker/credential", {"secret_sha256": digest})
            os.replace(identity.path("credential.next"), identity.path("credential"))
            identity.load()

    def finish_rotation(self):
        """After a restart: complete or drop a rotation that was interrupted between the two sides."""
        identity = self.identity
        with identity.lock:
            pending = identity.path("credential.next")
            if pending.exists():
                version, context, _ = identity.snapshot()
                token = pki.read_private(pending).decode().strip()
                status, _, _ = self._once("POST", "/worker/heartbeat", None, {}, None, (version, context, "Bearer " + token))
                if status == 200:
                    os.replace(pending, identity.path("credential"))
                    identity.load()
                elif status == 401:
                    pending.unlink()
            pending = identity.path("next.pem")
            if pending.exists() and b"CERTIFICATE" in pki.read_private(pending):
                self._activate_certificate()

    def certificate_due(self):
        identity = self.identity
        lifetime = identity.not_after - identity.not_before
        return datetime.now(timezone.utc) > identity.not_after - lifetime / 3

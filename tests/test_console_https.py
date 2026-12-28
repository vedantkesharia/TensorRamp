"""The console over HTTPS: a real TLS edge (Node.js) before a small server that records what reaches it. The whole way with Next.js,
the API and a browser is scripts/https_check.py."""
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from observability_support import ROOT
from tensorramp import console_tls, pki

NODE = shutil.which("node")
NAME = "console.internal"
needs_node = pytest.mark.skipif(not NODE, reason="Node.js is not installed")


class Edge:
    def __init__(self, port, authority, seen):
        self.port, self.authority, self.seen = port, authority, seen

    def context(self, authority=None, **options):
        context = ssl.create_default_context(cafile=str((authority or self.authority) / "ca.pem"))
        for key, value in options.items():
            setattr(context, key, value)
        return context

    def connect(self, context=None, name=NAME):
        return (context or self.context()).wrap_socket(socket.create_connection(("127.0.0.1", self.port), timeout=5), server_hostname=name)

    def send(self, raw, **options):
        with self.connect(**options) as stream:
            stream.sendall(raw)
            answer = b""
            try:
                while block := stream.recv(65536):
                    answer += block
            except (ConnectionError, ssl.SSLError, socket.timeout):
                pass
            return answer

    def ask(self, method="GET", path="/", body=b"", **headers):
        lines = {"Host": f"{NAME}:{self.port}", "Connection": "close", **({"Content-Length": len(body)} if method == "POST" else {}), **{key.replace("_", "-"): value for key, value in headers.items()}}
        answer = self.send((f"{method} {path} HTTP/1.1\r\n" + "".join(f"{key}: {value}\r\n" for key, value in lines.items() if value is not None) + "\r\n").encode() + body)
        head, _, rest = answer.partition(b"\r\n\r\n")
        return int(head.split()[1]), head.decode().lower(), rest


@pytest.fixture(scope="module")
def edge(tmp_path_factory):
    folder, seen = tmp_path_factory.mktemp("edge"), []

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, {key.lower(): value for key, value in self.headers.items()}, body))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.send_header("X-Frame-Options", "ALLOWALL")
            self.end_headers()
            self.wfile.write(b"ok")
        do_POST = do_GET

        def log_message(self, *arguments):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    console_tls.ensure(folder / "tls", NAME)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen([NODE, "server/edge.ts", "--name", NAME, "--port", str(port), "--upstream", f"http://127.0.0.1:{upstream.server_address[1]}", "--identity", str(folder / "tls/server.pem")],
                               cwd=ROOT / "frontend", stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={"PATH": os.environ["PATH"]})
    assert "edge_started" in process.stdout.readline(), process.stderr.read()
    yield Edge(port, folder / "tls", seen)
    process.terminate()
    assert process.wait(timeout=15) == 0
    upstream.shutdown()


@needs_node
def test_a_browser_that_trusts_the_authority_gets_the_page_with_strict_headers(edge):
    status, head, body = edge.ask()
    assert (status, body) == (200, b"ok")
    for header in ("strict-transport-security: max-age=31536000", "x-content-type-options: nosniff", "x-frame-options: deny", "referrer-policy: no-referrer"):
        assert header in head
    with edge.connect() as stream:
        assert stream.version() in ("TLSv1.2", "TLSv1.3")  # the older library of this Python has no 1.3; Node.js below has


@needs_node
def test_plain_text_old_protocols_and_other_names_get_nothing(edge):
    with socket.create_connection(("127.0.0.1", edge.port), timeout=5) as plain:
        plain.sendall(f"GET / HTTP/1.1\r\nHost: {NAME}:{edge.port}\r\n\r\n".encode())
        try:
            assert not plain.recv(100).startswith(b"HTTP/1.1 2")
        except ConnectionError:
            pass
    old = edge.context()
    old.minimum_version, old.maximum_version = ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1
    with pytest.raises((ssl.SSLError, ConnectionError)):
        edge.connect(old)
    with pytest.raises(ssl.SSLCertVerificationError):
        edge.connect(name="other.internal")
    with pytest.raises(ssl.SSLCertVerificationError):  # nobody has to trust it: the machine's own list does not contain it
        edge.connect(ssl.create_default_context())
    before = len(edge.seen)
    for host in ("evil.example", f"127.0.0.1:{edge.port}", NAME):
        assert edge.ask(Host=host)[0] == 421
    assert len(edge.seen) == before


@needs_node
def test_claims_about_the_client_never_reach_the_console(edge):
    edge.ask(X_Forwarded_For="127.0.0.1", X_Forwarded_Proto="http", Forwarded="for=127.0.0.1", X_Real_IP="127.0.0.1", X_Middleware_Subrequest="proxy", X_Client_Cert="CN=agent", Cookie="a=b")
    headers = edge.seen[-1][2]
    assert headers["cookie"] == "a=b" and headers["host"] == f"{NAME}:{edge.port}"
    assert not {name for name in headers if name.startswith(("x-", "forwarded"))}


@needs_node
def test_bodies_need_a_length_and_a_limit_and_cannot_hide_a_second_request(edge):
    before = len(edge.seen)
    assert edge.ask("POST", body=b"x" * 32769)[0] == 413
    host = f"Host: {NAME}:{edge.port}\r\n"
    for raw in (f"POST / HTTP/1.1\r\n{host}Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n",
                f"POST / HTTP/1.1\r\n{host}Content-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET /hidden HTTP/1.1\r\n{host}\r\n",
                f"POST / HTTP/1.1\r\n{host}Content-Length: 4\r\nContent-Length: 40\r\n\r\nabcd", f"GET / HTTP/1.1\r\n{host}X: a\r\n b\x00\r\n\r\n",
                f"GET http://169.254.169.254/ HTTP/1.1\r\n{host}\r\n", f"CONNECT evil.example:443 HTTP/1.1\r\n{host}\r\n", f"GET / HTTP/1.1\r\n{host}X-Big: {'a' * 17000}\r\n\r\n",
                f"GET / HTTP/1.1\r\n{host}{host}\r\n"):
        answer = edge.send(raw.encode())
        assert b" 200 " not in answer.split(b"\r\n")[0], raw[:200]
    assert [entry for entry in edge.seen[before:] if entry[1] == "/hidden" or entry[3]] == []
    assert edge.ask("POST", "/x", b"x" * 32768, Content_Type="application/json")[0] == 200 and len(edge.seen[-1][3]) == 32768
    assert edge.ask("POST", "/x", b"{}", Sec_Fetch_Site="cross-site")[0] == 403


@needs_node
def test_one_address_cannot_use_up_all_logins(edge):
    path = "/api/console/v1/session/login"
    answers = [edge.ask("POST", way, b"{}")[0] for way in (path, path + "/", "/api//console/v1/session/login", "/api/console/v1/session/%6cogin", path + "?a=1") * 3]
    assert answers[:10] == [200] * 10 and set(answers[10:]) == {429}
    assert edge.ask()[0] == 200


@needs_node
def test_a_slow_request_ends(edge):
    began = time.monotonic()
    with edge.connect() as stream:
        stream.settimeout(40)
        stream.sendall(f"GET / HTTP/1.1\r\nHost: {NAME}:{edge.port}\r\nX: ".encode())
        try:
            while stream.recv(1000):
                pass
        except (ConnectionError, ssl.SSLError):
            pass
    assert time.monotonic() - began < 35


@needs_node
@pytest.mark.parametrize("arguments", [["--address", "0.0.0.0"], ["--address", "10.0.0.5"], ["--address", "8.8.8.8", "--private-network"], ["--upstream", "http://example.com"], ["--upstream", "http://127.0.0.1:1/x"]])
def test_the_edge_refuses_to_start_where_it_would_be_exposed(tmp_path, arguments):
    console_tls.ensure(tmp_path / "tls", NAME)
    done = subprocess.run([NODE, "server/edge.ts", "--name", NAME, "--identity", str(tmp_path / "tls/server.pem"), *arguments], cwd=ROOT / "frontend", capture_output=True, text=True, timeout=20)
    assert done.returncode != 0 and "edge_started" not in done.stdout


# Certificates

def test_the_console_and_the_workers_have_separate_authorities(tmp_path):
    console_tls.ensure(tmp_path / "console", NAME)
    workers = pki.Authority.create(tmp_path / "workers")
    console = pki.Authority.load(tmp_path / "console")
    assert console.certificate.subject != workers.certificate.subject
    assert (tmp_path / "console/ca.pem").read_bytes() != (tmp_path / "workers/ca.pem").read_bytes()
    assert (tmp_path / "console/ca.key").stat().st_mode & 0o777 == (tmp_path / "console/server.pem").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="another name"):
        console_tls.ensure(tmp_path / "console", "other.internal")


def handshake(server_pem, authority, name):
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(server_pem)
    a, b = socket.socketpair()

    def answer():
        try:
            server.wrap_socket(a, server_side=True).close()
        except (OSError, ssl.SSLError):
            a.close()
    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        ssl.create_default_context(cafile=str(authority)).wrap_socket(b, server_hostname=name).close()
    finally:
        b.close()
        thread.join(5)


def test_the_authority_cannot_vouch_for_any_other_site(tmp_path):
    """Whoever steals its key can imitate the console, but not a bank."""
    console_tls.ensure(tmp_path / "tls", NAME)
    handshake(tmp_path / "tls/server.pem", tmp_path / "tls/ca.pem", NAME)
    forged = tmp_path / "forged.pem"
    pki.write_private(forged, pki.Authority.load(tmp_path / "tls").issue_server(["bank.example"], days=10))
    with pytest.raises(ssl.SSLCertVerificationError, match="permitted subtree"):
        handshake(forged, tmp_path / "tls/ca.pem", "bank.example")


def test_a_certificate_is_kept_and_renewed_in_time(tmp_path, monkeypatch):
    first, done = console_tls.ensure(tmp_path / "tls", "127.0.0.1")
    assert done == "created" and first.not_valid_after_utc - datetime.now(timezone.utc) > timedelta(days=89)
    assert console_tls.ensure(tmp_path / "tls", "127.0.0.1") == (first, "valid")
    monkeypatch.setattr(console_tls, "RENEW_BEFORE", timedelta(days=100))
    second, done = console_tls.ensure(tmp_path / "tls", "127.0.0.1")
    assert done == "renewed" and second.serial_number != first.serial_number


@needs_node
def test_an_address_as_name_works_with_tls_1_3(tmp_path):
    """In Node.js, because the library of the system Python on macOS does not know limits for addresses."""
    for folder, wanted in (("127.0.0.1", "TLSv1.3"), ("10.0.0.5", "refused")):
        console_tls.ensure(tmp_path / folder, folder)
    code = """const tls = require("node:tls"), fs = require("node:fs"), [pem, ca] = process.argv.slice(1).map((f) => fs.readFileSync(f));
    const s = tls.createServer({key: pem, cert: pem}, (c) => c.end()).listen(0, "127.0.0.1", () => {
      const c = tls.connect({host: "127.0.0.1", port: s.address().port, ca}, () => { console.log(c.getProtocol()); process.exit(0); }).on("error", (e) => { console.log(e.code); process.exit(0); }); }).on("tlsClientError", () => {});"""

    def result(server, authority):
        return subprocess.run([NODE, "-e", code, str(tmp_path / server / "server.pem"), str(tmp_path / authority / "ca.pem")], capture_output=True, text=True, timeout=20).stdout.strip()
    assert result("127.0.0.1", "127.0.0.1") == "TLSv1.3"
    assert result("10.0.0.5", "10.0.0.5") == "ERR_TLS_CERT_ALTNAME_INVALID" and result("127.0.0.1", "10.0.0.5") != "TLSv1.3"


def test_only_a_fitting_certificate_of_ones_own_is_accepted(tmp_path):
    authority = pki.Authority.create(tmp_path / "a")
    content = authority.issue_server([NAME], days=30)
    assert console_tls.own(content, NAME) == content
    with pytest.raises(ValueError, match="not for"):
        console_tls.own(content, "other.internal")
    with pytest.raises(ValueError, match="not valid today"):
        console_tls.own(content, NAME, now=datetime.now(timezone.utc) + timedelta(days=60))
    other = authority.issue_server([NAME], days=30)
    key, chain = content[:content.index(b"-----BEGIN CERTIFICATE")], other[other.index(b"-----BEGIN CERTIFICATE"):]
    if b"PRIVATE KEY" not in key:  # the key stands after the certificate
        end = content.index(b"-----BEGIN PRIVATE KEY")
        key, chain = content[end:], other[:other.index(b"-----BEGIN PRIVATE KEY")]
    with pytest.raises(ValueError, match="does not belong"):
        console_tls.own(chain + key, NAME)


@pytest.mark.parametrize("name", ["8.8.8.8", "0.0.0.0", "169.254.169.254", "Console.Internal", "a b", "-a", "", "a..b", "*.example.com", "1.2.3"], ids=[f"name{n}" for n in range(10)])
def test_names_that_are_public_or_malformed_are_refused(name):
    with pytest.raises(ValueError):
        console_tls.host_name(name)


def test_the_api_accepts_exactly_one_origin_over_https():
    from tensorramp.console_api import web_origin
    assert web_origin(f"https://{NAME}:3443").port == 3443 and web_origin(f"https://{NAME}").port is None
    for value in (f"http://{NAME}:3100", f"https://u@{NAME}", f"https://{NAME}/x", "https://8.8.8.8", f"https://{NAME.upper()}", "https://", "ftp://127.0.0.1:1"):
        with pytest.raises(ValueError):
            web_origin(value)

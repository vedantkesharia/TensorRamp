"""Takes alerts from the local Prometheus and writes down what began, what ended, and what is no longer known.

Prometheus sends to it as to an Alertmanager. The journal is a private file with one JSON object per line; the state is one JSON file.
Both hold names and labels of alerts, never a credential. Nothing leaves this machine unless a person has set up e-mail (alert_mail.py).

Prometheus reports an alert as resolved whenever its expression returns nothing, also because the metrics are gone. So before an end is
written down, Prometheus is asked whether the source of that alert is still being read. If not, the alert becomes `unknown`, not
`resolved`, and stays so until the source has answered again and the alert did not come back.

    python -m tensorramp.alert_receiver serve --port 9095 --prometheus http://127.0.0.1:9090 --directory DIR
    python -m tensorramp.alert_receiver show --directory DIR
    python -m tensorramp.alert_receiver test-mail --mail DIR/mail.json
"""
import argparse
import hashlib
import json
import os
import re
import signal
import smtplib
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import alert_mail

MAX_BODY, MAX_ALERTS, MAX_KNOWN, JOURNAL_BYTES = 1024 * 1024, 1000, 2000, 5_000_000
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal", "alerts")  # the last one is the name of the service in a cluster
SETTLE_SECONDS = 60  # an alert whose source is back gets this long, plus its own waiting time, to appear again
# value of the label "telemetry" of a rule: what must be true for its silence to mean anything
SOURCES = {"exporter": 'min(up{job="tensorramp"}) * min(tensorramp_exporter_collection_success) == 1', "exporter-scrape": 'min(up{job="tensorramp"}) == 1',
           "console": 'min(up{job="console"}) == 1', "worker-server": 'min(up{job="worker-server"}) == 1', "prometheus": 'min(up{job="prometheus"}) == 1'}
_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}")


def moment(value):
    """Prometheus writes nanoseconds; Python 3.9 reads at most microseconds."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)", value)
    if not match:
        raise ValueError("invalid time")
    return datetime.fromisoformat(match[1] + ("+00:00" if match[3] == "Z" else match[3])).timestamp() + float(match[2] or 0)


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def _labels(value):
    if not isinstance(value, dict) or len(value) > 32 or not all(isinstance(k, str) and _NAME.fullmatch(k) and isinstance(v, str) and len(v) <= 1024 for k, v in value.items()):
        raise ValueError("invalid labels")
    return dict(sorted(value.items()))


class Prometheus:
    def __init__(self, url):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "prometheus") or parts.username or parts.path not in ("", "/"):
            raise ValueError("Prometheus must be a plain address of this machine")
        self.url, self.opener = url.rstrip("/"), urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _get(self, path):
        with self.opener.open(self.url + path, timeout=3) as response:
            return json.loads(response.read(4 * MAX_BODY))["data"]

    def answers(self):
        try:
            self._get("/api/v1/query?query=1")
            return True
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def reads(self, source):
        """Whether the metrics behind an alert are being read right now. Any doubt means no."""
        try:
            return bool(self._get("/api/v1/query?" + urllib.parse.urlencode({"query": SOURCES[source]}))["result"])
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def active(self):
        """Labels of alerts that fire or wait for their time, or None."""
        try:
            return [_labels(item["labels"]) for item in self._get("/api/v1/alerts")["alerts"]]
        except (OSError, ValueError, KeyError, TypeError):
            return None


class Receiver:
    """state of an alert: firing, resolved or unknown"""

    def __init__(self, directory, prometheus, now=time.time, settle=SETTLE_SECONDS, mail=None):
        self.directory, self.prometheus, self.now, self.settle = Path(directory), prometheus, now, settle
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.journal, self.state = self.directory / "journal.jsonl", self.directory / "state.json"
        self.lock, self.reachable = threading.Lock(), None
        self.writing = threading.Lock()  # the mailer reports its own failures while the other lock may be held
        self.mailer = alert_mail.Mailer(mail, self.directory, self._write, now) if mail else None
        try:
            self.known = json.loads(self.state.read_text())
        except FileNotFoundError:
            self.known = {}

    def _write(self, event, entry=None, **more):
        line = {"at": stamp(self.now()), "event": event, **({key: entry[key] for key in ("labels", "summary", "began")} if entry else {}), **more}
        with self.writing:
            if self.journal.exists() and self.journal.stat().st_size > JOURNAL_BYTES:
                self.journal.replace(self.journal.with_suffix(".jsonl.1"))
            with os.fdopen(os.open(self.journal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as stream:
                stream.write(json.dumps(line, sort_keys=True) + "\n")
        if self.mailer:
            self.mailer.add(line)

    def _save(self):
        if len(self.known) > MAX_KNOWN:  # ended ones first; what fires is never forgotten
            for key in sorted((key for key, entry in self.known.items() if entry["state"] == "resolved"), key=lambda key: self.known[key]["changed"])[:len(self.known) - MAX_KNOWN]:
                del self.known[key]
        temporary = self.state.with_suffix(".new")
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
            json.dump(self.known, stream, indent=1, sort_keys=True)
        temporary.replace(self.state)

    def _change(self, entry, state, **more):
        entry.update(state=state, changed=self.now(), healthy_since=None)
        self._write(state, entry, **more)

    def _reads(self, entry):
        return self.prometheus.reads(entry["labels"].get("telemetry", ""))

    def accept(self, alerts):
        if not isinstance(alerts, list) or len(alerts) > MAX_ALERTS:
            raise ValueError("invalid alerts")
        parsed = []
        for alert in alerts:  # everything is checked before anything is written
            labels = _labels(alert["labels"])
            if "alertname" not in labels:
                raise ValueError("an alert has no name")
            summary = str((alert.get("annotations") or {}).get("summary", ""))[:500]
            parsed.append((hashlib.sha256(json.dumps(labels).encode()).hexdigest()[:32], labels, summary, moment(alert["startsAt"]), moment(alert["endsAt"])))
        with self.lock:
            for key, labels, summary, began, ends in parsed:
                entry, active = self.known.get(key), ends > self.now()
                if active:
                    if entry is None or entry["state"] == "resolved":
                        entry = self.known[key] = {"labels": labels, "summary": summary, "began": stamp(began)}
                        self._change(entry, "firing")
                    elif entry["state"] == "unknown":
                        self._change(entry, "firing", after="unknown")
                    entry["ends"] = ends
                elif entry is not None and entry["state"] == "firing":
                    if self._reads(entry):
                        self._change(entry, "resolved")
                    else:
                        self._change(entry, "unknown", reason="its metrics are not being read")
            self._save()

    def look(self):
        """Every few seconds: alerts Prometheus went silent about, unknown ones that can be decided, and Prometheus itself."""
        with self.lock:
            before, reachable = json.dumps(self.known, sort_keys=True), self.prometheus.answers()
            if reachable != self.reachable:
                if not reachable or self.reachable is not None:
                    self._write("monitoring_back" if reachable else "monitoring_lost")
                self.reachable = reachable
            active = self.prometheus.active() if reachable else None
            for entry in self.known.values():
                if entry["state"] == "firing" and entry["ends"] <= self.now():
                    self._change(entry, "unknown", reason="Prometheus stopped reporting it")
                elif entry["state"] == "unknown":
                    if active is None or entry["labels"] in active or not self._reads(entry):
                        entry["healthy_since"] = None
                    elif entry["healthy_since"] is None:
                        entry["healthy_since"] = self.now()
                    elif self.now() - entry["healthy_since"] >= self.settle:
                        self._change(entry, "resolved", after="unknown")
            if json.dumps(self.known, sort_keys=True) != before:
                self._save()

    def answer(self):
        with self.lock:
            return {"monitoring": self.reachable, "mail": self.mailer.answer() if self.mailer else None, "alerts": [{key: entry[key] for key in ("state", "labels", "summary", "began")} | {"changed": stamp(entry["changed"])}
                                                             for entry in sorted(self.known.values(), key=lambda entry: -entry["changed"])]}


def serve(receiver, port, address="127.0.0.1"):
    class Handler(BaseHTTPRequestHandler):
        timeout = 5
        server_version, sys_version = "TensorRamp", ""

        def reply(self, status, body):
            content = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def local(self):
            """A web page can send to this machine, but not under one of these names and with this content type."""
            return self.headers.get("Host", "").rsplit(":", 1)[0] in HOSTS

        def do_GET(self):
            if not self.local() or self.path not in ("/", "/-/ready"):
                return self.reply(404, {"error": "not found"})
            self.reply(200, receiver.answer() if self.path == "/" else {"ready": True})

        def do_POST(self):
            self.close_connection = True
            length = self.headers.get("Content-Length", "")
            if not self.local() or self.path != "/api/v2/alerts" or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply(404, {"error": "not found"})
            if not length.isdigit() or int(length) > MAX_BODY:
                return self.reply(413, {"error": "too large"})
            try:
                receiver.accept(json.loads(self.rfile.read(int(length))))
            except (ValueError, KeyError, TypeError, AttributeError):
                return self.reply(400, {"error": "invalid alerts"})
            self.reply(200, {})

        def log_message(self, *arguments):
            pass

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    return server


def show(directory, lines=20):
    try:
        known = json.loads((Path(directory) / "state.json").read_text())
    except FileNotFoundError:
        known = {}
    words = {"firing": "FIRING  ", "unknown": "UNKNOWN ", "resolved": "resolved"}
    for entry in sorted(known.values(), key=lambda entry: ("firing", "unknown", "resolved").index(entry["state"]))[:lines]:
        print(f"{words[entry['state']]}  {stamp(entry['changed'])}  {entry['labels']['alertname']}\n          {entry['summary']}")
    if not known:
        print("No alert has been received.")
    try:
        waiting = len(json.loads((Path(directory) / "waiting-mail.json").read_text())["notices"])
    except FileNotFoundError:
        waiting = 0
    if waiting:
        print(f"{waiting} notices wait for the mail server.")
    return any(entry["state"] != "resolved" for entry in known.values())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "show"):
        command = commands.add_parser(name)
        command.add_argument("--directory", type=Path, required=True)
    commands.add_parser("test-mail", help="send one message now").add_argument("--mail", type=Path, required=True)
    serving = commands.choices["serve"]
    serving.add_argument("--mail", type=Path, help="mail.json; its password is the file mail-password beside it")
    serving.add_argument("--address", default="127.0.0.1", help="another address than this machine needs --private-network")
    serving.add_argument("--private-network", action="store_true")
    serving.add_argument("--port", type=int, default=9095)
    serving.add_argument("--prometheus", default="http://127.0.0.1:9090")
    serving.add_argument("--interval-seconds", type=float, default=10)
    serving.add_argument("--settle-seconds", type=float, default=SETTLE_SECONDS)
    options = parser.parse_args(argv)
    os.umask(0o077)
    if options.command == "show":
        show(options.directory)
        return 0
    if options.command == "test-mail":
        try:
            settings = alert_mail.Settings.load(options.mail)
            refused = settings.send(alert_mail.compose(settings, [{"event": "test", "at": stamp(time.time()), "summary": "If you can read this, alerts reach you."}]))
        except (OSError, ValueError, smtplib.SMTPException) as error:
            print(f"Not sent: {error if type(error) is ValueError else alert_mail.failure(error)}", file=sys.stderr)
            return 1
        print(f"The mail server took the message for {len(settings.recipients) - refused} of {len(settings.recipients)} recipients. Check that it arrived.")
        return 1 if refused else 0
    from .remote_server import check_exposure
    check_exposure(options.address, options.private_network)
    receiver = Receiver(options.directory, Prometheus(options.prometheus), settle=options.settle_seconds, mail=alert_mail.Settings.load(options.mail) if options.mail else None)
    server, stopping = serve(receiver, options.port, options.address), threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stopping.set())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"event": "alert_receiver_started", "port": server.server_address[1]}), flush=True)
    if receiver.mailer:  # on its own, because a slow mail server must not delay the look at Prometheus
        def deliver():
            while not stopping.wait(1):
                receiver.mailer.deliver()
        threading.Thread(target=deliver, daemon=True).start()
    while not stopping.wait(options.interval_seconds):
        receiver.look()
    server.shutdown()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

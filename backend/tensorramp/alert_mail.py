"""Sends what the alert receiver writes down to people, by e-mail over SMTP.

Every notice first goes into a private file and leaves it only after a mail server has accepted it, so a restart or an unreachable server
loses nothing. Notices that come close together travel in one message. A message can arrive twice after a crash, but not silently never:
what waits is shown by `alerts`, and an outage of the mail server is in the journal.

It says nothing if the whole machine is off. Only somebody outside can notice that.
"""
import json
import os
import re
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

LOOPBACK = ("127.0.0.1", "localhost")
MAX_WAITING, MAX_LISTED = 500, 50
GROUP_SECONDS, PAUSE_SECONDS, RETRY_SECONDS = 10, 60, (30, 60, 300, 900)
_ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9.-]{1,253}")
_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
# In this order of urgency. An alert whose metrics are gone is never announced as over.
WORDS = {"monitoring_lost": "MONITORING LOST", "firing": "FIRING", "unknown": "UNKNOWN", "monitoring_back": "MONITORING BACK", "resolved": "RESOLVED", "test": "TEST"}
MEANING = {"monitoring_lost": "Prometheus does not answer. Until it is back, no alert can begin or end.",
           "firing": "The fault exists now.",
           "unknown": "This is NOT an all-clear: the metrics behind these alerts are missing, so nobody knows whether the fault still exists.",
           "monitoring_back": "Prometheus answers again.", "resolved": "The metrics are being read and show that the fault is over.",
           "test": "Only a test of this notification channel."}


class Settings:
    """mail.json: host, port, security, sender, recipients; optionally username, ca_file. The password is a file of its own."""

    def __init__(self, values, password=None):
        known = {"host", "port", "security", "sender", "recipients", "username", "ca_file", "environment"}
        if not isinstance(values, dict) or set(values) - known:
            raise ValueError("The mail settings have unknown entries")
        self.host, self.port, self.security = values.get("host"), values.get("port"), values.get("security", "starttls")
        self.sender, self.recipients = values.get("sender"), values.get("recipients")
        self.username, self.ca_file, self.password = values.get("username"), values.get("ca_file"), password
        self.environment = str(values.get("environment", ""))[:40]
        if not isinstance(self.host, str) or not _HOST.fullmatch(self.host) or not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("The mail server needs a name and a port")
        if self.security not in ("starttls", "tls", "none"):
            raise ValueError("The security of the mail connection is starttls, tls or none")
        if self.security == "none" and self.host not in LOOPBACK:
            raise ValueError("Mail without encryption is only possible to a server on this machine")
        if not isinstance(self.recipients, list) or not 1 <= len(self.recipients) <= 20:
            raise ValueError("Name 1 to 20 recipients")
        if not all(isinstance(address, str) and _ADDRESS.fullmatch(address) for address in (self.sender, *self.recipients)):
            raise ValueError("A mail address is not valid")
        if (self.username is None) != (password is None):
            raise ValueError("A user name needs a password, and the other way round")
        if password is not None and self.security == "none":
            raise ValueError("A password is never sent without encryption")

    @classmethod
    def load(cls, path):
        path = Path(path)
        values, secret = json.loads(path.read_text()), path.with_name("mail-password")
        if values.get("username") is None:
            return cls(values)
        if secret.stat().st_mode & 0o007:
            raise ValueError("The file with the mail password is readable by everybody")
        return cls(values, secret.read_text().rstrip("\n"))

    def send(self, message):
        """Returns how many recipients the server refused. Raises when it took the message for none."""
        context = ssl.create_default_context(cafile=self.ca_file) if self.security != "none" else None
        if context:
            context.minimum_version = ssl.TLSVersion.TLSv1_2
        kind, more = (smtplib.SMTP_SSL, {"context": context}) if self.security == "tls" else (smtplib.SMTP, {})
        with kind(self.host, self.port, timeout=15, local_hostname="tensorramp.invalid", **more) as server:
            if self.security == "starttls":
                server.starttls(context=context)  # raises when the server does not offer it; there is no way back to plain text
            if self.username is not None:
                server.login(self.username, self.password)
            return len(server.send_message(message, self.sender, self.recipients))


def compose(settings, notices, forgotten=0):
    groups = [(event, [notice for notice in notices if notice["event"] == event]) for event in WORDS]
    groups = [(event, found) for event, found in groups if found]
    counts = ", ".join(f"{WORDS[event]} {len(found)}" if len(found) > 1 else WORDS[event] for event, found in groups)
    names = sorted({notice["name"] for notice in notices if notice.get("name")})
    lines = []
    for event, found in groups:
        lines += [WORDS[event], MEANING[event], ""]
        for notice in found[:MAX_LISTED]:
            lines.append(f"- {notice['at']}  {notice.get('name') or 'monitoring'}" + (f"  [{notice['severity']}]" if notice.get("severity") else ""))
            lines += [f"  {notice[key]}" for key in ("summary", "reason") if notice.get(key)]
        if len(found) > MAX_LISTED:
            lines.append(f"- and {len(found) - MAX_LISTED} more, see the journal")
        lines.append("")
    if forgotten:
        lines += [f"{forgotten} older notices could not be kept while the mail server was away. They are in the journal.", ""]
    message = EmailMessage()
    # Names come from rule files, but a line break would still start a new header.
    subject = f"[TensorRamp{' ' + settings.environment if settings.environment else ''}] {counts}" + (": " + ", ".join(names[:3]) + (" ..." if len(names) > 3 else "") if names else "")
    message["Subject"] = re.sub(r"[^\x20-\x7e]", " ", subject)[:200]
    message["From"], message["To"] = settings.sender, ", ".join(settings.recipients)
    message["Date"], message["Message-ID"] = formatdate(), make_msgid(domain="tensorramp.invalid")
    message["Auto-Submitted"] = "auto-generated"
    message.set_content("\n".join(lines))
    return message


def failure(error):
    """The kind of the error only: answers of a mail server can contain addresses."""
    code = getattr(error, "smtp_code", None)
    return type(error).__name__ + (f" {code}" if isinstance(code, int) else "")


class Mailer:
    def __init__(self, settings, directory, journal=lambda event, **more: None, now=time.time):
        self.settings, self.file, self.journal, self.now = settings, Path(directory) / "waiting-mail.json", journal, now
        self.lock, self.error, self.failed, self.not_before = threading.Lock(), None, 0, 0.0
        try:
            found = json.loads(self.file.read_text())
        except FileNotFoundError:
            found = {"notices": [], "forgotten": 0}
        self.waiting, self.forgotten = found["notices"], found["forgotten"]

    def _save(self):
        temporary = self.file.with_suffix(".new")
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
            json.dump({"notices": self.waiting, "forgotten": self.forgotten}, stream)
        temporary.replace(self.file)

    def add(self, line):
        if line["event"] not in WORDS:
            return
        labels = line.get("labels") or {}
        with self.lock:
            if not self.waiting:
                self.not_before = max(self.not_before, self.now() + GROUP_SECONDS)
            self.waiting.append({"event": line["event"], "at": line["at"], "name": labels.get("alertname"), "severity": labels.get("severity"),
                                 "summary": line.get("summary"), "reason": line.get("reason")})
            if len(self.waiting) > MAX_WAITING:
                self.forgotten += len(self.waiting) - MAX_WAITING
                del self.waiting[:len(self.waiting) - MAX_WAITING]
            self._save()

    def deliver(self):
        """One attempt if something waits and its time has come. The lock is not held while the server is asked."""
        with self.lock:
            if not self.waiting or self.now() < self.not_before:
                return False
            notices, forgotten = list(self.waiting), self.forgotten
        try:
            refused = self.settings.send(compose(self.settings, notices, forgotten))
        except (OSError, smtplib.SMTPException, ValueError) as error:
            self.not_before = self.now() + RETRY_SECONDS[min(self.failed, len(RETRY_SECONDS) - 1)]
            self.failed += 1
            if self.error is None:
                self.journal("mail_failed", reason=failure(error))
            self.error = failure(error)
            return False
        with self.lock:
            sent = {id(notice) for notice in notices}  # some may have been forgotten or added meanwhile
            self.waiting = [notice for notice in self.waiting if id(notice) not in sent]
            self.forgotten -= forgotten
            self._save()
            self.not_before = self.now() + PAUSE_SECONDS
        if self.error is not None:
            self.journal("mail_back")
        if refused:
            self.journal("mail_partly_refused", reason=f"{refused} of {len(self.settings.recipients)} recipients")
        self.error, self.failed = None, 0
        return True

    def answer(self):
        with self.lock:
            return {"waiting": len(self.waiting), "error": self.error}

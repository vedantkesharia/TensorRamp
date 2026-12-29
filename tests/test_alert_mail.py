"""Alerts by mail, against a mail server on this machine with real TLS and a real login. Nothing leaves the machine."""
import json
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import smtp_receiver  # noqa: E402
from tensorramp import alert_mail, alert_receiver, pki  # noqa: E402
from tensorramp.alert_mail import Mailer, Settings, compose  # noqa: E402
from tests.test_alert_receiver import Fake, alert, events  # noqa: E402

LOGIN = ("alerts", "a password with spaces")


@pytest.fixture(scope="module")
def authority(tmp_path_factory):
    folder = tmp_path_factory.mktemp("mail-pki") / "ca"
    pki.Authority.create(folder)
    pki.write_private(folder / "server.pem", pki.Authority.load(folder).issue_server(["127.0.0.1"], 1))
    return folder


@pytest.fixture
def server(authority):
    found = smtp_receiver.Receiver(identity=authority / "server.pem", login=LOGIN)
    yield found
    found.close()


def values(server, authority, **changes):
    return {"host": "127.0.0.1", "port": server.port, "security": "starttls", "sender": "platform@tensorramp.example", "recipients": ["one@tensorramp.example"],
            "username": LOGIN[0], "ca_file": str(authority / "ca.pem"), "environment": "test", **changes}


@pytest.fixture
def world(tmp_path, server, authority):
    clock, fake = [1_800_000_000.0], Fake()
    receiver = alert_receiver.Receiver(tmp_path / "alerts", fake, now=lambda: clock[0], settle=60, mail=Settings(values(server, authority), LOGIN[1]))
    return receiver, fake, clock, server


def subjects(server):
    return [message["Subject"] for _, _, message, _ in server.messages]


def test_begin_unknown_and_end_are_three_different_messages(world):
    receiver, fake, clock, server = world
    receiver.accept([alert(clock)])
    assert not receiver.mailer.deliver() and server.messages == []  # first it waits for what comes together
    clock[0] += alert_mail.GROUP_SECONDS
    assert receiver.mailer.deliver()
    fake.readable = False
    receiver.accept([alert(clock, ends=-1)])  # Prometheus says "over", but only because the metrics are gone
    clock[0] += alert_mail.PAUSE_SECONDS
    assert receiver.mailer.deliver()
    fake.readable = True
    receiver.look()
    clock[0] += 60
    receiver.look()
    clock[0] += alert_mail.PAUSE_SECONDS
    assert receiver.mailer.deliver()
    assert subjects(server) == [f"[TensorRamp test] {word}: TensorRampOutboxDead" for word in ("FIRING", "UNKNOWN", "RESOLVED")]
    text = server.messages[1][2].get_content()
    assert "NOT an all-clear" in text and "its metrics are not being read" in text and "RESOLVED" not in text
    sender, recipients, message, encrypted = server.messages[0]
    assert encrypted and sender == "platform@tensorramp.example" and recipients == ["one@tensorramp.example"] and message["Auto-Submitted"] == "auto-generated"


def test_losing_prometheus_is_announced(world):
    receiver, fake, clock, server = world
    receiver.look()
    fake.up = False
    receiver.look()
    clock[0] += 60
    assert receiver.mailer.deliver() and "MONITORING LOST" in subjects(server)[0]
    fake.up = True
    receiver.look()
    clock[0] += 60
    assert receiver.mailer.deliver() and "MONITORING BACK" in subjects(server)[1]


def test_what_happens_together_is_one_message(world):
    receiver, _, clock, server = world
    receiver.accept([alert(clock, name=f"Alert{number}") for number in range(60)])
    clock[0] += 60
    assert receiver.mailer.deliver() and not receiver.mailer.deliver()
    assert subjects(server) == ["[TensorRamp test] FIRING 60: Alert0, Alert1, Alert10 ..."] and "and 10 more" in server.messages[0][2].get_content()


def test_an_unreachable_server_loses_nothing_even_over_a_restart(world, authority, tmp_path):
    receiver, fake, clock, server = world
    server.script = "later"
    receiver.accept([alert(clock)])
    for _ in range(3):
        clock[0] += 1000
        assert not receiver.mailer.deliver()
    assert events(receiver) == ["firing", "mail_failed"] and receiver.answer()["mail"] == {"waiting": 1, "error": "SMTPSenderRefused 451"}
    assert not receiver.mailer.deliver(), "a failed attempt waits before the next one"
    waiting = tmp_path / "alerts/waiting-mail.json"
    assert stat.S_IMODE(waiting.stat().st_mode) == 0o600
    again = alert_receiver.Receiver(tmp_path / "alerts", fake, now=lambda: clock[0], settle=60, mail=Settings(values(server, authority), LOGIN[1]))
    server.script = "take"
    assert again.mailer.deliver() and len(server.messages) == 1 and json.loads(waiting.read_text())["notices"] == []
    again.accept([alert(clock)])
    clock[0] += 1000
    assert not again.mailer.deliver() and len(server.messages) == 1, "a restart announces nothing twice"


def test_an_outage_is_journalled_once_and_its_end_too(world):
    receiver, _, clock, server = world
    server.script = "later"
    receiver.accept([alert(clock)])
    for _ in range(4):
        clock[0] += 1000
        receiver.mailer.deliver()
    server.script = "take"
    clock[0] += 1000
    assert receiver.mailer.deliver() and events(receiver) == ["firing", "mail_failed", "mail_back"]


def test_the_queue_is_bounded_and_says_what_it_dropped(world, monkeypatch):
    receiver, _, clock, server = world
    monkeypatch.setattr(alert_mail, "MAX_WAITING", 5)
    receiver.accept([alert(clock, name=f"Alert{number}") for number in range(8)])
    clock[0] += 60
    assert receiver.mailer.deliver() and "3 older notices could not be kept" in server.messages[0][2].get_content()
    assert receiver.mailer.forgotten == 0


def test_a_refused_recipient_is_noticed_and_the_others_get_it(server, authority, tmp_path):
    clock, journal = [0.0], []
    server.refused = {"gone@tensorramp.example"}
    settings = Settings(values(server, authority, recipients=["one@tensorramp.example", "gone@tensorramp.example"]), LOGIN[1])
    mailer = Mailer(settings, tmp_path, lambda event, **more: journal.append((event, more["reason"])), lambda: clock[0])
    mailer.add({"event": "firing", "at": "now", "labels": {"alertname": "A"}})
    clock[0] = 60
    assert mailer.deliver() and server.messages[0][1] == ["one@tensorramp.example"] and journal == [("mail_partly_refused", "1 of 2 recipients")]


def test_no_way_back_to_plain_text_and_no_foreign_certificate(server, authority, tmp_path):
    message = lambda settings: compose(settings, [{"event": "test", "at": "now"}])  # noqa: E731
    server.script = "no-starttls"
    settings = Settings(values(server, authority), LOGIN[1])
    with pytest.raises(alert_mail.smtplib.SMTPNotSupportedError):
        settings.send(message(settings))
    server.script = "take"
    unknown = Settings(values(server, authority, ca_file=None), LOGIN[1])
    with pytest.raises(alert_mail.ssl.SSLCertVerificationError):
        unknown.send(message(unknown))
    named = Settings(values(server, authority, host="localhost"), LOGIN[1])  # the certificate is for another name
    with pytest.raises(alert_mail.ssl.SSLCertVerificationError):
        named.send(message(named))
    wrong = Settings(values(server, authority), "wrong")
    with pytest.raises(alert_mail.smtplib.SMTPAuthenticationError) as error:
        wrong.send(message(wrong))
    assert alert_mail.failure(error.value) == "SMTPAuthenticationError 535"
    assert server.messages == [] and server.commands.count("AUTH") == 1, "the password was sent only after the certificate was checked"


def test_tls_from_the_first_byte(authority):
    server = smtp_receiver.Receiver(identity=authority / "server.pem", implicit=True, login=LOGIN)
    try:
        settings = Settings(values(server, authority, security="tls"), LOGIN[1])
        assert settings.send(compose(settings, [{"event": "test", "at": "now"}])) == 0 and server.messages[0][3]
    finally:
        server.close()


@pytest.mark.parametrize("changes, password", [
    ({"security": "none", "username": None, "host": "mail.example"}, None), ({"security": "none"}, "x"), ({"security": "ssl"}, "x"), ({}, None), ({"username": None}, "x"),
    ({"recipients": []}, "x"), ({"recipients": ["a@b.example\r\nBcc: c@d.example"]}, "x"), ({"sender": "nobody"}, "x"), ({"host": "a b"}, "x"), ({"port": 0}, "x"), ({"password": "x"}, "x")])
def test_unsafe_settings_are_refused(changes, password):
    base = {"host": "127.0.0.1", "port": 587, "sender": "a@b.example", "recipients": ["c@d.example"], "username": "u"}
    with pytest.raises(ValueError):
        Settings({**base, **changes}, password)


def test_a_name_cannot_add_a_header(server, authority):
    settings = Settings(values(server, authority), LOGIN[1])
    message = compose(settings, [{"event": "firing", "at": "now", "name": "A\r\nBcc: other@tensorramp.example", "summary": "s"}])
    assert "Bcc" not in message and "\n" not in message["Subject"]


def test_the_password_is_a_private_file_and_appears_nowhere(world, authority, tmp_path, capsys):
    receiver, _, clock, server = world
    folder = tmp_path / "mail"
    folder.mkdir()
    (folder / "mail.json").write_text(json.dumps(values(server, authority)))
    (folder / "mail-password").write_text(LOGIN[1] + "\n")
    (folder / "mail-password").chmod(0o644)
    assert alert_receiver.main(["test-mail", "--mail", str(folder / "mail.json")]) == 1 and "readable by everybody" in capsys.readouterr().err
    (folder / "mail-password").chmod(0o600)
    assert alert_receiver.main(["test-mail", "--mail", str(folder / "mail.json")]) == 0 and "TEST" in subjects(server)[0]
    receiver.accept([alert(clock)])
    clock[0] += 60
    receiver.mailer.deliver()
    written = "".join(path.read_text() for path in (tmp_path / "alerts").iterdir()) + capsys.readouterr().out + str(receiver.answer()) + "".join(m.as_string() for _, _, m, _ in server.messages)
    assert LOGIN[1] not in written

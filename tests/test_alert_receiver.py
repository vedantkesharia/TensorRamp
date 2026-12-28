"""The alert receiver: what it writes down, above all when metrics are missing. With a real Prometheus: scripts/alert_drill.py."""
import http.client
import json
import threading

import pytest

from tensorramp import alert_receiver
from tensorramp.alert_receiver import Prometheus, Receiver, moment, serve, stamp


class Fake:
    """What Prometheus would answer."""

    def __init__(self):
        self.up, self.readable, self.alerts = True, True, []

    def answers(self):
        return self.up

    def reads(self, source):
        return self.up and self.readable and source in alert_receiver.SOURCES

    def active(self):
        return self.alerts if self.up else None


@pytest.fixture
def world(tmp_path):
    clock = [1_800_000_000.0]
    fake = Fake()
    receiver = Receiver(tmp_path / "alerts", fake, now=lambda: clock[0], settle=60)
    return receiver, fake, clock


def alert(clock, ends=240, name="TensorRampOutboxDead", **labels):
    return {"labels": {"alertname": name, "telemetry": "exporter", **labels}, "annotations": {"summary": "s"}, "startsAt": stamp(clock[0] - 30).replace("+00:00", ".123456789Z"),
            "endsAt": stamp(clock[0] + ends)}


def events(receiver):
    return [json.loads(line)["event"] for line in receiver.journal.read_text().splitlines()]


def test_firing_and_resolution_are_written_once(world):
    receiver, _, clock = world
    for _ in range(3):
        receiver.accept([alert(clock)])
        clock[0] += 60
    receiver.accept([alert(clock, ends=-1)])
    receiver.accept([alert(clock, ends=-1)])
    assert events(receiver) == ["firing", "resolved"]
    receiver.accept([alert(clock)])  # the same fault again
    assert events(receiver) == ["firing", "resolved", "firing"]


def test_an_end_without_metrics_is_unknown_until_the_source_is_back(world):
    receiver, fake, clock = world
    receiver.accept([alert(clock)])
    fake.readable = False
    receiver.accept([alert(clock, ends=-1)])
    assert events(receiver) == ["firing", "unknown"]
    fake.readable = True
    receiver.look()
    clock[0] += 59
    receiver.look()
    assert events(receiver)[-1] == "unknown"
    clock[0] += 2
    receiver.look()
    assert events(receiver) == ["firing", "unknown", "resolved"]
    assert json.loads(receiver.journal.read_text().splitlines()[-1])["after"] == "unknown"


def test_a_fault_that_outlived_the_gap_is_firing_again_and_never_was_resolved(world):
    receiver, fake, clock = world
    receiver.accept([alert(clock)])
    fake.readable = False
    receiver.accept([alert(clock, ends=-1)])
    fake.readable, fake.alerts = True, [dict(sorted(alert(clock)["labels"].items()))]  # waits for its time again
    for _ in range(5):
        clock[0] += 60
        receiver.look()
    receiver.accept([alert(clock)])
    assert events(receiver) == ["firing", "unknown", "firing"]


def test_silence_of_prometheus_is_not_good_news(world):
    receiver, fake, clock = world
    receiver.look()
    receiver.accept([alert(clock)])
    fake.up = False
    clock[0] += 300
    receiver.look()
    assert events(receiver) == ["firing", "monitoring_lost", "unknown"]
    fake.up = True
    receiver.look()
    assert events(receiver)[-1] == "monitoring_back" and receiver.answer()["alerts"][0]["state"] == "unknown"


def test_an_alert_without_a_known_source_never_counts_as_resolved(world):
    receiver, _, clock = world
    odd = alert(clock)
    odd["labels"]["telemetry"] = "elsewhere"
    receiver.accept([odd])
    receiver.accept([{**odd, "endsAt": stamp(clock[0] - 1)}])
    assert events(receiver) == ["firing", "unknown"]


def test_a_restart_forgets_nothing(world):
    receiver, fake, clock = world
    receiver.accept([alert(clock)])
    again = Receiver(receiver.directory, fake, now=lambda: clock[0])
    again.accept([alert(clock), alert(clock, name="Other")])
    again.accept([alert(clock, ends=-1)])
    assert events(again) == ["firing", "firing", "resolved"]
    assert receiver.journal.stat().st_mode & 0o777 == receiver.state.stat().st_mode & 0o777 == 0o600


def test_memory_and_journal_stay_bounded(world, monkeypatch):
    receiver, _, clock = world
    monkeypatch.setattr(alert_receiver, "MAX_KNOWN", 5)
    monkeypatch.setattr(alert_receiver, "JOURNAL_BYTES", 2000)
    receiver.accept([alert(clock, name="Stays")])
    for number in range(20):
        receiver.accept([alert(clock, name=f"A{number}")])
        receiver.accept([alert(clock, name=f"A{number}", ends=-1)])
    assert len(receiver.known) == 5 and "Stays" in {entry["labels"]["alertname"] for entry in receiver.known.values()}
    assert receiver.journal.stat().st_size < 3000


def test_nothing_is_written_for_an_invalid_message(world):
    receiver, _, clock = world
    for bad in ({}, [{}], [{"labels": {}}], [alert(clock), {"labels": {"alertname": "x"}, "startsAt": "now", "endsAt": "later"}], [alert(clock)] * 1001,
                [{**alert(clock), "labels": {"alertname": "x" * 2000}}], [{**alert(clock), "labels": {"a-b": "c"}}]):
        with pytest.raises((ValueError, KeyError)):
            receiver.accept(bad)
    assert not receiver.journal.exists()
    assert moment("2026-12-27T00:00:00.5Z") + 0.5 == moment("2026-12-27T01:00:01+01:00")


def test_only_this_machine_and_only_prometheus_messages(world):
    receiver, _, clock = world
    server = serve(receiver, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port, good = server.server_address[1], json.dumps([alert(clock)])

    def send(method="POST", path="/api/v2/alerts", body=good, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request(method, path, body, {"Content-Type": "application/json", **headers})
        answer = connection.getresponse()
        found = answer.status, answer.read()
        connection.close()
        return found
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert send(Host="evil.example")[0] == send(**{"Content-Type": "text/plain"})[0] == send(path="/api/v1/alerts")[0] == 404
        assert send(body="nonsense")[0] == 400 and send(**{"Content-Length": str(2 ** 21)}, body=None)[0] == 413
        assert not receiver.journal.exists()
        assert send(Host="host.docker.internal:9095") == (200, b"{}")
        assert json.loads(send("GET", "/", None)[1])["alerts"][0]["state"] == "firing"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("url", ["https://127.0.0.1:9090", "http://example.com", "http://u:p@127.0.0.1:9090", "http://127.0.0.1:9090/x", "http://169.254.169.254"])
def test_it_asks_only_a_local_prometheus(url):
    with pytest.raises(ValueError):
        Prometheus(url)

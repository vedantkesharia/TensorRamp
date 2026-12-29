"""The command that starts and stops the local platform: what it must never do, and how it recognises its own processes. The whole path
with a database, containers and a browser is scripts/acceptance.py."""
import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from observability_support import ROOT
from tensorramp import tracking_cli

sys.path.insert(0, str(ROOT / "scripts"))
import local_platform  # noqa: E402
from local_platform import Platform, Problem  # noqa: E402

SOURCE = (ROOT / "scripts/local_platform.py").read_text()


@pytest.fixture
def platform(tmp_path, monkeypatch):
    monkeypatch.setattr(local_platform, "ROOT", tmp_path)
    found = Platform("acceptance")
    yield found
    for path in (tmp_path / ".local/platform/acceptance/run").glob("*.json"):
        try:
            os.killpg(json.loads(path.read_text())["pid"], signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def alive(pid):
    return bool(Platform.born(pid)) and "Z" not in subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout


def test_it_never_deletes_downloads_or_opens_a_port_to_others():
    for word in ('"down"', '"rm"', "prune", "DROP ", "TRUNCATE", "DELETE FROM", "SIGKILL", "0.0.0.0", '"pull"', '"install"', "--gpus", "enable-physical-gpu"):
        assert word not in SOURCE, word
    assert "--pull=never" in SOURCE and "--pull=false" in SOURCE and "--no-build" in SOURCE and SOURCE.count('"up", "-d"') == SOURCE.count('"--pull", "never"') == 2


def test_a_service_starts_once_and_ends_with_everything_it_started(platform, tmp_path):
    # Like MLflow: the parent ends at once and leaves its child behind.
    child = tmp_path / "child"
    code = f"import subprocess,sys,time;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);open({str(child)!r},'w').write(str(p.pid));time.sleep(60)"
    begin = lambda: platform.launch("demo", [sys.executable, "-c", code], platform.environment(), check=lambda: child.exists() and child.read_text())  # noqa: E731
    assert begin() == "started" and begin() == "already running"
    leader, orphan = platform.running("demo"), int(child.read_text())
    assert alive(leader) and alive(orphan)
    assert platform.end("demo") == "stopped" and not alive(leader) and not alive(orphan)
    assert platform.end("demo") == "not running"


def test_an_orphan_of_a_crashed_service_is_ended_too(platform, tmp_path):
    child = tmp_path / "child"
    code = f"import subprocess,sys,time;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);open({str(child)!r},'w').write(str(p.pid));time.sleep(60)"
    platform.launch("demo", [sys.executable, "-c", code], platform.environment(), check=lambda: child.exists() and child.read_text())
    leader = platform.running("demo")
    os.kill(leader, signal.SIGKILL)
    os.waitpid(leader, 0)
    assert platform.running("demo") is None and alive(int(child.read_text()))
    assert platform.end("demo") == "stopped"
    time.sleep(0.1)
    assert not alive(int(child.read_text()))


def test_a_reused_process_number_is_left_alone(platform):
    other = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        (platform.folder("run") / "demo.json").write_text(json.dumps({"pid": other.pid, "born": "Thu Jan  1 00:00:00 1970"}))
        assert platform.running("demo") is None and platform.end("demo") == "not running" and other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_a_port_of_another_program_is_refused(platform):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        with pytest.raises(Problem, match="used by another program"):
            platform.launch("demo", ["true"], {}, check=lambda: True, port=taken.getsockname()[1])
    assert platform.running("demo") is None


def test_a_service_that_ends_at_once_names_its_log(platform):
    with pytest.raises(Problem, match=r"logs/demo\.log"):
        platform.launch("demo", [sys.executable, "-c", "raise SystemExit(3)"], platform.environment(), check=lambda: False)


def test_services_do_not_inherit_the_terminal(platform, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", "owner")
    assert set(platform.environment()) == {"PATH", "HOME", "LANG", "TMPDIR", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"}


def test_private_files_are_never_replaced(platform, tmp_path):
    path = tmp_path / "secret"
    local_platform.private(path, "first")
    with pytest.raises(FileExistsError):
        local_platform.private(path, "second")
    assert path.read_text() == "first" and path.stat().st_mode & 0o777 == 0o600


def test_setup_makes_no_new_password_for_an_existing_volume(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(local_platform, "run", lambda *command, **_: subprocess.CompletedProcess(command, 0, "", ""))
    with pytest.raises(Problem, match="Restore .env"):
        local_platform.setup(platform, None)
    assert not (tmp_path / ".env").exists()


def test_a_missing_role_file_stops_a_service_instead_of_using_the_owner(platform):
    with pytest.raises(Problem, match="restricted database roles are missing"):
        platform.start_publisher()


def test_offered_capacity_is_checked_before_anything_happens(platform, capsys):
    for wrong in (["--cpu", "0"], ["--cpu", "nan"], ["--memory-gib", "0.5"], ["--concurrency", "0"]):
        values = {"--cpu": "1", "--memory-gib": "1", "--concurrency": "1", **dict([wrong])}
        assert local_platform.main(["--environment", "acceptance", "worker", "--name", "x", *[item for pair in values.items() for item in pair]]) == 1
        assert "Offer at least" in capsys.readouterr().err


def test_the_publisher_claims_nothing_while_mlflow_is_down(monkeypatch, capsys):
    answers, drained, handlers = [False, False, True, True], [], {}

    class Stop:
        def __init__(self):
            self.stopped = False

        def is_set(self):
            return self.stopped

        def set(self):
            self.stopped = True

        def wait(self, _):
            if not answers:
                handlers[signal.SIGTERM]()

    def drain(engine, uri, *, limit, backfill):
        assert backfill is False, "old results are sent only by an explicit drain"
        drained.append(len(answers))
        if len(drained) == 1:
            raise RuntimeError("postgresql://name:secret@host")
        return {"delivered": 1, "retried": 0, "dead": 0}

    monkeypatch.setattr(tracking_cli.threading, "Event", Stop)
    monkeypatch.setattr(tracking_cli.signal, "signal", lambda name, handler: handlers.update({name: handler}))
    monkeypatch.setattr(tracking_cli, "reachable", lambda _: answers.pop(0))
    monkeypatch.setattr(tracking_cli, "drain_outbox", drain)
    tracking_cli.watch(None, "http://127.0.0.1:1", 1, 5)
    output = capsys.readouterr().out
    assert drained == [1, 0] and "secret" not in output and '"RuntimeError"' in output and '"delivered": 1' in output


def test_the_linux_overlay_opens_nothing_beyond_this_machine():
    """Container networks are gone there, so the address each program listens on is the only limit."""
    done = subprocess.run(["docker", "compose", "-f", "compose.observability.yaml", "-f", "compose.observability.linux.yaml", "config", "--format", "json"], cwd=ROOT,
                          capture_output=True, text=True, env={**os.environ, "TENSORRAMP_UID": "1000", "TENSORRAMP_GID": "1000"})
    assert done.returncode == 0, done.stderr
    services = json.loads(done.stdout)["services"]
    assert "--web.listen-address=127.0.0.1:9090" in services["prometheus"]["command"] and services["grafana"]["environment"]["GF_SERVER_HTTP_ADDR"] == "127.0.0.1"
    assert services["exporter"].get("network_mode") is None and [port["host_ip"] for port in services["exporter"]["ports"]] == ["127.0.0.1"]
    assert all(service["read_only"] and service["cap_drop"] == ["ALL"] for service in services.values())
    assert services["exporter"]["user"] == "1000:1000" and services["grafana"]["user"] == "1000:0"


def test_commands_for_https_and_backup_check_before_they_change(platform, tmp_path, capsys):
    from local_platform import main
    for arguments in (["--address", "0.0.0.0"], ["--address", "10.0.0.5"], ["--name", "8.8.8.8"], ["--name", "Bad Name"], ["--port", "0"]):
        assert main(["--environment", "acceptance", "https", *arguments]) == 1
    assert not (platform.home / "https.json").exists() and platform.origin() == "http://127.0.0.1:3120"
    assert main(["--environment", "acceptance", "https", "--name", "console.internal", "--port", "3999"]) == 0
    assert platform.origin() == "https://console.internal:3999" and (platform.home / "tls/ca.key").stat().st_mode & 0o777 == 0o600
    assert main(["--environment", "acceptance", "https", "--off"]) == 0 and platform.https() is None
    (tmp_path / "empty").mkdir()
    assert main(["check-backup", str(tmp_path / "empty")]) == 1 and "not a complete backup" in capsys.readouterr().err


def test_mail_settings_are_private_and_checked_first(platform, tmp_path, monkeypatch, capsys):
    import io
    answer = lambda *more: local_platform.main(["--environment", "acceptance", "mail", *more])  # noqa: E731
    folder = tmp_path / ".local/platform/acceptance/mail"
    for wrong in ((), ("--host", "mail.example", "--from", "a@b.example", "--to", "c@d.example", "--security", "none"), ("--host", "mail.example", "--from", "a@b.example\nBcc: x", "--to", "c@d.example")):
        assert answer(*wrong) == 1 and not folder.exists()
    assert answer("--test") == 1
    monkeypatch.setattr(sys, "stdin", io.StringIO("secret-word\n"))
    assert answer("--host", "mail.example", "--from", "a@b.example", "--to", "c@d.example", "--username", "me", "--password-stdin") in (None, 0)
    assert json.loads((folder / "mail.json").read_text())["port"] == 587 and (folder / "mail-password").read_text() == "secret-word"
    assert "secret-word" not in (folder / "mail.json").read_text() and "secret-word" not in "".join(capsys.readouterr())
    assert folder.stat().st_mode & 0o777 == 0o700 and all(path.stat().st_mode & 0o777 == 0o600 for path in folder.iterdir())
    assert answer("--off") in (None, 0) and list(folder.iterdir()) == []


def test_remote_workers_are_refused_on_public_addresses(platform, tmp_path, capsys):
    begin = lambda *more: local_platform.main(["--environment", "acceptance", *more])  # noqa: E731
    settings = tmp_path / ".local/platform/acceptance/remote-workers.json"
    for wrong in (("--address", "0.0.0.0"), ("--address", "8.8.8.8", "--private-network"), ("--address", "10.0.0.5"), ("--name", "bad name")):
        assert begin("remote-workers", *wrong) == 1 and not settings.exists(), wrong
    assert begin("remote-workers", "--close-enrollment") == 1
    assert begin("invite", "--output", str(tmp_path / "invitation")) == 1 and not (tmp_path / "invitation").exists()
    capsys.readouterr()


def test_the_demo_shares_nothing_with_the_other_environments():
    import acceptance
    import demo

    others = [config for name, config in local_platform.ENVIRONMENTS.items() if name != "demo"]
    mine = local_platform.ENVIRONMENTS["demo"]
    ports = {value for value in mine.values() if type(value) is int} | {demo.MONITOR["exporter_port"]}
    assert len(ports) == 10  # nine services and the exporter
    assert not ports & {value for config in others for value in config.values() if type(value) is int} and acceptance.EXPORTER_PORT not in ports
    assert mine["database"] not in {config["database"] for config in others} and mine["tracking"].startswith(".local/platform/demo/")
    assert demo.MONITOR["role"] != acceptance.ROLE and demo.MONITOR["container"] != acceptance.PROMETHEUS

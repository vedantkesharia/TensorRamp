"""Who may do what in the console, and what happens to everybody else. Real PostgreSQL, real HTTP semantics, no mocked answers."""
import io
import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as Timeout
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from console_support import GIB, ORIGIN, PASSWORD, Person, headers, key, make_account, open_for, request, rows, start, target, tenant
from tensorramp import admission, console_admin, console_api, console_auth as auth, console_commands as commands, leases, physical_cpu, resources
from tensorramp.app import create_app
from tensorramp.console_api import create_console, web_origin
from test_observability import add_job, launch, server, simulated_worker  # noqa: F401 (fixture)


class World:
    def __init__(self, client, engine, url):
        self.client, self.engine, self.url = client, engine, url

    def person(self, role="administrator", tenants=()):
        return Person(self.client, self.engine, role, tenants)

    def login(self, username, password=PASSWORD, **changes):
        return self.client.post("/v1/session/login", json={"username": username, "password": password}, headers={"origin": ORIGIN, **changes})

    def sql(self, statement, **values):
        with self.engine.begin() as connection:
            connection.execute(text(statement), values)

    def rows(self, statement, **values):
        return rows(self.engine, statement, **values)


@pytest.fixture
def world(server):  # noqa: F811
    url = server.url(server.database())
    engine = create_engine(url)
    with TestClient(create_console(url, environment="development")) as client:
        yield World(client, engine, url)
    engine.dispose()


def refused(answer, status, code):
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text


def cookie_of(answer):
    line = answer.headers["set-cookie"]
    return line.split("=", 1)[1].split(";")[0], line


# Nothing without a session --------------------------------------------------------------------------------------------

def test_every_route_needs_a_session_except_four(world):
    app, checked = world.client.app, 0
    for route in app.routes:
        for method in route.methods - {"HEAD"}:
            path = re.sub(r"\{\w+\}", str(uuid.uuid4()), route.path)
            if (method, route.path) in console_api.OPEN:
                continue
            for cookie in ("", "tensorramp_session_3100=" + "x" * 43, "tensorramp_session_3100=" + "x" * 5000):
                answer = world.client.request(method, path, headers={"origin": ORIGIN, "cookie": cookie}, **({} if method == "GET" else {"json": {}}))
                refused(answer, 401, "signed_out")
            checked += 1
    assert checked == 46 and world.client.get("/docs").status_code == world.client.get("/openapi.json").status_code == 404


def test_the_session_route_says_nothing_about_accounts(world):
    before = world.client.get("/v1/session").json()
    assert before["setup_required"] is True and before["account"] is None and before["csrf_token"] is None
    _, name = make_account(world.engine)
    after = world.client.get("/v1/session")
    assert after.json()["setup_required"] is False and name not in after.text


# Login and sessions ---------------------------------------------------------------------------------------------------

def test_login_gives_a_protected_cookie_and_stores_only_hashes(world):
    account, name = make_account(world.engine)
    answer = world.login(" " + name.upper() + " ")
    token, line = cookie_of(answer)
    assert answer.status_code == 200 and answer.json()["account"]["username"] == name
    for part in ("HttpOnly", "SameSite=strict", "Path=/api/console", "Max-Age=43200"):
        assert part in line
    assert "Secure" not in line and token not in answer.text
    stored = json.dumps(world.rows("SELECT a.*, s.* FROM console_accounts a JOIN console_sessions s ON s.account_id = a.id"), default=str)
    assert token not in stored and PASSWORD not in stored and auth.digest(token) in stored and "$argon2id$v=19$m=65536,t=3,p=1$" in stored
    assert world.client.get("/v1/jobs", headers=headers(token)).status_code == 200


def test_https_adds_the_secure_attribute_and_other_machines_are_never_an_origin(world):
    _, name = make_account(world.engine)
    with TestClient(create_console(world.url, origin="https://localhost:3443")) as client:
        answer = client.post("/v1/session/login", json={"username": name, "password": PASSWORD}, headers={"origin": "https://localhost:3443"})
        assert answer.headers["set-cookie"].startswith("__Host-tensorramp_session_3443=") and "Path=/;" in answer.headers["set-cookie"] and "Secure;" in answer.headers["set-cookie"] + ";"
    for origin in ("http://example.com:3100", "http://127.0.0.1:3100/x", "http://127.0.0.1", "ftp://127.0.0.1:1", "http://u@127.0.0.1:3100", "http://127.0.0.1.evil:3100"):
        with pytest.raises(ValueError):
            web_origin(origin)


def test_wrong_name_and_wrong_password_look_the_same(world):
    _, name = make_account(world.engine)
    disabled, gone = make_account(world.engine)
    world.sql("UPDATE console_accounts SET disabled_at = now() WHERE id = :id", id=disabled)
    answers = [world.login(name, "wrong password here"), world.login("nobody-" + uuid.uuid4().hex[:6]), world.login(gone), world.login("not a name!"),
               world.login(name, "x" * 900)]
    assert {(item.status_code, item.text) for item in answers} == {(401, answers[0].text)}
    assert {row["reason"] for row in world.rows("SELECT reason FROM console_audit_events WHERE outcome = 'refused'")} == {"wrong_password", "unknown_name", "disabled"}


def test_guessing_is_blocked_also_in_parallel_and_the_block_names_no_account(world, monkeypatch):
    checks = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda password, encoded: checks.append(1) or real(password, encoded))
    _, name = make_account(world.engine)
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda index: world.login(name, f"guess number {index}"), range(16)))
    assert sorted({item.status_code for item in answers}) == [401, 429] and len(checks) == auth.FREE_FAILURES
    blocked = world.login(name)  # the right password does not help while the name is blocked
    refused(blocked, 429, "too_many_attempts")
    assert 0 < int(blocked.headers["retry-after"]) <= 31
    unknown = "nobody-" + uuid.uuid4().hex[:6]
    assert [world.login(unknown).status_code for _ in range(6)] == [401] * 5 + [429]
    world.sql("UPDATE console_login_limits SET blocked_until = now() - interval '1 second'")
    refused(world.login(name, "still guessing"), 401, "login_failed")
    refused(world.login(name), 429, "too_many_attempts")
    wait = world.rows("SELECT extract(epoch FROM max(blocked_until - window_started_at)) AS s FROM console_login_limits")[0]["s"]
    assert wait == 60, "the block doubles"
    world.sql("UPDATE console_login_limits SET blocked_until = now() - interval '1 second'")
    assert world.login(name).status_code == 200 and world.rows("SELECT count(*) AS n FROM console_login_limits")[0]["n"] == 1


def test_the_whole_console_limits_logins_per_minute(world, monkeypatch):
    monkeypatch.setattr(auth, "login", lambda *a, **k: (_ for _ in ()).throw(auth.Refused(401, "login_failed", "x")))
    answers = [world.login(f"name-{index}").status_code for index in range(console_api.LOGINS_PER_MINUTE + 2)]
    assert answers == [401] * console_api.LOGINS_PER_MINUTE + [429] * 2


def test_a_planted_cookie_never_becomes_a_session(world):
    account, name = make_account(world.engine)
    planted = "attacker-chosen-value-attacker-chosen-value"
    token, _ = cookie_of(world.login(name, cookie=f"tensorramp_session_3100={planted}"))
    assert token != planted
    refused(world.client.get("/v1/jobs", headers=headers(planted)), 401, "signed_out")
    second, _ = cookie_of(world.login(name, cookie=f"tensorramp_session_3100={token}"))  # signing in again replaces the old one
    refused(world.client.get("/v1/jobs", headers=headers(token)), 401, "signed_out")
    assert world.client.get("/v1/jobs", headers=headers(second)).status_code == 200


@pytest.mark.parametrize("change", ["last_active_at = now() - interval '31 minutes'",
                                    "created_at = now() - interval '13 hours', expires_at = now() - interval '1 second'"])
def test_sessions_end_when_idle_and_after_twelve_hours(world, change):
    person = world.person()
    assert person.get("jobs").status_code == 200
    world.sql(f"UPDATE console_sessions SET {change}")
    refused(person.get("jobs"), 401, "signed_out")
    refused(person.post("jobs/preview", x_user_active="1"), 401, "signed_out")


def test_only_activity_of_the_person_keeps_a_session_alive(world):
    person = world.person()
    world.sql("UPDATE console_sessions SET last_active_at = now() - interval '20 minutes'")
    age = lambda: world.rows("SELECT extract(epoch FROM now() - last_active_at) AS s FROM console_sessions")[0]["s"]  # noqa: E731
    person.get("jobs")
    assert age() > 1000, "polling is not activity"
    person.get("jobs", x_user_active="1")
    assert age() < 60


def test_logout_password_change_and_disabling_end_sessions(world):
    person, admin = world.person("viewer"), world.person()
    second = open_for(world.engine, person.id)
    assert person.post("session/logout").status_code == 200
    refused(person.get("jobs"), 401, "signed_out")
    assert world.client.get("/v1/jobs", headers=headers(second)).status_code == 200, "another browser stays signed in"
    person.token = second
    third = open_for(world.engine, person.id)
    refused(person.post("session/password", {"current": "wrong password here", "new": "another good phrase"}), 401, "login_failed")
    refused(person.post("session/password", {"current": PASSWORD, "new": "short"}), 422, "weak_password")
    refused(person.post("session/password", {"current": PASSWORD, "new": PASSWORD}), 422, "weak_password")
    changed = person.post("session/password", {"current": PASSWORD, "new": "another good phrase"})
    fresh, _ = cookie_of(changed)
    assert changed.status_code == 200
    for old in (second, third):
        refused(world.client.get("/v1/jobs", headers=headers(old)), 401, "signed_out")
    person.token = fresh
    assert person.get("jobs").status_code == 200 and world.login(person.username).status_code == 401
    person.token, other = open_for(world.engine, person.id), fresh
    assert person.post("session/logout", {"everywhere": True}).status_code == 200
    refused(world.client.get("/v1/jobs", headers=headers(other)), 401, "signed_out")
    person.token = open_for(world.engine, person.id)
    assert admin.post(f"accounts/{person.id}", {"disabled": True}).status_code == 200
    refused(person.get("jobs"), 401, "signed_out")
    refused(world.login(person.username, "another good phrase"), 401, "login_failed")


def test_a_temporary_password_opens_nothing_but_the_password_page(world):
    admin = world.person()
    issued = admin.post("accounts", {"username": "new.person", "role": "viewer"}).json()
    answer = world.login("new.person", issued["temporary_password"])
    token, _ = cookie_of(answer)
    assert answer.json()["account"]["must_change_password"] is True
    refused(world.client.get("/v1/jobs", headers=headers(token)), 403, "password_change_required")
    done = world.client.post("/v1/session/password", json={"current": issued["temporary_password"], "new": "my own long phrase"}, headers=headers(token))
    assert world.client.get("/v1/jobs", headers=headers(cookie_of(done)[0])).status_code == 200


# Requests from elsewhere ----------------------------------------------------------------------------------------------

def test_forged_requests_change_nothing(world):
    group = target(world.engine)[1]
    home = tenant(world.engine)
    person = world.person("operator", [home])
    other = world.person("operator", [home])
    body = request(home, group)
    for changes, code in (({"origin": None}, "foreign_origin"), ({"origin": "http://evil.example"}, "foreign_origin"), ({"origin": "null"}, "foreign_origin"),
                          ({"origin": "http://127.0.0.1:3101"}, "foreign_origin"), ({"x_csrf_token": None}, "csrf"), ({"x_csrf_token": "0" * 64}, "csrf"),
                          ({"x_csrf_token": auth.csrf_token(other.token)}, "csrf")):
        refused(person.post("jobs", body, key(), **changes), 403, code)
    form = world.client.post("/v1/jobs", content="workload=cpu-mlp", headers=headers(person.token, content_type="application/x-www-form-urlencoded"))
    refused(form, 415, "json_only")
    refused(world.client.post("/v1/session/login", json={"username": "a", "password": "b"}, headers={"origin": "http://evil.example"}), 403, "foreign_origin")
    assert world.rows("SELECT count(*) AS n FROM training_jobs")[0]["n"] == 0
    assert world.client.get("/v1/jobs", headers=headers(person.token, origin=None, x_csrf_token=None)).status_code == 200, "reading needs no confirmation"


def test_invalid_and_oversized_requests(world):
    group, home = target(world.engine)[1], tenant(world.engine)
    person = world.person("operator", [home])
    good = request(home, group)
    refused(person.post("jobs", {**good, "settings": {"x": 1}, "note": "y" * 40000}, key()), 413, "too_large")
    chunked = world.client.post("/v1/jobs", content=iter([b"{", b"}"]), headers=headers(person.token, content_type="application/json"))
    refused(chunked, 411, "length_required")
    for change in ({"image": "evil"}, {"command": ["sh"]}, {"workload": "qlora"}, {"cpu_millicores": "1000"}, {"seed": -1}, {"priority": 101}, {"max_attempts": 99},
                   {"checkpoint_every": 0}, {"tenant_id": "x"}, {"settings": {"steps": "12"}}, {"settings": {"steps": True}}, {"estimated_cost_microusd": 0}, {"gpu_count": 1}):
        refused(person.post("jobs", {**good, **change}, key()), 422, "invalid_request")
    for settings, code in (({"steps": 2001}, "invalid_setting"), ({"steps": 12.5}, "invalid_setting"), ({"batch_size": 7}, "invalid_setting"),
                           ({"device": 1}, "unsupported_setting"), ({"accumulation": 2}, "unsupported_setting"), ({"steps": 3}, "invalid_setting")):
        refused(person.post("jobs", {**good, "settings": settings}, key()), 422, code)
    for bad in (None, "short", "x" * 65, "with space in the key"):
        refused(person.post("jobs", good, bad), 422, "invalid_request")
    broken = world.client.post("/v1/jobs", content="{", headers=headers(person.token, content_type="application/json", idempotency_key=key()))
    refused(broken, 422, "invalid_request")
    assert world.rows("SELECT count(*) AS n FROM training_jobs")[0]["n"] == 0


# Roles and tenants ----------------------------------------------------------------------------------------------------

def test_a_viewer_reads_and_changes_nothing(world):
    worker, group = target(world.engine)
    home = tenant(world.engine)
    job = world.person("operator", [home]).post("jobs", request(home, group), key()).json()["job_id"]
    viewer = world.person("viewer", [home])
    detail = viewer.get(f"jobs/{job}").json()
    assert detail["job"]["id"] == job and detail["actions"] == []
    for path, body in (("jobs", request(home, group)), ("jobs/preview", request(home, group)), (f"jobs/{job}/cancel", {}), (f"jobs/{job}/retry", {}),
                       ("accounts", {"username": "abc", "role": "administrator"}), (f"accounts/{viewer.id}", {"role": "administrator"}),
                       (f"accounts/{viewer.id}/reset-password", {})):
        refused(viewer.post(path, body, key()), 403, "not_allowed")
    for path in ("submission", "accounts", "audit"):
        refused(viewer.get(path), 403, "not_allowed")
    assert world.rows("SELECT count(*) AS n FROM training_jobs WHERE state = 'queued'")[0]["n"] == 1
    assert world.rows("SELECT role FROM console_accounts WHERE id = :id", id=viewer.id)[0]["role"] == "viewer"
    assert world.rows("SELECT count(*) AS n FROM console_audit_events WHERE account_id = :id AND outcome = 'refused'", id=viewer.id)[0]["n"] == 7
    operator = world.person("operator", [home])
    for path in ("accounts", "audit"):
        refused(operator.get(path), 403, "not_allowed")
    refused(operator.post(f"accounts/{operator.id}", {"role": "administrator"}), 403, "not_allowed")


def test_tenants_are_invisible_to_each_other(world):
    worker, group = target(world.engine)
    mine, theirs = tenant(world.engine), tenant(world.engine)
    ann, bob, admin = world.person("operator", [mine]), world.person("operator", [theirs]), world.person()
    shared = key()
    own = ann.post("jobs", request(mine, group), shared).json()["job_id"]
    answer = bob.post("jobs", request(theirs, group), shared)  # the same key of another account
    foreign = answer.json()["job_id"]
    assert answer.status_code == 201 and foreign != own
    foreign_running, _ = start(world.engine, group, worker)
    with Session(world.engine) as session, session.begin():  # evidence of a manual run belongs to nobody
        evidence = add_job(session).id
        session.execute(text("INSERT INTO experiment_results (id, job_id, result_sha256, result_metadata) VALUES (:i, :j, :h, '{}')"),
                        {"i": str(uuid.uuid4()), "j": evidence, "h": "0" * 64})
        nobody = add_job(session).id
    ids = lambda who: {row["id"] for row in who.get("jobs").json()["items"]}  # noqa: E731
    assert ids(ann) == {own, evidence} and ids(bob) == {foreign, evidence} and ids(admin) == {own, foreign, evidence, nobody}
    refused(ann.get(f"jobs/{foreign}"), 404, "not_found")
    for path in (f"jobs/{foreign}/cancel", f"jobs/{foreign}/retry", f"jobs/{nobody}/cancel"):
        refused(ann.post(path, {}, key()), 404, "not_found")
    refused(ann.post("jobs", request(theirs, group), key()), 403, "tenant_not_allowed")
    refused(ann.post("jobs/preview", request(theirs, group)), 403, "tenant_not_allowed")
    refused(admin.post("jobs", request(str(uuid.uuid4()), group), key()), 422, "unknown_tenant")
    # Every list and every filter that names a job, reservation or tenant.
    for path in ("overview", "reservations", "scheduler", "scheduler/events", "scheduler/dispatches", "scheduler/preemptions", "checkpoints", "recoveries", "tenants",
                 "tracking/events", "submission", "experiments", f"scheduler/events?job_id={foreign}", f"checkpoints?job_id={foreign}", f"jobs?tenant_id={theirs}",
                 f"jobs?q={foreign}"):
        text_ = ann.get(path).text
        assert foreign not in text_ and theirs not in text_ and nobody not in text_, path
    assert foreign in admin.get("scheduler/events").text
    # Shared hardware is counted for everybody: what others use is not free.
    assert ann.get("workers").json()["items"][0]["reserved_cpu_millicores"] == 1000 == admin.get("workers").json()["items"][0]["reserved_cpu_millicores"]
    assert ann.get("capacity").json()["occupancy"] == admin.get("capacity").json()["occupancy"] != []
    # Access follows the account at once, without a new login.
    admin.post(f"accounts/{ann.id}", {"tenants": [mine, theirs]})
    assert ann.get(f"jobs/{foreign}").status_code == 200
    admin.post(f"accounts/{ann.id}", {"tenants": [], "role": "viewer"})
    assert ids(ann) == {evidence}
    refused(ann.post(f"jobs/{own}/cancel"), 403, "not_allowed")


def test_every_table_of_a_job_or_tenant_has_a_limited_view(world):
    """A new table with a job or tenant would otherwise be readable by everybody."""
    named = {row["t"] for row in world.rows("""SELECT DISTINCT table_name AS t FROM information_schema.columns
        WHERE table_schema = 'public' AND (column_name IN ('job_id', 'tenant_id') OR column_name LIKE '%\\_job\\_id')""")}
    views = {row["t"] for row in world.rows("SELECT table_name AS t FROM information_schema.views WHERE table_schema = 'tensorramp_console'")}
    unlimited = named - views
    assert unlimited == {"console_account_tenants", "console_audit_events"}, "both are read only by administrators, or for a job that was already found"
    assert world.rows("SELECT (SELECT count(*) FROM tensorramp_console.visible_jobs) AS n")[0]["n"] == 0, "no setting, no rows"


def test_a_race_between_a_change_and_losing_the_role(world):
    group, home = target(world.engine)[1], tenant(world.engine)
    person, admin = world.person("operator", [home]), world.person()
    with Session(world.engine) as session, session.begin():
        identity = auth.identify(session, person.token, lock=True)  # a command is running
        assert identity.role == "operator"
        with ThreadPoolExecutor(1) as pool:
            change = pool.submit(admin.post, f"accounts/{person.id}", {"role": "viewer"})
            with pytest.raises(Timeout):
                change.result(timeout=0.5)
            session.commit()
            assert change.result(timeout=5).status_code == 200
    refused(person.post("jobs", request(home, group), key()), 403, "not_allowed")


# Accounts -------------------------------------------------------------------------------------------------------------

def test_account_rules(world):
    admin = world.person()
    for username, role in (("ab", "viewer"), ("Has Space", "viewer"), ("x" * 65, "viewer"), ("good.name", "root")):
        assert admin.post("accounts", {"username": username, "role": role}).status_code == 422
    first = admin.post("accounts", {"username": "good.name", "role": "administrator"})
    assert first.status_code == 201 and len(first.json()["temporary_password"]) == 24
    refused(admin.post("accounts", {"username": "GOOD.name", "role": "viewer"}), 409, "name_taken")
    refused(admin.post("accounts", {"username": "other", "role": "viewer", "tenants": [str(uuid.uuid4())]}), 422, "unknown_tenant")
    refused(admin.post(f"accounts/{admin.id}", {"role": "viewer"}), 409, "own_account")
    refused(admin.post(f"accounts/{admin.id}", {"disabled": True}), 409, "own_account")
    refused(admin.post(f"accounts/{uuid.uuid4()}", {"disabled": True}), 404, "not_found")
    listing = admin.get("accounts").text + admin.get("audit").text
    assert first.json()["temporary_password"] not in listing and "argon2" not in listing and "token_hash" not in listing
    reset = admin.post(f"accounts/{first.json()['account_id']}/reset-password")
    assert reset.json()["temporary_password"] != first.json()["temporary_password"]


def test_two_administrators_cannot_remove_each_other(world):
    one, two = world.person(), world.person()
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda pair: pair[0].post(f"accounts/{pair[1].id}", {"disabled": True}).status_code, ((one, two), (two, one))))
    assert 200 in answers and world.rows("SELECT count(*) AS n FROM console_accounts WHERE disabled_at IS NULL")[0]["n"] == 1


def test_the_audit_trail_cannot_be_changed(world):
    world.person()
    for statement in ("UPDATE console_audit_events SET action = 'x'", "DELETE FROM console_audit_events", "TRUNCATE console_audit_events"):
        with pytest.raises(Exception, match="cannot be changed"):
            world.sql(statement)


def test_the_command_line_creates_one_administrator_and_takes_no_password_argument(world, monkeypatch, capsys):
    monkeypatch.setenv("TENSORRAMP_DATABASE_URL", world.url)
    create = ["create-administrator", "--username", "owner", "--password-stdin"]
    for password, code in (("short", 1), ("owner owner owner", 1), ("aaaaaaaaaaaaaaaa", 1), ("a good long phrase", 0), ("a good long phrase", 1)):
        monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
        assert console_admin.main(create) == code
    out = capsys.readouterr()
    assert "a good long phrase" not in out.out + out.err and "exists already" in out.err
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert console_admin.main(create[:-1]) == 1, "no terminal and no password: nothing is invented"
    with pytest.raises(SystemExit):
        console_admin.main(create + ["--password", "x"])
    assert world.login("owner", "a good long phrase").json()["account"]["must_change_password"] is False
    for _ in range(6):
        world.login("owner", "guess")
    monkeypatch.setattr("sys.stdin", io.StringIO("a different phrase\n"))
    assert console_admin.main(["reset-password", "--username", "owner", "--password-stdin"]) == 0
    assert world.login("owner", "a different phrase").status_code == 200


# Submission -----------------------------------------------------------------------------------------------------------

def test_a_submission_is_stored_enrolled_and_recorded_together(world):
    worker, group = target(world.engine)
    home = tenant(world.engine)
    person = world.person("operator", [home])
    options = person.get("submission").json()
    assert [row["id"] for row in options["tenants"]] == [home] and [row["id"] for row in options["targets"]] == [group]
    assert {row["id"] for row in options["workloads"]} == {"cpu-mlp", "lora-fixture"} and len(options["unavailable"]) == 3
    preview = person.post("jobs/preview", request(home, group, priority=7)).json()
    assert preview["checkpoints"] == 3 and preview["manifest"]["training_config"]["steps"] == 12 and preview["target"]["ready"] is False
    assert world.rows("SELECT count(*) AS n FROM training_jobs")[0]["n"] == 0, "a preview stores nothing"
    job = person.post("jobs", request(home, group, priority=7), key()).json()["job_id"]
    lora = person.post("jobs", request(home, group, workload="lora-fixture", settings={"steps": 3}, checkpoint_every=2), key())
    assert lora.status_code == 201, lora.text
    detail = person.get(f"jobs/{job}").json()
    assert (detail["job"]["status"], detail["job"]["priority"], detail["job"]["tenant_id"], detail["actions"]) == ("queued", 7, home, ["cancel"])
    assert detail["submission"]["submitted_by"] == person.username and [row["action"] for row in detail["decisions"]] == ["job_submitted"]
    stored = world.rows("SELECT specification->>'dataset_fingerprint' AS f, max_attempts FROM training_jobs WHERE id = :id", id=job)[0]
    assert stored == {"f": "a" * 64, "max_attempts": 3}
    assert "console:" not in person.get("jobs").text + person.get(f"jobs/{job}").text


def test_concurrent_repeats_create_one_job(world):
    group, home = target(world.engine)[1], tenant(world.engine)
    person, once = world.person("operator", [home]), key()
    with ThreadPoolExecutor(12) as pool:
        answers = list(pool.map(lambda _: person.post("jobs", request(home, group), once), range(12)))
    assert sorted(item.status_code for item in answers) == [200] * 11 + [201] and len({item.json()["job_id"] for item in answers}) == 1
    refused(person.post("jobs", request(home, group, seed=7), once), 409, "key_reused")
    for table in ("training_jobs", "supervised_jobs", "job_submissions", "experiment_specifications"):
        assert world.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"] == 1
    assert world.rows("SELECT count(*) AS n FROM console_audit_events WHERE action = 'job_submitted'")[0]["n"] == 1


def test_limits_cannot_be_passed(world, monkeypatch):
    worker, group = target(world.engine, cpu=2000)
    home = tenant(world.engine, max_cpu_millicores=1500, max_jobs=1)
    person = world.person("operator", [home])
    for change in ({"cpu_millicores": 1600}, {"cpu_millicores": 100}, {"ram_bytes": 3 * GIB}, {"ram_bytes": 1024}):
        refused(person.post("jobs", request(home, group, **change), key()), 422, "exceeds_limits")
    refused(person.post("jobs", request(home, str(uuid.uuid4())), key()), 422, "target_not_available")
    monkeypatch.setattr(commands, "MAX_OPEN_JOBS", 2)
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda _: person.post("jobs", request(home, group), key()).status_code, range(6)))
    assert sorted(answers) == [201, 201, 429, 429, 429, 429]
    # The quota is still the scheduler's decision: one job runs, the second waits although the hardware has room.
    from tensorramp.scheduling import reserve_next
    assert reserve_next(world.engine, group) and reserve_next(world.engine, group) is None
    assert world.rows("SELECT last_admission_reason AS r FROM supervised_jobs WHERE launch_id IS NULL")[0]["r"] == "quota_jobs"
    with Session(world.engine) as session, session.begin():
        commands.withdraw_target(session, group)
    refused(person.post("jobs", request(home, group), key()), 422, "target_not_available")


def test_a_target_name_is_free_again_after_withdrawal(world):
    groups = [target(world.engine)[1] for _ in range(2)]
    approve = lambda group: commands.approve_target(session, group, "CPU", probe=lambda _: {"cpu-mlp": "a" * 64})  # noqa: E731
    with Session(world.engine) as session, session.begin():
        approve(groups[0])
        with pytest.raises(ValueError, match="has this name"):
            approve(groups[1])
        commands.withdraw_target(session, groups[0])
        approve(groups[1])


def test_gpu_groups_cannot_be_approved_and_no_request_reaches_one(world):
    worker, group = target(world.engine)
    for change in ({"runtime": "nvidia-container"}, {"runtime": "simulated-gpu"}, {"runtime": "macos-sandbox"}):
        with Session(world.engine) as session:
            world.sql("UPDATE supervisor_groups SET runtime = :runtime WHERE id = :id", id=group, **change)
            with pytest.raises(ValueError, match="Only a CPU container group"):
                commands.approve_target(session, group, "gpu", probe=lambda _: {"cpu-mlp": "a" * 64})
    home = tenant(world.engine, max_gpus=1, max_vram_bytes=8 * GIB, budget_microusd=10)
    person = world.person("operator", [home])
    refused(person.post("jobs", request(home, group), key()), 422, "target_not_available")  # approved once, but no longer a CPU group
    world.sql("UPDATE supervisor_groups SET runtime = 'resource-cpu', image_id = :image WHERE id = :id", id=group, image="sha256:" + "2" * 64)
    refused(person.post("jobs", request(home, group), key()), 422, "target_not_available")  # another image was never checked


# Cancel and retry -----------------------------------------------------------------------------------------------------

def test_cancelling_waiting_and_reserved_jobs(world):
    from tensorramp.scheduling import reserve_next
    worker, group = target(world.engine)
    home = tenant(world.engine)
    person = world.person("operator", [home])
    waiting = person.post("jobs", request(home, group), key()).json()["job_id"]
    assert person.post(f"jobs/{waiting}/cancel").json() == {"job_id": waiting, "changed": True, "capacity_held": False}
    assert person.post(f"jobs/{waiting}/cancel").json()["changed"] is False, "repeating it is harmless"
    reserved = person.post("jobs", request(home, group), key()).json()["job_id"]
    assert reserve_next(world.engine, group, durable_dispatch=True)["job_id"] == reserved
    assert person.post(f"jobs/{reserved}/cancel").json() == {"job_id": reserved, "changed": True, "capacity_held": False}
    detail = person.get(f"jobs/{reserved}").json()
    assert detail["reservations"][0]["state"] == "released" and detail["dispatches"][0]["state"] == "abandoned" and detail["actions"] == ["retry"]
    assert reserve_next(world.engine, group) is None


def test_cancelling_a_running_job_keeps_its_capacity_until_the_end_is_proven(world, monkeypatch):
    worker, group = target(world.engine, cpu=1000, ram=GIB)
    home = tenant(world.engine)
    person = world.person("operator", [home])
    job = person.post("jobs", request(home, group), key()).json()["job_id"]
    running, token = start(world.engine, group, worker)
    person.post("jobs", request(home, group), key())
    assert running == job and person.post(f"jobs/{job}/cancel").json() == {"job_id": job, "changed": True, "capacity_held": True}
    with Session(world.engine) as session, session.begin():
        assert not leases.renew(session, job, worker, token, 30), "the worker has lost its authority"
        assert not leases.finish(session, job, worker, token)
        assert admission.usage(session, home)["jobs"] == 1
    from tensorramp.scheduling import reserve_next
    assert reserve_next(world.engine, group) is None, "the next job must wait"
    row = person.get(f"jobs/{job}").json()["reservations"][0]
    assert (row["state"], row["runtime_state"]) == ("claimed", "reclaiming")
    monkeypatch.setattr(physical_cpu, "_remove_owned", lambda *a: None)  # stands in for Docker's answer that the container is gone
    launch_id = world.rows("SELECT launch_id FROM resource_reservations WHERE job_id = :id", id=job)[0]["launch_id"]
    assert physical_cpu.reclaim(world.engine, job, launch_id, token)
    assert reserve_next(world.engine, group)


@pytest.mark.parametrize("rival", ["finish", "expire"])
def test_cancel_against_completion_and_recovery(world, rival):
    """Exactly one of the two wins, and the state never mixes."""
    worker, group = target(world.engine, cpu=8000, ram=8 * GIB)
    home = tenant(world.engine, max_jobs=8, max_cpu_millicores=8000, max_ram_bytes=8 * GIB)
    person = world.person("operator", [home])
    seen = set()
    for _ in range(4):
        job = person.post("jobs", request(home, group), key()).json()["job_id"]
        _, token = start(world.engine, group, worker)
        if rival == "expire":
            world.sql("UPDATE training_jobs SET lease_expires_at = now() - interval '1 second' WHERE id = :id", id=job)

        def other():
            with Session(world.engine) as session, session.begin():
                return leases.finish(session, job, worker, token) if rival == "finish" else leases.reconcile_expired(session, job)
        with ThreadPoolExecutor(2) as pool:
            one, two = pool.submit(person.post, f"jobs/{job}/cancel"), pool.submit(other)
            answer, result = one.result(), two.result()
        row = world.rows("""SELECT j.state, a.state AS attempt, (SELECT count(*) FROM execution_attempts x WHERE x.job_id = j.id) AS n
            FROM training_jobs j JOIN execution_attempts a ON a.job_id = j.id WHERE j.id = :id""", id=job)[0]
        assert row["n"] == 1
        if rival == "finish":
            assert (answer.status_code, result, row["state"], row["attempt"]) in ((200, False, "cancelled", "cancelled"), (409, True, "succeeded", "succeeded"))
        else:  # after a recovery the job waits again, and the cancellation ends that
            assert answer.status_code == 200 and row["state"] == "cancelled" and row["attempt"] in ("cancelled", "expired")
        seen.add(row["attempt"])
        world.sql("UPDATE resource_reservations SET runtime_state = 'terminated', state = 'released', released_at = now() WHERE job_id = :id", id=job)
    assert seen


def test_a_retry_is_a_new_job_and_leaves_the_old_one_alone(world):
    worker, group = target(world.engine)
    home = tenant(world.engine)
    person, once = world.person("operator", [home]), key()
    job = person.post("jobs", request(home, group, priority=5, workload="lora-fixture", settings={}, checkpoint_every=1), key()).json()["job_id"]
    refused(person.post(f"jobs/{job}/retry", {}, key()), 409, "not_retryable")
    world.sql("UPDATE training_jobs SET state = 'failed', execution_failures = 3 WHERE id = :id", id=job)
    assert person.get(f"jobs/{job}").json()["actions"] == ["retry"]
    refused(person.post(f"jobs/{job}/cancel"), 409, "already_finished")
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda _: person.post(f"jobs/{job}/retry", {}, once), range(6)))
    assert sorted(item.status_code for item in answers) == [200] * 5 + [201]
    new = answers[0].json()["job_id"]
    old, fresh = (person.get(f"jobs/{item}").json() for item in (job, new))
    assert old["job"]["status"] == "failed" and old["submission"]["retried_as"] == new and fresh["submission"]["retry_of"] == job
    assert fresh["configuration"] == old["configuration"] and fresh["job"]["priority"] == 5 and fresh["job"]["failures"] == 0


def test_jobs_from_elsewhere_can_be_seen_but_not_repeated(world):
    simulated_worker(world.engine)
    home = tenant(world.engine, max_gpus=1, max_vram_bytes=16 * GIB)
    _, job, _, _ = launch(world.engine, lease_seconds=60, tenant_id=home)
    person = world.person("operator", [home])
    assert person.get(f"jobs/{job}").json()["submission"] is None
    assert person.post(f"jobs/{job}/cancel").json()["changed"] is True
    refused(person.post(f"jobs/{job}/retry", {}, key()), 409, "not_retryable")


# The other ways in ----------------------------------------------------------------------------------------------------

def test_the_old_job_api_is_closed(world, monkeypatch):
    monkeypatch.delenv("TENSORRAMP_TRUSTED_JOB_API")
    with TestClient(create_app(world.url)) as client:
        assert client.get("/health").status_code == client.get("/ready").status_code == 200
        for method, path in (("POST", "/jobs"), ("GET", "/jobs"), ("GET", f"/jobs/{uuid.uuid4()}"), ("GET", f"/jobs/{uuid.uuid4()}/manifest"), ("GET", "/inference/benchmarks")):
            answer = client.request(method, path, json={"model_reference": "x"} if method == "POST" else None, headers={"x-forwarded-for": "127.0.0.1"})
            assert answer.status_code == 403 and "no login" in answer.json()["detail"], path
        routes = {route.path for route in client.app.routes if "GET" in route.methods or "POST" in route.methods} - {"/health", "/ready", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
        assert len(routes) == 8, "a new route must be checked here"
    assert world.rows("SELECT count(*) AS n FROM training_jobs")[0]["n"] == 0


def test_console_sessions_and_worker_credentials_do_not_mix(world):
    from tensorramp import worker_auth
    with Session(world.engine) as session, session.begin():
        _, credential = worker_auth.enroll(session, 60)
    refused(world.client.get("/v1/jobs", headers={"authorization": f"Bearer {credential}", "cookie": f"tensorramp_session_3100={credential}"}), 401, "signed_out")
    with Session(world.engine) as session:
        assert worker_auth.authenticate(session, f"Bearer {world.person().token}") is None


def test_logs_and_answers_hold_no_secret(world, monkeypatch):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root, events = logging.getLogger(), logging.getLogger("tensorramp.events")
    for logger in (root, events):
        logger.addHandler(handler)
    root.setLevel(logging.DEBUG)
    events.setLevel(logging.DEBUG)
    try:
        group, home = target(world.engine)[1], tenant(world.engine)
        person = world.person("operator", [home])
        answers = [world.login(person.username), world.login(person.username, "a wrong secret value"), world.login("typed-secret-as-name", "x"),
                   person.post("jobs", request(home, group), once := key()), person.get("jobs"), person.get("overview"), person.get("session"),
                   person.post("jobs", {**request(home, group), "settings": {"secret-setting-name": 1}}, key())]
        token, _ = cookie_of(answers[0])
        text_ = stream.getvalue() + "".join(item.text for item in answers) + json.dumps(world.rows("SELECT * FROM console_audit_events"), default=str)
    finally:
        for logger in (root, events):
            logger.removeHandler(handler)
        root.setLevel(logging.WARNING)
    for secret in (PASSWORD, "a wrong secret value", token, person.token, auth.digest(token), "argon2", "postgresql", once, "typed-secret-as-name"):
        assert secret not in text_, secret
    assert "job_submitted" in stream.getvalue()


def test_changes_are_limited_per_account(world, monkeypatch):
    monkeypatch.setattr(console_api, "CHANGES_PER_MINUTE", 3)
    with TestClient(create_console(world.url)) as client:
        person, other = Person(client, world.engine), Person(client, world.engine)
        assert [person.post(f"jobs/{uuid.uuid4()}/cancel").status_code for _ in range(5)] == [404] * 3 + [429] * 2
        assert other.post(f"jobs/{uuid.uuid4()}/cancel").status_code == 404


def test_idle_and_lifetime_are_what_the_documents_say():
    assert (auth.IDLE, auth.LIFETIME, auth.FREE_FAILURES) == (timedelta(minutes=30), timedelta(hours=12), 5)


def test_the_migration_can_be_undone_only_while_nothing_would_be_lost(world):
    import os
    import subprocess
    import sys
    alembic = lambda *command: subprocess.run([sys.executable, "-m", "alembic", *command], capture_output=True, text=True, timeout=60,  # noqa: E731
                                              env={**os.environ, "TENSORRAMP_DATABASE_URL": world.url, "PYTHONPATH": "backend:ml"})
    assert alembic("downgrade", "0033").returncode == 0
    assert world.rows("SELECT to_regclass('console_accounts') IS NULL AND to_regnamespace('tensorramp_console') IS NULL AS gone")[0]["gone"]
    assert alembic("upgrade", "head").returncode == 0 and alembic("check").returncode == 0
    make_account(world.engine)
    assert alembic("downgrade", "0033").returncode != 0 and world.rows("SELECT count(*) AS n FROM console_accounts")[0]["n"] == 1

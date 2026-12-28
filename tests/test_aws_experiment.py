"""The operator tool of the AWS experiment against a stand-in for AWS. SIMULATED: no cloud call is made here."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "deploy/aws")]

import aws_gpu_experiment as tool  # noqa: E402
import control  # noqa: E402
import probe  # noqa: E402

PRICES = {"m7i-flex.large": 0.0958, "g4dn.xlarge": 0.526, "gp3_gb_month": 0.08, "ipv4_hour": 0.005, "transfer_out_gb": 0.09}
GOOD = {"quota_vcpus": {"control": 16.0, "gpu": 4.0}, "zones": {"control": ["us-east-1a", "us-east-1b"], "gpu": ["us-east-1b"]},
        "images": {role: {"id": "ami-" + role, "device": "/dev/sda1", "disk_gb": 8} for role in tool.TYPES},
        "network": {"vpc": "vpc-1", "zones": {"us-east-1a": "subnet-a", "us-east-1b": "subnet-b"}}, "leftovers": {"volumes": []},
        "prices_usd": PRICES, "estimate_usd": {"total": 2.6}, "problems": []}


class Cloud:
    """Keeps the few resources that the tool creates, together with one stranger of every kind."""

    def __init__(self):
        other = [{"Key": tool.TAG, "Value": "trgpu-someone-else"}]
        self.instances = {"i-other": {"InstanceId": "i-other", "State": {"Name": "running"}, "Tags": other}}
        self.groups = {"sg-other": {"GroupId": "sg-other", "Tags": other, "IpPermissions": [], "IpPermissionsEgress": []}}
        self.volumes = {"vol-other": {"VolumeId": "vol-other", "Tags": other}}
        self.iam, self.calls, self.launched, self.fail = set(), [], [], set()

    def __call__(self, service, action, *rest, payload=None, region=None):
        self.calls.append(action)
        if action in self.fail:
            raise tool.AwsError("denied")
        payload, tagged = payload or {}, lambda rows: [r for r in rows if self._matches(r, rest, payload or {})]
        if action == "create-security-group":
            name = f"sg-{len(self.groups)}"
            self.groups[name] = {"GroupId": name, "Tags": payload["TagSpecifications"][0]["Tags"], "IpPermissions": [], "IpPermissionsEgress": [{"IpProtocol": "-1"}]}
            return {"GroupId": name}
        if action.startswith(("authorize-security-group", "revoke-security-group")):
            side = "IpPermissions" if action.endswith("ingress") else "IpPermissionsEgress"
            self.groups[payload["GroupId"]][side] = payload["IpPermissions"] if action.startswith("authorize") else []
            return {}
        if action == "run-instances":
            name = f"i-{len(self.instances)}"
            self.launched.append(payload)
            labels = payload["TagSpecifications"][0]["Tags"]
            self.instances[name] = {"InstanceId": name, "PrivateIpAddress": "10.0.0.5", "State": {"Name": "running"}, "Tags": labels,
                                    "NetworkInterfaces": [{"NetworkInterfaceId": "eni-1"}]}
            self.volumes["vol-" + name] = {"VolumeId": "vol-" + name, "Encrypted": True, "Tags": labels, "of": name}
            return {"Instances": [self.instances[name]]}
        if action == "terminate-instances":
            for name in rest[1:]:
                self.instances[name]["State"] = {"Name": "terminated"}
            return {}
        if action == "delete-volume":
            del self.volumes[rest[1]]
            return {}
        if action == "delete-security-group":
            assert not self.groups[rest[1]]["IpPermissions"], "a group that is still named by a rule cannot be deleted"
            del self.groups[rest[1]]
            return {}
        if service == "iam":
            kind = "profile" if "profile" in action else "role"
            if action.startswith("create"):
                self.iam.add((kind, payload.get("RoleName") or payload.get("InstanceProfileName")))
            elif action in ("delete-role", "delete-instance-profile"):
                self.iam.discard((kind, rest[1]))
            elif action.startswith("list"):
                return {"Roles": [{"RoleName": n} for k, n in self.iam if k == "role"], "InstanceProfiles": [{"InstanceProfileName": n} for k, n in self.iam if k == "profile"]}
            return {}
        return {"describe-instances": lambda: {"Reservations": [{"Instances": tagged(self.instances.values())}]},
                "describe-volumes": lambda: {"Volumes": tagged(self.volumes.values())}, "describe-security-groups": lambda: {"SecurityGroups": tagged(self.groups.values())},
                "describe-network-interfaces": lambda: {"NetworkInterfaces": []}, "describe-snapshots": lambda: {"Snapshots": []},
                "describe-addresses": lambda: {"Addresses": []}, "wait": dict, "describe-instance-information": lambda: {"InstanceInformationList": [1]},
                "describe-instance-attribute": lambda: {"InstanceInitiatedShutdownBehavior": {"Value": self.launched[-1]["InstanceInitiatedShutdownBehavior"]}}}[action]()

    @staticmethod
    def _matches(row, rest, payload):
        for text in rest:
            if text.startswith("Name=tag:"):
                return {"Key": tool.TAG, "Value": text.split("Values=")[1]} in row["Tags"]
            if text.startswith("Name=attachment"):
                return row.get("of") == text.split("Values=")[1]
        return row["Tags"][0]["Value"] != "trgpu-someone-else"  # leftovers of this account in the test


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    fake = Cloud()
    monkeypatch.setattr(tool, "aws", fake)
    monkeypatch.setattr(tool, "FOLDER", tmp_path)
    (tmp_path / "preflight.json").write_text(json.dumps({**GOOD, "checked_at": datetime.now(timezone.utc).isoformat()}))
    return fake


def ready(**changes):
    now = 1_000_000.0
    return {"id": "trgpu-x", "first_billable_at": now, "control_verified": True, "instances": {"control": {"created_at": now}}, **changes}, now


def test_cost_estimate_counts_every_billed_part():
    value = tool.cost(PRICES, {"control": 4, "gpu": 4})
    assert value["gpu_instance"] == pytest.approx(2.104) and value["gpu_address"] == 0.02
    assert value["total"] == pytest.approx(sum(v for k, v in value.items() if k != "total"), abs=1e-3) and 2.5 < value["total"] < 3
    state, now = ready()
    state["instances"]["control"]["ended_at"] = now + 3600
    assert tool.hours_used(state, now + 7200, until=now + 14400) == {"control": 1.0}


@pytest.mark.parametrize("changes, hours, prices, words", [
    ({}, 0.5, PRICES, None), ({"control_verified": False}, 0.5, PRICES, "verified"), ({}, 2.1, PRICES, "time"),
    ({}, 0.5, {**PRICES, "g4dn.xlarge": 1.4}, "review threshold"),
    ({"instances": {"control": {"created_at": 1_000_000.0, "ended_at": 1_000_100.0}}}, 0.5, PRICES, "gone"),
    ({"instances": {"control": {"created_at": 1_000_000.0}, "gpu": {"created_at": 1_000_000.0}}}, 0.5, PRICES, "already")])
def test_gpu_machine_is_created_only_within_the_limits(changes, hours, prices, words):
    state, now = ready(**changes)
    reason = tool.may_create("gpu", state, prices, now + hours * 3600)
    assert (reason is None) if words is None else words in reason


def test_preflight_problems_stop_everything(cloud, tmp_path):
    assert tool.problems(GOOD) == []
    assert "gpu quota" in tool.problems({**GOOD, "quota_vcpus": {"control": 16.0, "gpu": 0.0}})[0]
    assert "Free account plan" in tool.problems({**GOOD, "plan_and_credits": {"accountPlanType": "FREE"}})[0]
    assert "image" in tool.problems({**GOOD, "images": {**GOOD["images"], "control": {"disk_gb": 40}}})[0]
    assert tool.problems({**GOOD, "leftovers": {"volumes": ["vol-1"]}}) == ["resources of an earlier run exist"]
    assert "zone" in tool.problems({**GOOD, "network": {"zones": {"us-east-1a": "s"}}})[0]
    denied = {"error": "AwsError: denied"}
    assert tool.problems({**GOOD, "network": denied, "zones": denied, "leftovers": denied}) == ["zones", "network", "leftovers"]
    assert "a price is unknown" in tool.problems({k: v for k, v in GOOD.items() if k != "estimate_usd"})
    (tmp_path / "preflight.json").write_text(json.dumps({**GOOD, "checked_at": "2026-12-27T00:00:00+00:00", "problems": ["gpu quota"]}))
    with pytest.raises(SystemExit, match="Refused"):
        tool.create("control")
    assert cloud.calls == []
    with pytest.raises(SystemExit):
        tool.main(["create", "control"])  # without --approved
    assert cloud.calls == []


def test_machines_are_private_bounded_and_removed_without_touching_others(cloud):
    tool.create("control")
    state = tool.load()
    assert state["zone"] == "us-east-1b"  # the only zone with both machine types
    with pytest.raises(SystemExit, match="verified"):
        tool.create("gpu")
    tool.store({**state, "control_verified": True})
    tool.create("gpu")
    for request, disk in zip(cloud.launched, (30, 150)):
        assert request["InstanceInitiatedShutdownBehavior"] == "terminate" and request["MetadataOptions"]["HttpTokens"] == "required"
        assert request["MetadataOptions"]["HttpPutResponseHopLimit"] == 1 and "KeyName" not in request
        volume, = request["BlockDeviceMappings"]
        assert volume["Ebs"] == {"VolumeSize": disk, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}
        minutes = [int(value) for value in re.findall(r"\+(\d+)|=(\d+)min", request["UserData"]) for value in value if value]
        assert len(minutes) == 2 and max(minutes) < tool.MAX_HOURS * 60
        assert {entry["ResourceType"] for entry in request["TagSpecifications"]} == {"instance", "volume", "network-interface"}
    groups = tool.load()["groups"]
    inbound = {role: cloud.groups[group]["IpPermissions"] for role, group in groups.items()}
    assert inbound["gpu"] == [] and [rule["UserIdGroupPairs"] for rule in inbound["control"]] == [[{"GroupId": groups["gpu"]}]]
    assert "IpRanges" not in inbound["control"][0]
    tool.close_enrollment()
    rule, = cloud.groups[groups["control"]]["IpPermissions"]
    assert (rule["FromPort"], rule["ToPort"]) == (9443, 9443)
    result = tool.teardown()
    assert result["passed"] and not cloud.iam and set(cloud.groups) == {"sg-other"} and set(cloud.volumes) == {"vol-other"}
    assert cloud.instances["i-other"]["State"]["Name"] == "running"
    assert all("ended_at" in item for item in tool.load()["instances"].values())
    assert tool.teardown()["passed"]  # may be repeated


def test_rehearsal_has_one_closed_machine_and_never_a_gpu(cloud, tmp_path):
    from datetime import datetime, timezone
    (tmp_path / "preflight.json").write_text(json.dumps({**GOOD, "problems": ["gpu quota is 0 vCPU, 4 needed", "gpu machines are not offered on the Free account plan"], "checked_at": datetime.now(timezone.utc).isoformat()}))
    with pytest.raises(SystemExit, match="gpu quota"):
        tool.create("control")
    tool.create("control", rehearsal=True)
    request, = cloud.launched
    assert request["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == 16 and request["InstanceType"] == "m7i-flex.large"
    assert max(int(v) for v in re.findall(r"(?:\+|=)(\d+)", request["UserData"])) < 120
    group, = tool.load()["groups"].values()
    assert cloud.groups[group]["IpPermissions"] == []
    tool.store({**tool.load(), "control_verified": True})
    with pytest.raises(SystemExit, match="no GPU"):
        tool.create("gpu", rehearsal=True)
    with pytest.raises(SystemExit, match="another experiment"):
        tool.create("gpu")
    assert len(cloud.launched) == 1 and tool.status()["estimated_if_run_to_the_end_usd"] < 1 and tool.teardown()["passed"]
    assert cloud.instances["i-other"]["State"]["Name"] == "running" and set(cloud.volumes) == {"vol-other"}


def test_only_a_passed_verification_opens_the_way_to_a_gpu(cloud, monkeypatch):
    tool.create("control")
    answers = [(1, json.dumps({"passed": False, "checks": {"migration": {"passed": False}, "python": {"passed": True}}}), ""), (0, '{"checks": {}}', "")]
    monkeypatch.setattr(tool, "run", lambda role, script: answers.pop(0))
    assert tool.verify() == {"passed": False, "failed": ["migration"]}
    with pytest.raises(SystemExit, match="verified"):
        tool.create("gpu")
    assert tool.verify()["passed"]
    with pytest.raises(SystemExit, match="zone"):
        tool.create("gpu", zone="us-east-1a")  # has no GPU machine
    tool.create("gpu", zone="us-east-1b")
    assert cloud.launched[0]["ClientToken"] != cloud.launched[1]["ClientToken"]


def test_teardown_reports_what_it_could_not_remove(cloud):
    tool.create("control")
    cloud.fail = {"delete-security-group"}
    result = tool.teardown()
    assert not result["passed"] and result["remaining"]["groups"] and any("denied" in item for item in result["problems"])
    assert tool.load()["removed_at"] is None


@pytest.mark.parametrize("role", tuple(tool.TYPES))
def test_bundle_holds_only_reviewed_source(role):
    files = tool.bundle_files(role)
    assert sum(map(len, files.values())) < 2_000_000
    assert not [n for n in files if n.startswith((".", "docs/", "tests/", "notebooks/", "artifacts/")) or n.endswith((".pem", ".key", ".dump", ".zip", ".safetensors"))]
    assert "deploy/aws/control.py" in files and ("migrations/versions/0033_physical_gpus.py" in files) == (role == "control")
    assert ("docker/cuda-worker/Dockerfile" in files) == (role == "gpu")


@pytest.mark.parametrize("text", [b"-----BEGIN EC " + b"PRIVATE KEY-----", b"AKIA" + b"A" * 16, b"postgresql://user:" + b"0123456789abcdef@host/db"])
def test_a_secret_stops_the_bundle(tmp_path, monkeypatch, text):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/monitoring_role.py").write_bytes(text)
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="secret"):
        tool.bundle_files("control")


def test_transfer_checks_the_received_bytes(monkeypatch, tmp_path):
    data = bytes(range(256)) * 200

    def run(role, script, **_):
        done = subprocess.run(["bash", "-c", re.sub(r"base64 -w0", "base64 | tr -d '\\\\n'", re.sub(r"stat -c %s (\S+);", r"wc -c < \1;", script)).replace("sha256sum", "shasum -a 256")],
                              capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr
    monkeypatch.setattr(tool, "run", run)
    source = Path("/tmp") / f"tr-transfer-{tmp_path.name}"
    source.write_bytes(data)
    try:
        tool.pull("gpu", str(source), tmp_path / "copy")
        assert (tmp_path / "copy").read_bytes() == data
        with pytest.raises(SystemExit):
            tool.pull("gpu", "/tmp/a; rm x", tmp_path / "never")
    finally:
        source.unlink()


def test_account_numbers_are_hidden():
    assert tool.hide("arn:aws:iam::" + "1234" * 3 + ":user") == "arn:aws:iam::********1234:user"


def test_linux_stack_is_reachable_only_from_the_machine_itself():
    compose = yaml.safe_load((ROOT / "deploy/aws/compose.yaml").read_text())
    for name, service in compose["services"].items():
        assert "@sha256:" in service["image"] and "no-new-privileges:true" in service["security_opt"] and service["restart"] == "no"
        assert not {"privileged", "pid", "devices", "env_file"} & set(service) and "docker.sock" not in json.dumps(service)
        if name == "postgres":
            assert service["ports"] == ["127.0.0.1:55439:5432"] and "network_mode" not in service
        else:
            assert service["network_mode"] == "host" and "ports" not in service and service["cap_drop"] == ["ALL"] and service["read_only"]
    assert "--web.listen-address=127.0.0.1:9090" in compose["services"]["prometheus"]["command"]
    assert compose["services"]["grafana"]["environment"]["GF_SERVER_HTTP_ADDR"] == "127.0.0.1"
    local = yaml.safe_load((ROOT / "compose.observability.yaml").read_text())["services"]
    assert all(compose["services"][name]["image"] == local[name]["image"] for name in ("prometheus", "grafana"))
    config = yaml.safe_load((ROOT / "deploy/aws/prometheus.yml").read_text())
    assert set(config) == {"global", "rule_files", "scrape_configs"}
    assert all(target.startswith("127.0.0.1:") for job in config["scrape_configs"] for entry in job["static_configs"] for target in entry["targets"])
    setup = (ROOT / "deploy/aws/control-plane.sh").read_text()
    assert set(re.findall(r"--host (\S+?)[ \"]", setup)) == {"127.0.0.1", "$1"} and "0.0.0.0" not in setup
    units = dict(re.findall(r"^\s*(?:server_unit\(\).*\n\s*)?unit ([a-z]+) (env-[a-z]+) ", setup, re.M))
    assert units == {"server": "env-scheduler", "exporter": "env-exporter", "api": "env-scheduler", "mlflow": "env-none", "publisher": "env-tracking"}
    assert "InaccessiblePaths=$BASE-root" in setup and "> \"$BASE/env" not in setup, "no service can read the owner's database address"
    for name in ("control-plane.sh", "worker.sh"):
        assert subprocess.run(["bash", "-n", ROOT / "deploy/aws" / name]).returncode == 0


def test_exposed_sockets_are_found():
    text = ("LISTEN 0 4096 127.0.0.1:9090 0.0.0.0:*\nLISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*\nLISTEN 0 4096 10.0.0.5:9443 0.0.0.0:*\n"
            "LISTEN 0 4096 [::1]:25 [::]:*\n")
    ports = control.listening(text)
    assert control.exposed(ports, "10.0.0.5") == []
    assert control.exposed(control.listening(text + "LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\nLISTEN 0 128 *:3000 *:*\n"), "10.0.0.5") == [(22, "0.0.0.0"), (3000, "*")]


def test_gpu_samples(monkeypatch):
    line = "2026/12/27 10:00:00.000, {}, {}, 1, 30.5, 40\n"
    monkeypatch.setattr(probe.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, line.format(3, 0) + line.format(700, 41) + "cut off", ""))
    value = probe.sample(1, 200)
    assert (value["samples"], value["peak_memory_used_mib"], value["peak_duty_cycle_percent"], value["samples_with_activity"]) == (2, 700, 41, 1)

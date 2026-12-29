"""Operator tool for the bounded AWS GPU experiment. Runs on the operator's machine; needs `aws login`, never access keys.

preflight            read-only: identity, quota, offers, prices, images, network, leftovers; writes the cost estimate
bundle               the reviewed source files for both machines, with hashes; uploads nothing
create ROLE          one instance with its own security group, automatic shutdown and tags: control, gpu, or worker (a second machine without a GPU)
run ROLE -- COMMAND  a shell command through Systems Manager
verify               run every check on the control plane; only if all pass may a GPU machine be created
push ROLE            transfer the bundle and check every hash on the machine
pull ROLE PATH FILE  fetch one file and check its hash
status               elapsed time, estimated cost, limits
close-enrollment     remove the enrollment port from the security group
teardown             delete everything that this experiment created, and nothing else
audit                what is left

Every resource carries the experiment's tag. Deletion needs both the tag and this tool's own record or a tag lookup.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / ".local/aws"
REGION, TAG = "us-east-2", "tr-experiment"
HOME = {"pricing", "freetier", "iam"}  # these are answered from us-east-1 for every region
TYPES = {"control": "m7i-flex.large", "gpu": "g4dn.xlarge"}
DISK_GB = {"control": 30, "gpu": 150}
IMAGES = {"control": "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id",
          "gpu": "/aws/service/deeplearning/ami/x86_64/base-oss-nvidia-driver-gpu-ubuntu-24.04/latest/ami-id"}
QUOTAS = {"control": ("L-1216C47A", 2), "gpu": ("L-DB2E81BA", 4)}  # On-Demand vCPUs: standard families; G and VT families
MAX_HOURS, REVIEW_USD, LIMIT_USD = 4.0, 5.0, 10.0
STOP_HOURS = {"control": 3.75, "gpu": 3.5}  # after the first billable resource; the machine removes itself then
REHEARSAL = {"hours": 2.0, "stop_hours": 1.75, "usd": 1.0, "disk_gb": 16}  # control plane alone; a GPU machine is refused
PLATFORM_DISK_GB = 30  # the rehearsal of a complete installation: images, packages and a training image need about 15 GB
# Sessions without a GPU: they work on the Free account plan. `True` is the control plane alone.
SESSIONS = {True: {**REHEARSAL, "roles": ("control",)}, "platform": {**REHEARSAL, "roles": ("control",), "disk_gb": PLATFORM_DISK_GB},
            "distributed": {"hours": 3.0, "stop_hours": 2.6, "usd": 1.0, "disk_gb": PLATFORM_DISK_GB, "roles": ("control", "worker")}}
SESSIONS["kubernetes"] = SESSIONS["distributed"]  # the same two machines and limits as one k3s cluster; other ports
LEAST_GPU_HOURS = 1.5  # with less time left, a GPU machine could not finish and be cleaned up
POLICY = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
HOURS_PER_MONTH = 730
# Without S3, Run Command returns at most 24,000 characters. Its request limit is not documented; this stays well below 64 KB.
UP_BYTES, DOWN_BYTES = 30_000, 17_400


# --- limits: plain arithmetic, no cloud access ---------------------------------------------------------------------

def like(role):
    """A worker without a GPU is the same kind of machine as the control plane."""
    return "control" if role == "worker" else role


def cost(prices, hours, transfer_gb=1.0, disks=None):
    """Estimate in USD. `hours`: {role: hours}. Volumes are charged for as long as their machine exists."""
    parts = {}
    for role, value in hours.items():
        parts[role + "_instance"] = prices[TYPES[like(role)]] * value
        parts[role + "_disk"] = prices["gp3_gb_month"] * (disks or DISK_GB)[role] * value / HOURS_PER_MONTH
        parts[role + "_address"] = prices["ipv4_hour"] * value
    parts["transfer_out"] = prices["transfer_out_gb"] * transfer_gb if hours else 0.0
    return {**{name: round(value, 4) for name, value in parts.items()}, "total": round(sum(parts.values()), 4)}


def hours_used(state, now, *, until=None):
    """{role: hours} so far, or until the planned end for machines that still run."""
    result = {}
    for role, item in state["instances"].items():
        end = item.get("ended_at") or max(now, until or now)
        result[role] = max(0.0, (end - item["created_at"]) / 3600)
    return result


def session(state):
    """Limits of a session without a GPU."""
    return SESSIONS[state["rehearsal"]]


def disks(state):
    return dict.fromkeys(session(state)["roles"], session(state)["disk_gb"]) if state.get("rehearsal") else None


def may_create(role, state, prices, now):
    """Why this machine must not be created now, or None."""
    if role in state["instances"]:
        return "this machine was already created once"
    if state.get("rehearsal"):
        limits = session(state)
        if role not in limits["roles"]:
            return "a rehearsal has no GPU machine" if role == "gpu" else "this session has one machine"
        if now - (state.get("first_billable_at") or now) > (limits["stop_hours"] - 1) * 3600:
            return "too little time is left"
        planned = cost(prices, dict.fromkeys(limits["roles"], limits["hours"]), disks=disks(state))["total"]
        return "the projected cost reaches the rehearsal limit" if planned >= limits["usd"] else None
    if role not in TYPES:
        return "this session has no second machine without a GPU"
    started = state.get("first_billable_at") or now
    remaining = started + STOP_HOURS[role] * 3600 - now
    if role == "gpu":
        if not state.get("control_verified"):
            return "the control plane has not been verified"
        if state["instances"]["control"].get("ended_at"):
            return "the control plane is gone"
        if remaining < LEAST_GPU_HOURS * 3600:
            return "too little time is left"
    planned = {**hours_used(state, now, until=started + MAX_HOURS * 3600), role: max(0.0, started + MAX_HOURS * 3600 - now) / 3600}
    if cost(prices, planned)["total"] >= REVIEW_USD:
        return "the projected cost reaches the review threshold"
    return None


# --- source bundle -------------------------------------------------------------------------------------------------

CONTROL_ML = ("__init__", "artifacts", "inference_analysis", "inference_archive", "inference_matrix", "inference_spec", "llm_artifacts",
              "llm_contract", "llm_data", "llm_eval", "llm_spec", "spec")
BOTH = (r"backend/tensorramp/[a-z_]+\.py", r"configs/cuda-validation-job\.json", r"docker/cuda-worker/host-requirements\.lock",
        r"scripts/cuda_validation\.py", r"deploy/aws/[a-z-]+\.(py|sh)")
ALLOWED = {
    "control": BOTH + (r"ml/tensorramp_ml/(" + "|".join(CONTROL_ML) + r")\.py", r"alembic\.ini", r"migrations/(env\.py|script\.py\.mako|versions/[0-9a-z_]+\.py)",
                       r"observability/monitoring_[a-z_]+\.sql", r"observability/prometheus/rules\.yml",
                       r"observability/grafana/(dashboards/[a-z-]+\.json|provisioning/dashboards/tensorramp\.yml)",
                       r"scripts/monitoring_role\.py", r"deploy/aws/(compose\.yaml|prometheus\.yml|mlflow\.lock|grafana/datasource\.yml)"),
    "gpu": BOTH + (r"docker/cuda-worker/[A-Za-z.-]+", r"scripts/build_(cuda|llm_cpu)_worker\.py"),
    # what a person needs who installs the whole platform on one Linux machine, without documents, tests and notebooks
    "platform": (r"backend/tensorramp/[a-z_]+\.(py|json)", r"ml/tensorramp_ml/[a-z_]+\.py", r"alembic\.ini", r"migrations/(env\.py|script\.py\.mako|versions/[0-9a-z_]+\.py)", r"pyproject\.toml",
                 r"compose(\.observability(\.linux)?)?\.yaml", r"observability/.+\.(sql|ya?ml|json)", r"docker/(exporter|postgres|cpu-lora-worker)/[A-Za-z.-]+", r"docker/cuda-worker/host-requirements\.lock",
                 r"deploy/aws/(mlflow\.lock|platform-rehearsal\.sh|distributed\.sh|probe\.py)", r"deploy/linux/tensorramp\.service",
                 r"frontend/(app|components|lib|server)/.+\.(tsx?|css|json|svg|ico)", r"frontend/(package(-lock)?\.json|next\.config\.ts|next-env\.d\.ts|tsconfig\.json|postcss\.config\.mjs|proxy\.ts)",
                 r"scripts/(tensorramp|linux_install)\.sh", r"scripts/(local_platform|platform_recovery|monitoring_role|acceptance|recovery_drill|restart_drill|deployment_acceptance|smtp_receiver|distributed_acceptance|build_cpu_lora_worker|build_llm_cpu_worker)\.py")}
ALLOWED["kubernetes"] = (r"backend/tensorramp/[a-z_]+\.(py|json)", r"ml/tensorramp_ml/[a-z_]+\.py", r"alembic\.ini", r"migrations/(env\.py|script\.py\.mako|versions/[0-9a-z_]+\.py)",
                         r"observability/.+\.(sql|ya?ml|json)", r"docker/(control-plane|mlflow|exporter|frontend|cpu-lora-worker)/[A-Za-z.-]+", r"docker/cuda-worker/host-requirements\.lock",
                         r"deploy/kubernetes/(?!tensorramp/files/).+\.(ya?ml|tpl|sh)", r"deploy/kubernetes/tensorramp/files/[a-z]+\.sh", r"deploy/aws/(mlflow\.lock|platform-rehearsal\.sh|kubernetes\.sh|control\.py)",
                         r"frontend/(app|components|lib|server)/.+\.(tsx?|css|json|svg|ico)", r"frontend/(package(-lock)?\.json|next\.config\.ts|next-env\.d\.ts|tsconfig\.json|postcss\.config\.mjs|proxy\.ts)",
                         r"scripts/(kubernetes_local|kubernetes_drills|monitoring_role|smtp_receiver|build_cpu_lora_worker|build_llm_cpu_worker)\.py", r"tests/test_managed_llm_dispatch\.py")
SECRET = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bA(KI|SI)A[0-9A-Z]{16}\b|\bhf_[A-Za-z0-9]{30,}|postgres(ql)?(\+psycopg)?://[^:\s{}'\"]+:[^@\s{}'\"%]{8,}@")


def bundle_files(role):
    """Project files for one machine: only from the allowed list, only files Git does not ignore, none with a secret."""
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True, check=True)
    names = [name for name in listed.stdout.decode().split("\0") if any(re.fullmatch(rule, name) for rule in ALLOWED[role])]
    if role == "gpu":  # exactly what the image and the agent import
        sys.path.insert(0, str(ROOT / "scripts"))
        from build_cuda_worker import SOURCES
        names += [name for name in SOURCES if name not in names]
    files = {}
    for name in sorted(set(names)):
        path = ROOT / name
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise SystemExit(f"Not a plain project file: {name}")
        files[name] = path.read_bytes()
        if SECRET.search(files[name]):
            raise SystemExit(f"Looks like a secret; nothing was packed: {name}")
    return files


def bundle(role):
    files = bundle_files(role)
    manifest = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items())
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as archive:
        for name, data in {**files, "SOURCE-SHA256SUMS": manifest.encode()}.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), 0o755 if name.endswith(".sh") else 0o644
            archive.addfile(entry, io.BytesIO(data))
    FOLDER.mkdir(parents=True, exist_ok=True)
    path = FOLDER / f"source-{role}.tar.xz"
    path.write_bytes(buffer.getvalue())
    (FOLDER / f"source-{role}.sha256").write_text(manifest)
    print(json.dumps({"role": role, "files": len(files), "bytes": sum(map(len, files.values())), "archive_bytes": path.stat().st_size,
                      "archive_sha256": hashlib.sha256(buffer.getvalue()).hexdigest(), "manifest_sha256": hashlib.sha256(manifest.encode()).hexdigest()}))
    return path


# --- AWS -----------------------------------------------------------------------------------------------------------

class AwsError(Exception):
    pass


def hide(text):
    """Account numbers do not belong in output."""
    return re.sub(r"(?<!\d)\d{8}(\d{4})(?!\d)", r"********\1", text)


def aws(*arguments, region=REGION, payload=None):
    region = "us-east-1" if arguments[0] in HOME else region
    environment = {**os.environ, "AWS_PAGER": "", "AWS_PROFILE": os.environ.get("TENSORRAMP_AWS_PROFILE", "tensorramp-dev")}
    command = ["aws", *arguments, "--region", region, "--output", "json"]
    if payload is not None:
        command += ["--cli-input-json", json.dumps(payload)]
    done = subprocess.run(command, capture_output=True, text=True, env=environment,
                          timeout=660 if "wait" in arguments else 120)
    if done.returncode:
        raise AwsError(hide(done.stderr.strip()[:900]))
    return json.loads(done.stdout) if done.stdout.strip() else {}


def load():
    path = FOLDER / "experiment.json"
    return json.loads(path.read_text()) if path.exists() else {"id": None, "instances": {}, "groups": {}, "role": None}


def store(state):
    path = FOLDER / "experiment.json"
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(state, indent=1))
    temporary.chmod(0o600)
    temporary.replace(path)


def tags(state, kind=None):
    pairs = [{"Key": TAG, "Value": state["id"]}, {"Key": "Name", "Value": state["id"]}, {"Key": "purpose", "Value": "bounded-gpu-validation"}]
    return [{"ResourceType": kind, "Tags": pairs}] if kind else pairs


def price(service, **filters):
    listed = aws("pricing", "get-products", payload={"ServiceCode": service, "MaxResults": 100, "Filters": [
        {"Type": "TERM_MATCH", "Field": field, "Value": value} for field, value in filters.items()]})["PriceList"]
    found = set()
    for item in map(json.loads, listed):
        for offer in item["terms"].get("OnDemand", {}).values():
            for dimension in offer["priceDimensions"].values():
                if dimension["beginRange"] == "0" and float(dimension["pricePerUnit"].get("USD", 0)) > 0:
                    found.add(float(dimension["pricePerUnit"]["USD"]))
    if len(found) != 1:
        raise AwsError(f"Expected one price for {service} {filters}, found {sorted(found)}")
    return found.pop()


def attempt(action):
    try:
        return action()
    except (AwsError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        return {"error": f"{type(error).__name__}: {str(error)[:600]}"}


def leftovers():
    """Everything in this region with the tag of any run of this tool, plus its IAM names."""
    by_tag = [{"Name": "tag-key", "Values": [TAG]}]
    found = {}
    for name, command, key, identifier in (
            ("volumes", "describe-volumes", "Volumes", "VolumeId"), ("snapshots", "describe-snapshots", "Snapshots", "SnapshotId"),
            ("interfaces", "describe-network-interfaces", "NetworkInterfaces", "NetworkInterfaceId"),
            ("groups", "describe-security-groups", "SecurityGroups", "GroupId"), ("addresses", "describe-addresses", "Addresses", "AllocationId")):
        extra = {"OwnerIds": ["self"]} if name == "snapshots" else {}
        found[name] = [item[identifier] for item in aws("ec2", command, payload={"Filters": by_tag, **extra})[key]]
    found["instances"] = [i["InstanceId"] for r in aws("ec2", "describe-instances", payload={"Filters": by_tag})["Reservations"]
                          for i in r["Instances"] if i["State"]["Name"] != "terminated"]
    found["schedules"] = [s["Name"] for s in aws("scheduler", "list-schedules", "--name-prefix", "trgpu-")["Schedules"]]
    found["roles"] = [r["RoleName"] for r in aws("iam", "list-roles", "--path-prefix", "/tr-experiment/")["Roles"]]
    found["profiles"] = [p["InstanceProfileName"] for p in aws("iam", "list-instance-profiles", "--path-prefix", "/tr-experiment/")["InstanceProfiles"]]
    return found


def preflight():
    identity = aws("sts", "get-caller-identity")
    prices = {TYPES[role]: lambda role=role: price("AmazonEC2", instanceType=TYPES[role], regionCode=REGION, operatingSystem="Linux",
                                                    tenancy="Shared", preInstalledSw="NA", capacitystatus="Used", operation="RunInstances") for role in TYPES}
    prices["gp3_gb_month"] = lambda: price("AmazonEC2", volumeApiName="gp3", regionCode=REGION, productFamily="Storage", usagetype="USE2-EBS:VolumeUsage.gp3")
    prices["ipv4_hour"] = lambda: price("AmazonVPC", regionCode=REGION, group="VPCPublicIPv4Address", groupDescription="Hourly charge for In-use Public IPv4 Addresses")
    prices["transfer_out_gb"] = lambda: 0.09  # first paid tier; the monthly free amount is ignored on purpose
    questions = {
        "quota_vcpus": lambda: {role: aws("service-quotas", "get-service-quota", "--service-code", "ec2", "--quota-code", code)["Quota"]["Value"] for role, (code, _) in QUOTAS.items()},
        "zones": lambda: {role: sorted(o["Location"] for o in aws("ec2", "describe-instance-type-offerings", "--location-type", "availability-zone",
                                                                 "--filters", f"Name=instance-type,Values={TYPES[role]}")["InstanceTypeOfferings"]) for role in TYPES},
        "images": lambda: {role: describe_image(name) for role, name in IMAGES.items()},
        "network": network, "running_instances": lambda: sum(len(r["Instances"]) for r in aws("ec2", "describe-instances", "--filters", "Name=instance-state-name,Values=pending,running")["Reservations"]),
        "leftovers": leftovers, "ebs_encryption_by_default": lambda: aws("ec2", "get-ebs-encryption-by-default")["EbsEncryptionByDefault"],
        "plan_and_credits": lambda: {k: v for k, v in aws("freetier", "get-account-plan-state").items() if k != "accountId"}}
    with ThreadPoolExecutor(6) as pool:
        answers = {name: pool.submit(attempt, action) for name, action in {**questions, **{"price:" + n: a for n, a in prices.items()}}.items()}
        answers = {name: future.result() for name, future in answers.items()}
    known = {name[6:]: answers.pop(name) for name in list(answers) if name.startswith("price:")}
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "region": REGION, "account": hide(identity["Account"]),
              "identity_kind": identity["Arn"].split(":")[5].split("/")[0], **answers, "prices_usd": known}
    if all(type(value) is float for value in known.values()):
        report["estimate_usd"] = cost(known, {"control": MAX_HOURS, "gpu": MAX_HOURS})
    report["problems"] = problems(report)
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "preflight.json").write_text(json.dumps(report, indent=1))
    return report


def problems(report):
    """Reasons not to create anything."""
    found = [name for name, value in report.items() if isinstance(value, dict) and "error" in value and name != "plan_and_credits"]
    quota = report["quota_vcpus"]
    found += [f"{role} quota is {quota[role]:g} vCPU, {need} needed" for role, (_, need) in QUOTAS.items() if role in quota and quota[role] < need]
    if (report.get("plan_and_credits") or {}).get("accountPlanType") == "FREE":
        found.append("gpu machines are not offered on the Free account plan")
    if "estimate_usd" not in report:
        found.append("a price is unknown")
    elif report["estimate_usd"]["total"] >= REVIEW_USD:
        found.append("the estimate reaches the review threshold")
    images = report["images"]
    found += [f"{role} image needs {images[role]['disk_gb']} GB" for role in TYPES if role in images and images[role]["disk_gb"] > DISK_GB[role]]
    if "error" not in report["leftovers"] and any(report["leftovers"].values()):
        found.append("resources of an earlier run exist")
    if "error" in report["network"] or "error" in report["zones"]:
        pass  # already listed above: unknown is not the same as missing
    elif not report["network"].get("zones"):
        found.append("no default network with a public subnet")
    elif not set(report["network"]["zones"]) & set(report["zones"]["gpu"]) & set(report["zones"]["control"]):
        found.append("no zone offers both machine types")
    return found


def describe_image(parameter):
    image_id = aws("ssm", "get-parameter", "--name", parameter)["Parameter"]["Value"]
    image, = aws("ec2", "describe-images", "--image-ids", image_id)["Images"]
    root = next(d for d in image["BlockDeviceMappings"] if d["DeviceName"] == image["RootDeviceName"])
    return {"id": image_id, "name": image["Name"], "owner": image.get("ImageOwnerAlias") or hide(image["OwnerId"]), "device": image["RootDeviceName"],
            "disk_gb": root["Ebs"]["VolumeSize"], "extra_disks": sum("Ebs" in d for d in image["BlockDeviceMappings"]) - 1}


def network():
    listed = aws("ec2", "describe-vpcs", "--filters", "Name=is-default,Values=true")["Vpcs"]
    if not listed:
        return {"zones": {}}
    subnets = aws("ec2", "describe-subnets", "--filters", f"Name=vpc-id,Values={listed[0]['VpcId']}", "Name=default-for-az,Values=true")["Subnets"]
    return {"vpc": listed[0]["VpcId"], "zones": {s["AvailabilityZone"]: s["SubnetId"] for s in subnets if s["MapPublicIpOnLaunch"]}}


def user_data(minutes):
    """Three timers on the machine itself. Powering off terminates it, whether or not anybody is connected. The first two live in memory
    and would be lost if the machine restarted, planned or not, so the third is on its disk and names a fixed time."""
    return (f"#!/bin/bash\nshutdown -P +{minutes}\n"
            f"systemd-run --on-active={minutes + 3}min --unit=experiment-deadline /usr/bin/systemctl poweroff --force\n"
            f"end=$(date -u -d '+{minutes} minutes' '+%Y-%m-%d %H:%M:%S UTC')\n"
            "cat >/etc/systemd/system/experiment-end.service <<X\n[Unit]\nDescription=End of the experiment\n[Service]\nType=oneshot\nExecStart=/usr/bin/systemctl poweroff --force\nX\n"
            "cat >/etc/systemd/system/experiment-end.timer <<X\n[Unit]\nDescription=End of the experiment\n[Timer]\nOnCalendar=$end\nPersistent=true\n[Install]\nWantedBy=timers.target\nX\n"
            "systemctl daemon-reload\nsystemctl enable --now experiment-end.timer\nsync\n")


def schedule_end(role, state, at):
    """A schedule in AWS that terminates the machine even if its own timers fail and nobody is connected. Its role can end machines
    with this experiment's tag and do nothing else."""
    name = f"{state['id']}-end"
    if not state.get("end_role"):
        trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "scheduler.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
        arn = aws("iam", "create-role", payload={"RoleName": name, "Path": "/tr-experiment/", "AssumeRolePolicyDocument": json.dumps(trust), "Tags": tags(state)})["Role"]["Arn"]
        state["end_role"] = arn
        store(state)
        aws("iam", "put-role-policy", payload={"RoleName": name, "PolicyName": "end", "PolicyDocument": json.dumps({"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": "ec2:TerminateInstances", "Resource": f"arn:aws:ec2:{REGION}:*:instance/*", "Condition": {"StringEquals": {f"ec2:ResourceTag/{TAG}": state["id"]}}}]})})
    request = {"Name": f"{state['id']}-{role}", "ScheduleExpression": f"at({datetime.fromtimestamp(at, timezone.utc):%Y-%m-%dT%H:%M:%S})", "ScheduleExpressionTimezone": "UTC",
               "FlexibleTimeWindow": {"Mode": "OFF"}, "ActionAfterCompletion": "DELETE",
               "Target": {"Arn": "arn:aws:scheduler:::aws-sdk:ec2:terminateInstances", "RoleArn": state["end_role"], "Input": json.dumps({"InstanceIds": [state["instances"][role]["id"]]})}}
    for retry in range(12):
        try:
            aws("scheduler", "create-schedule", payload=request)
            break
        except AwsError as error:
            if "assume" not in str(error) or retry == 11:
                raise SystemExit(f"The schedule that ends the machine was not created: {error}. Run teardown now")
            time.sleep(5)  # a new role needs a few seconds to become visible
    found = aws("scheduler", "get-schedule", "--name", request["Name"])
    if found["State"] != "ENABLED" or found["ScheduleExpression"] != request["ScheduleExpression"]:
        raise SystemExit("The schedule that ends the machine is not active. Run teardown now")


def instance_request(role, state, image, subnet, minutes):
    disk = (disks(state) or DISK_GB)[role]
    return {
        "ImageId": image["id"], "InstanceType": TYPES[like(role)], "MinCount": 1, "MaxCount": 1, "ClientToken": f"{state['id']}-{role}-{subnet[-8:]}",
        "InstanceInitiatedShutdownBehavior": "terminate", "IamInstanceProfile": {"Name": state["role"]},
        "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 1, "HttpEndpoint": "enabled", "InstanceMetadataTags": "disabled"},
        "NetworkInterfaces": [{"DeviceIndex": 0, "SubnetId": subnet, "Groups": [state["groups"][role]], "AssociatePublicIpAddress": True, "DeleteOnTermination": True}],
        "BlockDeviceMappings": [{"DeviceName": image["device"], "Ebs": {"VolumeSize": disk, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}}],
        "UserData": user_data(minutes),
        "TagSpecifications": [entry for kind in ("instance", "volume", "network-interface") for entry in tags(state, kind)]}


def group_rules(role, groups, kind=None):
    """No machine accepts anything from the Internet. Outgoing: packages, Systems Manager, and the worker ports between the two."""
    web = [{"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]} for port in (80, 443)]
    if kind == "kubernetes":  # joining and the image transfer go to the control machine; WireGuard between the pods goes both ways
        rule = lambda name, protocol, port: {"IpProtocol": protocol, "FromPort": port, "ToPort": port, "UserIdGroupPairs": [{"GroupId": groups[name]}]}
        tunnel, server = [rule("worker" if role == "control" else "control", "udp", 51820)], [rule("worker" if role == "control" else "control", "tcp", port) for port in (6443, 9444)]
        return {"in": tunnel + (server if role == "control" else []), "out": web + tunnel + (server if role == "worker" else [])}
    if "worker" in groups:  # two machines without a GPU: the console over HTTPS is tried from the other machine too
        ports, other = ((3443, 3443), (9443, 9444)), "worker"
    else:
        ports, other = ((9443, 9444),), "gpu"
    peer = lambda name: [{"IpProtocol": "tcp", "FromPort": low, "ToPort": high, "UserIdGroupPairs": [{"GroupId": groups[name]}]} for low, high in ports]
    return {"in": peer(other) if role == "control" and groups.get(other) else [], "out": web + (peer("control") if role == other else [])}


def prepare(state, report):
    """Free resources: one role that only Systems Manager uses, and two security groups."""
    if not state["id"]:
        state["id"] = f"trgpu-{datetime.now(timezone.utc):%Y%m%d}-{secrets.token_hex(3)}"
        store(state)
    if not state["role"]:
        trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
        aws("iam", "create-role", payload={"RoleName": state["id"], "Path": "/tr-experiment/", "AssumeRolePolicyDocument": json.dumps(trust), "Tags": tags(state)})
        aws("iam", "attach-role-policy", "--role-name", state["id"], "--policy-arn", POLICY)
        aws("iam", "create-instance-profile", payload={"InstanceProfileName": state["id"], "Path": "/tr-experiment/", "Tags": tags(state)})
        aws("iam", "add-role-to-instance-profile", "--instance-profile-name", state["id"], "--role-name", state["id"])
        state["role"] = state["id"]
        store(state)
    roles = session(state)["roles"] if state.get("rehearsal") else tuple(TYPES)
    for role in roles:
        if role not in state["groups"]:
            created = aws("ec2", "create-security-group", payload={
                "GroupName": f"{state['id']}-{role}", "Description": "Bounded GPU validation", "VpcId": report["network"]["vpc"], "TagSpecifications": tags(state, "security-group")})
            state["groups"][role] = created["GroupId"]
            store(state)
    if not state.get("rules"):
        for role in roles:
            group = state["groups"][role]
            rules = group_rules(role, state["groups"], state.get("rehearsal"))
            aws("ec2", "revoke-security-group-egress", payload={"GroupId": group, "IpPermissions": [{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]})
            aws("ec2", "authorize-security-group-egress", payload={"GroupId": group, "IpPermissions": rules["out"]})
            if rules["in"]:
                aws("ec2", "authorize-security-group-ingress", payload={"GroupId": group, "IpPermissions": rules["in"]})
        state["rules"] = True
        store(state)


def create(role, rehearsal=False, zone=None):
    report, state, now = json.loads((FOLDER / "preflight.json").read_text()), load(), time.time()
    age = now - datetime.fromisoformat(report["checked_at"]).timestamp()
    if state["id"] and (state.get("rehearsal") or False) != rehearsal:
        raise SystemExit("Refused: another experiment is recorded; finish it and move its record away")
    state["rehearsal"] = rehearsal
    if rehearsal:
        report["problems"] = [item for item in report["problems"] if not item.startswith("gpu ")]
    if report["problems"] or age > 6 * 3600 and not state["instances"]:
        raise SystemExit(f"Refused: preflight {report['problems'] or 'is older than six hours'}")
    reason = may_create(role, state, report["prices_usd"], now)
    if reason:
        raise SystemExit(f"Refused: {reason}")
    prepare(state, report)
    zones = [state["zone"]] if state.get("zone") else sorted(set(report["network"]["zones"]) & set(report["zones"]["gpu"]) & set(report["zones"]["control"]))
    if zone and (zone not in report["network"]["zones"] or zone not in report["zones"][like(role)]):
        raise SystemExit("Refused: this zone does not offer the machine")
    zone = zone or zones[0]
    now = time.time()
    stop_hours = session(state)["stop_hours"] if rehearsal else STOP_HOURS[role]
    first = state.get("first_billable_at") or now
    request = instance_request(role, state, report["images"][like(role)], report["network"]["zones"][zone], int((first + (stop_hours) * 3600 - now) / 60))
    for retry in range(6):
        try:
            made, = aws("ec2", "run-instances", payload=request)["Instances"]
            break
        except AwsError as error:
            if "Invalid IAM Instance Profile" not in str(error) and "iamInstanceProfile" not in str(error) or retry == 5:
                raise
            time.sleep(5)  # a new profile needs a few seconds to become visible to EC2
    state.update(first_billable_at=first, zone=state.get("zone") or zone)
    state["instances"][role] = {"id": made["InstanceId"], "address": made["PrivateIpAddress"], "created_at": now, "image": report["images"][like(role)]["id"]}
    store(state)
    schedule_end(role, state, first + (stop_hours) * 3600 + 360)  # after the machine's own timers
    began = time.time()
    aws("ec2", "wait", "instance-running", "--instance-ids", made["InstanceId"])
    behavior = aws("ec2", "describe-instance-attribute", "--instance-id", made["InstanceId"], "--attribute", "instanceInitiatedShutdownBehavior")
    if behavior["InstanceInitiatedShutdownBehavior"]["Value"] != "terminate":
        raise SystemExit("The machine would not remove itself at the deadline. Run teardown now")
    volumes = aws("ec2", "describe-volumes", "--filters", f"Name=attachment.instance-id,Values={made['InstanceId']}")["Volumes"]
    state["instances"][role].update(volumes=[v["VolumeId"] for v in volumes], interface=made["NetworkInterfaces"][0]["NetworkInterfaceId"])
    store(state)
    while not aws("ssm", "describe-instance-information", "--filters", f"Key=InstanceIds,Values={made['InstanceId']}")["InstanceInformationList"]:
        if time.time() - began > 420:
            raise SystemExit("Systems Manager does not reach the machine. Do not open SSH; run teardown")
        time.sleep(5)
    code, out, _ = run(role, "cloud-init status --wait >/dev/null; systemctl is-active experiment-end.timer && systemctl list-timers experiment-end.timer --no-legend", timeout=300)
    if code:
        raise SystemExit("The deadline that survives a restart was not set. Run teardown now")
    print(json.dumps({"role": role, "zone": zone, "deadline_on_disk": " ".join(out.split()[1:5]), "volumes": len(volumes), "encrypted": all(v["Encrypted"] for v in volumes), "reachable_after_seconds": round(time.time() - began)}))


def run(role, script, *, timeout=600, quiet=False):
    """Returns (exit code, stdout, stderr). Commands stay readable in the account for 30 days, so none may hold a secret."""
    target = load()["instances"][role]["id"]
    sent = aws("ssm", "send-command", payload={
        "InstanceIds": [target], "DocumentName": "AWS-RunShellScript", "TimeoutSeconds": 60,
        "Parameters": {"commands": ["#!/bin/bash", *script.splitlines()], "executionTimeout": [str(timeout)]}})["Command"]["CommandId"]
    until, delay = time.time() + timeout + 60, 0.5
    while time.time() < until:
        time.sleep(delay)
        delay = min(delay * 1.4, 5)
        try:
            answer = aws("ssm", "get-command-invocation", "--command-id", sent, "--instance-id", target)
        except AwsError as error:
            if "InvocationDoesNotExist" in str(error):
                continue
            raise
        if answer["Status"] not in ("Pending", "InProgress", "Delayed"):
            return answer["ResponseCode"], answer["StandardOutputContent"], answer["StandardErrorContent"]
    raise AwsError("The command did not finish in time")


def verify():
    state = load()
    code, out, error = run("control", f"bash /opt/tensorramp/src/deploy/aws/control-plane.sh verify {state['instances']['control']['address']}")
    (FOLDER / "control-verify.json").write_text(out)
    state["control_verified"] = code == 0
    store(state)
    failed = [name for name, item in json.loads(out)["checks"].items() if not item["passed"]] if out.startswith("{") else [error[-300:]]
    return {"passed": code == 0, "failed": failed}


def push(role):
    kind = load().get("rehearsal")
    data = bundle(kind if kind == "kubernetes" else "platform" if kind in ("platform", "distributed") else role).read_bytes()
    parts = [data[i:i + UP_BYTES] for i in range(0, len(data), UP_BYTES)]

    def send(item):
        number, part = item
        code, _, error = run(role, f"umask 077; mkdir -p /opt/tensorramp/in\nbase64 -d > /opt/tensorramp/in/{number:04d} <<'EOF'\n{base64.b64encode(part).decode()}\nEOF")
        if code:
            raise AwsError(error[-300:])
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(send, enumerate(parts)))
    code, out, error = run(role, f"""set -e
cd /opt/tensorramp
cat in/* > source.tar.xz; rm -r in
echo "{hashlib.sha256(data).hexdigest()}  source.tar.xz" | sha256sum -c --quiet
rm -rf src; mkdir src; tar -xJf source.tar.xz -C src --no-same-owner
cd src; sha256sum -c --quiet SOURCE-SHA256SUMS
[ "$(find . -type f ! -name SOURCE-SHA256SUMS | wc -l)" = "$(wc -l < SOURCE-SHA256SUMS)" ]
sha256sum SOURCE-SHA256SUMS | cut -d' ' -f1""")
    print(json.dumps({"role": role, "verified_on_machine": code == 0, "manifest_sha256": out.strip(), "error": error[-300:]}))
    return code


def pull(role, remote, local):
    if not re.fullmatch(r"/[A-Za-z0-9._/-]+", remote):
        raise SystemExit("Unexpected path")
    code, out, error = run(role, f"stat -c %s {remote}; sha256sum {remote} | cut -d' ' -f1")
    if code:
        raise SystemExit(error[-300:])
    size, digest = out.split()

    def fetch(number):
        code, text, error = run(role, f"tail -c +{number * DOWN_BYTES + 1} {remote} | head -c {DOWN_BYTES} | base64 -w0")
        if code:
            raise AwsError(error[-300:])
        return base64.b64decode(text, validate=False)
    with ThreadPoolExecutor(8) as pool:
        data = b"".join(pool.map(fetch, range(-(-int(size) // DOWN_BYTES))))
    if len(data) != int(size) or hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("The received file differs from the original")
    local = Path(local)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(data)
    print(json.dumps({"file": local.name, "bytes": len(data), "sha256": digest}))


def status():
    state, prices, now = load(), json.loads((FOLDER / "preflight.json").read_text())["prices_usd"], time.time()
    first = state.get("first_billable_at")
    end = first and first + (session(state)["hours"] if state.get("rehearsal") else MAX_HOURS) * 3600
    return {"experiment": state["id"], "elapsed_hours": first and round((now - first) / 3600, 3),
            "latest_end_utc": end and (datetime.fromtimestamp(end, timezone.utc) + timedelta()).isoformat(timespec="seconds"),
            "estimated_so_far_usd": cost(prices, hours_used(state, now), 0.0, disks(state))["total"],
            "estimated_if_run_to_the_end_usd": cost(prices, hours_used(state, now, until=end), disks=disks(state))["total"],
            "machines": {role: "ended" if item.get("ended_at") else "created" for role, item in state["instances"].items()}}


def close_enrollment():
    groups = load()["groups"]
    if load().get("rehearsal") == "kubernetes":
        raise SystemExit("Not for a cluster: its port 9444 only serves the images for ten minutes")
    rules = group_rules("control", groups)["in"]
    aws("ec2", "revoke-security-group-ingress", payload={"GroupId": groups["control"], "IpPermissions": rules})
    aws("ec2", "authorize-security-group-ingress", payload={"GroupId": groups["control"], "IpPermissions": [{**rule, "ToPort": rule["FromPort"]} for rule in rules]})
    print("Port 9444 closed")


def owned(state, items, identifier):
    """Only resources that carry this experiment's own tag value."""
    return [item[identifier] for item in items if {"Key": TAG, "Value": state["id"]} in item.get("Tags", [])]


def teardown():
    state = load()
    if not state["id"]:
        raise SystemExit("No experiment is recorded")
    mine = [f"Name=tag:{TAG},Values={state['id']}"]
    problems_ = []

    def step(name, action):
        try:
            action()
        except AwsError as error:
            if "NoSuchEntity" not in str(error) and "NotFound" not in str(error):
                problems_.append(f"{name}: {error}")
    listed = [i for r in aws("ec2", "describe-instances", "--filters", *mine)["Reservations"] for i in r["Instances"]]
    machines = owned(state, listed, "InstanceId")
    if machines:
        aws("ec2", "terminate-instances", "--instance-ids", *machines)
        asked = time.time()
        for item in state["instances"].values():
            item.setdefault("ended_at", asked)
        store(state)
        for _ in range(3):  # each wait gives up after ten minutes
            try:
                aws("ec2", "wait", "instance-terminated", "--instance-ids", *machines)
                break
            except (AwsError, subprocess.TimeoutExpired):
                continue
    for volume in owned(state, aws("ec2", "describe-volumes", "--filters", *mine)["Volumes"], "VolumeId"):
        step("volume", lambda: aws("ec2", "delete-volume", "--volume-id", volume))
    for card in owned(state, [{**c, "Tags": c.get("TagSet", [])} for c in aws("ec2", "describe-network-interfaces", "--filters", *mine)["NetworkInterfaces"]], "NetworkInterfaceId"):
        step("interface", lambda: aws("ec2", "delete-network-interface", "--network-interface-id", card))
    groups = [g for g in aws("ec2", "describe-security-groups", "--filters", *mine)["SecurityGroups"] if g["GroupId"] in owned(state, [g], "GroupId")]
    for group in groups:  # the two groups name each other, so the rules go first
        for side, rules in (("ingress", group["IpPermissions"]), ("egress", group["IpPermissionsEgress"])):
            if rules:
                step("rules", lambda: aws("ec2", f"revoke-security-group-{side}", payload={"GroupId": group["GroupId"], "IpPermissions": [
                    {k: v for k, v in rule.items() if v != []} for rule in rules]}))
    for group in groups:
        step("group", lambda: aws("ec2", "delete-security-group", "--group-id", group["GroupId"]))
    name = state["id"]  # created by this tool under this exact name
    step("profile", lambda: aws("iam", "remove-role-from-instance-profile", "--instance-profile-name", name, "--role-name", name))
    step("profile", lambda: aws("iam", "delete-instance-profile", "--instance-profile-name", name))
    step("policy", lambda: aws("iam", "detach-role-policy", "--role-name", name, "--policy-arn", POLICY))
    step("role", lambda: aws("iam", "delete-role", "--role-name", name))
    for schedule in aws("scheduler", "list-schedules", "--name-prefix", name)["Schedules"]:
        step("schedule", lambda: aws("scheduler", "delete-schedule", "--name", schedule["Name"]))
    step("end policy", lambda: aws("iam", "delete-role-policy", "--role-name", name + "-end", "--policy-name", "end"))
    step("end role", lambda: aws("iam", "delete-role", "--role-name", name + "-end"))
    remaining = leftovers()
    state["removed_at"] = time.time() if not any(remaining.values()) else None
    store(state)
    return {"passed": not problems_ and not any(remaining.values()), "problems": problems_, "remaining": remaining}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "status", "teardown", "audit", "close-enrollment", "verify"):
        commands.add_parser(name)
    for name in ("bundle", "create", "run", "push", "pull"):
        command = commands.add_parser(name)
        command.add_argument("role", choices=(*TYPES, "platform" if name == "bundle" else "worker"))
        if name == "create":
            command.add_argument("--approved", action="store_true", help="this session was approved to create billable machines")
            command.add_argument("--zone", help="another zone, if the first one has no capacity; traffic between zones costs $0.01 per GB each way")
            command.add_argument("--rehearsal", action="store_true", help="control plane alone: 2 hours, $1, small disk, no GPU")
            command.add_argument("--platform", action="store_true", help="the same limits, for installing the whole platform: docs/AWS_CPU_REHEARSAL.md")
            command.add_argument("--distributed", action="store_true", help="control and worker without a GPU: 3 hours, $1; docs/AWS_DISTRIBUTED_PLAN.md")
            command.add_argument("--kubernetes", action="store_true", help="the same two machines as one k3s cluster: 3 hours, $1; docs/AWS_KUBERNETES_PLAN.md")
        if name == "run":
            command.add_argument("--timeout", type=int, default=600)
            command.add_argument("script", help="shell text, or - to read it from standard input")
        if name == "pull":
            command.add_argument("remote")
            command.add_argument("local", type=Path)
    o = parser.parse_args(argv)
    if sys.platform == "darwin":  # a sleeping Mac stops watching while the machines go on
        subprocess.Popen(["/usr/bin/caffeinate", "-is", "-w", str(os.getpid())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if o.command == "create":
            if not o.approved:
                parser.error("creating a machine needs an approved session and --approved")
            return create(o.role, "kubernetes" if o.kubernetes else "distributed" if o.distributed else "platform" if o.platform else o.rehearsal, o.zone)
        if o.command == "run":
            code, out, error = run(o.role, sys.stdin.read() if o.script == "-" else o.script, timeout=o.timeout)
            print(out, end="")
            print(error, end="", file=sys.stderr)
            return code
        if o.command == "bundle":
            return bundle(o.role) and None
        if o.command in ("push", "pull"):
            return push(o.role) if o.command == "push" else pull(o.role, o.remote, o.local)
        if o.command == "close-enrollment":
            return close_enrollment()
        value = {"preflight": preflight, "status": status, "teardown": teardown, "verify": verify, "audit": leftovers}[o.command]()
        print(json.dumps(value, indent=1))
        return 1 if value.get("problems") or value.get("passed") is False else 0
    except AwsError as error:
        print(f"AWS: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

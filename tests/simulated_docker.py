"""SIMULATED container runtime for gpu_support.py: just the Docker commands the agent uses. Starts plain local processes."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

root, args = Path(sys.argv[1]), sys.argv[2:]
if args[:1] == ["--host"]:
    args = args[2:]
box = root / "containers"


def load(key):
    for path in box.glob("*.json"):
        value = json.loads(path.read_text())
        if key in (value["id"], value["name"]):
            return value
    print("Error: No such container: " + key, file=sys.stderr)
    sys.exit(1)


def save(value):
    temporary = box / (value["id"] + ".tmp")
    temporary.write_text(json.dumps(value))
    os.replace(temporary, box / (value["id"] + ".json"))


def inspect(value):
    a = value["args"]
    after = lambda name: a[a.index(name) + 1]
    flag = lambda name: next(x.split("=", 1)[1] for x in a if x.startswith(name + "="))
    mount = dict(part.split("=") for part in after("--mount").split(","))
    return {"Id": value["id"], "State": {"Status": value["status"], "ExitCode": value["code"]},
            "Config": {"Labels": dict(x.split("=", 1) for i, x in enumerate(a) if a[i - 1] == "--label"), "User": after("--user"),
                       "Env": [x for i, x in enumerate(a) if a[i - 1] == "--env"]},
            "Mounts": [{"Type": mount["type"], "Source": mount["src"], "Destination": mount["dst"]}],
            "HostConfig": {"DeviceRequests": [{"Driver": "", "Count": 0, "DeviceIDs": value["gpus"]}], "Devices": [],
                           "Privileged": False, "NetworkMode": flag("--network"), "ReadonlyRootfs": "--read-only" in a,
                           "CapDrop": [flag("--cap-drop")], "CapAdd": None, "SecurityOpt": [flag("--security-opt")],
                           "PidMode": "", "IpcMode": "private", "Memory": int(flag("--memory")),
                           "NanoCpus": int(float(flag("--cpus")) * 1e9), "PidsLimit": int(flag("--pids-limit"))}}


if args[0] == "context":
    print("unix:///simulated/docker.sock")
elif args[0] == "info":
    print(json.dumps({"nvidia": {}, "runc": {}}) if "Runtimes" in args[-1] else json.dumps(
        {"ID": "simulated-daemon", "NCPU": 8, "MemTotal": 16 * 1024**3, "Architecture": "x86_64", "OSType": "linux",
         "MemoryLimit": True, "SwapLimit": True, "CPUCfsQuota": True, "CgroupVersion": "2"}))
elif args[:2] == ["image", "inspect"]:
    print(json.dumps([{"Id": args[2], "Os": "linux", "Architecture": "amd64", "Config": {
        "Labels": {"org.tensorramp.runtime": "cuda-worker-v1", "org.tensorramp.cuda": "12.8"}, "User": "65532:65532",
        "Cmd": ["python", "-m", "tensorramp_ml.cuda_worker"], "Env": ["PATH=/usr/bin"]}}]))
elif args[0] == "create":
    gpus = [args[args.index("--gpus") + 1].split(",")[0].split("=")[1]]
    value = {"id": uuid4().hex * 2, "name": args[args.index("--name") + 1], "args": args, "image": next(a for a in args if a.startswith("sha256:")), "gpus": gpus, "status": "created",
             "code": 0, "pid": None, "computes_on": gpus}
    save(value)
    print(value["id"])
elif args[0] == "ps":
    label = args[-1].split("=", 1)[1]
    print("\n".join(v["id"] for v in (json.loads(p.read_text()) for p in box.glob("*.json"))
                    if v["status"] == "running" and label in v["args"]))
elif args[:2] == ["container", "inspect"]:
    print(json.dumps([inspect(load(args[2]))]))
elif args[0] == "start":
    value = load(args[-1])
    staging = inspect(value)["Mounts"][0]["Source"]
    here = Path(__file__).resolve().parent
    command = [str(here / "simulated_cuda_workload.py")]
    if value["args"][-1] != value["image"]:  # the validation probe: answer with what the test prepared, then wait for the end
        command = ["-c", f"print(open({str(root / 'probe.json')!r}).read(), flush=True); import sys; sys.stdin.read()"]
    errors = (root.parent / f"workload-{value['id'][:8]}.err").open("x")  # beside the other logs of the test
    process = subprocess.Popen([sys.executable, *command], cwd=staging, start_new_session=True, stderr=errors, env={
        "PATH": f"{root}/bin:/usr/bin:/bin", "HOME": staging, "TMPDIR": staging, "SIMULATED_VISIBLE_GPU": value["gpus"][0],
        "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{here.parent}/backend:{here.parent}/ml"})
    group = root / "proc" / str(process.pid)
    group.mkdir()
    (group / "cgroup").write_text(f"0::/system.slice/docker-{value['id']}.scope\n")
    save({**value, "status": "running", "pid": process.pid})
    code = process.wait()
    (group / "cgroup").unlink()
    group.rmdir()
    if (box / (value["id"] + ".json")).exists():
        save({**value, "status": "exited", "pid": process.pid, "code": code})
    sys.exit(code)
elif args[:2] == ["container", "rm"]:
    value = load(args[-1])
    if value["status"] == "running":
        try:
            os.killpg(value["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
        for _ in range(100):
            if not (root / "proc" / str(value["pid"])).exists():
                break
            time.sleep(0.05)
    (box / (value["id"] + ".json")).unlink()
else:
    sys.exit("unsupported simulated docker command")

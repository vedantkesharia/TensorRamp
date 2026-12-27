"""Stages of the manual Kaggle vLLM experiment, run one at a time from the reviewed notebook.

Each stage writes into its own new folder. A finished stage is verified and skipped when repeated; an unfinished one is
never reused or overwritten: `--retry` first moves it to `attempts/`. JSON results are files, never parsed from output.
"""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

from . import inference_archive as archive
from . import inference_matrix as matrix
from .artifacts import write_json
from .inference_adapter import verify_adapter
from .inference_analysis import CLIENT_CORES, log_facts
from .inference_archive import ADAPTER_SHA256, BASE_ONLY, CELLS, STAGES, Session, StageRecord, load_stage
from .inference_benchmark import Endpoint, run_benchmark
from .inference_spec import Provenance, validate_report
from .llm_spec import QWEN, QWEN_REVISION

ADAPTER_PACKAGE = "vllm-lora-adapter-v4-step8.bin"
LOCK = "configs/vllm-0.23.0-cp313-linux-x86_64.txt"
EXPORT_RESERVE = 900        # seconds always kept for stopping, exporting, downloading and manual shutdown
PILOT_LIMIT = 200           # 120 s run limit plus one 60 s request timeout and writing
CELL_LIMIT = matrix.RUN_SECONDS[matrix.VERSION] + 80
LIMITS = {"inputs": 60, "hardware": 60, "install": 1500, "runtime": 420, "model": 900, "overhead": 240,
          "serve-lora": 900, "adapter-check": 420, "pilot": PILOT_LIMIT, "pilot-adapter": PILOT_LIMIT, "freeze": 30, "stop-lora": 120, "serve-base": 900,
          "stop-base": 120, **{name: CELL_LIMIT for name in (*CELLS, *BASE_ONLY)}}
OVERHEAD_REQUESTS = 160
CPU_STAGES = ("inputs", "install", "runtime", "overhead")
GROUPS = {"cells": CELLS, "base-only": BASE_ONLY}
NEEDS = {"install": ("inputs",), "runtime": ("install",), "overhead": ("inputs",), "model": ("runtime",),
         "serve-lora": ("inputs", "hardware", "runtime", "model"), "adapter-check": ("serve-lora",),
         "pilot": ("adapter-check",), "pilot-adapter": ("pilot",), "freeze": ("pilot", "pilot-adapter"), "stop-lora": ("serve-lora",),
         "serve-base": ("stop-lora",), "stop-base": ("serve-base",),
         **{name: ("freeze",) for name in CELLS}, **{name: ("serve-base", "freeze") for name in BASE_ONLY}}
SERVER_ENVIRONMENT = {
    "VLLM_USE_FLASHINFER_SAMPLER": "0",     # it would compile kernels during startup; greedy decoding never needs it
    "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1",
    "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "CUDA_DEVICE_ORDER": "PCI_BUS_ID"}


@dataclass
class Context:
    work: Path              # evidence, below /kaggle/working
    runtime: Path           # environment, model and caches: large and not exported
    source: Path
    input_root: Path = Path("/kaggle/input")
    smi: str = "nvidia-smi"
    server: tuple = ()      # replaces the vLLM command in tests
    port: int = 8000

    @property
    def python(self):
        return self.runtime / "venv/bin/python"

    def session(self):
        return Session.model_validate_json((self.work / "session.json").read_bytes())

    def remaining(self):
        session = self.session()
        started = datetime.fromisoformat(session.started_utc)
        return session.session_minutes * 60 - (datetime.now(timezone.utc) - started).total_seconds()

    def environment(self, **extra):
        """The caller's environment without credentials."""
        secret = re.compile(r"^(AWS_|KAGGLE_|HF_TOKEN|HUGGING|GOOGLE_)|TOKEN|SECRET|PASSWORD|API_KEY|CREDENTIAL", re.I)
        return {**{key: value for key, value in os.environ.items() if not secret.search(key)}, **extra}

    def evidence(self, stage, name):
        return json.loads((self.work / "stages" / stage / name).read_bytes())


def utc():
    return datetime.now(timezone.utc).isoformat()


def tail(path, lines=15):
    return "\n".join(path.read_text(errors="replace").splitlines()[-lines:]) if path.is_file() else ""


def kill_group(process):
    for number, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 10)):
        try:
            os.killpg(process.pid, number)
            process.wait(wait)
            return
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            continue


def child(arguments, log, *, timeout, env):
    """Run a bounded command with all its output in a log file; the result, if any, is a separate file."""
    with log.open("ab") as stream:
        process = subprocess.Popen([str(item) for item in arguments], stdin=subprocess.DEVNULL, stdout=stream,
                                   stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            code = process.wait(timeout)
        except BaseException:
            kill_group(process)
            raise
    if code:
        raise RuntimeError(f"Command failed with exit code {code}; see {log}\n{tail(log)}")


def child_main(context, name, output, log, *, timeout, **env):
    child([context.python, "-m", "tensorramp_ml.inference_kaggle", name, "--output", output], log, timeout=timeout,
          env=context.environment(PYTHONPATH=os.environ.get("PYTHONPATH", ""), PYTHONDONTWRITEBYTECODE="1",
                                  HF_HOME=str(context.runtime / "hf"), HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
                                  HF_HUB_DISABLE_TELEMETRY="1", **env))


# Setup stages

def inputs(context, root, record):
    session = context.session()
    package = archive.find_package(context.input_root, ADAPTER_PACKAGE, session.adapter_package_sha256)
    folder = context.runtime / "adapter"
    if not folder.exists():
        archive.safe_extract(package, folder, max_files=3, max_bytes=8 * 1024 * 1024)
    files = verify_adapter(folder)
    if files != ADAPTER_SHA256:
        raise ValueError("This is not the validated v4 step-8 adapter")
    write_json(root / "adapter.json", {"files": files, "package_sha256": session.adapter_package_sha256})


def hardware(context, root, record):
    text = subprocess.run([context.smi, "--query-gpu=index,uuid,name,memory.total,memory.free,driver_version",
                           "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30, check=True).stdout
    (root / "nvidia-smi.csv").write_text(text)
    gpus = archive.parse_inventory(text)
    write_json(root / "hardware.json", {
        "assigned": gpus, "selected": archive.select_gpu(gpus), "cpu_count": os.cpu_count(),
        "platform": platform.platform(), "libc": list(platform.libc_ver()),
        "memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")})


def host_problems(version, libc, versions, free_bytes):
    """Compatibility of the Kaggle image itself, checked before anything is downloaded."""
    name, _, number = " ".join(libc).partition(" ")
    checks = {
        f"python_{'.'.join(map(str, version[:3]))}_is_not_3.13": tuple(version[:2]) != (3, 13),
        f"needs_glibc_2.34_found_{name}_{number}": name != "glibc" or tuple(map(int, number.split(".")[:2])) < (2, 34),
        "needs_12_gib_free_disk": free_bytes < 12 * 1024**3,
        **{f"preinstalled_{package}_{versions.get(package)}_is_not_{expected}":
           (versions.get(package) or "").split("+")[0] != expected
           for package, expected in archive.SYSTEM_VERSIONS.items()}}
    return [name for name, bad in checks.items() if bad]


def installed_versions(names):
    found = {}
    for name in names:
        try:
            found[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            found[name] = None
    return found


def install(context, root, record):
    """An environment that adds the pinned wheels on top of the untouched preinstalled Torch and CUDA packages."""
    before = installed_versions(archive.SYSTEM_VERSIONS)
    context.runtime.mkdir(parents=True, exist_ok=True)
    problems = host_problems(sys.version_info, platform.libc_ver(), before, shutil.disk_usage(context.runtime).free)
    write_json(root / "host.json", {"python": platform.python_version(), "libc": list(platform.libc_ver()),
                                    "preinstalled": before, "problems": problems})
    if problems:
        raise RuntimeError(f"Unsupported Kaggle image: {', '.join(problems)}")
    environment = context.runtime / "venv"
    if environment.exists():
        shutil.rmtree(environment)      # ours, left by an unfinished install; packages are never mixed
    log, lock = root / "install.log", context.source / LOCK
    # Without pip: Debian-style images lack ensurepip. The preinstalled pip then installs into the new environment.
    child([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", environment], log, timeout=120,
          env=context.environment())
    child([sys.executable, "-m", "pip", "--python", context.python, "--disable-pip-version-check", "install", "--no-deps",
           "--ignore-installed", "--require-hashes", "--only-binary=:all:", "--no-cache-dir", "--no-input",
           "--progress-bar", "off", "-r", lock], log, timeout=LIMITS["install"] - 150, env=context.environment())
    if installed_versions(archive.SYSTEM_VERSIONS) != before:
        raise RuntimeError("The preinstalled packages changed")


def runtime(context, root, record):
    gpu = None
    if context.session().mode == "gpu":
        gpu = context.evidence("hardware", "hardware.json")["selected"]
    child_main(context, "probe", root / "probe.json", root / "probe.log", timeout=LIMITS["runtime"] - 20,
               **({} if gpu is None else {"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": str(gpu["index"])}),
               TENSORRAMP_PROBE_GPU="0" if gpu is None else "1")
    problems = archive.runtime_problems(json.loads((root / "probe.json").read_bytes()), gpu)
    if problems:
        raise RuntimeError(f"Unsupported runtime: {', '.join(problems)}")


def model(context, root, record):
    child_main(context, "fetch-model", root / "model.json", root / "download.log", timeout=LIMITS["model"] - 20)
    value = json.loads((root / "model.json").read_bytes())
    problems = archive.model_problems(value["files"])
    if problems:
        raise RuntimeError(f"Model files differ from the pinned revision: {', '.join(problems)}")
    low, high = matrix.PROMPT_TOKENS
    if not all(low <= length <= high for length in value["prompt_tokens"]):
        raise RuntimeError(f"Prompts have {min(value['prompt_tokens'])}-{max(value['prompt_tokens'])} tokens, expected {low}-{high}")


def overhead(context, root, record):
    try:
        child([sys.executable, context.source / "scripts/inference_overhead.py", "--output", root / "overhead.json",
               "--requests", OVERHEAD_REQUESTS, "--concurrency", *matrix.CONCURRENCY], root / "overhead.log", timeout=LIMITS["overhead"] - 20,
              env=context.environment(PYTHONPATH=os.environ.get("PYTHONPATH", "")))
    except RuntimeError:
        if not (root / "overhead.json").is_file():
            raise
        # The fake stream is faster than a T4 may be, so each real cell is judged by its own client CPU use.
        record.warnings.append("client_overhead_check_failed")


# Server control

def process_start(pid):
    """Identity of a live process, so a reused process id is never signalled. None if it is gone or a zombie."""
    if Path("/proc/self/stat").exists():
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            return None
        return None if fields[0] in "ZX" else fields[19]
    text = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout
    return None if not text.strip() or text.strip()[0] == "Z" else text.split(None, 1)[1].strip()


def port_open(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def server_state(context, server_id):
    return json.loads((context.work / "servers" / server_id / "state.json").read_bytes())


def running_servers(context):
    folder = context.work / "servers"
    states = [json.loads(path.read_bytes()) for path in sorted(folder.glob("*/state.json"))] if folder.is_dir() else []
    return [state for state in states if process_start(state["pid"]) == state["start"]]


def healthy(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def start_sampler(context, folder, name, *arguments):
    output, log = folder / f"{name}.jsonl", folder / f"{name}-sampler.log"
    with log.open("wb") as stream:
        process = subprocess.Popen(
            [sys.executable, "-m", "tensorramp_ml.inference_gpu_sampler", "--output", str(output), *map(str, arguments)],
            stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True,
            env=context.environment())
    deadline = time.monotonic() + 15
    while "sampling" not in log.read_text():
        if process.poll() is not None or time.monotonic() > deadline:
            kill_group(process)
            raise RuntimeError(f"{name} sampler did not start\n{tail(log)}")
        time.sleep(.05)
    return {"pid": process.pid, "start": process_start(process.pid)}


def last_memory(folder):
    samples = [json.loads(line) for line in (folder / "gpu.jsonl").read_text().splitlines()]
    return next((row["used_mib"] for row in reversed(samples) if "used_mib" in row), None)


def serve(context, root, record, server):
    if running_servers(context) or port_open(context.port):
        raise RuntimeError(f"A server is already running or port {context.port} is in use; stop it first")
    count = len(list((context.work / "servers").glob(f"{server}-*"))) + 1 if (context.work / "servers").is_dir() else 1
    server_id = record.server_id = f"{server}-{count}"
    folder = context.work / "servers" / server_id
    folder.mkdir(parents=True)
    hardware = context.evidence("hardware", "hardware.json")
    arguments = matrix.server_arguments(context.runtime / "adapter" if server == "lora" else None, port=context.port)
    provenance = archive.make_provenance(context.session().model_dump(), hardware, context.evidence("runtime", "probe.json"),
                                         arguments)
    # vLLM 0.23.0 converts this value with int(), so it must be an index; the runtime stage matched it to the GPU UUID.
    environment = {**SERVER_ENVIRONMENT, "CUDA_VISIBLE_DEVICES": str(hardware["selected"]["index"]),
                   "HF_HOME": str(context.runtime / "hf"), "VLLM_CACHE_ROOT": str(context.runtime / f"cache-{server_id}")}
    state = {"server_id": server_id, "port": context.port, "samplers": [], "pid": 0, "start": None}

    def save():
        (folder / "state.json").write_text(json.dumps(state))

    try:
        state["samplers"].append(start_sampler(context, folder, "gpu", "--gpu-uuid", hardware["selected"]["uuid"],
                                               "--command", context.smi))
        save()
        command = context.server or (str(context.python), "-m", "vllm.entrypoints.cli.main", "serve")
        inherited = context.environment(**environment)
        inherited.pop("PYTHONPATH", None)
        log, launched_utc, launched = folder / "server.log", utc(), time.monotonic()
        with log.open("wb") as stream:
            process = subprocess.Popen([*command, *arguments], stdin=subprocess.DEVNULL, stdout=stream,
                                       stderr=subprocess.STDOUT, env=inherited, start_new_session=True)
        state.update(pid=process.pid, start=process_start(process.pid))
        save()
        while not healthy(context.port):
            if process.poll() is not None:
                raise RuntimeError(f"Server exited with code {process.returncode} while starting\n{tail(log, 30)}")
            if time.monotonic() - launched > LIMITS[f"serve-{server}"] - 60:
                raise TimeoutError(f"Server was not ready in time\n{tail(log, 30)}")
            time.sleep(.25)
        ready = time.monotonic() - launched
        Endpoint(f"http://127.0.0.1:{context.port}", provenance).preflight(QWEN)
        state["samplers"].append(start_sampler(context, folder, "metrics", "--metrics-port", context.port))
        save()
        time.sleep(1.5)     # one GPU sample after startup
        write_json(root / "provenance.json", provenance.model_dump(mode="json"))
        write_json(root / "startup.json", {
            "server_id": server_id, "arguments": arguments, "environment": {
                key: value for key, value in environment.items()}, "launched_utc": launched_utc,
            "seconds_to_ready": ready, "idle_used_mib": hardware["selected"]["total_mib"] - hardware["selected"]["free_mib"],
            "ready_used_mib": last_memory(folder), **log_facts(log.read_text(errors="replace"))})
    except BaseException:
        save()
        stop_server(context, server_id)
        raise


def stop_server(context, server_id, *, grace=60):
    """Stop only the recorded processes, and record how it went."""
    folder, state = context.work / "servers" / server_id, server_state(context, server_id)
    started, forced = time.monotonic(), False
    was_running = state["pid"] > 0 and process_start(state["pid"]) == state["start"]
    if was_running:
        os.killpg(state["pid"], signal.SIGTERM)
        while process_start(state["pid"]) == state["start"]:
            if time.monotonic() - started > grace:
                forced = True
                break
            time.sleep(.1)
        # Engine processes share the group; whatever is left must not keep the GPU.
        try:
            os.killpg(state["pid"], signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    seconds = time.monotonic() - started
    if was_running:
        time.sleep(2)       # let the sampler see the memory being released
    for sampler in state["samplers"]:
        if process_start(sampler["pid"]) == sampler["start"]:
            os.kill(sampler["pid"], signal.SIGTERM)
            deadline = time.monotonic() + 10
            while process_start(sampler["pid"]) == sampler["start"] and time.monotonic() < deadline:
                time.sleep(.05)
    result = {"server_id": server_id, "stopped_utc": utc(), "was_running": was_running, "forced": forced, "seconds": seconds,
              "port_closed": not port_open(state["port"]),
              "used_mib_after": last_memory(folder) if (folder / "gpu.jsonl").is_file() else None}
    (folder / "shutdown.json").write_text(json.dumps(result))
    return result


def stop(context, root, record, server):
    record.server_id = load_stage(context.work, f"serve-{server}").server_id
    result = stop_server(context, record.server_id)
    write_json(root / "shutdown.json", result)
    if not result["was_running"]:
        record.warnings.append("server_had_already_stopped")
    if result["forced"]:
        record.warnings.append("server_had_to_be_killed")
    if not result["port_closed"]:
        raise RuntimeError("The server port is still open")


# Measurement stages

def benchmark(context, record, server, workload):
    serving = load_stage(context.work, f"serve-{server}")
    record.server_id = serving.server_id
    state = server_state(context, serving.server_id)
    if process_start(state["pid"]) != state["start"]:
        raise RuntimeError(f"The server is no longer running\n{tail(context.work / 'servers' / serving.server_id / 'server.log', 30)}")
    provenance = Provenance.model_validate(context.evidence(f"serve-{server}", "provenance.json"))
    return run_benchmark(workload, f"http://127.0.0.1:{state['port']}", provenance=provenance)


def measure(context, root, record, server, workload):
    report = benchmark(context, record, server, workload)
    write_json(root / "report.json", report.model_dump(mode="json"))
    validate_report((root / "report.json").read_bytes())
    record.problems = matrix.cell_problems(report)
    if report.client_cpu.mean_cores > CLIENT_CORES:
        record.warnings.append("client_cpu_high")
    summary = report.summary
    print(f"  {workload.workload_id}: {summary.succeeded}/{summary.planned} ok, TTFT p50 {summary.ttft_ms.p50.value} ms, "
          f"output {summary.output_token_throughput_per_second.value} tokens/s, client {report.client_cpu.mean_cores:.2f} cores"
          + (f", PROBLEMS: {record.problems}" if record.problems else ""), flush=True)


def adapter_check(context, root, record):
    reports = [benchmark(context, record, "lora", matrix.check_workload(name)) for name in (QWEN, matrix.ADAPTER_NAME, QWEN)]
    result = matrix.compare_outputs(*reports)
    write_json(root / "check.json", {"result": result, "reports": [report.model_dump(mode="json") for report in reports]})
    if not result["adapter_applied"]:
        raise RuntimeError(f"No evidence that the adapter changes outputs: {result}")


def freeze(context, root, record):
    data = (context.work / "stages/pilot/report.json").read_bytes()
    plan = matrix.freeze_plan(data)
    adapter = validate_report((context.work / "stages/pilot-adapter/report.json").read_bytes())
    problems = matrix.cell_problems(adapter)
    if problems:
        raise ValueError(f"Adapter pilot is not usable: {', '.join(problems)}")
    cells = matrix.cell_seconds(validate_report(data), adapter)
    seconds = matrix.REPEATS * sum(cells.values()) + 3 * len(CELLS)
    write_json(root / "estimate.json", {"cell_seconds": cells, "cell_limit_seconds": matrix.RUN_SECONDS[plan.version],
                                        "matrix_seconds": seconds, "remaining_seconds": context.remaining()})
    slow = matrix.slow_cells(cells, plan.version)
    if slow:
        raise TimeoutError(f"These cells would come too close to their {matrix.RUN_SECONDS[plan.version]} s limit: "
                           f"{', '.join(f'{name} {cells[name]:.0f} s' for name in slow)}; export the partial evidence")
    print(f"  SLO {plan.slo.model_dump()}; the 18 cells need about {seconds / 60:.0f} minutes", flush=True)
    if context.remaining() < seconds + EXPORT_RESERVE:
        raise TimeoutError("The matrix does not fit into the remaining session; export the partial evidence")
    write_json(root / "plan.json", plan.model_dump(mode="json"))


def action(context, name):
    simple = {"inputs": inputs, "hardware": hardware, "install": install, "runtime": runtime, "model": model,
              "overhead": overhead, "adapter-check": adapter_check, "freeze": freeze}
    if name in simple:
        return simple[name]
    if name.startswith("serve-"):
        return lambda *args: serve(*args, name[6:])
    if name.startswith("stop-"):
        return lambda *args: stop(*args, name[5:])
    if name == "pilot":
        return lambda *args: measure(*args, "lora", matrix.pilot_workload())
    if name == "pilot-adapter":
        return lambda *args: measure(*args, "lora", matrix.adapter_pilot_workload())
    plan = matrix.load_plan((context.work / "stages/freeze/plan.json").read_bytes())
    if name in CELLS:
        return lambda *args: measure(*args, "lora", matrix.planned_workload(plan, CELLS.index(name)))
    return lambda *args: measure(*args, "base", matrix.cell_workload(
        "base", matrix.CONCURRENCY[BASE_ONLY.index(name)], 1, plan.slo))


def run_stage(context, name, *, retry=False):
    session = context.session()
    if session.version != matrix.VERSION:
        raise ValueError(f"This code runs experiment {matrix.VERSION}; {session.version} evidence can only be validated")
    if session.mode == "cpu" and name not in CPU_STAGES:
        raise PermissionError(f"Stage {name} needs a GPU session; this is a CPU-only setup check")
    root = context.work / "stages" / name
    done = load_stage(context.work, name)
    if done is not None:
        print(f"{name}: already complete, files verified", flush=True)
        return done
    needs = NEEDS.get(name, ()) + (("hardware",) if name in ("install", "runtime") and session.mode == "gpu" else ())
    unmet = [need for need in needs if load_stage(context.work, need) is None]
    if unmet:
        raise RuntimeError(f"{name} needs these completed stages first: {', '.join(unmet)}")
    if context.remaining() < LIMITS[name] + EXPORT_RESERVE:
        raise TimeoutError(f"Not enough session time left for {name}; export the evidence and stop the session")
    if root.exists():
        if not retry:
            raise FileExistsError(f"{name} did not finish earlier. Its evidence is kept in {root}; "
                                  "review it, then repeat with RETRY to archive it and start this stage again")
        attempts = context.work / "attempts"
        attempts.mkdir(exist_ok=True)
        root.rename(attempts / f"{name}-{len(list(attempts.glob(name + '-*'))) + 1}")
    root.mkdir(parents=True)
    record, started = StageRecord(name=name, status="running", started_utc=utc()), time.monotonic()

    def save():
        temporary = root / "stage.json.tmp"
        temporary.write_text(record.model_dump_json())
        os.replace(temporary, root / "stage.json")

    save()
    print(f"{name}: started, {context.remaining() / 60:.0f} session minutes left", flush=True)
    try:
        action(context, name)(context, root, record)
        record.status, record.files = "complete", archive.stage_files(root)
    except BaseException as error:
        record.status, record.error = "failed", f"{type(error).__name__}: {error}"[:2000]
        raise
    finally:
        record.ended_utc, record.seconds = utc(), time.monotonic() - started
        save()
    print(f"{name}: complete in {record.seconds:.0f} s" + (f", warnings: {record.warnings}" if record.warnings else ""), flush=True)
    return record


def finish(context, output_folder):
    """Stop anything still running, then export whatever evidence exists."""
    for state in running_servers(context):
        name = "stop-" + state["server_id"].rsplit("-", 1)[0]
        if load_stage(context.work, name.replace("stop", "serve")) is not None and not (context.work / "stages" / name).exists():
            try:
                run_stage(context, name)
                continue
            except TimeoutError:
                pass
        stop_server(context, state["server_id"])
    path, evaluation = archive.export_archive(context.work, output_folder)
    print(json.dumps({"archive": str(path), "sha256": archive.sha256(path), "bytes": path.stat().st_size,
                      "status": evaluation["status"], "matrix_complete": evaluation["matrix_complete"],
                      "missing_stages": evaluation["missing_stages"], "problems": evaluation["problems"],
                      "session_minutes_left": round(context.remaining() / 60)}, indent=1), flush=True)
    return path, evaluation


# Commands that run inside the new environment and write one JSON file

def requirement_problems(root, version=importlib.metadata.version, requires=importlib.metadata.requires, environment=None):
    """Unmet requirements anywhere below `root`. What the preinstalled Torch itself needs is tested by running it."""
    from packaging.requirements import Requirement
    problems, seen, queue = set(), set(), [(root, frozenset())]
    while queue:
        name, extras = queue.pop()
        if (name.lower(), extras) in seen:
            continue
        seen.add((name.lower(), extras))
        for line in requires(name) or ():
            need = Requirement(line)
            if need.marker and not any(need.marker.evaluate({**(environment or {}), "extra": extra}) for extra in extras or {""}):
                continue
            try:
                found = version(need.name)
            except importlib.metadata.PackageNotFoundError:
                problems.add(f"{need.name} is missing (needed by {name})")
                continue
            if not need.specifier.contains(found, prereleases=True):
                problems.add(f"{need.name} {found} does not satisfy {need.specifier} (needed by {name})")
            if need.name not in archive.SYSTEM_VERSIONS:
                queue.append((need.name, frozenset(need.extras)))
    return sorted(problems)


def probe(output):
    import torch
    import vllm
    result = {
        "python": platform.python_version(), "torch_cuda": torch.version.cuda, "torch_file": torch.__file__,
        "torch_inside_environment": Path(torch.__file__).is_relative_to(sys.prefix), "vllm_file": vllm.__file__,
        "versions": installed_versions(("vllm", *archive.SYSTEM_VERSIONS, "transformers", "tokenizers", "numpy", "safetensors",
                                        "huggingface-hub", "fastapi", "pydantic")),
        "requirement_problems": requirement_problems("vllm"), "gpu": None}
    if os.environ.get("TENSORRAMP_PROBE_GPU") == "1":
        properties = torch.cuda.get_device_properties(0)
        value = torch.randn(64, 64, device="cuda", dtype=torch.float16)
        product = value @ value
        from vllm.platforms import current_platform
        result["gpu"] = {
            "count": torch.cuda.device_count(), "name": properties.name, "uuid": "GPU-" + str(properties.uuid).replace("GPU-", ""),
            "capability": list(torch.cuda.get_device_capability(0)),
            "fp16_kernel": bool(torch.isfinite(product).all()) and product.dtype == torch.float16,
            "vllm_device": current_platform.get_device_name(0)}
    write_json(output, result)


def fetch_model(output):
    """Download the pinned files, hash them, and count prompt tokens with the pinned tokenizer."""
    from huggingface_hub import snapshot_download
    from transformers import AutoTokenizer
    names = [*archive.MODEL_BLOBS, "model.safetensors"]
    folder = Path(snapshot_download(QWEN, revision=QWEN_REVISION, allow_patterns=names, token=False))
    files = {}
    for name in names:
        if name == "model.safetensors":
            files[name] = {"sha256": archive.sha256(folder / name)}
        else:
            data = (folder / name).read_bytes()
            files[name] = {"git_blob_sha1": hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()}
    tokenizer = AutoTokenizer.from_pretrained(folder)
    workload = matrix.make_workload("lengths", QWEN, concurrency=1, measured=200, warmup=matrix.WARMUP)
    lengths = [len(tokenizer(tokenizer.apply_chat_template(workload.messages(prompt), tokenize=False, add_generation_prompt=True),
                             add_special_tokens=False)["input_ids"]) for prompt in workload.prompts]
    write_json(output, {"model": QWEN, "revision": QWEN_REVISION, "files": files, "prompt_tokens": lengths})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run", "export", "probe", "fetch-model"])
    parser.add_argument("stages", nargs="*", metavar="stage", help="stage names, or the groups cells and base-only")
    parser.add_argument("--work", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--retry", action="append", default=[], metavar="STAGE")
    args = parser.parse_args()
    if args.command in ("probe", "fetch-model"):
        return {"probe": probe, "fetch-model": fetch_model}[args.command](args.output)
    context = Context(args.work, args.runtime, args.source)
    if args.command == "export":
        return finish(context, args.output)
    names = [name for item in args.stages for name in GROUPS.get(item, (item,))]
    unknown = sorted({*names, *args.retry} - set(STAGES))
    if unknown:
        parser.error(f"unknown stages: {', '.join(unknown)}")
    for name in names:
        run_stage(context, name, retry=name in args.retry)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as error:
        print(f"STOPPED: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        raise SystemExit(1)

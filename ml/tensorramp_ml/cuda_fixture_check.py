"""Manual check on a Kaggle T4: the managed worker's own small FP16 LoRA job, run without TensorRamp around it.

Each run starts `python -m tensorramp_ml.cuda_worker`, the command of the worker image, with the packages of that image, and talks to it
as the agent does. Nothing here trains. This proves the workload on real CUDA hardware. It proves NOTHING about scheduling, container
isolation, recovery by a remote worker or giving a GPU back: there is no control plane, no agent and no container.

Stages, in order: device, install, reference, repeat, interrupted, resumed, observe; then export. The orchestrating part uses the
standard library only, because it runs under Kaggle's own Python. `probe` runs inside the installed environment.
"""
import argparse
import csv
import hashlib
import json
import os
import platform
import queue
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "v1"
JOB, LOCK = "configs/cuda-validation-job.json", "docker/cuda-worker/requirements.lock"
STAGES = ("device", "install", "reference", "repeat", "interrupted", "resumed", "observe")
KILL_AT = 6
# The worker image has Python 3.12, Kaggle has 3.13. The published standalone build, not the image's own interpreter.
PYTHON_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
              "cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz")
PYTHON_SHA256, PYTHON_BYTES = "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad", 31010528
FREE_BYTES = 20 * 1024**3
INSTALL_SECONDS, RUN_SECONDS, STARTUP_SECONDS, SILENCE_SECONDS = 900, 240, 180, 60
EXPORT_SECONDS = 180  # always kept for the export
HEARTBEAT_SECONDS = 0.5  # as the agent


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=1, sort_keys=True, allow_nan=False) + "\n")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Context:
    def __init__(self, work, runtime, source, worker=("-m", "tensorramp_ml.cuda_worker"), probe=("-m", "tensorramp_ml.cuda_fixture_check", "probe")):
        self.work, self.runtime, self.source = Path(work).resolve(), Path(runtime).resolve(), Path(source).resolve()
        self.python, self.worker, self.probe = self.runtime / "venv/bin/python", worker, probe

    def stage(self, name):
        return self.work / "stages" / name

    def read(self, stage, name):
        return json.loads((self.stage(stage) / name).read_text())

    def complete(self, name):
        path = self.stage(name) / "stage.json"
        return path.is_file() and json.loads(path.read_text())["status"] == "complete"

    def seconds_left(self):
        session = json.loads((self.work / "session.json").read_text())
        end = datetime.fromisoformat(session["started_utc"]) + timedelta(minutes=session["session_minutes"])
        return (end - datetime.now(timezone.utc)).total_seconds() - EXPORT_SECONDS

    def environment(self, home):
        """Built from nothing, like the environment of the container, plus what Kaggle needs to find the driver."""
        gpu = self.read("device", "device.json")["selected"]
        libraries = [name for name in os.environ.get("LD_LIBRARY_PATH", "").split(":") if name and (Path(name) / "libcuda.so.1").exists()]
        return {"PATH": f"{self.runtime / 'bin'}:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home), "LANG": "C.UTF-8",
                **({"LD_LIBRARY_PATH": ":".join(libraries)} if libraries else {}),
                "PYTHONPATH": f"{self.source / 'backend'}:{self.source / 'ml'}", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
                "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1", "CUDA_VISIBLE_DEVICES": gpu["uuid"],
                "TENSORRAMP_EXECUTION_ENVIRONMENT": "kaggle"}


def device(context, root):
    """Every assigned GPU, the one T4 that is used, and whether the worker's own parser understands this driver."""
    smi = shutil.which("nvidia-smi")
    if smi is None:
        raise RuntimeError("No NVIDIA GPU here. In Kaggle choose the accelerator GPU T4 x2")
    ask = lambda *arguments: subprocess.run([smi, *arguments], capture_output=True, text=True, timeout=30, check=True).stdout
    names = ("index", "uuid", "name", "memory.total", "memory.used", "driver_version", "compute_cap")
    rows = csv.reader(ask("--query-gpu=" + ",".join(names), "--format=csv,noheader,nounits").strip().splitlines(), skipinitialspace=True)
    assigned = [dict(zip(names, row)) for row in rows]
    usable = [row for row in assigned if row["name"] == "Tesla T4"]
    if not usable:
        raise RuntimeError("No Tesla T4 assigned. In Kaggle choose the accelerator GPU T4 x2")
    xml = ask("-q", "-x")
    (root / "nvidia-smi.xml").write_text(xml)
    from tensorramp.nvidia import GpuProblem, parse
    try:
        parsed = parse(xml, ask("--query-gpu=uuid,compute_cap", "--format=csv,noheader"))
        parser = {"understood": set(parsed["devices"]) == {row["uuid"] for row in assigned}, "snapshot": parsed}
    except GpuProblem as problem:
        parser = {"understood": False, "problem": problem.reason}
    write_json(root / "device.json", {
        "assigned": assigned, "selected": usable[0], "agent_parser": parser, "cpu_count": os.cpu_count(), "machine": platform.machine(),
        "libc": list(platform.libc_ver()), "kaggle_python": platform.python_version(),
        "memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")})
    # Kaggle gives two T4s, and the worker rightly refuses a machine that shows it two. A container would show one; so does this.
    folder = context.runtime / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "nvidia-smi").write_text(f"#!/bin/sh\nexec '{smi}' -i '{usable[0]['uuid']}' \"$@\"\n")
    (folder / "nvidia-smi").chmod(0o755)


def call(arguments, log, *, timeout, env):
    with log.open("a") as stream:
        stream.write("$ " + " ".join(map(str, arguments)) + "\n")
        stream.flush()
        done = subprocess.run(list(map(str, arguments)), stdout=stream, stderr=subprocess.STDOUT, timeout=timeout, env=env)
    if done.returncode:
        print("\n".join(log.read_text().splitlines()[-15:]))
        raise RuntimeError(f"Command failed with exit code {done.returncode}; see {log.name}")


def install(context, root):
    """Python 3.12 and exactly the packages of the worker image. Kaggle's own packages are neither used nor changed."""
    libc, number = platform.libc_ver()
    free = shutil.disk_usage(context.runtime).free
    problems = [name for name, bad in {
        "needs_x86_64_linux": (platform.system(), platform.machine()) != ("Linux", "x86_64"),
        "needs_glibc_2.28": libc != "glibc" or tuple(map(int, number.split(".")[:2])) < (2, 28),
        "needs_20_gib_free_disk": free < FREE_BYTES}.items() if bad]
    write_json(root / "host.json", {"libc": [libc, number], "free_bytes": free, "problems": problems})
    if problems:
        raise RuntimeError("Unsupported machine: " + ", ".join(problems))
    log, temporary = root / "install.log", context.runtime / "tmp"
    for path in (context.runtime / "python", context.runtime / "venv", temporary):
        if path.exists():
            shutil.rmtree(path)  # ours, left by an unfinished install
    temporary.mkdir()
    archive = temporary / "python.tar.gz"
    with urllib.request.urlopen(PYTHON_URL, timeout=60) as source, archive.open("wb") as target:
        shutil.copyfileobj(source, target)
    if archive.stat().st_size != PYTHON_BYTES or sha256(archive) != PYTHON_SHA256:
        raise RuntimeError("The downloaded Python is not the reviewed one")
    with tarfile.open(archive) as source:
        source.extractall(context.runtime, filter="data")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(temporary), "TMPDIR": str(temporary), "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1"}
    call([context.runtime / "python/bin/python3.12", "-m", "venv", context.runtime / "venv"], log, timeout=120, env=env)
    pip = [context.python, "-m", "pip", "--disable-pip-version-check"]
    began = time.monotonic()  # the same command as in docker/cuda-worker/Dockerfile
    call([*pip, "install", "--no-cache-dir", "--no-input", "--progress-bar", "off", "--only-binary=:all:", "--no-deps", "--require-hashes",
          "--index-url=https://pypi.org/simple", "-r", context.source / LOCK], log, timeout=INSTALL_SECONDS, env=env)
    seconds = time.monotonic() - began
    call([*pip, "check"], log, timeout=120, env=env)
    listed = subprocess.run([*map(str, pip), "list", "--format=json"], capture_output=True, text=True, check=True, timeout=60, env=env).stdout
    write_json(root / "packages.json", {"packages": {row["name"]: row["version"] for row in json.loads(listed)}, "install_seconds": seconds})
    shutil.rmtree(temporary)


def end(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def watch_memory(context, stop, found):
    """Memory of the whole device, which includes what PyTorch does not count."""
    while not stop.is_set():
        done = subprocess.run([str(context.runtime / "bin/nvidia-smi"), "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=30)
        if done.returncode == 0 and done.stdout.strip().isdigit():
            found.append(int(done.stdout) * 1024**2)
        stop.wait(0.5)


def train(context, root, *, resume=None, kill_at=None):
    """One managed worker process, driven like an agent drives it. With `kill_at` it is killed right after that checkpoint."""
    manifest = json.loads((context.source / JOB).read_text())
    folder = context.runtime / ("run-" + root.name)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir()
    if resume is not None:
        shutil.copytree(resume, folder / "resume")
    gpu = {"uuid": context.read("device", "device.json")["selected"]["uuid"], "vram_bytes": manifest["resources"]["min_vram_bytes"]}
    request = {"manifest": manifest, "resume": resume is not None, "heartbeat_seconds": HEARTBEAT_SECONDS, "runtime_name": "nvidia-container", "gpu": gpu}
    messages, memory, stop, silence, first, completed, killed = queue.Queue(), [], threading.Event(), 0.0, None, False, False
    limit = min(RUN_SECONDS, context.seconds_left())
    if limit < 60:
        raise RuntimeError("Too little time left in this session")
    with (root / "worker.stderr").open("w") as stderr, (root / "messages.jsonl").open("w") as log:
        began = last = time.monotonic()
        process = subprocess.Popen([str(context.python), *context.worker], cwd=folder, env=context.environment(folder), text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, start_new_session=True)
        threading.Thread(target=pump, args=(process.stdout, messages), daemon=True).start()
        watcher = threading.Thread(target=watch_memory, args=(context, stop, memory), daemon=True)
        watcher.start()
        try:
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            while True:
                now = time.monotonic()
                allowed = min(began + limit, last + (STARTUP_SECONDS if first is None else SILENCE_SECONDS)) - now
                try:
                    line = messages.get(timeout=max(0.01, allowed))
                except queue.Empty:
                    raise RuntimeError("The worker was silent or ran too long") from None
                now = time.monotonic()
                if line is None:
                    break
                message = json.loads(line)
                first, silence = (now - began, 0.0) if first is None else (first, max(silence, now - last))
                last = now
                log.write(json.dumps({"at": round(now - began, 4), **message}) + "\n")
                log.flush()
                if message["type"] == "checkpoint":
                    print(f"  checkpoint {message['step']}")
                    if message["step"] == kill_at:
                        end(process)
                        killed = True
                        break
                    process.stdin.write('{"type":"continue"}\n')
                    process.stdin.flush()
                completed = completed or message["type"] == "completed"
            if not killed:
                process.wait(timeout=30)
        finally:
            stop.set()
            end(process)
            process.wait(timeout=30)
            watcher.join(timeout=35)
            seconds = time.monotonic() - began
            if (folder / "llm-output").is_dir():
                shutil.copytree(folder / "llm-output", root / "llm-output")
    write_json(root / "run.json", {
        "exit_code": process.returncode, "completed": completed, "killed_after_checkpoint": kill_at if killed else None, "seconds": seconds,
        "first_message_seconds": first, "largest_silence_seconds": silence, "peak_device_bytes": max(memory, default=None),
        "device_samples": len(memory), "request": {key: value for key, value in request.items() if key != "manifest"}})
    if killed != (kill_at is not None) or (not killed and (process.returncode or not completed)):
        print("\n".join((root / "worker.stderr").read_text().splitlines()[-15:]))
        raise RuntimeError("The worker did not end as planned")


def pump(stream, messages):
    for line in stream:
        messages.put(line)
    messages.put(None)


def observe(context, root):
    """The same training once more in one process that looks at gradients and frozen weights, and reads the saved states."""
    folder = context.runtime / "observe"
    folder.mkdir(exist_ok=True)
    output = folder / "observation.json"
    output.unlink(missing_ok=True)
    states = [f"{name}={context.stage(name) / 'llm-output/checkpoints' / f'step-{step:06d}'}"
              for name, step in (("reference", 12), ("repeat", 12), ("interrupted", KILL_AT), ("resumed", 12))]
    call([context.python, *context.probe, "--job", context.source / JOB, "--output", output, "--gpu",
          context.read("device", "device.json")["selected"]["uuid"], *(part for state in states for part in ("--state", state))],
         root / "observe.log", timeout=max(60, min(RUN_SECONDS, context.seconds_left())), env=context.environment(folder))
    shutil.copyfile(output, root / "observation.json")


def probe(job, output, uuid, states):
    """Runs in the installed environment. Uses the workload's own fixture, trainer and update function; it only looks."""
    import torch
    from tensorramp.domain import Manifest
    from .cuda_worker import check_device
    from .llm_contract import validate_llm_manifest
    from .llm_fixture import create_fixture
    from .llm_training import LLMTrainer
    manifest = Manifest.model_validate(json.loads(Path(job).read_text()))
    config, _ = validate_llm_manifest(manifest)
    report = check_device(manifest, {"uuid": uuid, "vram_bytes": manifest.resources.min_vram_bytes})
    tokenizer, _, prepared, factory = create_fixture(config)
    trainer = LLMTrainer(factory(), tokenizer, prepared, manifest)
    names = {id(value): name for name, value in trainer.model.named_parameters()}
    digest = lambda value: hashlib.sha256(value.detach().cpu().contiguous().numpy().tobytes()).hexdigest()
    frozen = lambda: {names[id(value)]: digest(value) for value in trainer.frozen}
    adapters = lambda: {name: digest(value) for name, value in sorted(trainer.adapter_state().items())}
    seen = {"largest": 0.0, "nonfinite": 0, "tensors": 0}

    def look(gradient):
        seen["tensors"] += 1
        value = gradient.detach().float()
        seen["nonfinite"] += int(not bool(torch.isfinite(value).all()))
        seen["largest"] = max(seen["largest"], float(value.abs().max()))

    def forward(_module, _inputs, output):
        for value in output if isinstance(output, (tuple, list)) else [output]:
            if isinstance(value, torch.Tensor) and value.dtype == torch.float16 and value.requires_grad:
                value.register_hook(look)
    for module in trainer.model.modules():
        module.register_forward_hook(forward)
    before, steps = frozen(), []
    while trainer.step < config.steps:
        seen.update(largest=0.0, nonfinite=0, tensors=0)
        old = adapters()
        metric = trainer.train_step()
        gradients = [value.grad for value in trainer.trainable]  # unscaled by the optimizer step, kept until the next one
        new = adapters()
        steps.append({"step": trainer.step, "loss": metric["loss"], "scale": trainer.scaler.get_scale(),
                      "gradients": len(gradients), "finite_gradients": sum(g is not None and bool(torch.isfinite(g).all()) for g in gradients),
                      "gradient_norm": float(torch.stack([g.float().norm() for g in gradients]).norm()),
                      "fp16_gradient_tensors": seen["tensors"], "fp16_nonfinite": seen["nonfinite"], "fp16_largest": seen["largest"],
                      "changed_adapter_tensors": sum(old[name] != new[name] for name in old), "adapter_tensors": len(old)})
    saved = {}
    for name, path in (item.split("=", 1) for item in states):
        state = torch.load(Path(path) / "state.pt", map_location="cpu", weights_only=True)
        optimizer = list(state["optimizer"]["state"].values())
        saved[name] = {"file_sha256": sha256(Path(path) / "state.pt"), "step": state["step"], "cursor": state["cursor"], "scaler": state["scaler"],
                       "optimizer_steps": [int(item["step"]) for item in optimizer], "cuda_rng_sha256": [digest(item) for item in state["rng"]["cuda"]],
                       "moments_finite": all(bool(torch.isfinite(item[key]).all()) for item in optimizer for key in ("exp_avg", "exp_avg_sq"))}
    write_json(Path(output), {
        "environment": {key: report[key] for key in ("python", "torch", "cuda", "cudnn", "driver", "gpu", "execution_environment", "visible_gpu_count",
                                                     "selected_gpu_uuid", "libraries")},
        "trainable_dtypes": sorted({str(value.dtype) for value in trainer.trainable}), "frozen_dtypes": sorted({str(value.dtype) for value in trainer.frozen}),
        "frozen_before": before, "frozen_after": frozen(), "steps": steps, "final_adapter": adapters(), "saved_states": saved})


ACTIONS = {
    "device": device, "install": install, "observe": observe, "reference": train, "repeat": train,
    "interrupted": lambda context, root: train(context, root, kill_at=KILL_AT),
    "resumed": lambda context, root: train(context, root, resume=context.stage("interrupted") / f"llm-output/checkpoints/step-{KILL_AT:06d}")}


def files_of(root):
    return {path.relative_to(root).as_posix(): sha256(path) for path in sorted(root.rglob("*")) if path.is_file()}


def run_stage(context, name):
    """A finished stage is kept; an unfinished one is set aside, never overwritten, and done again."""
    if context.complete(name):
        print(f"{name}: already done")
        return
    missing = [other for other in STAGES[:STAGES.index(name)] if not context.complete(other)]
    if missing:
        raise RuntimeError(f"Run {missing[0]} first")
    if context.seconds_left() <= 0:
        raise RuntimeError("The time of this session is over. Go to the export cell")
    root = context.stage(name)
    if root.exists():
        count = len(list(root.parent.glob(name + ".failed-*")))
        if count >= 2:
            raise RuntimeError(f"{name} failed {count + 1} times. Go to the export cell")
        root.rename(root.with_name(f"{name}.failed-{count + 1}"))
    root.mkdir(parents=True)
    record, began = {"name": name, "started_utc": utc(), "status": "failed", "error": None}, time.monotonic()
    print(f"{name}: started")
    try:
        ACTIONS[name](context, root)
        record["status"] = "complete"
    except BaseException as error:
        record["error"] = f"{type(error).__name__}: {error}"[:500]
        raise
    finally:
        record.update(seconds=time.monotonic() - began, ended_utc=utc(), files=files_of(root))
        write_json(root / "stage.json", record)
        print(f"{name}: {record['status']} after {record['seconds']:.0f} s")


def export(context, output):
    """One archive with everything recorded, complete or not. Judging it is the job of the offline validator."""
    done = [name for name in STAGES if context.complete(name)]
    label = "complete" if len(done) == len(STAGES) else "partial"
    path = Path(output) / f"tensorramp-cuda-fixture-check-{VERSION}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{label}.zip"
    files = {name: value for name, value in files_of(context.work).items() if name != "EVIDENCE_MANIFEST.json"}
    write_json(context.work / "EVIDENCE_MANIFEST.json", {"version": VERSION, "exported_utc": utc(), "stages_complete": done, "files": files})
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as target:
        for name in ("EVIDENCE_MANIFEST.json", *files):
            target.write(context.work / name, name)
    print(f"{label}: {', '.join(done) or 'no stage'} finished\n{path.name}  {path.stat().st_size} bytes\nSHA-256 {sha256(path)}")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "export"):
        command = commands.add_parser(name)
        for option in ("--work", "--runtime", "--source"):
            command.add_argument(option, type=Path, required=True)
        command.add_argument("stages", nargs="+", choices=STAGES) if name == "run" else command.add_argument("--output", type=Path, required=True)
    look = commands.add_parser("probe")
    for option in ("--job", "--output", "--gpu"):
        look.add_argument(option, required=True)
    look.add_argument("--state", action="append", default=[])
    options = parser.parse_args(argv)
    if options.command == "probe":
        return probe(options.job, options.output, options.gpu, options.state)
    context = Context(options.work, options.runtime, options.source)
    if options.command == "export":
        export(context, options.output)
        return
    try:
        for name in options.stages:
            run_stage(context, name)
    except Exception as error:
        raise SystemExit(f"{type(error).__name__}: {error}")


if __name__ == "__main__":
    sys.exit(main())

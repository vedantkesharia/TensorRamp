"""Build the source package, adapter package and disabled-by-default notebook of the manual vLLM experiment.

Builds are byte-for-byte reproducible. Existing files are only replaced with --replace; --check compares without writing.
The adapter package contains private weights: it stays in ignored artifacts/ and belongs in a private Dataset only.
"""
import argparse
import hashlib
import inspect
import io
import json
from pathlib import Path
import zipfile

from tensorramp_ml import inference_archive as archive
from tensorramp_ml.inference_adapter import MANIFEST, verify_adapter
from tensorramp_ml.inference_kaggle import ADAPTER_PACKAGE, LOCK
from tensorramp_ml.inference_matrix import RUN_SECONDS, VERSION
from tensorramp_ml.inference_spec import ADAPTER_FILES

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PACKAGE = "vllm-benchmark-source-v2.bin"
NOTEBOOK = "vllm_lora_benchmark_kaggle_v2.ipynb"
ADAPTER = ROOT / ".local/adapters/tensorramp-lora-v4"
SESSION_MINUTES = 90
SOURCES = ("backend/tensorramp/__init__.py", "backend/tensorramp/domain.py", "backend/tensorramp/resource_contracts.py",
           LOCK, "scripts/inference_overhead.py", *(f"ml/tensorramp_ml/{name}.py" for name in (
               "__init__", "spec", "artifacts", "llm_spec", "llm_data", "llm_eval", "llm_artifacts", "inference_spec",
               "inference_benchmark", "inference_fake_server", "inference_matrix", "inference_adapter",
               "inference_gpu_sampler", "inference_analysis", "inference_archive", "inference_kaggle")))


def pack(files):
    """A ZIP whose bytes depend only on names and content: stored, fixed time, sorted."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as target:
        for name in sorted(files):
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            entry.external_attr, entry.create_system = 0o100644 << 16, 3
            target.writestr(entry, files[name])
    return stream.getvalue()


def source_package():
    files = {}
    for name in SOURCES:
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Not a regular source file: {name}")
        files[name] = path.read_bytes()
    records = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return pack({**files, "SOURCE_MANIFEST.json": json.dumps({"schema_version": 1, "files": records}, sort_keys=True).encode()})


def adapter_package(folder=ADAPTER):
    if verify_adapter(folder) != archive.ADAPTER_SHA256:
        raise ValueError("Not the validated v4 step-8 adapter")
    return pack({name: (folder / name).read_bytes() for name in (*ADAPTER_FILES, MANIFEST)})


def markdown(text):
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip().splitlines(keepends=True)}


def code(text):
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
            "source": text.strip().splitlines(keepends=True)}


def setup_cell(source_sha256, adapter_sha256):
    helpers = "\n\n".join(inspect.getsource(item) for item in (
        archive.find_package, archive.safe_extract, archive.verify_source))
    return f'''
MODE = "off"                 # "cpu": free setup check without a GPU. "gpu": the approved experiment.
APPROVE_DOWNLOADS = False    # True allows the pinned wheels (~1.4 GiB) and, in "gpu" mode, the pinned model (~1 GiB).
SESSION_STARTED_UTC = ""     # When this Kaggle session started, for example "2026-12-27T18:05:00+00:00".
SESSION_MINUTES = {SESSION_MINUTES}
RETRY = []                   # Name an unfinished stage here to archive its evidence and run it again.

SOURCE_SHA256 = "{source_sha256}"
ADAPTER_PACKAGE_SHA256 = "{adapter_sha256}"

from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import hashlib, json, os, shutil, stat, subprocess, sys, zipfile

if MODE not in ("cpu", "gpu") or APPROVE_DOWNLOADS is not True:
    raise PermissionError("This notebook is disabled. Review the runbook, then set MODE and APPROVE_DOWNLOADS.")
started = datetime.fromisoformat(SESSION_STARTED_UTC.replace("Z", "+00:00"))
if started.tzinfo is None:
    raise ValueError("SESSION_STARTED_UTC needs a UTC offset")
elapsed = (datetime.now(timezone.utc) - started).total_seconds()
if not -5 <= elapsed < SESSION_MINUTES * 60:
    raise ValueError("SESSION_STARTED_UTC is in the future, or the session cap has already passed")

{helpers}

INPUT = Path("/kaggle/input")
SOURCE_BIN = find_package(INPUT, "{SOURCE_PACKAGE}", SOURCE_SHA256)
find_package(INPUT, "{ADAPTER_PACKAGE}", ADAPTER_PACKAGE_SHA256)    # both are checked before any folder is created
print("Verified packages in", SOURCE_BIN.parent)

NAME = "tensorramp-vllm-{VERSION}" + ("-cpu-check" if MODE == "cpu" else "")
WORK, RUNTIME, SOURCE = Path("/kaggle/working") / NAME, Path("/kaggle/tmp") / NAME, Path("/kaggle/tmp") / (NAME + "-source")
SESSION = {{"schema_version": "1", "version": "{VERSION}", "mode": MODE, "started_utc": started.isoformat(), "session_minutes": SESSION_MINUTES,
           "source_package_sha256": SOURCE_SHA256, "adapter_package_sha256": ADAPTER_PACKAGE_SHA256}}
if not SOURCE.exists():
    safe_extract(SOURCE_BIN, SOURCE, max_files=60, max_bytes=4 * 1024 * 1024)
verify_source(SOURCE)
if WORK.exists():
    if json.loads((WORK / "session.json").read_text()) != SESSION:
        raise FileExistsError(f"{{WORK}} belongs to a different session. Download it if needed and start a fresh Kaggle session.")
    print("Continuing this session; finished stages will be verified and skipped")
else:
    WORK.mkdir(parents=True)
    shutil.copyfile(SOURCE / "SOURCE_MANIFEST.json", WORK / "SOURCE_MANIFEST.json")
    (WORK / "session.json").write_text(json.dumps(SESSION))

ENV = {{**os.environ, "PYTHONPATH": f"{{SOURCE / 'backend'}}:{{SOURCE / 'ml'}}", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}}

def command(name, *arguments):
    result = subprocess.run([sys.executable, "-m", "tensorramp_ml.inference_kaggle", name, *arguments, "--work", str(WORK),
                             "--runtime", str(RUNTIME), "--source", str(SOURCE)], env=ENV)
    if result.returncode:
        raise SystemExit("Stopped. Read the message above. The evidence is kept; the export cell still works.")

def run(*stages, gpu=True):
    if gpu and MODE != "gpu":
        print("Skipped: this stage needs the GPU session")
        return
    command("run", *stages, *(part for name in RETRY for part in ("--retry", name)))
'''


def notebook(source_sha256, adapter_sha256):
    def step(title, text, source):
        return [markdown(f"## {title}\n\n{text}"), code(source)]
    cells = [
        markdown(f"""
# TensorRamp: Qwen2.5-0.5B-Instruct with and without our LoRA adapter on vLLM {archive.VLLM}

**Manual experiment, disabled by default. Not a TensorRamp-managed run.** Nothing is installed, downloaded or started until you set `MODE` and `APPROVE_DOWNLOADS` in the first cell.

It measures serving performance (latency, throughput, SLO attainment, memory), not model quality. One selected Tesla T4 is used; on T4 x2 the second GPU stays idle but is still allocated to the session.

Run the cells one at a time, top to bottom. Each stage keeps its evidence in its own folder; running a finished cell again only verifies it. If any cell stops, go to the export cell: it saves partial evidence too.

Attach one **private** Dataset with the two files `{SOURCE_PACKAGE}` and `{ADAPTER_PACKAGE}`. Never make it public: the second file contains adapter weights.
"""),
        code(setup_cell(source_sha256, adapter_sha256)),
        *step("1. Adapter and GPU", "Verifies the v4 step-8 adapter, records every assigned GPU and selects one T4.",
              'run("inputs", gpu=False)\nrun("hardware")'),
        *step("2. Pinned vLLM environment", "Checks Python, glibc, disk and the preinstalled Torch first. The preinstalled packages are not modified. "
              "About 3–10 minutes; progress goes to `stages/install/install.log`.", 'run("install", gpu=False)'),
        *step("3. Compatibility", "Checks versions, requirements, CUDA, the one visible GPU, compute capability 7.5 and an FP16 kernel.",
              'run("runtime", gpu=False)'),
        *step("4. Client overhead", "Measures the benchmark client against a scripted local server. **The CPU-only setup check ends here:** "
              "stop that session and start a GPU session for the rest.", 'run("overhead", gpu=False)'),
        *step("5. Pinned model", "Downloads the pinned revision, compares every file with its published hash and counts prompt tokens.",
              'run("model")'),
        *step("6. Server with the adapter, and proof that it is active", "One LoRA-enabled server answers both base and adapter requests. "
              "The check compares greedy outputs of base, adapter and base again.", 'run("serve-lora")\nrun("adapter-check")'),
        *step("7. Pilot and frozen SLOs", "The base pilot sets the SLOs by a fixed rule (twice its p95). A second pilot sends the same load to the adapter, "
              "only to predict cell times. `freeze` stops if a cell would come close to its time limit or the matrix would not fit "
              "into the session.", 'run("pilot")\nrun("pilot-adapter")\nrun("freeze")'),
        *step("8. The 18 cells", "Two targets, concurrency 1, 4 and 16, three repetitions, in a frozen shuffled order. "
              f"About 26 minutes at the speed seen in the first run; each cell may take up to {RUN_SECONDS[VERSION] // 60} minutes. "
              "If interrupted, run it again: finished cells are skipped.", 'run("cells")'),
        *step("9. Stop the first server", "Records shutdown time and released memory.", 'run("stop-lora")'),
        *step("10. Reference server without LoRA support", "Shows what enabling LoRA itself costs in memory and base-model speed. "
              "One repetition per concurrency level, reported separately from the matrix.",
              'run("serve-base")\nrun("base-only")\nrun("stop-base")'),
        *step("11. Export", "Stops any server that is still running, rechecks all evidence and writes one archive. It works after a failure too and then "
              "labels the archive `partial`.", '''
command("export", "--output", "/kaggle/working")
from IPython.display import FileLink, display
for path in sorted(Path("/kaggle/working").glob("tensorramp-vllm-benchmark-*.zip")):
    display(FileLink(os.path.relpath(path)))
'''),
        markdown("""
## 12. Download, then shut down by hand

1. Download the ZIP and compare its SHA-256 with the value printed above.
2. In Kaggle, choose **Run → Stop session** (or the power icon) and check that no session is listed as active. The notebook cannot stop the session, and an idle GPU session keeps using quota.
3. Do not publish this notebook with its outputs, the Dataset or the archive.
"""),
    ]
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python", "version": "3.13"}}, "nbformat": 4, "nbformat_minor": 4}


def build():
    source, adapter = source_package(), adapter_package()
    value = notebook(hashlib.sha256(source).hexdigest(), hashlib.sha256(adapter).hexdigest())
    return {ROOT / "artifacts" / SOURCE_PACKAGE: source, ROOT / "artifacts" / ADAPTER_PACKAGE: adapter,
            ROOT / "notebooks" / NOTEBOOK: (json.dumps(value, indent=1, ensure_ascii=False) + "\n").encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    files = build()
    different = [path for path, data in files.items() if not path.is_file() or path.read_bytes() != data]
    existing = [str(path.relative_to(ROOT)) for path in different if path.exists()]
    if args.check and different:
        raise SystemExit(f"Out of date: {', '.join(str(path.relative_to(ROOT)) for path in different)}")
    if existing and not args.replace:
        raise SystemExit(f"Already exists with other content: {', '.join(existing)}; use --replace")
    for path in different:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(files[path])
    for path, data in files.items():
        print(hashlib.sha256(data).hexdigest(), len(data), path.relative_to(ROOT))


if __name__ == "__main__":
    main()

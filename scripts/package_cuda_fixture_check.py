"""Build the source package and the disabled notebook of the manual FP16 check of the CUDA worker's job (docs/KAGGLE_CUDA_FIXTURE_CHECK.md).

The package holds the sources of the worker image, its package lock, its validation job, and the check. Builds are byte-for-byte
reproducible. Existing files are only replaced with --replace; --check compares without writing.
"""
import argparse
import hashlib
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml"), str(ROOT / "scripts")]
from build_cuda_worker import SOURCES as IMAGE_SOURCES  # noqa: E402
from package_vllm_benchmark import code, markdown, pack  # noqa: E402
from tensorramp_ml import inference_archive as archive  # noqa: E402
from tensorramp_ml.cuda_fixture_check import JOB, KILL_AT, LOCK, VERSION  # noqa: E402

PACKAGE = f"cuda-fixture-check-source-{VERSION}.bin"
NOTEBOOK = f"cuda_fixture_check_kaggle_{VERSION}.ipynb"
SESSION_MINUTES = 30
SOURCES = (*IMAGE_SOURCES, JOB, LOCK, "backend/tensorramp/nvidia.py", "ml/tensorramp_ml/cuda_fixture_check.py")


def source_package():
    files = {}
    for name in SOURCES:
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Not a regular source file: {name}")
        files[name] = path.read_bytes()
    records = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return pack({**files, "SOURCE_MANIFEST.json": json.dumps({"schema_version": 1, "files": records}, sort_keys=True).encode()})


def setup_cell(source_sha256):
    helpers = "\n\n".join(inspect.getsource(item) for item in (archive.find_package, archive.safe_extract, archive.verify_source))
    return f'''
RUN_CHECK = False            # True starts the approved check.
APPROVE_DOWNLOADS = False    # True allows Python 3.12 (31 MB) and the 69 pinned packages (4.0 GB).
SESSION_STARTED_UTC = ""     # When this Kaggle session started, for example "2026-12-28T18:05:00+00:00".
SESSION_MINUTES = {SESSION_MINUTES}

SOURCE_SHA256 = "{source_sha256}"

from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import hashlib, json, os, shutil, stat, subprocess, sys, zipfile

if RUN_CHECK is not True or APPROVE_DOWNLOADS is not True:
    raise PermissionError("This notebook is disabled. Read the guide, then set RUN_CHECK and APPROVE_DOWNLOADS.")
started = datetime.fromisoformat(SESSION_STARTED_UTC.replace("Z", "+00:00"))
if started.tzinfo is None:
    raise ValueError("SESSION_STARTED_UTC needs a UTC offset")
if not -5 <= (datetime.now(timezone.utc) - started).total_seconds() < SESSION_MINUTES * 60:
    raise ValueError("SESSION_STARTED_UTC is in the future, or the time limit has already passed")

{helpers}

PACKAGE = find_package(Path("/kaggle/input"), "{PACKAGE}", SOURCE_SHA256)
NAME = "tensorramp-cuda-fixture-check-{VERSION}"
WORK, RUNTIME, SOURCE = Path("/kaggle/working") / NAME, Path("/kaggle/tmp") / NAME, Path("/kaggle/tmp") / (NAME + "-source")
SESSION = {{"version": "{VERSION}", "started_utc": started.isoformat(), "session_minutes": SESSION_MINUTES, "source_package_sha256": SOURCE_SHA256}}
if not SOURCE.exists():
    safe_extract(PACKAGE, SOURCE, max_files=60, max_bytes=4 * 1024 * 1024)
verify_source(SOURCE)
RUNTIME.mkdir(parents=True, exist_ok=True)
if WORK.exists():
    if json.loads((WORK / "session.json").read_text()) != SESSION:
        raise FileExistsError(f"{{WORK}} belongs to a different session. Download it if needed and start a fresh Kaggle session.")
    print("Continuing this session; finished stages are kept")
else:
    WORK.mkdir(parents=True)
    shutil.copyfile(SOURCE / "SOURCE_MANIFEST.json", WORK / "SOURCE_MANIFEST.json")
    (WORK / "session.json").write_text(json.dumps(SESSION))

def command(name, *arguments):
    env = {{**os.environ, "PYTHONPATH": f"{{SOURCE / 'backend'}}:{{SOURCE / 'ml'}}", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}}
    result = subprocess.run([sys.executable, "-m", "tensorramp_ml.cuda_fixture_check", name, *arguments, "--work", str(WORK),
                             "--runtime", str(RUNTIME), "--source", str(SOURCE)], env=env)
    if result.returncode:
        raise SystemExit("Stopped. Read the message above. Everything recorded is kept; the export cell still works.")
print("Verified", PACKAGE.name)
'''


def notebook(source_sha256):
    def step(title, text, source):
        return [markdown(f"## {title}\n\n{text}"), code(source)]
    cells = [
        markdown(f"""
# TensorRamp: the CUDA worker's small FP16 job on a real Tesla T4

**Manual check, disabled by default. Not a TensorRamp-managed run.** It shows that the training program of the CUDA worker works on real CUDA hardware. It shows **nothing** about GPU scheduling, container isolation, recovery by a remote worker or giving a GPU back: there is no control plane, no agent and no container here.

The model is tiny, random and generated on the spot. No model, dataset or adapter is downloaded or uploaded, and the losses say nothing about quality.

Attach one **private** Dataset with the single file `{PACKAGE}`. Accelerator **GPU T4 x2**, internet **on**. Only one of the two GPUs is made visible to the training.

Run the cells one at a time, top to bottom. If one stops, go to the export cell.
"""),
        code(setup_cell(source_sha256)),
        *step("1. GPU", "Lists the assigned GPUs and selects one T4. Takes seconds and downloads nothing.", 'command("run", "device")'),
        *step("2. Packages of the worker image", "Python 3.12 and the 69 packages with their recorded hashes, in a folder of their own. Kaggle's packages are not changed. "
              "Expected: about 6 minutes, at most 15.", 'command("run", "install")'),
        *step("3. Train", f"Twelve steps without interruption, the same again, then a run that is killed after checkpoint {KILL_AT}, and its continuation. "
              "Expected: about 3 minutes.", 'command("run", "reference", "repeat", "interrupted", "resumed")'),
        *step("4. Look inside", "The same training once more, recording gradients, frozen weights and saved states. Expected: under a minute.", 'command("run", "observe")'),
        *step("5. Export", "Writes one archive, also after a failure.", '''
command("export", "--output", "/kaggle/working")
from IPython.display import FileLink, display
for path in sorted(Path("/kaggle/working").glob("tensorramp-cuda-fixture-check-*.zip")):
    display(FileLink(os.path.relpath(path)))
'''),
        markdown("""
## 6. Download, then shut down by hand

1. Download the ZIP and compare its SHA-256 with the value printed above.
2. Choose **Run → Stop session** and check that no session is active. The notebook cannot do this, and an idle GPU session keeps using quota.
3. Keep the notebook, the Dataset and the archive private.
"""),
    ]
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python", "version": "3.13"}}, "nbformat": 4, "nbformat_minor": 4}


def build():
    source = source_package()
    value = notebook(hashlib.sha256(source).hexdigest())
    return {ROOT / "artifacts" / PACKAGE: source, ROOT / "notebooks" / NOTEBOOK: (json.dumps(value, indent=1, ensure_ascii=False) + "\n").encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--replace", action="store_true")
    options = parser.parse_args()
    files = build()
    different = [path for path, data in files.items() if not path.is_file() or path.read_bytes() != data]
    if options.check and different:
        raise SystemExit("Out of date: " + ", ".join(path.name for path in different))
    if any(path.exists() for path in different) and not options.replace:
        raise SystemExit("Already exists with other content; use --replace")
    for path in different:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(files[path])
    for path, data in files.items():
        print(hashlib.sha256(data).hexdigest(), len(data), path.relative_to(ROOT))


if __name__ == "__main__":
    main()

"""Build a separate source-only package and approval-gated Kaggle notebook."""
import hashlib
import json
import os
import runpy
import shutil
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "artifacts/qlora-comparison-source-v4.zip"
UPLOAD_PACKAGE = ROOT / "artifacts/qlora-comparison-source-v4.bin"
NOTEBOOK = ROOT / "notebooks/qlora_comparison_kaggle_v4.ipynb"
PREFIX = "tensorramp-qlora-source"
SOURCE_ARCHIVE_NAMES = (UPLOAD_PACKAGE.name, PACKAGE.name)

sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
from tensorramp_ml.llm_runtime import QLORA_BACKEND_VERSION


GPU_INVENTORY_HELPERS = '''
def parse_assigned_t4s(output):
    rows = [line.strip() for line in output.splitlines() if line.strip()]
    if len(rows) not in (1, 2):
        raise RuntimeError("Expected one or two assigned Tesla T4 GPUs")
    assigned = []
    for line in rows:
        parts = [value.strip() for value in line.split(",")]
        if len(parts) != 6:
            raise RuntimeError("Could not verify the assigned GPU inventory")
        try:
            index = int(parts[0])
        except ValueError as error:
            raise RuntimeError("Invalid assigned GPU index") from error
        gpu = {
            "index": index,
            "uuid": parts[1],
            "name": parts[2],
            "memory_total": parts[3],
            "memory_free": parts[4],
            "driver": parts[5],
        }
        if (index < 0 or not gpu["uuid"].startswith("GPU-")
                or gpu["name"] != "Tesla T4"
                or not gpu["driver"]):
            raise RuntimeError("Only identified Tesla T4 devices are permitted")
        assigned.append(gpu)
    if (len({gpu["index"] for gpu in assigned}) != len(assigned)
            or len({gpu["uuid"] for gpu in assigned}) != len(assigned)):
        raise RuntimeError("Assigned GPU identities must be unique")
    return assigned

def memory_mib(value):
    parts = value.split()
    if len(parts) != 2 or parts[1] != "MiB":
        raise RuntimeError("Could not parse assigned GPU memory")
    try:
        return int(parts[0].replace(",", ""))
    except ValueError as error:
        raise RuntimeError("Could not parse assigned GPU memory") from error

def choose_selected_t4(assigned):
    return next((gpu for gpu in assigned if memory_mib(gpu["memory_free"]) >= 8192), None)
'''

FINALIZER_SOURCE = r'''
import hashlib, json, os, sys, tempfile, time, zipfile
from pathlib import Path
from tensorramp_ml.cuda_comparison import _validate_hardware_session, export_comparison, validate_comparison
from tensorramp_ml.llm_artifacts import validate_llm_bundle

WORK, WORKING = Path(sys.argv[1]), Path(sys.argv[2])
DEADLINE, QLORA_BACKEND_VERSION = float(sys.argv[3]), sys.argv[4]
OUTPUTS = WORKING / "qlora-comparison-result.zip"
PARTIAL_OUTPUT = WORK / ".qlora-comparison-result.zip.partial"

def check_reserve():
    if DEADLINE - time.monotonic() < 490:
        raise TimeoutError("Stop; preserve eight minutes for private download and manual shutdown")

check_reserve()
if OUTPUTS.exists() or OUTPUTS.is_symlink() or PARTIAL_OUTPUT.exists() or PARTIAL_OUTPUT.is_symlink():
    raise FileExistsError("Output exists; preserve it and stop")

reports = {}
for method in ("lora", "qlora"):
    check_reserve()
    root = WORK / method
    reports[method] = validate_comparison(root, require_cuda=(method == "lora"), max_session_minutes=120)
    manifest, _ = validate_llm_bundle(root / "smoke")
    if manifest.training_method != method:
        raise ValueError("Stage manifest does not match its adaptation method")
    if method == "qlora":
        for stage in ("smoke", "uninterrupted", "interrupted", "resumed"):
            check_reserve()
            _, result = validate_llm_bundle(root / stage)
            if result.hardware.get("bitsandbytes") != QLORA_BACKEND_VERSION:
                raise ValueError("QLoRA stage runtime does not match the pinned backend")

check_reserve()
lora_manifest, _ = validate_llm_bundle(WORK / "lora/smoke")
qlora_manifest, qlora_smoke_result = validate_llm_bundle(WORK / "qlora/smoke")
_validate_hardware_session(WORK / "qlora", qlora_smoke_result.hardware, max_session_minutes=120)
lora_data = lora_manifest.model_dump(mode="json")
qlora_data = qlora_manifest.model_dump(mode="json")
lora_data.pop("training_method")
qlora_data.pop("training_method")
if lora_data != qlora_data:
    raise ValueError("LoRA/QLoRA model, dataset or training settings are not matched")
if (WORK / "lora/smoke/selection.json").read_bytes() != (WORK / "qlora/smoke/selection.json").read_bytes():
    raise ValueError("Frozen example selection differs between methods")
lora_runtime = validate_llm_bundle(WORK / "lora/smoke")[1].hardware
runtime_keys = (
    "assigned_gpu_count", "assigned_gpu_uuids", "assigned_gpu_models",
    "selected_gpu_uuid", "gpu", "torch", "cuda", "driver", "libraries", "bitsandbytes",
)
if any(lora_runtime.get(key) != qlora_smoke_result.hardware.get(key) for key in runtime_keys):
    raise ValueError("The method arms do not share the same GPU and software runtime")

comparison = {
    "schema_version": 1, "execution_mode": "manual Kaggle; not managed remote execution",
    "model": lora_manifest.model_reference, "model_revision": lora_manifest.model_revision,
    "dataset": lora_manifest.dataset_reference,
    "dataset_revision": lora_manifest.training_config["dataset_revision"],
    "seed": lora_manifest.seed, "steps": 8, "interruption_step": 4,
    "qlora_backend": QLORA_BACKEND_VERSION,
    "quantization": {"load_in_4bit": True, "type": "nf4", "double_quant": True, "compute": "fp16"},
    "lora": reports["lora"], "qlora": reports["qlora"],
    "limitations": [
        "single seed", "small held-out splits", "one selected T4 visible and used",
        "one or two assigned T4s recorded; account quota debit not inferred",
        "not a quality-significance test",
    ],
}
(WORK / "comparison.json").write_text(json.dumps(comparison, sort_keys=True, allow_nan=False))
check_reserve()

with tempfile.TemporaryDirectory(dir=WORK) as tmp:
    staging = Path(tmp)
    files = {}
    for method in ("lora", "qlora"):
        check_reserve()
        archive = staging / f"{method}-comparison.zip"
        export_comparison(WORK / method, archive, require_cuda=(method == "lora"), max_session_minutes=120)
        files[archive.name] = {
            "size": archive.stat().st_size,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        }
    manifest_path = WORK / "comparison.json"
    files["comparison.json"] = {
        "size": manifest_path.stat().st_size,
        "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    }
    if sum(item["size"] for item in files.values()) > 256 * 1024**2:
        raise ValueError("Combined result exceeds 256 MiB")
    check_reserve()
    with zipfile.ZipFile(PARTIAL_OUTPUT, "x", compression=zipfile.ZIP_STORED) as target:
        for name in files:
            target.write(staging / name if name.endswith(".zip") else manifest_path, name)
        target.writestr("comparison-manifest.json", json.dumps(
            {"schema_version": 1, "files": files}, sort_keys=True,
        ))
with zipfile.ZipFile(PARTIAL_OUTPUT) as archive:
    if archive.testzip() is not None:
        raise ValueError("Combined result archive failed CRC validation")
check_reserve()
os.link(PARTIAL_OUTPUT, OUTPUTS)
PARTIAL_OUTPUT.unlink()
print("Validated output; download privately, then manually stop the Kaggle session.")
print("Remaining seconds:", max(0, int(DEADLINE-time.monotonic())))
'''

SOURCE_LOADER = r'''
def locate_source_archive(dataset_root, input_root, source_sha256, archive_names):
    input_root = Path(input_root).resolve()
    root = Path(dataset_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Private Dataset mount must be a regular input directory")
    root = root.resolve(strict=True)
    if os.path.commonpath((str(input_root), str(root))) != str(input_root):
        raise ValueError("Source package must come from the Kaggle input mount")
    candidates = [root/name for name in archive_names
                  if (root/name).is_symlink() or (root/name).exists()]
    if len(candidates) != 1:
        raise ValueError("Attach exactly one preserved source archive; use the .bin upload to prevent Kaggle extraction")
    archive_path = candidates[0]
    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError("Source archive must be a regular file")
    if archive_path.stat().st_size > 2 * 1024**2:
        raise ValueError("Source archive exceeds its size bound")
    if hashlib.sha256(archive_path.read_bytes()).hexdigest() != source_sha256:
        raise ValueError("Source archive hash mismatch")
    return archive_path

def materialize_source(dataset_root, input_root, work, source_sha256, archive_names, prefix):
    archive_path = locate_source_archive(dataset_root, input_root, source_sha256, archive_names)
    destination = Path(work)/"source"
    destination.mkdir(exist_ok=False)
    with zipfile.ZipFile(archive_path) as source:
        entries = source.infolist()
        if (len(entries) > 100 or sum(item.file_size for item in entries) > 2 * 1024**2
                or len({item.filename for item in entries}) != len(entries)):
            raise ValueError("Source archive exceeds bounds or contains duplicate entries")
        manifest_name = f"{prefix}/SOURCE_MANIFEST.json"
        manifest_info = [item for item in entries if item.filename == manifest_name]
        if len(manifest_info) != 1 or manifest_info[0].file_size <= 0:
            raise ValueError("Missing or invalid source manifest")
        manifest = json.loads(source.read(manifest_info[0]))
        records = manifest.get("files") if isinstance(manifest, dict) else None
        if (not isinstance(manifest, dict) or manifest.get("schema_version") != 1
                or not isinstance(records, dict)
                or len(records) > 100):
            raise ValueError("Invalid source manifest")
        expected = {manifest_name}
        for relative, record in records.items():
            path = PurePosixPath(relative) if isinstance(relative, str) else None
            if (path is None or not relative or "\\" in relative or path.is_absolute()
                    or ".." in path.parts or not path.parts
                    or path.parts[0] not in {"backend", "ml", "configs"}
                    or not isinstance(record, dict)
                    or type(record.get("size")) is not int
                    or not 0 <= record["size"] <= 512 * 1024
                    or not isinstance(record.get("sha256"), str)
                    or len(record["sha256"]) != 64
                    or any(char not in "0123456789abcdef" for char in record["sha256"])):
                raise ValueError("Invalid source manifest entry")
            expected.add(f"{prefix}/{relative}")
        if {item.filename for item in entries} != expected:
            raise ValueError("Unexpected source archive paths")
        for item in entries:
            mode = item.external_attr >> 16
            if (item.is_dir() or stat.S_ISLNK(mode)
                    or item.file_size < 0 or item.file_size > 512 * 1024):
                raise ValueError("Unsafe source archive entry")
            if item.filename == manifest_name:
                continue
            relative = item.filename.removeprefix(f"{prefix}/")
            path = PurePosixPath(relative)
            if (not relative or "\\" in relative or path.is_absolute()
                    or ".." in path.parts):
                raise ValueError("Unsafe source path")
            record = records[relative]
            output = destination.joinpath(*path.parts)
            output.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            size = 0
            with source.open(item) as incoming, output.open("xb") as outgoing:
                while True:
                    chunk = incoming.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > record["size"]:
                        raise ValueError("Source file expanded beyond its manifest")
                    digest.update(chunk)
                    outgoing.write(chunk)
            if size != record["size"] or digest.hexdigest() != record["sha256"]:
                raise ValueError("Source file integrity mismatch")
    return destination
'''


def build_package(output=PACKAGE):
    base = runpy.run_path(str(ROOT / "scripts/package_kaggle.py"))
    paths = base["paths"] + ["ml/tensorramp_ml/cuda_comparison.py"]
    records = {}
    output.parent.mkdir(exist_ok=True)
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
        for relative in paths:
            path = ROOT / relative
            if path.is_symlink() or not path.is_file():
                raise ValueError("Only reviewed regular source files may be packaged")
            data = path.read_bytes()
            records[relative] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            archive.writestr(f"{PREFIX}/{relative}", data)
        archive.writestr(
            f"{PREFIX}/SOURCE_MANIFEST.json",
            json.dumps({"schema_version": 1, "files": records}, sort_keys=True),
        )
    return output


def build_upload_archive(source=PACKAGE, output=UPLOAD_PACKAGE):
    if source.is_symlink() or not source.is_file():
        raise ValueError("Upload archive source must be a regular file")
    output.parent.mkdir(exist_ok=True)
    if output.is_symlink() or output.exists():
        raise FileExistsError(output)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                dir=output.parent, prefix=f".{output.name}.", suffix=".tmp",
                delete=False) as stream:
            temporary = Path(stream.name)
        shutil.copyfile(source, temporary)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(temporary, output)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return output


def _markdown(text):
    return {"cell_type": "markdown", "metadata": {}, "source": text.splitlines(keepends=True)}


def _code(text):
    return {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": text.splitlines(keepends=True),
    }


def build_notebook(source_sha256):
    cells = [
        _markdown(f"""# TensorRamp matched LoRA / QLoRA pilot

**Manual Kaggle experiment only. Not a managed TensorRamp worker.** This notebook is disabled by default; it performs no setup, downloads or training until you manually enable it after reviewing the runbook and checking account quota. The requested setup may assign one or two Tesla T4 GPUs (including Kaggle T4 x2); the notebook records every assigned identity and exposes exactly one selected T4 to PyTorch. It does not claim that a two-T4 session allocated only one GPU. Maximum session duration is 120 minutes including downloads, evaluation, export and manual shutdown; additional monetary spending is $0. Check current account quota and availability yourself.

The only planned public downloads after you manually start the experiment are the pinned model/tokenizer, pinned dataset and pinned Python wheels. Attach exactly one byte-preserved `qlora-comparison-source-v4.bin` archive with the SHA-256 in the first code cell. Kaggle may auto-extract a `.zip` Dataset and discard the original archive; the `.bin` extension preserves these reviewed ZIP bytes for hash verification. The earlier source package has a different hash and cannot be reused unchanged. Preserve existing Kaggle datasets and evidence. Use the fixed experiment manifest and source integrity check. Do not run all cells before reviewing the account quota and gates.

The earlier eight-step comparison timed out with incomplete QLoRA evaluation. This notebook retains the same workload and runs full QLoRA stages first; completion within 120 minutes is not guaranteed. Training stops at least 12 minutes before the deadline. Validation/export must finish with at least eight minutes remaining for download and manual shutdown. Do not extend the session or change the workload mid-run.
"""),
        _code(f'''# All gates remain closed until the user intentionally starts a manual session.
SESSION_STARTED_UTC = ""
SESSION_MINUTES = 120
DATASET_ROOT = ""  # Set to the private Dataset mount containing qlora-comparison-source-v4.bin.
ALLOW_PUBLIC_DOWNLOADS = False
RUN_COMPARISON = False
SOURCE_SHA256 = "{source_sha256}"
QLORA_BACKEND_VERSION = "{QLORA_BACKEND_VERSION}"

from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import hashlib, json, os, shutil, signal, stat, subprocess, sys, time, zipfile

if RUN_COMPARISON is not True or ALLOW_PUBLIC_DOWNLOADS is not True:
    raise PermissionError("No experiment or downloads are enabled in this prepared notebook")
if type(SESSION_MINUTES) is not int or not 1 <= SESSION_MINUTES <= 120:
    raise ValueError("Session cap must be between 1 and 120 minutes")
if not SESSION_STARTED_UTC or not DATASET_ROOT:
    raise ValueError("Enter the approved GPU start time and private Dataset mount")
started = datetime.fromisoformat(SESSION_STARTED_UTC.replace("Z", "+00:00"))
if started.tzinfo is None:
    raise ValueError("Session start needs a timezone")
elapsed = (datetime.now(timezone.utc) - started).total_seconds()
if elapsed < -5 or elapsed >= SESSION_MINUTES * 60:
    raise RuntimeError("Invalid or expired GPU session start")
DEADLINE = time.monotonic() + SESSION_MINUTES * 60 - max(0, elapsed)
WORKING = Path("/kaggle/working")
WORK = WORKING / "tensorramp-qlora-comparison"
SESSION = {{
    "started_utc": started.isoformat(),
    "deadline_utc": datetime.fromtimestamp(started.timestamp() + SESSION_MINUTES * 60, timezone.utc).isoformat(),
}}

def bounded(args, *, env=None, reserve=730, capture=False):
    remaining = int(DEADLINE - time.monotonic() - reserve)
    if remaining <= 0:
        raise TimeoutError("Stop; preserve the required time for export and manual shutdown")
    with subprocess.Popen(
        args, env=env, start_new_session=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=None, text=True,
    ) as process:
        try:
            stdout, _ = process.communicate(timeout=remaining)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            if isinstance(error, subprocess.TimeoutExpired) and error.output:
                print(error.output)
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            raise
        if process.returncode:
                if stdout:
                    print(stdout)
                raise subprocess.CalledProcessError(process.returncode, args, output=stdout)
        return stdout

def run_json_probe(code, name):
    output = WORK / name
    if output.exists() or output.is_symlink():
        raise FileExistsError("Probe output exists; preserve it and stop")
    bounded([sys.executable, "-c", code, str(output)], env=ENV, reserve=850)
    if output.is_symlink() or not output.is_file() or output.stat().st_size > 128 * 1024:
        raise ValueError("Invalid probe output")
    with output.open(encoding="utf-8") as stream:
        result = json.load(stream)
    if not isinstance(result, dict):
        raise ValueError("Probe output must be a JSON object")
    return result

{SOURCE_LOADER}

DATASET_ROOT = Path(DATASET_ROOT)
SOURCE_ARCHIVE_NAMES = {SOURCE_ARCHIVE_NAMES!r}
locate_source_archive(DATASET_ROOT, Path("/kaggle/input"), SOURCE_SHA256, SOURCE_ARCHIVE_NAMES)
try:
    WORK.mkdir(exist_ok=False)
except FileExistsError as error:
    raise FileExistsError("Prior work exists; preserve it and start a fresh Kaggle session") from error
(WORK / "session.json").write_text(json.dumps(SESSION, sort_keys=True))
SOURCE = materialize_source(
    DATASET_ROOT, Path("/kaggle/input"), WORK, SOURCE_SHA256,
    SOURCE_ARCHIVE_NAMES, "{PREFIX}",
)
BACKEND = SOURCE / "backend"
ML = SOURCE / "ml"
sys.path[:0] = [str(BACKEND), str(ML)]
print("Verified source package:", SOURCE_SHA256)
'''),
        _markdown("""## Hardware admission before package or model downloads

The approved proposal accepts one or two assigned Tesla T4s. Every assigned GPU identity is recorded; one selected UUID is exposed to the notebook kernel and child processes through `CUDA_VISIBLE_DEVICES`, and the runtime must report exactly one visible device. If Kaggle assigns another model, no GPU, more than two GPUs, duplicate/unverifiable identities, or no T4 with at least 8 GiB free, stop. T4 x2 means two GPUs are allocated for the session even though training uses one; the account's exact quota debit is not inferred.
"""),
        _code(f'''# Inventory only; do not import Torch until a single physical device is confirmed.
inventory_output = subprocess.check_output(
    ["nvidia-smi", "--query-gpu=index,uuid,name,memory.total,memory.free,driver_version", "--format=csv,noheader"],
    text=True, timeout=10,
)
{GPU_INVENTORY_HELPERS}
assigned = parse_assigned_t4s(inventory_output)
selected_gpu = choose_selected_t4(assigned)
if selected_gpu is None:
    raise RuntimeError("Require at least 8 GiB free VRAM on a selected T4 before downloads")
assigned_gpu_uuids = [gpu["uuid"] for gpu in assigned]
selected_gpu_uuid = selected_gpu["uuid"]
if "torch" in sys.modules:
    raise RuntimeError("Restart the notebook kernel before applying the single-GPU mask")
os.environ["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
os.environ["CUDA_VISIBLE_DEVICES"] = selected_gpu_uuid
inventory_evidence = {{
    "assigned_gpu_count": len(assigned),
    "assigned_gpus": assigned,
    "selected_gpu_uuid": selected_gpu_uuid,
    "selection_rule": "first listed Tesla T4 with at least 8 GiB free VRAM",
}}
(WORK / "assigned-gpu-inventory.json").write_text(
    json.dumps(inventory_evidence, sort_keys=True),
)
if shutil.disk_usage(WORKING).free < 4 * 1024**3:
    raise RuntimeError("Require at least 4 GiB free disk")
ENV = {{
    key: value for key, value in os.environ.items()
    if not (key.startswith(("AWS_", "KAGGLE_KEY", "KAGGLE_API_TOKEN", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"))
            or key in {{"KAGGLE_USERNAME", "HUGGINGFACE_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS"}})
}}
ENV["PYTHONPATH"] = os.pathsep.join(map(str, (ML, BACKEND)))
import importlib.metadata
TORCH_VERSION_BEFORE_OVERLAY = importlib.metadata.version("torch")
ENV.update(
    CUDA_DEVICE_ORDER="PCI_BUS_ID", CUDA_VISIBLE_DEVICES=selected_gpu_uuid,
    TENSORRAMP_EXECUTION_ENVIRONMENT="kaggle", HF_HOME=str(WORK / "hf-cache"),
    HF_HUB_DISABLE_IMPLICIT_TOKEN="1", HF_HUB_DISABLE_TELEMETRY="1",
    HF_DATASETS_DISABLE_PROGRESS_BARS="1", HF_DATASETS_OFFLINE="0",
    HF_HUB_OFFLINE="0", PYTHONDONTWRITEBYTECODE="1",
    TENSORRAMP_TORCH_VERSION=TORCH_VERSION_BEFORE_OVERLAY,
)
print("Assigned GPU count:", len(assigned))
for gpu in assigned:
    print("Assigned GPU:", gpu["index"], gpu["uuid"], gpu["name"],
          "(selected)" if gpu["uuid"] == selected_gpu_uuid else "(not visible to training)")
print("Selected GPU UUID:", selected_gpu_uuid)

# Pinned package setup is local to this notebook workspace; Torch/CUDA are protected.
OVERLAY = WORK / "dependency-overlay"
BNB_OVERLAY = WORK / "bitsandbytes-overlay"
install_code = r"""
import sys, time
from pathlib import Path
from tensorramp_ml.kaggle_pilot import install_overlay
install_overlay(Path(sys.argv[1]), timeout=int(sys.argv[2]))
"""
bounded([sys.executable, "-c", install_code, str(OVERLAY), str(max(1, int(DEADLINE-time.monotonic()-850)))],
        env=ENV, reserve=850)
BNB_OVERLAY.mkdir(exist_ok=False)
bounded([
    sys.executable, "-m", "pip", "--disable-pip-version-check", "install",
    "--no-deps", "--only-binary=:all:", "--no-cache-dir", "--target", str(BNB_OVERLAY),
    f"bitsandbytes=={{QLORA_BACKEND_VERSION}}",
], env=ENV, reserve=850)
ENV["PYTHONPATH"] = os.pathsep.join(map(str, (BNB_OVERLAY, OVERLAY, ML, BACKEND)))
'''),
        _markdown("""## Pinned runtime and no-model QLoRA kernel gate

Install the pinned `bitsandbytes` release only after the user manually starts the session. Before fetching model weights or dataset files, verify the existing Torch/CUDA runtime, import the exact backend, and execute a tiny NF4 forward/backward kernel on the selected T4. Any incompatibility stops the experiment before model/data downloads. This gate still does not replace the later real-model one-update smoke.
"""),
        _code(f'''from tensorramp_ml.llm_runtime import QLORA_BACKEND_VERSION
if QLORA_BACKEND_VERSION != "{QLORA_BACKEND_VERSION}":
    raise RuntimeError("Source package backend pin differs from this notebook")
probe = r"""
import importlib.metadata as md, json, os, sys
import numpy as np
import torch, bitsandbytes as bnb
from tensorramp_ml.llm_runtime import preflight
from tensorramp_ml.llm_dependencies import runtime_pins
from tensorramp_ml.llm_spec import LLMConfig
if sys.version_info < (3, 10):
    raise RuntimeError("bitsandbytes 0.50.0 requires Python >=3.10")
if md.version("bitsandbytes") != "{QLORA_BACKEND_VERSION}":
    raise RuntimeError("Unexpected bitsandbytes version")
if np.__version__ != runtime_pins()["numpy"]:
    raise RuntimeError("Python-compatible pinned NumPy was not installed")
if str(torch.__version__) != os.environ["TENSORRAMP_TORCH_VERSION"]:
    raise RuntimeError("Dependency setup changed the preinstalled PyTorch build")
torch_numpy = torch.from_numpy(np.asarray([1.0, 2.0], dtype=np.float32))
if not np.array_equal(torch_numpy.numpy(), np.asarray([1.0, 2.0], dtype=np.float32)):
    raise RuntimeError("PyTorch and NumPy interoperability failed")
config = LLMConfig()
report = preflight(config, method="qlora")
if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
    raise RuntimeError("Expected one CUDA-visible device")
torch.manual_seed(42)
layer = bnb.nn.Linear4bit(16, 8, bias=False, compute_dtype=torch.float16,
                         compress_statistics=True, quant_type="nf4").to("cuda")
inputs = torch.randn(2, 16, device="cuda", dtype=torch.float16, requires_grad=True)
output = layer(inputs)
output.float().sum().backward()
if not torch.isfinite(output).all() or inputs.grad is None or not torch.isfinite(inputs.grad).all():
    raise RuntimeError("NF4 CUDA forward/backward smoke failed")
report.update(
    peak_allocated_bytes=torch.cuda.max_memory_allocated(),
    peak_reserved_bytes=torch.cuda.max_memory_reserved(),
    python=sys.version.split()[0], bitsandbytes=md.version("bitsandbytes"),
)
with open(sys.argv[1], "x", encoding="utf-8") as result_file:
    json.dump(report, result_file, sort_keys=True)
"""
runtime = run_json_probe(probe, "kernel-probe.json")
if (runtime.get("assigned_gpu_count") != len(assigned)
        or runtime.get("assigned_gpu_uuids") != assigned_gpu_uuids
        or runtime.get("assigned_gpu_models") != [gpu["name"] for gpu in assigned]
        or runtime.get("selected_gpu_uuid") != selected_gpu_uuid
        or runtime.get("visible_gpu_count") != 1
        or runtime.get("gpu") != "Tesla T4"):
    raise RuntimeError("Child runtime GPU assignment differs from the recorded Kaggle inventory")
if runtime["peak_reserved_bytes"] > runtime["total_vram_bytes"] * 0.85:
    raise RuntimeError("Backend-only smoke used over 85% of assigned VRAM")
(WORK / "runtime-preflight.json").write_text(json.dumps(runtime, sort_keys=True))
(WORK / "hardware.json").write_text(json.dumps({{
    "assigned_gpu_count": len(assigned),
    "assigned_gpus": assigned,
    "assigned_gpu_models": [gpu["name"] for gpu in assigned],
    "selected_gpu_uuid": runtime["selected_gpu_uuid"],
    "selected_gpu": runtime["gpu"],
    "unselected_assigned_gpu_uuids": [
        gpu["uuid"] for gpu in assigned if gpu["uuid"] != runtime["selected_gpu_uuid"]
    ],
    "cuda_visible_gpu_uuids": [runtime["selected_gpu_uuid"]],
    "visible_gpu_count": runtime["visible_gpu_count"],
    "free_GiB": runtime["free_vram_bytes"] / 2**30,
    "torch": runtime["torch"], "CUDA_build": runtime["cuda"], "driver": runtime["driver"],
}}, sort_keys=True))
print("CUDA/QLoRA kernel gate passed; no model or dataset weights loaded.")
'''),
        _markdown("""## Fixed comparison and protected evidence

Both methods use the pinned Qwen model/tokenizer and dataset revisions, the same deterministic selection (32 train, 8 validation, 8 test and 8 unseen examples; selection seed 23), seed 42, rank 8/alpha 16/dropout 0.05, `q_proj`/`v_proj`, AdamW at 2e-4, microbatch 1, accumulation 4, context 1024, FP16 compute, gradient checkpointing and 8 optimizer updates. Each method gets a one-update smoke, an uninterrupted 0→8 control and a separate 0→4→restore→8 path. The QLoRA one-update result also passes TensorRamp's existing measured-admission validator before the full run.

The only planned method difference is FP16 base weights (LoRA) versus 4-bit NF4 with double quantization (QLoRA), FP16 compute and the pinned bitsandbytes backend. Evaluation baselines are measured separately for each representation; report both absolute metrics and changes from each method's own baseline. This includes base-quantization effects and is not a claim of statistical equivalence.
"""),
        _code('''CONFIG = SOURCE / "configs/phase3-qwen-pilot.json"
if not CONFIG.is_file() or CONFIG.is_symlink():
    raise ValueError("Pinned workload configuration is missing")
PREPARED = {}
for method in ("lora", "qlora"):
    target = WORK / "prepared" / method
    target.parent.mkdir(exist_ok=True)
    bounded([
        sys.executable, "-m", "tensorramp_ml.llm_runner", "prepare",
        str(CONFIG), str(target), "--method", method, "--approve-public-download",
    ], env=ENV, reserve=850)
    PREPARED[method] = target
for method_root in (WORK / "lora", WORK / "qlora"):
    method_root.mkdir(exist_ok=False)
    shutil.copyfile(WORK / "hardware.json", method_root / "hardware.json")
    shutil.copyfile(WORK / "session.json", method_root / "session.json")
'''),
        _code('''def runner(method, command, *args):
    manifest = PREPARED[method] / "manifest.json"
    return bounded([sys.executable, "-m", "tensorramp_ml.llm_runner", command,
                    str(manifest), *map(str, args), "--approve-public-download"], env=ENV, reserve=730)

BASELINES = {}
for method in ("lora", "qlora"):
    BASELINES[method] = WORK / f"{method}-baseline.json"
    runner(method, "baseline", BASELINES[method])

def run_stage(method, name, *, stop_at=None, resume=None):
    root = WORK / method
    output = root / name
    telemetry = root / f"{name}.telemetry.json"
    if output.exists() or telemetry.exists() or output.is_symlink() or telemetry.is_symlink():
        raise FileExistsError("Stage exists; preserve it and do not silently rerun")
    args = [str(output)]
    if stop_at is not None:
        args += ["--stop-at", str(stop_at)]
    if resume is not None:
        args += ["--resume", str(resume), "--trust-local-checkpoint"]
    else:
        args += ["--baseline", str(BASELINES[method])]
    args += ["--telemetry", str(telemetry)]
    runner(method, "run", *args)

run_stage("qlora", "smoke", stop_at=1)

# Require a real QLoRA model update and measured memory before any LoRA training.
from tensorramp_ml.llm_runtime import QLORA_CONFIG, validate_cuda_admission
from tensorramp_ml.llm_spec import LLMConfig
from tensorramp_ml.llm_artifacts import validate_llm_bundle
qlora_manifest, qlora_smoke = validate_llm_bundle(WORK / "qlora/smoke")
qlora_config = LLMConfig.model_validate(qlora_manifest.training_config)
admission_probe = r"""
import json, sys
from tensorramp_ml.llm_runtime import preflight
from tensorramp_ml.llm_spec import LLMConfig
with open(sys.argv[1], "x", encoding="utf-8") as result_file:
    json.dump(preflight(LLMConfig(), method="qlora"), result_file, sort_keys=True)
"""
runtime = run_json_probe(admission_probe, "admission-probe.json")
smoke_test = {
    "status": "passed",
    "gpu_uuid": qlora_smoke.hardware["selected_gpu_uuid"],
    "model_revision": qlora_manifest.model_revision,
    "used_device_indices": [0],
    "checkpoint_schema_version": "2",
    "runtime": qlora_smoke.hardware,
    "peak_allocated_bytes": qlora_smoke.memory["peak_allocated_bytes"],
    "quantization_config": {**QLORA_CONFIG, "bnb_4bit_compute_dtype": qlora_config.precision},
}
admission = validate_cuda_admission(
    qlora_manifest, runtime, estimated_memory_bytes=qlora_smoke.memory["peak_reserved_bytes"],
    smoke_test=smoke_test,
)
if qlora_smoke.memory["peak_reserved_bytes"] > runtime["total_vram_bytes"] * 0.85:
    raise RuntimeError("QLoRA model smoke used over 85% of assigned VRAM")
(WORK / "qlora-smoke-admission.json").write_text(json.dumps(admission, sort_keys=True))

# Do not begin even the LoRA smoke unless the QLoRA admission test passed.
run_stage("lora", "smoke", stop_at=1)
'''),
        _code('''for method in ("qlora", "lora"):
    run_stage(method, "uninterrupted", stop_at=None)
    run_stage(method, "interrupted", stop_at=4)
    run_stage(
        method, "resumed",
        resume=WORK / method / "interrupted/checkpoints/step-000004",
    )
    print(method, "completed; seconds remaining:", int(DEADLINE-time.monotonic()))
'''),
        _code(f'''if DEADLINE - time.monotonic() < 720:
    raise TimeoutError("Stop; preserve twelve minutes for export, private download and manual shutdown")
FINALIZER = WORK / "finalize_qlora_comparison.py"
if FINALIZER.exists() or FINALIZER.is_symlink():
    raise FileExistsError("Finalizer exists; preserve current outputs and stop")
FINALIZER.write_text({FINALIZER_SOURCE!r}, encoding="utf-8")
OUTPUTS = WORKING / "qlora-comparison-result.zip"
finalizer_output = bounded(
    [sys.executable, str(FINALIZER), str(WORK), str(WORKING),
     str(DEADLINE), QLORA_BACKEND_VERSION],
    env=ENV, reserve=490, capture=True,
)
print(finalizer_output)
if not OUTPUTS.is_file() or OUTPUTS.is_symlink():
    raise RuntimeError("Bounded finalizer did not publish the validated result")
from IPython.display import FileLink, display
display(FileLink(str(OUTPUTS)))
'''),
        _markdown("""## Measurements and shutdown

Inspect both method reports for peak allocated/reserved VRAM, token throughput, checkpoint size/save/restore timing and held-out validation/test/unseen metrics. Compare uninterrupted and resumed paths within each method, then compare LoRA and QLoRA as a single-seed pilot. The 8-example splits cannot establish significance. The notebook cannot stop an idle Kaggle session: download the result, stop the session manually in Kaggle's controls, and verify it is stopped before the 120-minute cap.

If dependency, backend-kernel, one-update QLoRA, memory, integrity or time gates fail, preserve logs and partial outputs and stop. Do not change versions, model/data revisions, GPU count or run length inside the approved session.
"""),
    ]
    return {
        "cells": cells,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python", "version": "3.13"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def build(output=PACKAGE, notebook=NOTEBOOK, upload=None):
    if notebook.is_symlink() or notebook.exists():
        raise FileExistsError(notebook)
    package = build_package(output)
    if upload is None and output == PACKAGE:
        upload = UPLOAD_PACKAGE
    if upload is not None:
        build_upload_archive(package, upload)
    source_sha = hashlib.sha256(package.read_bytes()).hexdigest()
    notebook.parent.mkdir(exist_ok=True)
    with notebook.open("x", encoding="utf-8") as stream:
        json.dump(build_notebook(source_sha), stream, indent=1)
        stream.write("\n")
    return package, notebook


def refresh_notebook(package=PACKAGE, notebook=NOTEBOOK):
    if (package.is_symlink() or not package.is_file()
            or notebook.is_symlink() or not notebook.is_file()):
        raise FileNotFoundError("Refresh requires the existing package and notebook")
    source_sha = hashlib.sha256(package.read_bytes()).hexdigest()
    rendered = json.dumps(build_notebook(source_sha), indent=1) + "\n"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=notebook.parent,
                prefix=".qlora_comparison_kaggle.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(rendered)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, notebook)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def notebook_from_existing(package=PACKAGE, notebook=NOTEBOOK):
    if package.is_symlink() or not package.is_file():
        raise FileNotFoundError("Existing source package required")
    source_sha = hashlib.sha256(package.read_bytes()).hexdigest()
    with notebook.open("x", encoding="utf-8") as stream:
        json.dump(build_notebook(source_sha), stream, indent=1)
        stream.write("\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["--refresh-notebook"]:
        refresh_notebook()
        print(NOTEBOOK.relative_to(ROOT))
    elif sys.argv[1:] == ["--notebook-from-existing"]:
        notebook_from_existing()
        print(NOTEBOOK.relative_to(ROOT))
    elif len(sys.argv) == 1:
        package, notebook = build()
        print(package.relative_to(ROOT))
        print(UPLOAD_PACKAGE.relative_to(ROOT))
        print(notebook.relative_to(ROOT))
    else:
        raise SystemExit("Usage: package_qlora_comparison.py [--refresh-notebook|--notebook-from-existing]")

"""Offline tests for the approval-gated QLoRA package and notebook."""
import ast
import hashlib
import importlib.metadata
import json
import os
import runpy
import signal
import stat
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def source_materializer(module):
    namespace = {
        "Path": Path, "PurePosixPath": PurePosixPath, "hashlib": hashlib,
        "json": json, "os": os, "stat": stat, "zipfile": zipfile,
    }
    exec(module["SOURCE_LOADER"], namespace)
    return namespace["materialize_source"]


def test_qlora_package_and_notebook_are_new_source_only_artifacts(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = module["build_package"](tmp_path / "qlora-comparison-source.zip")
    source_hash = hashlib.sha256(package.read_bytes()).hexdigest()
    notebook = module["build_notebook"](source_hash)

    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        assert any(name.endswith("/cuda_comparison.py") for name in names)
        assert not any(".env" in name or "PROJECT_HANDOFF" in name or name.endswith((".pt", ".safetensors", ".parquet")) for name in names)
        manifest = json.loads(archive.read("tensorramp-qlora-source/SOURCE_MANIFEST.json"))
        for name, record in manifest["files"].items():
            contents = archive.read(f"tensorramp-qlora-source/{name}")
            assert len(contents) == record["size"]
            assert hashlib.sha256(contents).hexdigest() == record["sha256"]
        empty_init = "backend/tensorramp/__init__.py"
        assert manifest["files"][empty_init]["size"] == 0
        assert manifest["files"][empty_init]["sha256"] == hashlib.sha256(b"").hexdigest()

    code = []
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            source = "".join(cell["source"])
            ast.parse(source)
            assert cell["outputs"] == []
            code.append(source)
    text = "\n".join(code)
    all_cells = "\n".join("".join(cell["source"]) for cell in notebook["cells"])
    assert f'SOURCE_SHA256 = "{source_hash}"' in text
    assert "ALLOW_PUBLIC_DOWNLOADS = False" in text
    assert "RUN_COMPARISON = False" in text
    assert "SESSION_MINUTES = 120" in text
    assert "one or two assigned Tesla T4 GPUs" in text
    assert "T4 x2" in all_cells
    assert "len(rows) not in (1, 2)" in text
    assert 'CUDA_VISIBLE_DEVICES=selected_gpu_uuid' in text
    assert 'os.environ["CUDA_VISIBLE_DEVICES"] = selected_gpu_uuid' in text
    assert 'if "torch" in sys.modules:' in text
    assert "notebook kernel and child processes" in all_cells
    assert "stderr=None" in text
    assert '"assigned_gpu_count": len(assigned)' in text
    assert 'assigned-gpu-inventory.json' in text
    assert '"selected_gpu_uuid": runtime["selected_gpu_uuid"]' in text
    assert '"unselected_assigned_gpu_uuids"' in text
    assert text.index('run_stage("qlora", "smoke"') < text.index("validate_cuda_admission") < text.index('run_stage("lora", "smoke"')
    assert "does not claim that a two-T4 session allocated only one GPU" in all_cells
    assert "bitsandbytes=={QLORA_BACKEND_VERSION}" in text
    assert "numpy as np" in text
    assert "torch_numpy.numpy()" in text
    assert "runtime_pins()" in text
    assert 'ENV["PYTHONPATH"] = os.pathsep.join(map(str, (ML, BACKEND)))' in text
    assert "prepare" in text and "uninterrupted" in text and "interrupted" in text and "resumed" in text
    assert "validate_cuda_admission" in text
    assert "qlora-comparison-result.zip" in text
    assert "qlora-comparison-source-v4.bin" in all_cells
    assert "Kaggle may auto-extract a `.zip` Dataset" in all_cells
    assert text.index('ENV["PYTHONPATH"] = os.pathsep.join(map(str, (ML, BACKEND)))') < text.index(
        'bounded([sys.executable, "-c", install_code'
    )
    finalizer = module["FINALIZER_SOURCE"]
    ast.parse(finalizer)
    assert "reserve=730" in text and "reserve=490" in text
    assert "os.link(PARTIAL_OUTPUT, OUTPUTS)" in finalizer
    assert "archive.testzip()" in finalizer
    assert "check_reserve()" in finalizer
    existing_package_hash = hashlib.sha256(module["PACKAGE"].read_bytes()).hexdigest() if module["PACKAGE"].exists() else source_hash
    previous_cuda_package_hash = hashlib.sha256(
        (ROOT / "artifacts/cuda-comparison-source.zip").read_bytes()
    ).hexdigest()
    assert existing_package_hash != previous_cuda_package_hash
    assert "preserve eight minutes for private download and manual shutdown" in finalizer
    assert "preserve twelve minutes for export, private download and manual shutdown" in text


def test_hash_verified_bin_mount_allows_empty_source_files(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = module["build_package"](tmp_path / "source.zip")
    mount = tmp_path / "input"
    mount.mkdir()
    upload = mount / module["UPLOAD_PACKAGE"].name
    module["build_upload_archive"](package, upload)
    assert upload.read_bytes() == package.read_bytes()

    work = tmp_path / "work"
    work.mkdir()
    verified = source_materializer(module)(
        mount, tmp_path, work, hashlib.sha256(package.read_bytes()).hexdigest(),
        module["SOURCE_ARCHIVE_NAMES"], module["PREFIX"],
    )
    empty_init = verified / "backend/tensorramp/__init__.py"
    assert empty_init.is_file()
    assert empty_init.read_bytes() == b""


def test_packaged_validator_accepts_120_only_with_explicit_approval(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    mount = tmp_path / "input"
    mount.mkdir()
    module["build_upload_archive"](module["PACKAGE"], mount / module["UPLOAD_PACKAGE"].name)
    work = tmp_path / "work"
    work.mkdir()
    source = source_materializer(module)(
        mount, tmp_path, work, hashlib.sha256(module["PACKAGE"].read_bytes()).hexdigest(),
        module["SOURCE_ARCHIVE_NAMES"], module["PREFIX"],
    )
    script = '''
import json, sys
from pathlib import Path
from tensorramp_ml.cuda_comparison import _validate_hardware_session
root = Path(sys.argv[1])
uuid = "GPU-a"
hardware = {"assigned_gpu_count": 1, "assigned_gpus": [{"uuid": uuid, "name": "Tesla T4"}],
    "assigned_gpu_models": ["Tesla T4"], "selected_gpu_uuid": uuid, "selected_gpu": "Tesla T4",
    "unselected_assigned_gpu_uuids": [], "cuda_visible_gpu_uuids": [uuid], "visible_gpu_count": 1,
    "free_GiB": 8, "torch": "2.11.0+cu130", "CUDA_build": "13.0", "driver": "580"}
runtime = {"device": "cuda", "execution_environment": "kaggle", "visible_gpu_count": 1,
    "assigned_gpu_count": 1, "assigned_gpu_models": ["Tesla T4"], "assigned_gpu_uuids": [uuid],
    "selected_gpu_uuid": uuid, "gpu": "Tesla T4", "torch": hardware["torch"],
    "cuda": hardware["CUDA_build"], "driver": hardware["driver"]}
(root / "hardware.json").write_text(json.dumps(hardware))
(root / "session.json").write_text(json.dumps({"started_utc": "2026-12-25T00:00:00+00:00",
                                                "deadline_utc": "2026-12-25T02:00:00+00:00"}))
try:
    _validate_hardware_session(root, runtime)
except ValueError as error:
    assert "45-minute" in str(error)
else:
    raise AssertionError("Default limit changed")
_validate_hardware_session(root, runtime, max_session_minutes=120)
'''
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(source / "ml"), str(source / "backend"))))
    subprocess.run([sys.executable, "-c", script, str(work)], cwd=tmp_path, env=env, check=True, timeout=30)


def test_autoextracted_zip_mount_is_rejected_without_preserved_archive(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = module["build_package"](tmp_path / "source.zip")
    mount = tmp_path / "input"
    mount.mkdir()
    with zipfile.ZipFile(package) as source:
        source.extractall(mount)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="preserved source archive"):
        source_materializer(module)(
            mount, tmp_path, work, hashlib.sha256(package.read_bytes()).hexdigest(),
            module["SOURCE_ARCHIVE_NAMES"], module["PREFIX"],
        )
    assert not (work / "source").exists()


@pytest.mark.parametrize(("minutes", "error"), [
    (120, "Attach exactly one preserved source archive"),
    (121, "Session cap must be between 1 and 120 minutes"),
])
def test_generated_session_gate_rejects_bad_mount_before_creating_work(tmp_path, minutes, error):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    notebook = module["build_notebook"]("0" * 64)
    cell = next("".join(c["source"]) for c in notebook["cells"]
                if c["cell_type"] == "code" and "SESSION_STARTED_UTC" in "".join(c["source"]))
    input_root = tmp_path / "input"
    working = tmp_path / "working"
    input_root.mkdir()
    working.mkdir()
    bad_mount = input_root / "wrong-dataset"
    bad_mount.mkdir()
    cell = cell.replace('SESSION_STARTED_UTC = ""', f'SESSION_STARTED_UTC = "{datetime.now(timezone.utc).isoformat()}"')
    cell = cell.replace('DATASET_ROOT = ""', f'DATASET_ROOT = {str(bad_mount)!r}')
    cell = cell.replace('ALLOW_PUBLIC_DOWNLOADS = False', 'ALLOW_PUBLIC_DOWNLOADS = True')
    cell = cell.replace('RUN_COMPARISON = False', 'RUN_COMPARISON = True')
    cell = cell.replace('SESSION_MINUTES = 120', f'SESSION_MINUTES = {minutes}')
    cell = cell.replace('Path("/kaggle/working")', f'Path({str(working)!r})')
    cell = cell.replace('Path("/kaggle/input")', f'Path({str(input_root)!r})')
    proc = subprocess.run([sys.executable, "-c", cell], text=True, capture_output=True)
    assert proc.returncode != 0
    assert error in proc.stderr
    assert not (working / "tensorramp-qlora-comparison").exists()


def test_hash_mismatch_and_archive_path_symlink_and_size_guards(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    materialize = source_materializer(module)
    package = module["build_package"](tmp_path / "source.zip")
    mount = tmp_path / "input"
    mount.mkdir()
    upload = mount / module["UPLOAD_PACKAGE"].name
    module["build_upload_archive"](package, upload)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="hash mismatch"):
        materialize(mount, tmp_path, work, "0" * 64, module["SOURCE_ARCHIVE_NAMES"], module["PREFIX"])

    def malicious_archive(name, contents, *, symlink=False):
        manifest_name = f'{module["PREFIX"]}/SOURCE_MANIFEST.json'
        record = {"size": len(contents), "sha256": hashlib.sha256(contents).hexdigest()}
        archive = mount / module["UPLOAD_PACKAGE"].name
        archive.unlink()
        info = zipfile.ZipInfo(f'{module["PREFIX"]}/{name}')
        if symlink:
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(archive, "w") as target:
            target.writestr(manifest_name, json.dumps({"schema_version": 1, "files": {name: record}}))
            target.writestr(info, contents)
        return hashlib.sha256(archive.read_bytes()).hexdigest()

    for name, contents, symlink, expected in (
        ("../escape.py", b"x", False, "manifest entry"),
        ("ml/evil.py", b"x", True, "Unsafe source archive entry"),
        ("ml/large.py", b"x" * (512 * 1024 + 1), False, "Invalid source manifest entry"),
    ):
        digest = malicious_archive(name, contents, symlink=symlink)
        with pytest.raises(ValueError, match=expected):
            materialize(mount, tmp_path, work, digest, module["SOURCE_ARCHIVE_NAMES"], module["PREFIX"])
        (work / "source").rmdir() if (work / "source").exists() else None


def test_generated_setup_cell_sets_pythonpath_before_importing_overlay_child(tmp_path, monkeypatch):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = module["build_package"](tmp_path / "source.zip")
    notebook = module["build_notebook"](hashlib.sha256(package.read_bytes()).hexdigest())
    setup_cell = next(
        "".join(cell["source"]) for cell in notebook["cells"]
        if cell["cell_type"] == "code" and "# Inventory only" in "".join(cell["source"])
    )

    source = tmp_path / "src"
    ml = source / "ml"
    backend = source / "backend"
    package_dir = ml / "tensorramp_ml"
    package_dir.mkdir(parents=True)
    backend.mkdir()
    (package_dir / "__init__.py").write_text("")
    marker = tmp_path / "child-imported.txt"
    (package_dir / "kaggle_pilot.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "def install_overlay(target, timeout):\n"
        "    Path(target).mkdir(exist_ok=True)\n"
        "    Path(os.environ['TENSORRAMP_CHILD_MARKER']).write_text(os.environ['PYTHONPATH'])\n"
    )
    work = tmp_path / "work"
    working = tmp_path / "working"
    work.mkdir()
    working.mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "TENSORRAMP_CHILD_MARKER": str(marker)}
    real_subprocess = subprocess
    child_envs = []

    def bounded(args, *, env, reserve, capture=False):
        child_envs.append(dict(env))
        if args[1] == "-c":
            return real_subprocess.run(args, env=env, check=True, timeout=10, capture_output=True, text=True)
        return ""

    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.11.0+cu130")
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: (
        "0, GPU-a, Tesla T4, 15360 MiB, 14000 MiB, 580.178.04\n"
        "1, GPU-b, Tesla T4, 15360 MiB, 12000 MiB, 580.178.04\n"
    ))
    namespace = {
        "WORK": work, "WORKING": working, "SOURCE": source, "ML": ml, "BACKEND": backend,
        "DEADLINE": __import__("time").monotonic() + 1800,
        "QLORA_BACKEND_VERSION": "0.50.0",
        "Path": Path, "PurePosixPath": PurePosixPath, "hashlib": hashlib, "json": json,
        "os": SimpleNamespace(environ=env, pathsep=os.pathsep),
        "sys": SimpleNamespace(modules={}, path=[], executable=sys.executable),
        "subprocess": SimpleNamespace(check_output=subprocess.check_output),
        "shutil": SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=5 * 1024**3)),
        "time": __import__("time"), "bounded": bounded,
    }
    exec(compile(setup_cell, "<generated-gpu-setup>", "exec"), namespace)

    assert marker.is_file()
    assert marker.read_text() == os.pathsep.join((str(ml), str(backend)))
    assert child_envs[0]["PYTHONPATH"] == os.pathsep.join((str(ml), str(backend)))
    assert child_envs[0]["CUDA_VISIBLE_DEVICES"] == "GPU-a"
    inventory = json.loads((work / "assigned-gpu-inventory.json").read_text())
    assert inventory["assigned_gpu_count"] == 2
    assert [gpu["uuid"] for gpu in inventory["assigned_gpus"]] == ["GPU-a", "GPU-b"]
    assert namespace["ENV"]["PYTHONPATH"].split(os.pathsep) == [
        str(work / "bitsandbytes-overlay"), str(work / "dependency-overlay"),
        str(ml), str(backend),
    ]


def test_python_313_uses_metadata_compatible_numpy_pin():
    from tensorramp_ml.llm_dependencies import PINS, PYTHON_313_NUMPY, runtime_pins
    assert runtime_pins((3, 12, 9))["numpy"] == PINS["numpy"] == "2.0.2"
    assert runtime_pins((3, 13, 16))["numpy"] == PYTHON_313_NUMPY == "2.2.6"
    assert {key: value for key, value in runtime_pins((3, 13, 16)).items() if key != "numpy"} == {
        key: value for key, value in PINS.items() if key != "numpy"
    }
    with pytest.raises(RuntimeError, match="no verified dependency pins"):
        runtime_pins((3, 14, 0))


def test_v4_notebook_and_preserved_upload_archive_match_source_hash():
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package_hash = hashlib.sha256(module["PACKAGE"].read_bytes()).hexdigest()
    upload_hash = hashlib.sha256(module["UPLOAD_PACKAGE"].read_bytes()).hexdigest()
    assert package_hash == upload_hash
    notebook = json.loads(module["NOTEBOOK"].read_text())
    assert notebook == module["build_notebook"](package_hash)


def test_qlora_gpu_inventory_accepts_one_or_two_t4s_and_selects_one():
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    namespace = {}
    exec(module["GPU_INVENTORY_HELPERS"], namespace)
    parse = namespace["parse_assigned_t4s"]
    choose = namespace["choose_selected_t4"]

    one = parse(
        "0, GPU-a, Tesla T4, 15360 MiB, 14000 MiB, 550.54.15\n"
    )
    assert len(one) == 1
    assert choose(one)["uuid"] == "GPU-a"

    two = parse(
        "0, GPU-a, Tesla T4, 15360 MiB, 7000 MiB, 550.54.15\n"
        "1, GPU-b, Tesla T4, 15360 MiB, 12000 MiB, 550.54.15\n"
    )
    assert [gpu["uuid"] for gpu in two] == ["GPU-a", "GPU-b"]
    assert choose(two)["uuid"] == "GPU-b"
    assert choose([{**two[0], "memory_free": "12000 MiB"}])["uuid"] == "GPU-a"

    with pytest.raises(RuntimeError, match="one or two"):
        parse("")
    with pytest.raises(RuntimeError, match="one or two"):
        parse("\n".join(
            f"{index}, GPU-{index}, Tesla T4, 15360 MiB, 14000 MiB, 550.54.15"
            for index in range(3)
        ))
    with pytest.raises(RuntimeError, match="Only identified Tesla T4"):
        parse("0, GPU-a, A100, 40960 MiB, 40000 MiB, 550.54.15")
    with pytest.raises(RuntimeError, match="unique"):
        parse(
            "0, GPU-a, Tesla T4, 15360 MiB, 14000 MiB, 550.54.15\n"
            "1, GPU-a, Tesla T4, 15360 MiB, 14000 MiB, 550.54.15\n"
        )
    assert choose([{**two[0], "memory_free": "7000 MiB"}]) is None


def test_qlora_generator_refuses_to_overwrite_existing_outputs(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = tmp_path / "existing.zip"
    package.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        module["build_package"](package)
    notebook = tmp_path / "existing.ipynb"
    notebook.write_text("keep")
    with pytest.raises(FileExistsError):
        module["build"](tmp_path / "fresh.zip", notebook)
    assert package.read_bytes() == b"keep"
    assert notebook.read_text() == "keep"


def test_qlora_explicit_notebook_refresh_uses_existing_package_hash(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = tmp_path / "source.zip"
    package.write_bytes(b"preserved package")
    notebook = tmp_path / "comparison.ipynb"
    notebook.write_text("old notebook")
    module["refresh_notebook"](package, notebook)

    expected_hash = hashlib.sha256(package.read_bytes()).hexdigest()
    rendered = json.loads(notebook.read_text())
    assert rendered == module["build_notebook"](expected_hash)
    assert package.read_bytes() == b"preserved package"
    assert {path.name for path in tmp_path.iterdir()} == {"source.zip", "comparison.ipynb"}


def generated_functions(cell, names, namespace):
    tree = ast.parse(cell)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in functions} == set(names)
    exec(compile(ast.Module(body=functions, type_ignores=[]), "<generated functions>", "exec"), namespace)


def test_generated_json_probe_separates_diagnostics_and_rejects_partial_output(tmp_path, capfd):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    notebook = module["build_notebook"]("0" * 64)
    cell = next("".join(c["source"]) for c in notebook["cells"]
                if c["cell_type"] == "code" and "def run_json_probe" in "".join(c["source"]))
    ns = {
        "WORK": tmp_path, "DEADLINE": time.monotonic() + 1000, "ENV": dict(os.environ),
        "Path": Path, "sys": sys, "os": os, "time": time, "signal": signal,
        "subprocess": subprocess, "json": json,
    }
    generated_functions(cell, {"bounded", "run_json_probe"}, ns)
    script = (
        "import json,sys\n"
        "print('stdout diagnostic {not json}', flush=True)\n"
        "print('bitsandbytes warning', file=sys.stderr, flush=True)\n"
        "with open(sys.argv[1], 'x') as out: json.dump({'visible_gpu_count': 1}, out)\n"
    )
    assert ns["run_json_probe"](script, "valid.json") == {"visible_gpu_count": 1}
    captured = capfd.readouterr()
    assert "stdout diagnostic" in captured.out
    assert "bitsandbytes warning" in captured.err
    with pytest.raises(FileExistsError):
        ns["run_json_probe"](script, "valid.json")
    with pytest.raises(json.JSONDecodeError):
        ns["run_json_probe"]("import sys; open(sys.argv[1], 'x').write('{')", "partial.json")
    with pytest.raises(ValueError, match="Invalid probe output"):
        ns["run_json_probe"]("import sys; open(sys.argv[1], 'x').write('x' * 131073)", "large.json")
    with pytest.raises(subprocess.CalledProcessError):
        ns["run_json_probe"]("raise SystemExit(4)", "failed.json")


def test_generated_probe_preserves_reserve_and_timed_out_partial(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    notebook = module["build_notebook"]("0" * 64)
    cell = next("".join(c["source"]) for c in notebook["cells"]
                if c["cell_type"] == "code" and "def run_json_probe" in "".join(c["source"]))
    ns = {
        "WORK": tmp_path, "DEADLINE": time.monotonic() + 849, "ENV": dict(os.environ),
        "Path": Path, "sys": sys, "os": os, "time": time, "signal": signal,
        "subprocess": subprocess, "json": json,
    }
    generated_functions(cell, {"bounded", "run_json_probe"}, ns)
    with pytest.raises(TimeoutError, match="preserve the required time"):
        ns["run_json_probe"]("raise AssertionError('must not start')", "never.json")
    assert not (tmp_path / "never.json").exists()
    ns["DEADLINE"] = time.monotonic() + 851.5
    script = "import sys,time; open(sys.argv[1], 'x').write('{'); time.sleep(10)"
    with pytest.raises(subprocess.TimeoutExpired):
        ns["run_json_probe"](script, "partial.json")
    assert (tmp_path / "partial.json").read_text() == "{"
    with pytest.raises(FileExistsError):
        ns["run_json_probe"](script, "partial.json")


def test_generated_training_timeout_keeps_twelve_minute_reserve(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    notebook = module["build_notebook"]("0" * 64)
    cell = next("".join(c["source"]) for c in notebook["cells"]
                if c["cell_type"] == "code" and "def bounded" in "".join(c["source"]))
    ns = {
        "DEADLINE": time.monotonic() + 731.5,
        "time": time, "signal": signal, "os": os, "subprocess": subprocess,
    }
    generated_functions(cell, {"bounded"}, ns)
    with pytest.raises(subprocess.TimeoutExpired):
        ns["bounded"]([sys.executable, "-c", "import time; time.sleep(10)"])
    assert ns["DEADLINE"] - time.monotonic() > 720


def test_generated_runner_passes_baseline_only_for_fresh_stages_and_preserves_partial(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    notebook = module["build_notebook"]("0" * 64)
    cell = next("".join(c["source"]) for c in notebook["cells"]
                if c["cell_type"] == "code" and "def run_stage" in "".join(c["source"]))
    work = tmp_path / "work"
    (work / "lora").mkdir(parents=True)
    calls = []

    def bounded(args, *, env, reserve):
        calls.append((args, env, reserve))

    prepared = {"lora": tmp_path / "prepared"}
    baselines = {"lora": tmp_path / "baseline.json"}
    env = {"CUDA_VISIBLE_DEVICES": "GPU-selected"}
    ns = {"WORK": work, "PREPARED": prepared, "BASELINES": baselines, "ENV": env,
          "bounded": bounded, "sys": sys}
    generated_functions(cell, {"runner", "run_stage"}, ns)
    ns["run_stage"]("lora", "interrupted", stop_at=4)
    checkpoint = work / "lora" / "interrupted/checkpoints/step-000004"
    ns["run_stage"]("lora", "resumed", resume=checkpoint)
    fresh, resumed = calls[0][0], calls[1][0]
    assert fresh[:5] == [sys.executable, "-m", "tensorramp_ml.llm_runner", "run",
                         str(prepared["lora"] / "manifest.json")]
    assert fresh[fresh.index("--baseline") + 1] == str(baselines["lora"])
    assert fresh[fresh.index("--stop-at") + 1] == "4"
    assert "--resume" not in fresh
    assert resumed[resumed.index("--resume") + 1] == str(checkpoint)
    assert "--trust-local-checkpoint" in resumed
    assert "--baseline" not in resumed
    assert all(call[1] == env and call[2] == 730 for call in calls)
    assert all("--telemetry" in call[0] and "--approve-public-download" in call[0] for call in calls)
    partial = work / "lora" / "uninterrupted"
    partial.mkdir()
    (partial / "manifest.json").write_text("partial")
    with pytest.raises(FileExistsError, match="Stage exists"):
        ns["run_stage"]("lora", "uninterrupted")
    (work / "lora" / "resumed.telemetry.json").write_text("completed")
    with pytest.raises(FileExistsError, match="Stage exists"):
        ns["run_stage"]("lora", "resumed", resume=checkpoint)
    assert len(calls) == 2
    assert (partial / "manifest.json").read_text() == "partial"


@pytest.mark.parametrize("expire_during_export", [False, True])
def test_generated_finalizer_uses_explicit_cap_and_preserves_reserve(tmp_path, monkeypatch, expire_during_export):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    work = tmp_path / "work"
    working = tmp_path / "working"
    working.mkdir()
    for method in ("lora", "qlora"):
        smoke = work / method / "smoke"
        smoke.mkdir(parents=True)
        (smoke / "selection.json").write_text("same selection")
    clock = [1000.0]
    deadline = 2000.0
    calls = []

    def manifest(method):
        return SimpleNamespace(
            training_method=method, model_reference="model", model_revision="revision",
            dataset_reference="dataset", training_config={"dataset_revision": "data-revision"},
            seed=42, model_dump=lambda mode: {"training_method": method, "config": "same"},
        )

    def validate_bundle(path):
        method = path.parent.name
        return manifest(method), SimpleNamespace(hardware={"bitsandbytes": "0.50.0"})

    def validate(root, *, require_cuda, max_session_minutes):
        calls.append(("validate", root.name, require_cuda, max_session_minutes))
        return {"method": root.name}

    def export(root, archive, *, require_cuda, max_session_minutes):
        calls.append(("export", root.name, require_cuda, max_session_minutes))
        archive.write_bytes(b"fixture")
        if expire_during_export:
            clock[0] = deadline - 489

    def hardware(root, runtime, *, max_session_minutes):
        calls.append(("hardware", root.name, max_session_minutes))

    fake_comparison = SimpleNamespace(
        _validate_hardware_session=hardware, export_comparison=export, validate_comparison=validate,
    )
    fake_artifacts = SimpleNamespace(validate_llm_bundle=validate_bundle)
    monkeypatch.setitem(sys.modules, "tensorramp_ml.cuda_comparison", fake_comparison)
    monkeypatch.setitem(sys.modules, "tensorramp_ml.llm_artifacts", fake_artifacts)
    monkeypatch.setitem(sys.modules, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(sys, "argv", ["finalizer", str(work), str(working), str(deadline), "0.50.0"])
    source = compile(module["FINALIZER_SOURCE"], "<generated finalizer>", "exec")
    if expire_during_export:
        with pytest.raises(TimeoutError, match="eight minutes"):
            exec(source, {})
        assert not (working / "qlora-comparison-result.zip").exists()
    else:
        exec(source, {})
        with zipfile.ZipFile(working / "qlora-comparison-result.zip") as archive:
            assert archive.testzip() is None
            assert set(archive.namelist()) == {
                "lora-comparison.zip", "qlora-comparison.zip", "comparison.json", "comparison-manifest.json",
            }
        assert not (work / ".qlora-comparison-result.zip.partial").exists()
    assert calls and all(call[-1] == 120 for call in calls)
    assert any(call[:2] == ("validate", "lora") for call in calls)
    assert any(call[:2] == ("validate", "qlora") for call in calls)


def test_notebook_from_existing_preserves_source_and_refuses_overwrite(tmp_path):
    module = runpy.run_path(str(ROOT / "scripts/package_qlora_comparison.py"))
    package = tmp_path / "source.zip"
    package.write_bytes(b"existing source")
    notebook = tmp_path / "new.ipynb"
    module["notebook_from_existing"](package, notebook)
    assert json.loads(notebook.read_text()) == module["build_notebook"](hashlib.sha256(package.read_bytes()).hexdigest())
    with pytest.raises(FileExistsError):
        module["notebook_from_existing"](package, notebook)
    assert package.read_bytes() == b"existing source"

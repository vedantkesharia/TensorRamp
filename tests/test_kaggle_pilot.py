"""Offline tests for source mounting, protected dependencies, and archive admission."""
import ast
import json
import runpy
import zipfile
from pathlib import Path

import pytest
from tensorramp_ml.kaggle_pilot import dependency_plan, unpack_pilot

ROOT = Path(__file__).resolve().parents[1]


def notebook_source_loader(tmp_path):
    notebook = json.loads((ROOT/"notebooks/phase3_kaggle_pilot.ipynb").read_text())
    cell = next("".join(c["source"]) for c in notebook["cells"] if "def materialize_source(" in "".join(c["source"]))
    # Execute only definitions and constants, never notebook I/O or GPU cells.
    nodes = ast.parse(cell).body
    selected = [node for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef))
                or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ALLOWED" for t in node.targets))
                or (isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == "ALLOWED")]
    namespace = {"Path": Path, "json": json}
    exec(compile(ast.Module(body=selected, type_ignores=[]), "<notebook-bootstrap>", "exec"), namespace)
    return namespace["materialize_source"]


@pytest.mark.parametrize("extracted", [False, True])
def test_private_dataset_mount(tmp_path, extracted):
    mount = tmp_path/"dataset"
    mount.mkdir()
    archive = mount/"phase3-kaggle-source.zip"
    runpy.run_path(str(ROOT/"scripts/package_kaggle.py"))["build_package"](archive)
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        assert not any(".env" in n or "PROJECT_HANDOFF" in n or n.endswith(".pt") for n in names)
        if extracted:
            z.extractall(mount)  # known local generated package
    if extracted:
        archive.unlink()
    load = notebook_source_loader(tmp_path)
    dest = tmp_path/"verified"
    assert load(mount, dest) == len(names)-1
    assert (dest/"configs/phase3-qwen-pilot.json").read_bytes() == (ROOT/"configs/phase3-qwen-pilot.json").read_bytes()


def test_source_integrity_failure(tmp_path):
    mount = tmp_path/"dataset"
    mount.mkdir()
    archive = mount/"phase3-kaggle-source.zip"
    runpy.run_path(str(ROOT/"scripts/package_kaggle.py"))["build_package"](archive)
    with zipfile.ZipFile(archive) as z:
        z.extractall(mount)
    archive.unlink()
    (mount/"tensorramp-phase3-source/configs/phase3-qwen-pilot.json").write_text("{}")
    dest = tmp_path/"rejected"
    with pytest.raises(ValueError, match="integrity"):
        notebook_source_loader(tmp_path)(mount, dest)
    assert not dest.exists()


def test_planned_dependency_changes_protect_cuda():
    report = {"install":[{"metadata":{"name":"transformers","version":"4.51.3"}}]}
    assert dependency_plan(report) == ["transformers==4.51.3"]
    for name in ("torch","TorchVision","nvidia-cublas-cu12","triton","cuda-runtime"):
        with pytest.raises(RuntimeError, match="protected CUDA"):
            dependency_plan({"install":[{"metadata":{"name":name,"version":"2.0"}}]})


def test_outer_archive_rejects_unexpected_paths(tmp_path):
    archive = tmp_path/"bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../evil.zip", b"x")
        z.writestr("interrupted.zip", b"x")
        z.writestr("resumed.zip", b"x")
    output = tmp_path/"unpacked"
    with pytest.raises(ValueError, match="Unexpected pilot archive"):
        unpack_pilot(archive, output)
    assert not output.exists()


def test_python_compatibility_guard():
    from tensorramp_ml.kaggle_compat import check_python
    for version in ((3,10,0),(3,12,0),(3,13,16)):
        check_python(version)
    for version in ((3,9,6),(3,14,0),(4,0,0)):
        with pytest.raises(RuntimeError):
            check_python(version)


def test_cpu_compatibility_smoke(monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    from tensorramp_ml.kaggle_compat import cpu_smoke
    cpu_smoke()

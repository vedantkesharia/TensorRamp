"""Build a separate source-only package and reviewable comparison notebooks."""
import copy
import hashlib
import json
import runpy
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "artifacts/cuda-comparison-source.zip"


def build_package(output=PACKAGE):
    original = runpy.run_path(str(ROOT / "scripts/package_kaggle.py"))
    paths = original["paths"] + ["ml/tensorramp_ml/cuda_comparison.py"]
    output.parent.mkdir(exist_ok=True)
    records = {}
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
        for relative in paths:
            path = ROOT / relative
            if path.is_symlink() or not path.is_file():
                raise ValueError("Only reviewed regular source files may be packaged")
            data = path.read_bytes()
            records[relative] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            archive.writestr(f"tensorramp-phase3-source/{relative}", data)
        archive.writestr("tensorramp-phase3-source/SOURCE_MANIFEST.json",
                         json.dumps({"schema_version": 1, "files": records}, sort_keys=True))
    return output


def _source(cell):
    return "".join(cell["source"])


def _set(cell, text):
    cell["source"] = text.splitlines(keepends=True)


def _markdown(text):
    return {"cell_type": "markdown", "metadata": {}, "source": text.splitlines(keepends=True)}


def _code(text):
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
            "source": text.splitlines(keepends=True)}


def build_notebook(platform):
    if platform not in ("kaggle", "colab"):
        raise ValueError("Unsupported platform")
    notebook = copy.deepcopy(json.loads((ROOT / "notebooks/phase3_kaggle_pilot.ipynb").read_text()))
    cells = notebook["cells"]
    _set(cells[0], "# TensorRamp CUDA comparison\n\nManual only. No run is approved by this notebook. Preserve the earlier pilot evidence.\n")
    source = _source(cells[1])
    source = source.replace('SESSION_STARTED_UTC = ""', 'SESSION_STARTED_UTC = ""\nSESSION_MINUTES = None  # Enter the separately approved total session limit.')
    source = source.replace('if not SESSION_STARTED_UTC:', 'if type(SESSION_MINUTES) is not int or not 1 <= SESSION_MINUTES <= 360:\n    raise ValueError("Enter the approved session limit in minutes")\nif not SESSION_STARTED_UTC:')
    source = source.replace("45*60", "SESSION_MINUTES*60")
    source = source.replace('WORKING/"tensorramp-phase3-kaggle"', 'WORKING/"tensorramp-cuda-comparison"')
    source = source.replace(
        "# No torch import in the notebook kernel. Mask the second assigned GPU before\n# importing torch in a fresh child; preserve an existing scheduler mask.",
        "# No torch import in the notebook kernel. Restrict the child to one selected GPU;\n"
        "# any other assigned T4 remains allocated but is not visible to TensorRamp.")
    source = source.replace('ENV.update(CUDA_VISIBLE_DEVICES=selected_gpu,', 'ENV.update(CUDA_DEVICE_ORDER="PCI_BUS_ID", CUDA_VISIBLE_DEVICES=selected_gpu,')
    source = source.replace('"--query-gpu=index,name,driver_version,memory.total,memory.free"', '"--query-gpu=index,uuid,name,driver_version,memory.total,memory.free"')
    source = source.replace("import sys, json, shutil, subprocess, importlib.metadata as md",
                            "import sys, os, json, shutil, subprocess, importlib.metadata as md")
    source = source.replace('print(json.dumps({"execution_environment":"kaggle",',
        'uuid=subprocess.check_output(["nvidia-smi","--id="+os.environ["CUDA_VISIBLE_DEVICES"],"--query-gpu=uuid","--format=csv,noheader"],text=True).strip()\n'
        'if not uuid.startswith("GPU-") or "\\n" in uuid: raise RuntimeError("Expected one physical GPU UUID")\n'
        'print(json.dumps({"gpu_uuid":uuid,"execution_environment":"kaggle",')
    source = source.replace('bounded([sys.executable,"-c",hardware_probe], ENV)',
                            'hardware=bounded([sys.executable,"-c",hardware_probe], ENV, capture=True)\n(WORK/"hardware.json").write_text(hardware)\nprint(hardware)')
    if platform == "kaggle":
        _set(cells[0], """# TensorRamp CUDA comparison — approved Kaggle scope

Manual execution only. Kaggle free T4 or T4 x2 allocation; accept one or two assigned physical NVIDIA T4 GPUs, but expose and use exactly one selected GPU in PyTorch. The second T4 in a T4 x2 allocation remains allocated but must not be visible to the workload. Require at least 8 GiB free VRAM on the selected GPU. Maximum session time is 45 minutes and additional spending is $0. Only the pinned Qwen model/tokenizer, structured-extraction dataset and dependencies required by this package are approved for download. A T4 x2 session allocates two GPUs for the full wall time and consumes two-GPU-equivalent capacity; Kaggle's exact quota deduction is determined by its account quota display. Preserve the earlier pilot evidence.
""")
        source = source.replace(
            "# Fill the UTC time when you enabled the GPU, e.g. 2026-12-20T22:00:00Z.\n# On your Mac: date -u +%Y-%m-%dT%H:%M:%SZ",
            "# Enter the UTC time you enabled the approved T4/T4 x2 accelerator. Prepare the notebook and inputs first.")
        source = source.replace(
            'SESSION_MINUTES = None  # Enter the separately approved total session limit.',
            'SESSION_MINUTES = 45  # Approved maximum; reduce this if you choose a shorter session.')
        source = source.replace(
            'not 1 <= SESSION_MINUTES <= 360',
            'not 1 <= SESSION_MINUTES <= 45')
        source = source.replace(
            'physical=subprocess.check_output(["nvidia-smi","--query-gpu=name","--format=csv,noheader"],text=True).strip().splitlines()',
            'assigned_rows=subprocess.check_output(["nvidia-smi","--query-gpu=index,uuid,name,driver_version,memory.total,memory.free","--format=csv,noheader"],text=True).strip().splitlines()\n'
            'assigned=[]\n'
            'for row in assigned_rows:\n'
            '    fields=[value.strip() for value in row.split(",")]\n'
            '    if len(fields)!=6: raise RuntimeError("Could not parse assigned GPU inventory")\n'
            '    assigned.append({"index":fields[0],"uuid":fields[1],"name":fields[2],'
            '"driver":fields[3],"memory_total":fields[4],"memory_free":fields[5]})\n'
            'physical=[gpu["name"] for gpu in assigned]\n'
            'if len(assigned) not in (1,2) or any("t4" not in gpu["name"].lower() for gpu in assigned):\n'
            '    raise RuntimeError("Approval allows one or two assigned NVIDIA T4 GPUs only")')
        source = source.replace(
            'if not uuid.startswith("GPU-") or "\\n" in uuid: raise RuntimeError("Expected one physical GPU UUID")',
            'if not uuid.startswith("GPU-") or "\\n" in uuid: raise RuntimeError("Expected one physical GPU UUID")\n'
            'if uuid not in {gpu["uuid"] for gpu in assigned}: raise RuntimeError("Selected GPU is not in the assigned inventory")\n'
            'if torch.cuda.device_count()!=1: raise RuntimeError("TensorRamp must see exactly one CUDA GPU")\n'
            'selected=next(gpu for gpu in assigned if gpu["uuid"]==uuid)\n'
            'if torch.cuda.get_device_name(0).strip().casefold()!=selected["name"].casefold():\n'
            '    raise RuntimeError("PyTorch device does not match the selected GPU UUID")')
        source = source.replace(
            '{"gpu_uuid":uuid,"execution_environment":"kaggle","assigned_gpu_count":len(physical),\n'
            '    "assigned_gpu_models":physical,"visible_gpu_count":torch.cuda.device_count(),',
            '{"selected_gpu_uuid":uuid,"execution_environment":"kaggle","assigned_gpu_count":len(assigned),\n'
            '    "assigned_gpus":assigned,"assigned_gpu_models":physical,\n'
            '    "visible_gpu_count":torch.cuda.device_count(),"cuda_visible_gpu_uuids":[uuid],\n'
            '    "unselected_assigned_gpu_uuids":[gpu["uuid"] for gpu in assigned if gpu["uuid"]!=uuid],')
        _set(cells[6], """## 4. Manual review gate — do not start training yet

Confirm the hardware output reports one or two assigned physical NVIDIA T4 GPUs, lists every assigned UUID, identifies the selected GPU UUID, and reports exactly one CUDA-visible UUID/device for PyTorch. On T4 x2, the other assigned GPU must be listed as unselected and excluded by the one-device `CUDA_VISIBLE_DEVICES` mask. Require at least 8 GiB free VRAM on the selected GPU, at least 4 GiB free disk, unchanged Kaggle Torch/CUDA, compatible pinned dependencies, public metadata connectivity and sufficient time. T4 x2 consumes a two-GPU allocation for the session; the 45-minute wall limit is not a one-GPU quota claim. Check Kaggle's quota display before proceeding and do not assume a single-GPU deduction. Keep at least 8 minutes for final export, download and shutdown. Stop if anything fails. Only after reviewing these results, set `RUN_COMPARISON = True` in the next cell and continue. No model or dataset weights are downloaded before the following preparation cell.
""")
        _set(cells[1], source)
        cells[0] = notebook["cells"][0]
    if platform == "colab":
        source = source.replace('Path("/kaggle/working")', 'Path("/content")')
        source = source.replace('shutil.disk_usage("/kaggle/working")', 'shutil.disk_usage("/content")')
        source = source.replace('"TENSORRAMP_EXECUTION_ENVIRONMENT"="kaggle"', '"TENSORRAMP_EXECUTION_ENVIRONMENT"="colab"')
        source = source.replace('TENSORRAMP_EXECUTION_ENVIRONMENT="kaggle"', 'TENSORRAMP_EXECUTION_ENVIRONMENT="colab"')
        source = source.replace('"execution_environment":"kaggle"', '"execution_environment":"colab"')
    _set(cells[1], source)
    source = _source(cells[3])
    source = source.replace('"llm_transfer","llm_dependencies","kaggle_pilot","kaggle_compat")',
                            '"llm_transfer","llm_dependencies","kaggle_pilot","kaggle_compat","cuda_comparison")')
    source = source.replace("phase3-kaggle-source.zip", "cuda-comparison-source.zip")
    if platform == "kaggle":
        source = source.replace(
            'archives = list(root.rglob("cuda-comparison-source.zip"))',
            'archives = list(root.rglob("cuda-comparison-source.zip"))\n'
            '    SOURCE_SHA256 = "fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998"\n'
            '    if archives and any(hashlib.sha256(path.read_bytes()).hexdigest()!=SOURCE_SHA256 for path in archives):\n'
            '        raise ValueError("Source ZIP SHA-256 mismatch; verify the private Dataset contents")')
    if platform == "colab":
        source = source.replace('DATASET_ROOT = "/kaggle/input/REPLACE_WITH_YOUR_PRIVATE_DATASET_PATH"',
            'from google.colab import files\nDATASET_ROOT = "/content/tensorramp-comparison-input"\n'
            'Path(DATASET_ROOT).mkdir(exist_ok=False)\n'
            'uploaded = files.upload()\n'
            'if set(uploaded) != {"cuda-comparison-source.zip"} or len(uploaded["cuda-comparison-source.zip"]) > 2*1024**2:\n'
            '    raise ValueError("Upload only the reviewed source ZIP")\n'
            '(Path(DATASET_ROOT)/"cuda-comparison-source.zip").write_bytes(uploaded["cuda-comparison-source.zip"])')
        source = source.replace('Path("/kaggle/input")', 'Path("/content")')
        source = source.replace("Choose one attached private Dataset below /kaggle/input",
                                "Choose the uploaded source directory below /content")
    _set(cells[3], source)
    source = _source(cells[7]).replace("RUN_PILOT", "RUN_COMPARISON")
    start = source.index("def recover_or_run(")
    end = source.index("def export_or_verify(", start)
    source = source[:start] + '''def verify_stage(output, expected_start, expected_step, expected_status):
    import json, math
    from tensorramp_ml.llm_artifacts import validate_llm_bundle
    telemetry_path=WORK/(output.name+".telemetry.json")
    if output.is_symlink() or telemetry_path.is_symlink() or not telemetry_path.is_file() or telemetry_path.stat().st_size>65536:
        raise RuntimeError("Stage evidence is incomplete or unsafe; preserve it and stop")
    _,result=validate_llm_bundle(output)
    if (result.starting_step,result.final_step,result.status)!=(expected_start,expected_step,expected_status):
        raise RuntimeError("Existing stage has unexpected lineage or completion; preserve it and stop")
    baseline_record=json.loads(BASELINE.read_text())
    if result.baseline!=baseline_record["evaluation"]:
        raise RuntimeError("Stage baseline differs from the frozen baseline; preserve it and stop")
    telemetry=json.loads(telemetry_path.read_bytes())
    expected_keys={"experiment_id","manifest_sha256","restore_seconds","restore_verified","checkpoint_seconds"}
    if (set(telemetry)!=expected_keys or telemetry["experiment_id"]!=str(result.experiment_id)
            or telemetry["manifest_sha256"]!=result.manifest_sha256
            or not isinstance(telemetry["checkpoint_seconds"],list)
            or any(not isinstance(item,dict) or set(item)!={"step","seconds"}
                   or type(item["seconds"]) not in (int,float) or not math.isfinite(item["seconds"])
                   or item["seconds"]<0 for item in telemetry["checkpoint_seconds"])
            or [item["step"] for item in telemetry["checkpoint_seconds"]]!=result.checkpoints):
        raise RuntimeError("Stage telemetry does not match the validated result")
    if expected_start:
        if (type(telemetry["restore_seconds"]) not in (int,float) or telemetry["restore_seconds"]<0
                or telemetry["restore_verified"]!=["adapter","optimizer","scheduler","scaler","rng","sampler"]):
            raise RuntimeError("Resumed stage lacks complete restoration evidence")
    elif telemetry["restore_seconds"] is not None or telemetry["restore_verified"]!=[]:
        raise RuntimeError("Unexpected restore evidence in fresh stage")
    return result
def recover_or_run(output, expected_start, expected_step, expected_status, *args):
    telemetry=WORK/(output.name+".telemetry.json")
    if output.exists() or telemetry.exists() or output.is_symlink() or telemetry.is_symlink():
        if not output.exists() or not telemetry.exists():
            raise RuntimeError("Partial stage exists; preserve evidence and stop rather than rerun")
        verify_stage(output,expected_start,expected_step,expected_status)
        print("Reusing validated completed stage:",output.name)
        return
    tr("run",MANIFEST,output,*args,"--telemetry",telemetry)
    verify_stage(output,expected_start,expected_step,expected_status)
def export_comparison_or_verify(target):
    import hashlib, tempfile
    def sha(path):
        h=hashlib.sha256()
        with path.open("rb") as stream:
            while chunk:=stream.read(1024*1024): h.update(chunk)
        return h.digest()
    if target.exists():
        if target.is_symlink() or not target.is_file():
            raise RuntimeError("Existing comparison archive is unsafe; preserve it and stop")
        with tempfile.TemporaryDirectory(dir=WORK) as temp:
            candidate=Path(temp)/"comparison.zip"
            bounded([sys.executable,"-m","tensorramp_ml.cuda_comparison","export",str(WORK),str(candidate)],ENV,reserve=480)
            if sha(candidate)!=sha(target):
                raise RuntimeError("Existing comparison archive differs from validated evidence; preserve it and stop")
    else:
        bounded([sys.executable,"-m","tensorramp_ml.cuda_comparison","export",str(WORK),str(target)],ENV,reserve=480)
''' + source[end:]
    _set(cells[7], source)
    _set(cells[11], '''BASELINE=WORK/"baseline.json"
if BASELINE.is_symlink():
    raise RuntimeError("Existing baseline is unsafe; preserve it and stop")
if not BASELINE.exists():
    tr("baseline",MANIFEST,BASELINE,"--approve-public-download")
elif not BASELINE.is_file() or BASELINE.stat().st_size>16*1024**2:
    raise RuntimeError("Existing baseline is unsafe; preserve it and stop")
baseline_check=r"""
import json,sys
from pathlib import Path
from tensorramp.domain import Manifest
from tensorramp_ml.llm_runtime import runtime_fingerprint
from tensorramp_ml.llm_spec import validate_llm_manifest
from tensorramp_ml.spec import digest
manifest=Manifest.model_validate_json(Path(sys.argv[1]).read_bytes())
config,_=validate_llm_manifest(manifest)
record=json.loads(Path(sys.argv[2]).read_bytes())
if (set(record)!={"manifest_sha256","runtime","evaluation"}
        or record["manifest_sha256"]!=digest(manifest.model_dump(mode="json"))
        or record["runtime"]!=runtime_fingerprint(config.device)
        or set(record["evaluation"])!={"validation","test","unseen"}):
    raise ValueError("Existing baseline does not match the approved manifest and runtime")
"""
bounded([sys.executable,"-c",baseline_check,str(MANIFEST),str(BASELINE)],ENV,reserve=180)
baseline=json.loads(BASELINE.read_bytes())
print("Validated baseline provenance and evaluation splits.")
print({k:v["summary"] for k,v in baseline["evaluation"].items()})
print("Remaining seconds:",int(DEADLINE-time.monotonic()))
''')
    source = _source(cells[13]).replace("tensorramp-phase3-kaggle-smoke.zip", "cuda-comparison-smoke.zip")
    source = source.replace(
        'recover_or_run(SMOKE,1,',
        'recover_or_run(SMOKE,0,1,"interrupted",')
    _set(cells[13], source)
    cells = cells[:14]
    cells += [
        _markdown("## 8. Fresh uninterrupted control, 0 to 8\n"),
        _code('''if not globals().get("SMOKE_PASSED",False): raise RuntimeError("Smoke has not passed")
FULL=WORK/"uninterrupted"
recover_or_run(FULL,0,8,"completed","--baseline",BASELINE,"--approve-public-download")
export_or_verify(FULL,WORKING/"cuda-comparison-uninterrupted.zip")
link(WORKING/"cuda-comparison-uninterrupted.zip")
'''),
        _markdown("## 9. Fresh interrupted path, 0 to 4\n"),
        _code('''MID=WORK/"interrupted"
recover_or_run(MID,0,4,"interrupted","--baseline",BASELINE,"--stop-at","4","--approve-public-download")
export_or_verify(MID,WORKING/"cuda-comparison-interrupted.zip")
link(WORKING/"cuda-comparison-interrupted.zip")
'''),
        _markdown("## 10. New-process restore and completion, 4 to 8\n"),
        _code('''FINAL=WORK/"resumed"
recover_or_run(FINAL,4,8,"completed","--resume",MID/"checkpoints/step-000004","--trust-local-checkpoint","--approve-public-download")
export_or_verify(FINAL,WORKING/"cuda-comparison-resumed.zip")
link(WORKING/"cuda-comparison-resumed.zip")
'''),
        _markdown("## 11. Validate, export privately, and stop the session\n"),
        _code('''COMBINED=WORKING/"cuda-comparison-result.zip"
bounded([sys.executable,"-m","tensorramp_ml.cuda_comparison","validate",str(WORK)],ENV,reserve=480)
export_comparison_or_verify(COMBINED)
link(COMBINED)
print("Download the archive, then stop and verify termination of the GPU session.")
print("Seconds before deadline:",max(0,int(DEADLINE-time.monotonic())))
'''),
    ]
    if platform == "colab":
        _set(cells[-1], _source(cells[-1]) + '\nfiles.download(str(COMBINED))\n')
    for cell in cells:
        if cell["cell_type"] == "code":
            cell["execution_count"], cell["outputs"] = None, []
    notebook["cells"] = cells
    return notebook


if __name__ == "__main__":
    print(build_package().relative_to(ROOT))
    for platform in ("kaggle", "colab"):
        suffix = "_approved_45m" if platform == "kaggle" else ""
        path = ROOT / f"notebooks/cuda_comparison_{platform}{suffix}.ipynb"
        with path.open("x") as stream:
            json.dump(build_notebook(platform), stream, indent=1)
            stream.write("\n")
        print(path.relative_to(ROOT))

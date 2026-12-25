"""Prepare the private, source-only Kaggle Dataset upload."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT/"artifacts"/"phase3-kaggle-source.zip"
PREFIX = "tensorramp-phase3-source"
paths = [
    "backend/tensorramp/__init__.py", "backend/tensorramp/domain.py", "backend/tensorramp/resource_contracts.py",
    "configs/phase3-qwen-pilot.json",
    *[f"ml/tensorramp_ml/{name}.py" for name in (
        "__init__", "spec", "artifacts", "training", "checkpoint", "compare",
        "llm_spec", "llm_data", "llm_eval", "llm_runtime", "llm_training",
        "llm_artifacts", "llm_checkpoint", "llm_runner", "llm_transfer", "llm_dependencies", "kaggle_pilot", "kaggle_compat",
    )],
]
def build_package(output=OUTPUT):
    output.parent.mkdir(exist_ok=True)
    records = {}
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for relative in paths:
            path = ROOT/relative
            if path.is_symlink() or not path.is_file():
                raise ValueError("Only reviewed regular source files may be packaged")
            data = path.read_bytes()
            records[relative] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            archive.writestr(f"{PREFIX}/{relative}", data)
        archive.writestr(f"{PREFIX}/SOURCE_MANIFEST.json", json.dumps({
            "schema_version": 1, "files": records,
        }, sort_keys=True))
    return output


if __name__ == "__main__":
    print(build_package().relative_to(ROOT))

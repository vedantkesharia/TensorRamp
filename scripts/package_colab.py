"""Build a source-only upload for the manually launched Colab notebook."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT/"artifacts"/"phase3-colab-source.zip"
paths = [ROOT/"backend/tensorramp/__init__.py", ROOT/"backend/tensorramp/domain.py", ROOT/"backend/tensorramp/resource_contracts.py",
         ROOT/"configs/phase3-qwen-pilot.json"]
paths += sorted((ROOT/"ml/tensorramp_ml").glob("*.py"))
OUTPUT.parent.mkdir(exist_ok=True)
with ZipFile(OUTPUT, "w", compression=ZIP_DEFLATED) as archive:
    for path in paths:
        archive.write(path, path.relative_to(ROOT).as_posix())
print(OUTPUT.relative_to(ROOT))

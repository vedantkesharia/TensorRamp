"""Explicit ZIP packaging and bounded, path-checked local extraction."""
import argparse
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path

from .llm_artifacts import MAX_BUNDLE, MAX_FILE, validate_llm_bundle


def export_bundle(root, output):
    _, result = validate_llm_bundle(root)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED) as archive:
        for name in ["result.json"] + [item.path for item in result.artifacts]:
            archive.write(root/name, name)


def import_archive(archive_path, output):
    if output.exists():
        raise FileExistsError(output)
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if len(entries) > 500 or sum(item.file_size for item in entries) > MAX_BUNDLE:
            raise ValueError("Oversized archive")
        names = [item.filename for item in entries]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate ZIP path")
        for item in entries:
            if (item.is_dir() or item.file_size <= 0 or item.file_size > MAX_FILE or
                stat.S_ISLNK(item.external_attr >> 16) or not (
                    item.filename in {"manifest.json", "selection.json", "result.json"} or
                    re.fullmatch(r"checkpoints/step-[0-9]{6}/(?:checkpoint\.json|state\.pt|adapter_model\.safetensors|adapter_config\.json)", item.filename)
                )):
                raise ValueError("Unsafe ZIP entry")
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".bundle-", dir=output.parent))
        try:
            for item in entries:
                path = staging/item.filename
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, path.open("xb") as target:
                    remaining = item.file_size
                    while chunk := source.read(min(1024**2, remaining+1)):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ValueError("ZIP expanded beyond declared size")
                        target.write(chunk)
                    if remaining:
                        raise ValueError("Incomplete ZIP file")
            validate_llm_bundle(staging)
            staging.rename(output)
        finally:
            if staging.exists():
                shutil.rmtree(staging)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["export", "unpack"])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    (export_bundle if args.command == "export" else import_archive)(args.source, args.output)

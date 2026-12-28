"""Build the CUDA worker image on the GPU host itself. Without --approve-download it only lists what would be fetched.

Refuses to build anywhere but on 64-bit x86 Linux: building it elsewhere would download gigabytes that cannot be checked there.
"""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from build_llm_cpu_worker import SOURCES as SHARED

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "docker/cuda-worker"
SOURCES = (*SHARED, "ml/tensorramp_ml/cuda_worker.py")
FREE_BYTES = 40 * 10**9  # wheels, their unpacked size (about twice as much, not measured) and layers


def plan():
    downloads = json.loads((PACKAGE / "downloads.json").read_text())
    base = re.search(r"^FROM (\S+)$", (PACKAGE / "Dockerfile").read_text(), re.M).group(1)
    return {"base_image": base, "python_packages": len(downloads["wheels"]), "package_bytes": downloads["total_bytes"],
            "platform": downloads["platform"], "cuda": "12.8", "minimum_free_bytes": FREE_BYTES}


def fill(context):
    """The build context. The image keeps these modes, and training runs as another user, who must be able to read the files."""
    before = os.umask(0o022)  # worker.sh sets 077
    try:
        for name in ("Dockerfile", "requirements.lock"):
            shutil.copyfile(PACKAGE / name, context / name)
        for name in SOURCES:
            (context / "source" / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, context / "source" / name)
    finally:
        os.umask(before)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="tensorramp-cuda-worker:local")
    parser.add_argument("--approve-download", action="store_true", help="the listed download was approved for this machine")
    options = parser.parse_args(argv)
    print(json.dumps(plan(), indent=2))
    if not options.approve_download:
        return
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise SystemExit("The CUDA image is built only on the x86_64 Linux GPU host")
    if not re.fullmatch(r"tensorramp-cuda-worker:[a-z0-9][a-z0-9_.-]{0,80}", options.tag):
        raise SystemExit("Invalid project-local image tag")
    if shutil.disk_usage(ROOT).free < FREE_BYTES:
        raise SystemExit("Not enough free disk space")
    with tempfile.TemporaryDirectory(prefix="tensorramp-cuda-") as directory:
        fill(Path(directory))
        subprocess.run(["docker", "build", "--platform", "linux/amd64", "--tag", options.tag, directory], check=True)
    print(subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", options.tag],
                         capture_output=True, text=True, check=True).stdout.strip())


if __name__ == "__main__":
    main()

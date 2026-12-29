"""Build the CPU training image from public packages, on the machine that will use it. Without --approve-download it only shows the plan."""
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
PACKAGE = ROOT / "docker/cpu-lora-worker"
SOURCES = ("backend/tensorramp/__init__.py", *SHARED)
TAG = "tensorramp-cpu-worker:lora-py312"
MACHINES = {"x86_64": ("linux/amd64", 299_084_032), "arm64": ("linux/arm64", 208_398_970), "aarch64": ("linux/arm64", 208_398_970)}
FREE_BYTES = 6 * 10**9


def plan():
    target, size = MACHINES[platform.machine()]
    return {"base_image": re.search(r"^FROM (\S+)$", (PACKAGE / "Dockerfile").read_text(), re.M).group(1), "platform": target, "package_bytes": size,
            "minimum_free_bytes": FREE_BYTES}


def fill(context):
    """The build context: the reviewed list of files and nothing else. Training runs as another user, who must be able to read them."""
    before = os.umask(0o022)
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
    parser.add_argument("--tag", default=TAG)
    parser.add_argument("--approve-download", action="store_true", help="the listed download was approved for this machine")
    options = parser.parse_args(argv)
    if platform.machine() not in MACHINES:
        raise SystemExit("There are no packages for this processor")
    print(json.dumps(plan(), indent=2))
    if not options.approve_download:
        return
    if not re.fullmatch(r"tensorramp-cpu-worker:[a-z0-9][a-z0-9_.-]{0,80}", options.tag):
        raise SystemExit("Invalid project-local image tag")
    if shutil.disk_usage(ROOT).free < FREE_BYTES:
        raise SystemExit("Not enough free disk space")
    with tempfile.TemporaryDirectory(prefix="tensorramp-cpu-") as directory:
        os.chmod(directory, 0o755)
        fill(Path(directory))
        subprocess.run(["docker", "build", "--platform", plan()["platform"], "--tag", options.tag, directory], check=True)
    print(subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", options.tag], capture_output=True, text=True, check=True).stdout.strip())


if __name__ == "__main__":
    main()

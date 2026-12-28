"""A SIMULATED NVIDIA worker host. No GPU, driver or NVIDIA container runtime is involved in anything that uses this file.

Files in one directory play the driver tool, the process table and the container runtime. The XML follows the structure
of published `nvidia-smi -q -x` output of a Tesla T4. Observations are always reported as source "simulated", which the
control plane accepts only for pools created as simulated.
"""
import json
import os
import sys
from pathlib import Path

from tensorramp.nvidia import NvidiaHost

GIB = 1024**3
T4 = "GPU-00000000-5111-4111-8111-000000000001"
OTHER = "GPU-00000000-5111-4111-8111-000000000002"
IMAGE = "sha256:" + "c" * 64
APPROVED = {"uuid": T4, "model": "Tesla T4", "total_bytes": 15360 * 1024**2, "compute_capability": "7.5"}
TESTS = Path(__file__).resolve().parent

SMI = '''import json, os, sys
from pathlib import Path
root = Path({root!r}); state = json.loads((root / "state.json").read_text())
if state.get("broken"): sys.exit(9)
visible = sys.argv[sys.argv.index("-i") + 1] if "-i" in sys.argv else os.environ.get("SIMULATED_VISIBLE_GPU")
gpus = [g for g in state["gpus"] if visible in (None, g["uuid"])]
if "-x" not in sys.argv:
    names = next(a for a in sys.argv if a.startswith("--query-gpu=")).split("=")[1].split(",")
    values = lambda g: {{"uuid": g["uuid"], "name": g["model"], "compute_cap": g["cap"], "driver_version": state["driver"],
                        "index": str(state["gpus"].index(g)), "memory.used": f"{{g['used']}} MiB",
                        "memory.total": f"{{g['total']}} MiB", "memory.free": f"{{g['total'] - g['used']}} MiB"}}
    text = "\\n".join(", ".join(values(g)[n] for n in names) for g in gpus)
    print(text.replace(" MiB", "") if "nounits" in " ".join(sys.argv) else text); sys.exit()
running = [json.loads(p.read_text()) for p in (root / "containers").glob("*.json")]
def one(g):
    pids = g["pids"] + [c["pid"] for c in running if c["status"] == "running" and g["uuid"] in c["computes_on"]]
    listed = "".join(f"<process_info><pid>{{p}}</pid><type>C</type><used_memory>300 MiB</used_memory></process_info>" for p in pids)
    return f"""<gpu id="0"><product_name>{{g['model']}}</product_name>
<mig_mode><current_mig>{{g['mig']}}</current_mig><pending_mig>{{g['mig']}}</pending_mig></mig_mode><uuid>{{g['uuid']}}</uuid>
<fb_memory_usage><total>{{g['total']}} MiB</total><reserved>0 MiB</reserved><used>{{g['used']}} MiB</used><free>{{g['total'] - g['used']}} MiB</free></fb_memory_usage>
<compute_mode>{{g['mode']}}</compute_mode><utilization><gpu_util>{{g['busy']}} %</gpu_util></utilization>
<ecc_errors><volatile><sram_uncorrectable>0</sram_uncorrectable><dram_uncorrectable>{{g['ecc']}}</dram_uncorrectable></volatile></ecc_errors>
<retired_pages><pending_blacklist>No</pending_blacklist><pending_retirement>No</pending_retirement></retired_pages>
<remapped_rows>N/A</remapped_rows><processes>{{g['listing'] or listed}}</processes></gpu>"""
print(f"""<?xml version="1.0" ?>
<!DOCTYPE nvidia_smi_log SYSTEM "nvsmi_device_v12.dtd">
<nvidia_smi_log><driver_version>{{state['driver']}}</driver_version><cuda_version>{{state['cuda']}}</cuda_version>
<attached_gpus>{{len(gpus)}}</attached_gpus>{{''.join(map(one, gpus))}}</nvidia_smi_log>""")
'''


def device(uuid=T4, **changes):
    return {"uuid": uuid, "model": "Tesla T4", "cap": "7.5", "total": 15360, "used": 3, "mig": "N/A", "mode": "Default",
            "ecc": 0, "busy": 0, "pids": [], "listing": "", **changes}


class SimulatedHost(NvidiaHost):
    source = "simulated"

    def __init__(self, root):
        self.root = Path(root)
        self.smi, self.proc = str(self.root / "bin/nvidia-smi"), self.root / "proc"

    @classmethod
    def create(cls, root, *devices, driver="570.86.15", cuda="12.8"):
        host = cls(root)
        for name in ("bin", "containers", "proc/sys/kernel/random"):
            (host.root / name).mkdir(parents=True)
        (host.root / "smi.py").write_text(SMI.format(root=str(host.root)))
        for name, source in (("nvidia-smi", f'#!/bin/sh\nexec "{sys.executable}" -I "{host.root}/smi.py" "$@"\n'),
                             ("docker", f'#!/bin/sh\nexec "{sys.executable}" "{TESTS}/simulated_docker.py" "{host.root}" "$@"\n')):
            path = host.root / "bin" / name
            path.write_text(source)
            path.chmod(0o755)
        host.reboot("first")
        host.process(1, "0::/init.scope")
        host.write({"driver": driver, "cuda": cuda, "gpus": list(devices) or [device()]})
        return host

    def write(self, state):
        temporary = self.root / "state.tmp"
        temporary.write_text(json.dumps(state))
        os.replace(temporary, self.root / "state.json")

    def change(self, uuid=T4, **changes):
        state = json.loads((self.root / "state.json").read_text())
        next(gpu for gpu in state["gpus"] if gpu["uuid"] == uuid).update(changes)
        self.write(state)

    def set(self, **changes):
        self.write({**json.loads((self.root / "state.json").read_text()), **changes})

    def reboot(self, name):
        (self.proc / "sys/kernel/random/boot_id").write_text(name)

    def process(self, pid, group):
        (self.proc / str(pid)).mkdir(exist_ok=True)
        (self.proc / str(pid) / "cgroup").write_text(group + "\n")

    def end(self, pid):
        (self.proc / str(pid) / "cgroup").unlink()
        (self.proc / str(pid)).rmdir()


def cuda_manifest(cpu_manifest, *, vram_bytes=4 * GIB, cpu_millicores=1000, ram_bytes=GIB):
    """The generated workload of an existing CPU test manifest, for one GPU."""
    from tensorramp.domain import Manifest
    from tensorramp_ml.llm_contract import make_generated_cuda_manifest
    value = cpu_manifest if isinstance(cpu_manifest, Manifest) else Manifest.model_validate(cpu_manifest)
    return make_generated_cuda_manifest(value, cpu_millicores=cpu_millicores, ram_bytes=ram_bytes,
                                        vram_bytes=vram_bytes).model_dump(mode="json")

"""Runs the real CUDA worker entry point on the CPU, with the few torch functions that need a GPU replaced. SIMULATED."""
import os
import sys
from types import SimpleNamespace

import torch

UUID, TOTAL = os.environ.get("SIMULATED_VISIBLE_GPU") or os.environ["CUDA_VISIBLE_DEVICES"], 15360 * 1024**2
torch.version.cuda = "12.8"
torch.backends.cudnn.version = lambda: 90100
for name, value in dict(
        is_available=lambda: True, device_count=lambda: 1, get_device_capability=lambda *_: (7, 5),
        get_device_properties=lambda *_: SimpleNamespace(name="Tesla T4", uuid=UUID, total_memory=TOTAL),
        mem_get_info=lambda *_: (TOTAL - 1024**2, TOTAL), is_bf16_supported=lambda **_: False,
        reset_peak_memory_stats=lambda: None, max_memory_allocated=lambda: 1024**2, max_memory_reserved=lambda: 2 * 1024**2,
        synchronize=lambda: None, manual_seed_all=lambda _: None, get_rng_state_all=lambda: [torch.zeros(4, dtype=torch.uint8)],
        set_rng_state_all=lambda _: None).items():
    setattr(torch.cuda, name, value)
make, move, autocast = torch.tensor, torch.nn.Module.to, torch.autocast


def on_cpu(options):
    return {**options, **({"device": "cpu"} if options.get("device") == "cuda" else {})}


torch.tensor = lambda *args, **options: make(*args, **on_cpu(options))
torch.nn.Module.to = lambda self, *args, **options: move(self, *args, **on_cpu(options))
torch.autocast = lambda device_type, **options: autocast("cpu", **options)

if sys.argv[1:2] == ["probe"]:
    from tensorramp_ml.cuda_fixture_check import main  # noqa: E402
else:
    from tensorramp_ml.cuda_worker import main  # noqa: E402

main()

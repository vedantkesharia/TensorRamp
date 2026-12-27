# 0035: Native CUDA worker and proof of GPU release

**Accepted and implemented 2026-12-27. Tested with simulated devices only.** Completes steps 4 and 5 of decision 0034 in code; GPU verification is pending.

## Decision

- **A GPU worker is a remote pool with approved devices.** Admission, dispatch, fencing, quotas and budgets are the existing code. There is no second control plane.
- **Off by default, three separate permissions:** approved UUID, server option, agent option.
- **The agent on the host is the only source** of device facts. Reports by the workload are checked but never decide.
- **Release needs evidence**, stored in `gpu_releases` and enforced by a PostgreSQL trigger (migration 0033).
- **Contract by extension:** the files whose hashes are part of the vLLM evidence stay unchanged. `llm_contract.py` adds the generated CUDA workload beside them.
- **Only the small generated FP16 LoRA job is accepted.** Pretrained LoRA and QLoRA stay refused until their path has been tested.

## Reasons and rejected options

| Rejected | Because |
|---|---|
| `CUDA_VISIBLE_DEVICES` for isolation | A workload can change it |
| "GPU memory is empty" as proof | A paused workload can return |
| Releasing after a long timeout | Time proves nothing about a process |
| Killing foreign processes, GPU reset | Would harm other users of the machine |
| A command that forces a release | Nothing could check the claim behind it |
| NVIDIA's CUDA base image | Sets `NVIDIA_VISIBLE_DEVICES=all`; torch already contains its CUDA libraries |
| NVML bindings | One more dependency; `nvidia-smi` comes with the driver. Its XML format is not guaranteed, so unknown output is refused |

## Consequences

- A machine that never returns keeps its GPU quarantined for ever.
- Recovery needs the same GPU and driver.
- A process that uses more than 1 GiB outside TensorRamp blocks the device.
- The administrator of a worker machine stays trusted.

Use: `../CUDA_WORKER.md`.

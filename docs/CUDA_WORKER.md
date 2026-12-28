# Native CUDA worker

**For the AWS session use `AWS_GPU_RUNBOOK.md`.** It has the exact commands; operator commands go through `control-plane.sh operate`.

How a Linux machine with an NVIDIA GPU runs managed TensorRamp training, and how its GPU is given back safely.

**Status (2026-12-27): no GPU has run this code.** Everything below was tested with a simulated NVIDIA host.

| Capability | Implemented | Tested | GPU-verified |
|---|---|---|---|
| GPU discovery and health checks | Yes | Simulated; parser also run on seven published `nvidia-smi` samples | Pending |
| Exclusive reservation, quotas, budget, fencing | Yes | Locally verified on PostgreSQL with simulated devices | Pending |
| Container restrictions | Yes | Arguments and refusals only; no NVIDIA runtime here | Pending |
| Termination and reclamation | Yes | Simulated devices; removal also with a real CPU container | Pending |
| Managed FP16 LoRA, small generated model | Yes | Simulated: real agent, real training code, on the CPU | Pending |
| Recovery from a checkpoint on the same GPU | Yes | Simulated; same adapter hash as the uninterrupted run | Pending |
| Managed LoRA with the pretrained model | Refused | - | Pending: needs a model download and a tested path into the container |
| Managed QLoRA | Contract only; refused | Contract tests | Pending |
| GPU preemption | Disabled | Refusal tested | Pending |
| CUDA image | Package exists | Never built | Pending |

The Kaggle runs were manual. They do not verify any row above. The training program of the generated job alone passed on a real T4 (`CUDA_FIXTURE_EVIDENCE.md`).

## Runtime classes

| Class | Name in the code | State |
|---|---|---|
| Native CPU | `macos-sandbox` | Local only |
| Isolated CPU container | `linux-container`, `resource-cpu` | Local and remote |
| Simulated GPU | `simulated-nvidia` pools | Tests only |
| Physical NVIDIA GPU | `nvidia-container` | Remote agent on Linux only, off by default |
| Anything else | - | Refused |

A GPU job is never moved to a CPU. If no GPU qualifies, it waits.

## Three separate permissions

A GPU is used only if all three are given:

1. **Operator approves the device:** `remote_admin add-pool --gpus FILE` with its full UUID.
2. **Control plane:** `remote_server --enable-physical-gpu`. Without it GPU jobs stay queued. Reclaiming never depends on it.
3. **Worker:** `worker_agent run --enable-physical-gpu --gpu-image-id sha256:...`.

## What the agent checks

The agent runs `/usr/bin/nvidia-smi` on the host every 20 seconds and reports the result. Training code has no part in this.

- **Recorded:** UUID, model, memory, driver, supported CUDA version, compute capability, health, duty cycle, number of processes.
- **Refused:** MIG, prohibited compute mode, memory errors, compute capability below 7, a driver older than the image's CUDA version, unknown or foreign processes, more than 1 GiB in use, duplicate or shortened UUIDs, a model or size different from what was approved.
- **All or nothing:** if the output contradicts itself, no device of that machine is usable.
- **Freshness:** an observation older than 60 seconds does not count.

**Runtime generation** is a hash of the machine's boot ID, the Docker daemon's ID and the driver version. It changes with a reboot, so evidence from before it is no longer accepted.

## Isolation

The container gets one device through `--gpus device=UUID`. The NVIDIA runtime then adds only that device to the container's kernel device rules. `CUDA_VISIBLE_DEVICES` is not used for this.

It also has: no network, a read-only root, no capabilities, no new privileges, the agent's non-root user, limits on CPU, memory and processes, one private staging directory. It has no Docker socket, credential, key or database address. The agent compares what Docker recorded with this list before it starts the container.

- Images that set `NVIDIA_VISIBLE_DEVICES` are refused. NVIDIA's own CUDA images set it to `all`.
- GPU memory cannot be limited per container. Exclusive use of the whole GPU is the limit.

## When is a GPU free again?

**An expired lease, a lost connection or a dead agent never frees a GPU.** Release needs a report from the same agent, for the same attempt, fencing token, reservation, container, device and current runtime generation, that:

1. the container is gone, according to the same Docker daemon that created it;
2. no process of that container is left in the host's process table;
3. no process uses the device;
4. at most 1 GiB is in use. This is only an extra condition: **an empty GPU proves nothing**, because a paused workload may hold no memory.

PostgreSQL refuses to end a claimed GPU reservation without this record, whatever the application does.

| State | Meaning |
|---|---|
| `reserved`, `starting`, `running` | Normal use |
| `state unknown` | The lease ended; nothing is known about the workload |
| `termination requested` | The agent must remove the container |
| `workload ended, device not confirmed` | Container gone, device not yet clear |
| `quarantined, state unknown` / `quarantined, workload ended` | Waiting for proof; the GPU stays blocked |
| `safe to release`, `released` | Proven |

| Failure | What happens |
|---|---|
| Training or container crashes | The agent proves the end; the GPU is free again |
| Agent crashes and restarts | It finds its old container, removes it and reports |
| Connection lost | The agent stops the workload itself before its lease ends. The GPU stays held until it reports |
| Container cannot be removed, or a process survives | Quarantine; the agent keeps trying |
| Another program uses the GPU | Quarantine. **It is never killed and the GPU is never reset** |
| Device disappears | `missing`; its reservation stays held |
| Machine rebooted | Reported under the new generation |
| Machine lost for good | The GPU stays quarantined for ever. No command overrides this |

**Limits**

- The administrator of a worker machine is trusted. They could report a false removal.
- A replaced worker identity cannot take over a GPU that an older identity registered.
- The host must show all processes. A process table mounted with `hidepid` for the agent's user is treated as unknown.

## Recovery and numerical equality

Checkpoints record the GPU's UUID and the driver. A job resumes only on the **same GPU with the same driver and libraries**. Otherwise it fails instead of continuing with unknown differences.

Four different claims, never to be mixed:

| Claim | State |
|---|---|
| Optimizer, scheduler, scaler, random state and position are restored | Tested on CPU |
| Training continues after the restore | Tested on CPU |
| Results are equal within a tolerance | Tested on CPU; on a GPU pending |
| Results are identical bit for bit | Seen on CPU; **not promised on a GPU** |

**Answered on 2026-12-28:** the FP16 loss scaler starts high, which could have overflowed with this tiny random model. On a real T4 it did not; the largest gradient was a fifth of the limit.

## What has to be fetched for a GPU host

Nothing was downloaded. Every item needs approval.

| Item | Version | Size | Pinned by |
|---|---|---:|---|
| Base image | `python:3.12-slim-bookworm` | not measured | Digest in `docker/cuda-worker/Dockerfile` |
| 69 Python packages for the image, among them torch 2.8.0 with CUDA 12.8 | `docker/cuda-worker/requirements.lock` | 4.02 GB | SHA-256 each |
| 30 Python packages for agent and control plane | `docker/cuda-worker/host-requirements.lock` | 18 MB | SHA-256 each |

- **Disk:** 40 GB free is required for the build. The unpacked size is an estimate.
- **Host:** x86_64 Linux, Python 3.12, Docker with the NVIDIA Container Toolkit, a driver that supports CUDA 12.8. Drivers for CUDA 12 start at version 525; `nvidia-smi` must show 12.8 or newer.
- **Permissions:** a normal user that may use Docker. That is nearly equal to root, so use a machine for this purpose only.
- **Not checked:** whether the package list installs on Linux. `pip check` runs during the build.

## Validation on a real GPU

**Do this only in an approved session.** `scripts/cuda_validation.py` refuses to run without `--physical-gpu-approved`. The cloud part is in `AWS_GPU_VALIDATION_PLAN.md`.

Set `PYTHONPATH=backend:ml` everywhere. `P=.venv/bin/python`.

**1. Prepare both machines**

```sh
python3.12 -m venv .venv
.venv/bin/pip install --only-binary=:all: --require-hashes -r docker/cuda-worker/host-requirements.lock
```

**2. Worker: check and build**

```sh
$P -m tensorramp.worker_agent gpus > gpus-seen.json          # changes nothing
$P scripts/cuda_validation.py --physical-gpu-approved host --output evidence
$P scripts/build_cuda_worker.py                              # only lists the download
$P scripts/build_cuda_worker.py --approve-download           # prints the image ID
$P scripts/cuda_validation.py --physical-gpu-approved isolation --image-id IMAGE --gpu UUID --output evidence
```

The isolation check starts one container. It compares the GPU inside with the approved UUID and tries to see other GPUs, use the network and write to the root. Then it stops the container by force and waits for proof that the GPU is free. **Stop the session if it fails.**

**3. Control plane**

Follow "Set up" in `REMOTE_WORKERS.md`, with these differences:

- Issue the server certificate for the private address.
- Start the server with `--host PRIVATE_ADDRESS --private-network --enable-physical-gpu`. Public, link-local and wildcard addresses are still refused.
- `add-pool ... --cpu-millicores 2000 --ram-bytes 8589934592 --image-id IMAGE --gpus approved.json`. The file holds the `devices` list from `gpus-seen.json`, with only the device to be used.

**4. Worker: run the agent**

```sh
$P -m tensorramp.worker_agent run --identity ... --server https://PRIVATE_ADDRESS:9443 --staging ... \
  --enable-physical-gpu --gpu-image-id IMAGE --checkpoint-pause-seconds 5   # the pause leaves time for the drills
```

**5. Jobs and drills, one at a time**

Start each job with `cuda_validation.py --physical-gpu-approved submit --group-id GROUP`. Save its evidence with `evidence --job-id JOB --output evidence`.

| Drill | Do | Expected |
|---|---|---|
| Normal run | Nothing | `succeeded`, one release record |
| Agent crash | `kill -9` the agent after a checkpoint, start it again | Old container removed, GPU proven free, second attempt with a higher token resumes |
| Container crash | `docker kill` this job's container | Same, without waiting for the lease |
| Lost connection | `deploy/aws/worker.sh block 150 ADDRESS`: drops the packets on the worker itself and restores them on its own. Changing the security group does **not** work: AWS lets open connections continue | Workload stops before its lease ends; GPU held until the agent reports |
| Foreign process | Start a second, own CUDA container while a job runs | Release waits; after you stop that container, the GPU is released |
| Second job | Submit two jobs together | The second waits; both never run at once |

**6. Finish**

1. Stop the agent with `SIGTERM` and wait for its exit.
2. Check that no container with the label `org.tensorramp.agent` is left, and that `remote_admin list` and the evidence show no held reservation.
3. Copy `evidence/` away and compare the printed SHA-256 values.
4. `remote_admin revoke --agent-id AGENT`, then delete the identity, invitation and CA directories.

**Pass:** host and isolation reports say `passed`; every job's evidence says `passed` and `hardware_evidence: true`; every drill ended as expected; no GPU stays reserved. Anything less is partial and is reported as partial.

## Tests

| File | Contents |
|---|---|
| `tests/test_nvidia_host.py` | Discovery, health, container arguments and refusals, workload contract |
| `tests/test_gpu_workers.py` | Admission, evidence, database rules, crash recovery with a real agent |
| `tests/test_cuda_validation.py` | The validation script and the image package |

`tests/gpu_support.py`, `simulated_docker.py` and `simulated_cuda_workload.py` play the machine. Their observations carry the source `simulated`, which the control plane never mixes with real ones, the GPU panels never show, and the evidence export marks as `hardware_evidence: false`.

Decision: `decisions/0035-native-cuda-worker.md`.

## Sources

[NVIDIA Container Toolkit, Docker](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/docker-specialized.html), [CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/), [Docker GPU access](https://docs.docker.com/engine/containers/gpu/).

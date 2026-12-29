# Release plan without a managed GPU

**Decision by the owner, 2026-12-29: the AWS account stays on the Free plan for the current scope of the project.** No upgrade, no GPU machine; the approved quota of 4 vCPU stays unused. Decision 0042. **TensorRamp has never managed a job on a physical GPU, and this release will say so.**

## What the release claims

| Class | What belongs to it |
|---|---|
| **Implemented**, not run in its real place | CUDA image, GPU worker setup; the newest parts of the Helm charts |
| **Locally verified** (one Mac) | Scheduling, fencing, recovery, checkpoints, console, roles, backup, alerts, CPU pods on a local cluster (charts of 2026-12-27) |
| **Cloud-verified, CPU** | Installation, the whole chain, restart and hard reset on **one** machine (`AWS_CPU_REHEARSAL.md`); control plane and worker on **two** machines with five faults, quarantine, alerts and restore (`AWS_DISTRIBUTED_PLAN.md`) |
| **GPU-verified by hand** | LoRA against QLoRA, vLLM benchmark, FP16 stability, killed and resumed training equal bit by bit. On Kaggle, outside TensorRamp's control |
| **Simulated** | GPU discovery, reservation, quarantine, release, GPU alerts |
| **Not verified** | Every managed GPU job: isolation, exact UUID, recovery, release, managed LoRA, QLoRA, serving; GPUs on Kubernetes |

No earlier criterion was lowered: `PROJECT_ACCEPTANCE.md`, section 5, stays open as it was. The release has its own, smaller list.

## Release criteria

| | Criterion | State |
|---|---|---|
| R1 | Installation by the guide on an empty Linux machine | **Done** 2026-12-29 |
| R2 | Control plane and worker on two machines, all stages of `AWS_DISTRIBUTED_PLAN.md` | **Done** 2026-12-29 |
| R3 | The present Helm charts installed, drilled, backed up, restored and removed | **Open; the local part needs approval**, below |
| R4 | Scan for known vulnerabilities; every serious finding fixed or explained | **Needs approval**, `SECURITY_REVIEW.md` |
| R5 | Review by somebody who did not write the code | **Open**, `REVIEW_PACKAGE.md` |
| R6 | Full regression and browser suite on the released code | Repeat on the final commit |
| R7 | README, console and documents name what is simulated or unverified | Done; check again at the end |
| R8 | No secret or private file can enter Git | Checked by `test_repository_hygiene.py` at every run |
| R9 | **A complete real end-to-end TensorRamp demonstration has been successfully rehearsed, recorded and reviewed** | Runbook and separate environment ready: `DEMO_RUNBOOK.md`. **Not recorded.** Comes after R3, R5 and R6 |

**Without R5 the release may only be called "reviewed internally".** Without R3 the charts are called experimental.

## Kubernetes in the cloud (R3)

**Not in the same session as the two machines.** Both runs would want the same ports, disk and memory, a failure could no longer be traced to one of them, and the cluster is not ready:

| Missing | Why it matters |
|---|---|
| Images for x86-64 | The locks of `docker/control-plane` and `docker/mlflow` are for ARM64 and Python 3.11. x86-64 locks for Python 3.12 exist and can be used |
| Frontend image | Never built |
| The present charts | Console, alerts, backup and restricted roles were rendered, never installed. **Faults should show up on the Mac, where they cost nothing** |
| Tool | `scripts/kubernetes_local.py` knows only the local cluster |

1. **On the Mac, $0, needs approval.** Exact proposal: `KUBERNETES_PLAN.md`, "Next local run".
2. **Then one AWS session, separately approved:** two `m7i-flex.large`, self-managed [k3s](https://docs.k3s.io/release-notes/v1.36.X) of the same Kubernetes line (1.36), control plane on one node, agent on the other. No EKS. Expected 2 hours, **about $0.50**; limit 3 hours, $2. Needed between the nodes: [TCP 6443 and UDP 8472](https://docs.k3s.io/installation/requirements), and TCP 10250. To be settled in step 1: whether k3s enforces our network rules and the limit of processes per pod.

GPU pods stay unverified whatever these runs show.

## Kaggle

**No further run is needed, and a notebook does not become a worker.** Reasons:

- The worker's guarantees need its own container runtime and a view of the host's processes. A notebook is itself a container and offers neither, so reservation, isolation and release could not be proven. What remains is running training code, and that is already shown.
- The notebook would have to reach the control plane, which has no public address on purpose. A tunnel would give that up.
- **The useful connection exists:** archives are checked offline, registered with hashes and shown as *run by hand*, in the console and in MLflow.

A new run is justified only if the model, the locked packages or the CUDA worker's training program change.

## Demonstration and video (R9)

`DEMO_RUNBOOK.md`: a 7-minute video of the browser workflow with a real CPU job, a killed container and its recovery, then the recorded Kaggle, AWS and Kubernetes evidence, each named for what it is. It runs in the environment `demo` (`scripts/demo.py`), apart from the development data. A video goes public only if the owner decides so.

## Order

1. ~~Two machines on AWS (R2)~~, done. 2. Charts on the Mac. 3. Charts on AWS (R3). 4. Scans (R4), possible at any time. 5. Independent review (R5). 6. Final regression (R6). 7. Rehearse, record and review the video (R9). Then release.

**Cost of what is left: about $0.50; limit $2.** Managed GPU work returns only if the owner decides on another machine with a GPU: `GPU_ROADMAP.md`.

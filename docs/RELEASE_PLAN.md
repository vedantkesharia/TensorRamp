# Release plan without a managed GPU

**Decision by the owner, 2026-12-29: the AWS account stays on the Free plan for the current scope of the project.** No upgrade, no GPU machine; the approved quota of 4 vCPU stays unused. Decision 0042. **TensorRamp has never managed a job on a physical GPU, and this release will say so.**

**Approved, 2026-12-31:** Codex approved commit `7ed96773a8b055bef4fa2e311e59806ff57a8bca` for the agreed **private, operator-controlled CPU release** and closed the last two blockers. **Application development is frozen.** Open is only R9, the video. Later commits may change documents and pictures only; a change of code needs R6 again.

## What the release claims

| Class | What belongs to it |
|---|---|
| **Implemented**, not run in its real place | CUDA image, GPU worker setup; the newest parts of the Helm charts |
| **Locally verified** (one Mac) | Scheduling, fencing, recovery, checkpoints, console, roles, backup, alerts, CPU pods on a local cluster (present charts, 2026-12-30) |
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
| R3 | The present Helm charts installed, drilled, backed up, restored and removed | **Done:** local 2026-12-29, two AWS machines 2026-12-30, there after repairs and repeated stages. **Repeated locally on 2026-12-30: 19 of 19 drills; on 2026-12-31 with the last repairs: 11 of 11 chosen drills, among them the upgrade; after the two last corrections 10 of 10** |
| R4 | Scan for known vulnerabilities; every serious finding fixed or explained | Scans **done** 2026-12-30. **It cannot be said that every serious finding is resolved:** grouped advisories are not determined and the final images were not scanned. Accepted for the private CPU scope: `SECURITY_REVIEW.md` |
| R5 | Review by somebody who did not write the code | First review by Codex done; corrections made; every finding compared: 8 closed, 5 partly, 2 accepted, 1 not addressed, after three gaps were repaired on 2026-12-31. **Follow-up review: hold, three blockers. All three repaired on 2026-12-31; Codex closed one; the other two were incomplete and were completed. Done 2026-12-31: Codex closed these two as well and approved commit `7ed9677` for the private CPU scope.** Reported by the owner; `SECURITY_REVIEW.md` |
| R6 | Full regression and browser suite on the released code | Passed 2026-12-30 on the code of commit `fffb539` (`TESTING.md`); again on 2026-12-30 on the application code of commit `e9b0256`, with all corrections: 1,057 and 97; one earlier run had a failure without a known cause (`TESTING.md`). Again on 2026-12-31 with the three repairs: 1,095 and 97. After the follow-up review: 1,117 and 97, on `900a5bc` plus the removal of one unused import. After the two last corrections: 1,127 and 97. **Repeat only if code changes again** |
| R7 | README, console and documents name what is simulated or unverified | Done; check again at the end |
| R8 | No secret or private file can enter Git | Checked by `test_repository_hygiene.py` at every run |
| R9 | **A complete real end-to-end TensorRamp demonstration has been successfully rehearsed, recorded and reviewed** | Runbook and separate environment ready: `DEMO_RUNBOOK.md`, prepared and walked through by script on 2026-12-31. **Not yet rehearsed by a person, not recorded.** R3, R5 and R6 are done |

**Without R5 the release may only be called "reviewed internally".** Without R3 the charts are called experimental.

## Kubernetes in the cloud (R3)

1. **On the Mac: done** on 2026-12-29. Results: `TESTING.md`; use: `KUBERNETES_RUNBOOK.md`.
2. **Two machines in AWS with k3s: done** on 2026-12-30, about $0.27. k3s enforces our network rules and the limit of processes per pod. Results and faults: `AWS_KUBERNETES_PLAN.md`.

**After the review (2026-12-30):** the gap after the last checkpoint is closed, and rules, backup and agent accounts of the charts were changed (decision 0044). **The runs above did not contain these changes.** A new run on a fresh local cluster with newly built images did, on the same day: `TESTING.md`. The corrected code has not run on AWS.

GPU pods stay unverified whatever these runs show.

## Kaggle

**No further run is needed, and a notebook does not become a worker.** Reasons:

- The worker's guarantees need its own container runtime and a view of the host's processes. A notebook is itself a container and offers neither, so reservation, isolation and release could not be proven. What remains is running training code, and that is already shown.
- The notebook would have to reach the control plane, which has no public address on purpose. A tunnel would give that up.
- **The useful connection exists:** archives are checked offline, registered with hashes and shown as *run by hand*, in the console and in MLflow.

A new run is justified only if the model, the locked packages or the CUDA worker's training program change.

## Demonstration and video (R9)

`DEMO_RUNBOOK.md`: a video of about 7½ minutes of the browser workflow with a real CPU job, a killed container and its recovery, then the recorded Kaggle, AWS and Kubernetes evidence, each named for what it is. It runs in the environment `demo` (`scripts/demo.py`), apart from the development data. A video goes public only if the owner decides so.

## Order

1. ~~Two machines on AWS (R2)~~, done. 2. ~~Charts on the Mac~~, done. 3. ~~Charts on AWS (R3)~~, done. 4. ~~Scans (R4)~~, done. 5. ~~Independent review (R5)~~, done. 6. ~~Final regression (R6)~~, done. 7. **Next:** rehearse, record and review the video (R9). Then release.

**What is left costs nothing.** Managed GPU work returns only if the owner decides on another machine with a GPU: `GPU_ROADMAP.md`.

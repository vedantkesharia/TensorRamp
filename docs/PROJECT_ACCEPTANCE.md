# Final acceptance checklist

State on 2026-12-29 UTC. Each line appears once, under the strongest claim that its evidence supports. **No managed GPU job has ever run.**

## 1. Implemented, not executed in its real environment

- [ ] CUDA worker image: package and build script. Never built
- [ ] AWS worker setup (`worker.sh`): never run on a GPU machine
- [ ] Helm charts after the change to restricted roles: rendered only; the version before ran on a local cluster
- [ ] Console, alert receiver and nightly backup in the Helm charts: rendered; the backup script alone was run with a restore
- [ ] GPU profile for Kubernetes: for review; the agent refuses it
- [ ] Contract for managed QLoRA: refuses everything today

## 2. Locally verified: real processes, database and CPU containers on one Mac

- [x] Job lifecycle, leases, fencing tokens, retries, cancellation
- [x] Scheduler: quotas, budget, priorities, fairness, preemption at a checkpoint
- [x] Checkpoints: atomic, hashed, restored; recovery after killed containers, agents and services
- [x] Remote workers with mutual TLS, enrollment, rotation, revocation. Also between two machines in AWS (2026-12-29)
- [x] Restricted database roles; tenants, accounts, roles and audit trail
- [x] Console: submit, observe, cancel, quotas, targets, checklist
- [x] MLflow delivery, repeated without duplicates
- [x] Prometheus, Grafana, alert rules; delivery to a local file with start, end and `unknown` (`OBSERVABILITY.md`)
- [x] Console over HTTPS with secure cookies, in Chrome on one machine (`CONSOLE_SECURITY.md`)
- [x] Backup of the whole platform; restore into an empty place; an interrupted job finished there (`BACKUP_AND_RECOVERY.md`)
- [x] Internal security review, 9 findings, all fixed (`SECURITY_REVIEW.md`)
- [x] The whole chain in a fresh environment: install, HTTPS, remote worker over mutual TLS, LoRA job, killed worker, equal result, MLflow, metrics, mail, backup, restore (`scripts/deployment_acceptance.py`)
- [x] Alerts by e-mail to a local test server with TLS and login
- [x] One-command operation; the acceptance run from an empty platform
- [x] Kubernetes with CPU pods: recovery, preemption, lost node, console over HTTPS in a browser, alerts by e-mail, loss of all data and restore (local cluster, since removed)

**On one empty Ubuntu machine in AWS (2026-12-29, `AWS_CPU_REHEARSAL.md`):**

- [x] Installation by the written guide, x86-64 training image, service file
- [x] The whole chain from installation to a compared restore, worker and control plane on the same machine
- [x] Restart and hard reset in the middle of a job
- [x] The control plane of the GPU session: 19 of 19 checks

## 3. Simulated only

- [x] GPU discovery, reservation, exclusive use, quarantine and proof of release: invented devices, real database rules
- [x] The *managed* FP16 job, from admission to release: CPU stand-in. Its training program alone ran on a real GPU, see section 4
- [x] Recovery of a GPU job after an agent crash; foreign process on the GPU
- [x] Scheduling over many GPUs
- [x] GPU alerts: fired with invented numbers

## 4. Real GPU, run by hand on Kaggle, outside TensorRamp's control

- [x] Pretrained Qwen LoRA in FP16, interrupted and resumed (`CUDA_COMPARISON_EVIDENCE.md`)
- [x] LoRA against QLoRA, matched, 8 steps (`QLORA_COMPARISON_EVIDENCE.md`)
- [x] vLLM benchmark, 18 of 18 cells (`VLLM_KAGGLE_EVIDENCE.md`)

These prove the training and serving code, **not** scheduling, isolation, managed recovery or release of a GPU.

- [x] **The CUDA worker's own FP16 job** with the image's 69 packages, killed and resumed, equal bit by bit: 23 of 23 checks (`CUDA_FIXTURE_EVIDENCE.md`)

## 5. Managed GPU, awaiting verification

**On hold since 2026-12-29: no machine with a GPU is available (decision 0042). Nothing here has passed.** The smaller release list is in `RELEASE_PLAN.md` and does not replace these lines.

| | Capability | Session | Accepted when |
|---|---|---|---|
| [ ] | Discovery on a real driver | 1 | `host` report passed, source `nvidia-smi` |
| [ ] | Exact UUID, one device per container | 1 | `isolation` report passed |
| [ ] | Exclusive reservation bound to the device | 1 | Evidence names the same UUID in reservation, container and result |
| [ ] | Managed FP16 LoRA, small generated model | 1 | `succeeded`, `hardware_evidence: true` |
| [ ] | Checkpoints published and restored on a GPU | 1 | Attempt 2 continues from an accepted checkpoint |
| [ ] | Recovery: agent, container, connection | 1 | Three drills passed |
| [ ] | Release only with proof; quarantine | 1 | A release record for every reservation; foreign process drill passed |
| [ ] | Result in MLflow, GPU metrics in Prometheus and Grafana | 1 | Saved `observe` files |
| [ ] | Managed pretrained LoRA | 2 | `GPU_ROADMAP.md`, B |
| [ ] | Managed QLoRA | 2 | `GPU_ROADMAP.md`, C |
| [ ] | GPU pods on Kubernetes | 3 | `GPU_ROADMAP.md`, D |
| [ ] | Managed vLLM serving, **optional** | 3 | `GPU_ROADMAP.md`, E |

**On two machines (`AWS_DISTRIBUTED_PLAN.md`):**

- [x] Helm charts with k3s: recovery on the other machine, network loss, machine reset, alert, loss of all data and restore, 2026-12-30, after repairs (`AWS_KUBERNETES_PLAN.md`). CPU only
- [x] Enrollment, training, five faults, quarantine, monitoring with an alert that began and ended, and restore between two real machines, 2026-12-29. CPU only, one sample per fault

## 6. Needed before anybody else may use it

- [x] A LoRA job cut off after its last checkpoint finishes (2026-12-30, decision 0044), locally verified
- [ ] An alert for a failed nightly backup in Kubernetes: built and tested in the rule engine, not seen live
- [ ] The changed Helm charts (accounts, admission rules, signed backup) on a cluster
- [x] TLS and secure cookies for the console, and a decision against an identity provider for now (0040)
- [x] A tested restore of a backup, also on a second machine (2026-12-29)
- [ ] Alerts that reach a person: e-mail is implemented; a real provider needs your settings and approval
- [x] Installation by the written guide on an empty Linux machine
- [ ] Independent security review: an internal one is done and does not count here. Codex, a program, did a first one; its follow-up is open
- [x] Scan for published vulnerabilities, 2026-12-30: `SECURITY_REVIEW.md`, with the risks that remain
- [ ] The work reviewed by a second person. Committed until 2026-12-27

**The project is finished** when 1, 5 (without the optional line) and 6 are checked. **A smaller, honest finish** is session 1 plus the lines of section 1 that it covers: a managed platform proven on one real GPU, with everything else named as open.

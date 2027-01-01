# Implementation status

**2026-12-31: approved for the private CPU release at commit `7ed9677`; application development is frozen** (`RELEASE_PLAN.md`).

| Kind of execution | Status |
|---|---|
| Managed CPU jobs | **Locally verified** on the approved code, also in a local Kubernetes cluster. On AWS machines with an earlier state |
| GPU experiments by hand (LoRA, QLoRA, vLLM, FP16 recovery on a T4) | **GPU-verified**, on Kaggle, not managed by TensorRamp |
| Managed GPU jobs | Reservation, isolation and release **simulated**. A run on a physical GPU is **pending** |
| Demonstration video | **Partially completed:** environment, script and pictures ready; rehearsal by a person and recording pending |

**Full list by strength of evidence:** `PROJECT_ACCEPTANCE.md`.

## Charts of today on a local cluster (2026-12-29; no migration)

Three node containers on one Mac, CPU only, $0, deleted afterwards. Twelve drills passed in one run: `TESTING.md`.

| Capability | Status |
|---|---|
| Console over HTTPS in a real browser, restricted database accounts, MLflow, Prometheus, Grafana | **Locally verified** in the cluster |
| Alert that began and ended, both by encrypted e-mail | **Locally verified**, test mail server |
| Nightly backup, loss of database and checkpoints, restore into a new installation | **Locally verified**; the backup stays in the same cluster and is not encrypted |
| Recovery on the other node, lost node, preemption, restarts, reinstallation, complete removal | **Locally verified** |
| The same on two AWS machines with k3s (`AWS_KUBERNETES_PLAN.md`) | **Done** 2026-12-30: every stage passed after repairs, not in one uninterrupted run. CPU only |
| x86-64 images of control plane, MLflow and frontend | Built and used on the two AWS machines, 2026-12-30 |
| GPU pods | **Pending** |

## Control plane and worker on two machines (2026-12-29; no migration)

Two CPU machines in AWS, 19 minutes, about $0.07, removed afterwards. **No GPU.** Details: `AWS_DISTRIBUTED_PLAN.md`.

| Capability | Status |
|---|---|
| Enrollment, mutual TLS, HTTPS console, quota, scheduling, CPU LoRA, checkpoints between two machines | **Verified on those machines** |
| Agent killed, container killed, 10 s and 180 s without network, reset of the whole worker machine | **Verified on those machines**, one sample each; every result equal to the undisturbed job |
| Quarantine, release only after proof, late messages refused | **Verified on those machines** |
| MLflow without duplicates, alert that began and ended, Grafana | **Verified on those machines** |
| Backup restored on the other machine | **Verified on those machines** |
| Schedule in AWS and timers that end a machine | Created and active, also after the reset. They never had to act |
| Environment `demo` for recordings (`scripts/demo.py`) | Implemented; **locally verified** with a real job, a killed container, MLflow, Prometheus and Grafana |
| Way back to the same page after an expired session | Fault found by the browser suite. Fixed, with a test |
| Charts of today on a cluster | See the next section |

## Release without a managed GPU; two machines prepared (2026-12-29; no migration)

*State before the section above.*

**No AWS resource, no GPU, $0.** Decision 0042, `RELEASE_PLAN.md`.

| Capability | Status |
|---|---|
| AWS session with a control plane and a separate worker (`AWS_DISTRIBUTED_PLAN.md`) | Tool and drills implemented; **simulated**: the tool against a stand-in for AWS, the drills on one Mac with a relay as network. The script for the Linux machines was checked for syntax only. **Pending approval** |
| Fault drills between control plane and worker: killed agent, killed container, 10 s and 180 s without network, late messages, alert, restore | **Locally verified** with real processes and CPU containers, second machine simulated |
| Files of a job whose agent was killed | Fault found by these drills: they stayed on the worker for ever. Fixed, with a test |
| Full identifier of a GPU in the events of the console | Fault found by the regression. Fixed, with a test |
| A schedule in AWS that ends each machine from outside | Implemented; tested against the stand-in only |
| Console and landing page: no managed GPU job, Kaggle runs marked as run by hand | Implemented |
| Managed GPU execution | **Pending, on hold**; code unchanged |

## A real Linux machine (2026-12-29 UTC; no change to the application)

One empty Ubuntu 24.04 machine in AWS, removed afterwards; about $0.13. **No GPU, no second machine.** Details: `AWS_CPU_REHEARSAL.md`.

| Capability | Status |
|---|---|
| Installation by the guide, CPU training image for x86-64, x86-64 worker, service file | **Verified on that machine** |
| Whole chain, restart and hard reset during a job | **Verified on that machine** |
| Control plane script of the GPU session with restricted roles and alert receiver | **Verified on that machine**, 19 of 19 checks |
| Deadline on the disk for every AWS machine | Implemented; the timer survived three restarts there. Setting it at the first start is tested in a container only |

## Deployment on other machines (2026-12-28, evening; no migration)

*State before the section above.*

**Local only. No GPU, no AWS.** Decision 0041.

| Capability | Status |
|---|---|
| Whole chain from a fresh environment to a verified restore, with a remote worker and a real LoRA job | Implemented; **locally verified** on macOS (`scripts/deployment_acceptance.py`) |
| Remote workers, mail and approval as single commands | Implemented; **locally verified** |
| Alerts by e-mail, missing data named `UNKNOWN` | Implemented; **locally verified** with a test server. No real provider |
| CPU workers on x86-64 | Implemented; tested without such a machine |
| CPU training image for x86-64 and ARM64; Linux installation script; service file | Implemented; **pending**: never built or run on Linux |
| Console, alert receiver, nightly backup in the charts | Implemented; rendered offline. Backup script **locally verified** with a restore |
| Alert receiver on the AWS control plane | Implemented; rehearsed offline |
| Rehearsal on an independent Linux machine | **Pending**, needs approval (`AWS_CPU_REHEARSAL.md`) |
| Scan for published vulnerabilities | **Done** 2026-12-30; repairs and remaining risks in `SECURITY_REVIEW.md` |
| Recovery of a LoRA job after its last checkpoint, before its result | Implemented; **locally verified** 2026-12-30 (decision 0044) |
| Signed backups; restore that is complete or invisible | Implemented; **locally verified**, also in a local cluster |
| Alerts for a failed, old or missing nightly backup | Implemented; **locally verified** live in a cluster; two of three with a shortened rule or an invented record (`TESTING.md`) |
| Own Kubernetes account and own pods for each agent; image check before a pod is made | Implemented; **locally verified** by a real API server |
| Capacity of a pod given up while it starts | Implemented; **locally verified** in a cluster |
| MLflow: login, and only the calls that are needed | Implemented; **locally verified** |
| Transfers outside the event loop, with limits held until the last byte | Implemented; **locally verified**, also in a local cluster (2026-12-31): places held by uploads, further downloads refused, the other worker renews. Slow readers of a download only in local tests |
| Backups are signed only when complete; damaged ones do not count (2026-12-31) | Implemented; **locally verified**, also in a local cluster |
| Restore refuses any backup, also an older signed one, that lacks a named file (2026-12-31) | Implemented; **locally verified**, also in a local cluster |
| Archives of comparisons are compared with their recorded hash at backup and restore (2026-12-31) | Implemented; **locally verified**, also in a local cluster |
| Inference benchmarks, and the sums about them, follow the tenant of their training job (2026-12-31) | Implemented; **locally verified** |
| Upgrade from the reviewed commit `16d9b42` with its own charts and images during a LoRA job (2026-12-31) | **Locally verified** in a local cluster |
| The control plane refuses a last LoRA checkpoint without its result; outdated agents get no new job (2026-12-31) | Implemented; **locally verified** with the real old agent code, also in a local cluster |
| Independent review | **Done.** Codex, a program, approved commit `7ed9677` for the private, operator-controlled CPU release on 2026-12-31; not a professional audit. Accepted limits: `SECURITY_REVIEW.md` |

## Release readiness: HTTPS, recovery, alerts, Linux, review (2026-12-28 UTC)

*State before the section above.*

**Local only. No GPU, no AWS.**

| Capability | Status |
|---|---|
| Console over HTTPS: own server at the edge, own authority, `__Host-` cookie, content policy, limits | Implemented; **locally verified** in Chrome. Off by default. Not tried between machines |
| Backup and restore of the whole platform | Implemented; **locally verified**: development data restored equal; a lost platform's CPU job finished with the same result |
| Alert delivery with start, end and `unknown` | Implemented; **locally verified**: 26 rules in the rule engine, 19 live. Reaches a file, no person |
| Access review and attacks on real endpoints | **Locally verified**; internal, not independent. 7 findings fixed |
| Installation on Linux | **Partially completed**: guide and overlay exist; rehearsed in containers without frontend, Grafana and jobs. No Linux host |
| Identity provider, second factor | Not built, on purpose (decision 0040) |
| Backup, alert delivery and console in the charts and on AWS | **Pending** |

## Kaggle check of the CUDA worker's job, repository audit (2026-12-28 UTC)

| Capability | Status |
|---|---|
| The CUDA worker's FP16 training program with the image's packages: stable, killed, resumed, equal bit by bit | **GPU-verified by hand** on a Kaggle T4, 23 of 23 checks (`CUDA_FIXTURE_EVIDENCE.md`). **Not a managed run** |
| The same job managed by TensorRamp: scheduling, isolation, remote recovery, giving the GPU back | **Pending**; simulated only |
| Notebook, source package and offline validator (`KAGGLE_CUDA_FIXTURE_CHECK.md`) | Implemented and used |
| Ignore rules for secrets, state, models, evidence and build output | **Locally verified** by a test, together with a scan of all files that Git could take |

## Preparation of the first managed GPU session (2026-12-28 UTC)

**Offline only. No AWS, no GPU. No managed GPU job has ever run.**

| Capability | Status |
|---|---|
| Runbook with commands, clock, cost, stop rules, teardown (`AWS_GPU_RUNBOOK.md`) | Written; shell syntax checked with a stand-in for the AWS tool |
| Control plane setup with restricted roles: `start`, checks, invitation, enrollment, operator commands | **Simulated**: real scripts in Linux containers, with stand-ins for systemd, sudo and Docker |
| CUDA image readable for the training user | Implemented; fault and fix shown with a small image. **The real image was never built** |
| Database roles on a new PostgreSQL server | Implemented; **locally verified** |
| Simulated GPU job with crash and foreign process, server under the scheduler role | **Simulated**; no statement refused |
| Repeated MLflow delivery | **Locally verified** on a copy: 19 records again, no change (`MLFLOW_PROVENANCE.md`) |
| The GPU session itself | **Pending, on hold**: the owner keeps the Free plan (0042) |

## Operational hardening and daily use (2026-12-27; migration 0035)

**Local only. CPU only.**

| Capability | Status |
|---|---|
| Six restricted database roles; services no longer use the superuser | Implemented; **locally verified**: allowed and forbidden statements against PostgreSQL. Limits damage, does not separate tenants |
| One command for setup, start, stop, status, worker, administrator, backup | Implemented; **locally verified** on development and on an empty platform |
| Tenants, quotas, scheduling policy, approval of targets, revoking remote workers in the console | Implemented; **locally verified**. Memberships stay part of the account |
| Inviting remote workers, offering capacity, GPU approval | Command line only, on purpose |
| Readiness checklist, reasons for waiting, quota next to capacity | Implemented; **locally verified** from real state |
| Metrics, six new alerts and a dashboard for console, access and quotas | Implemented; **locally verified**: collected, and rules evaluated, by the running Prometheus. The new alerts were not seen firing with real causes |
| Acceptance run from an empty platform, 13 steps with real CPU containers | **Locally verified** |
| Helm charts and AWS scripts with restricted roles | **Partially completed**: rendered and tested offline; not installed on a cluster, not run on Linux or AWS |
| TLS, identity provider, second factor | **Pending** |
| Managed GPU work, steps A to F in `GPU_ROADMAP.md` | **Pending**: the AWS GPU quota is 0 |

- **Guides:** `LOCAL_DEVELOPMENT.md`, `CONSOLE_SECURITY.md`. **Decision:** 0039.

## Authenticated console and job management (2026-12-28 UTC)

**Local only. CPU only.**

| Capability | Status |
|---|---|
| Accounts, Argon2id, sessions, CSRF, login limits, roles, audit trail (migration 0034) | Implemented; **locally verified** |
| Tenant limits as database views below every console query | Implemented; **locally verified**, with a test that finds tables without a view |
| Submit, cancel, submit again; form with server check and confirmation | Implemented; **locally verified** in Chrome with real CPU containers, checkpoints and MLflow |
| Recovery after a killed container, seen from the browser | **Locally verified** on one Mac |
| Old job API closed by default | Implemented; **locally verified** |
| Changed Helm chart (`jobApi.trusted`) and AWS files (revision 0034) | Implemented; rendered and unit-tested only, not installed again |
| Physical GPU, pretrained LoRA, QLoRA from the console | **Not enabled**, on purpose |
| Pause and resume by a person | Not supported by the scheduler; pauses by the scheduler are shown |
| `SELECT`-only database role | Done in the next milestone, see above |
| TLS, identity provider, second factor | **Pending** |
| First AWS GPU validation | **Pending**: GPU quota and account eligibility are not confirmed |

- **Guide:** `CONSOLE_SECURITY.md`. **Decision:** 0038, accepted with changes.

## Frontend and read-only console API (2026-12-27 local, 2026-12-28 UTC)

**Read-only at that time; login and changes followed on 2026-12-28, see above.**

| Capability | Status |
|---|---|
| Console API: 27 `GET` routes, typed, bounded pages, read-only sessions, loopback only | Implemented; **locally verified** on disposable databases, the test registry and the development registry |
| Landing page with recorded evidence and its scope | Implemented; **locally verified** in Chrome |
| Overview, jobs, workers, scheduler, recovery | Implemented; **locally verified**. Busy states were checked with the test registry, because development has no managed jobs or workers |
| Training comparison and vLLM analytics | Implemented; **locally verified** against the registered Kaggle evidence |
| Light and dark, desktop to phone, keyboard, accessibility rules | **Locally verified** with Chrome and axe-core only |
| Live physical GPU data | **Pending**: no GPU worker exists |
| Database role with `SELECT` only for the console | **Pending** |
| Login, roles, submitting and cancelling jobs | Done in the next milestone, see above |

- **Guide:** `FRONTEND.md`. **Decisions:** 0037 (accepted), 0038 (accepted later). No migration.

## Local Kubernetes and Helm (2026-12-27 UTC)

**CPU only. Nothing here is GPU-verified.**

| Capability | Status |
|---|---|
| Two Helm charts, namespaces, probes, limits, secrets by name, volumes | Implemented; **locally verified** on Kubernetes 1.36.4, installed twice from zero |
| Network policies, agent rights, admission policy | **Locally verified** from inside the cluster; 14 forbidden pods refused |
| Agent that runs training as pods | Implemented; **locally verified** with real CPU pods |
| Checkpoints, recovery on another node, equality with the uninterrupted run | **Locally verified** for the small generated LoRA workload |
| Preemption, killed agent, restarts of server and database, graceful stop | **Locally verified** |
| Lost node: end of authority, quarantine, proof after return | **Locally verified** with a frozen node container |
| Uninstall and install again with all data | **Locally verified** |
| MLflow delivery, Prometheus, Grafana | **Locally verified** in the cluster |
| GPU profile | **Partially completed**: renders; the agent refuses it |
| GPU pod, separate machines, cloud volumes, real network | **Pending** |

- **Not specific to Kubernetes, found here:** a healthy workload was ended when the control plane was away for more than 5 s, or when it needed more than 5 s to start (both fixed); there was no command to register the checkpoint store, which would also have stopped the AWS experiment at its first checkpoint (fixed in both).
- **Runbook:** `KUBERNETES_RUNBOOK.md`. **Decision:** 0036. No migration.

## AWS GPU validation (2026-12-27 UTC, in progress)

| Part | Status |
|---|---|
| Provisioning, limits, teardown, automatic shutdown | Implemented; **verified in AWS** for the control plane; GPU machine **simulated** only |
| Linux control plane, host-network monitoring, MLflow server | **Verified** on one AWS machine, 19 of 19 checks, TLS 1.3 |
| Linux setup of the GPU worker | Implemented; only its enrollment stages were run, on the control plane |
| Measurement and stale-token tools | Implemented; **locally verified** on a simulated GPU job |
| Account preflight | Run; **failed**: GPU quota 0, `us-east-1` is not available to this account, `us-east-2` is; Free plan. Prices and credits confirmed |
| Real machines, GPU, cross-host TLS, recovery, quarantine drill | **Pending** |

## Native CUDA worker (2026-12-27 UTC)

**No GPU was used. Nothing in this table is GPU-verified.**

| Capability | Status |
|---|---|
| GPU discovery, health, freshness | Implemented; **simulated**. Parser also run on seven published samples of real `nvidia-smi` output |
| Exclusive reservation by UUID, quota, budget, fencing | Implemented; database rules **locally verified**, devices **simulated** |
| Container isolation with one device | Implemented; arguments and refusals tested; **no NVIDIA runtime has run it** |
| Proof of release, quarantine, database enforcement | Implemented; **locally verified** on PostgreSQL with **simulated** devices |
| Managed FP16 LoRA on CUDA, small generated model | Implemented; **simulated** on the CPU |
| Recovery on the same GPU | Implemented; **simulated** |
| Managed pretrained LoRA on CUDA | **Pending**; refused |
| Managed QLoRA | **Partially completed**: contract and checks exist; execution refused |
| GPU preemption | Disabled until hardware verification |
| CUDA image | Definition and hash locks exist; **never built** |
| Validation script for a real host | Implemented; its logic tested with simulated tools |
| Dashboard 5, four alerts | Queries **locally verified** with invented numbers; no real GPU data |
| Private network option of the worker server | Implemented; refusal tests only |
| AWS and Kubernetes | Plans only at that time; see the newer entries above |

- **Tests:** 654 passed, 0 failed, 4 skipped. Both databases at 0033 without drift.
- **Runbook:** `CUDA_WORKER.md`. **Decision:** 0035.
- **Next bounded milestone:** first AWS GPU validation, `AWS_GPU_VALIDATION_PLAN.md`. **Not approved, not started.**

## Authenticated remote workers (2026-12-27 UTC)

| Capability | Status |
|---|---|
| Private CA, enrollment, rotation, revocation | Implemented; **locally verified** with real TLS and PostgreSQL |
| Mutual TLS combined with the scoped credential on every request | **Locally verified** (TLS 1.2; 1.3 needs a newer Python) |
| Separate worker agent, dispatch, checkpoints, results, preemption | **Locally verified** with separate processes and real CPU containers |
| Recovery on a second agent, equal to the uninterrupted run | **Locally verified** for the small generated LoRA workload |
| Lost worker keeps its capacity until removal is confirmed | **Locally verified** |
| Several worker machines | **Simulated**: two agents, one Mac, one Docker daemon |
| Real network, real second machine, CUDA | **Pending** |

- **Tests:** full regression **547 passed, 0 failed, 4 skipped**; earlier runs with failures are listed in `TESTING.md`. Both databases at 0032 without drift.
- **Not done:** alerts and dashboard panels for the worker server; rebuild of the running exporter image.
- **Runbook, threat model and limits:** `REMOTE_WORKERS.md`. Decision 0034.
- **Next at that time:** the CUDA worker; now implemented, see above. The missing alerts and panels exist now as well.

## Observability foundation (2026-12-27 UTC)

| Capability | Status |
|---|---|
| Read-only metrics exporter, restricted role, JSON logs | Implemented; **locally verified** on PostgreSQL 17 |
| Failure drills | **Locally verified** with metrics and logs, two with real worker containers |
| Prometheus, Grafana, Compose stack | Running locally since 2026-12-27; **locally verified** |
| Alerts | 14 loaded and evaluated; 5 **locally verified** from failure to clearing, 2 seen firing only, 7 never seen firing |
| Monitoring role in development | Created with approval; cannot write or open another database |

- **Tests:** full regression **516 passed, 0 failed, 0 skipped**; details in `TESTING.md`. Both databases at 0031 without drift.
- **Live session:** focused and live tests only, no new full regression; `TESTING.md`. Runbook and results: `OBSERVABILITY.md`.
- **Next at that time:** authenticated remote workers; now done, see above.

## Complete vLLM comparison, inference registry and MLflow runs (2026-12-27 UTC)

| Capability | Status |
|---|---|
| Base-versus-adapter serving comparison on one T4 | **GPU-verified** (manual run v2): 18 of 18 cells, 3 of 3 reference cells. Results: `VLLM_KAGGLE_EVIDENCE.md` |
| Inference evidence registry, importer, read-only API | Implemented; **locally verified** on PostgreSQL (migration 0031, decision 0032) |
| MLflow run tree through the outbox | Implemented; **locally verified** against MLflow 2.22.1, including a server killed during delivery |
| Partial evidence import | Implemented and tested; v1 is deliberately **not** registered |
| Synthetic inference reports | Still files only; the registry refuses them |
| TensorRamp-managed inference, live serving metrics | Pending; does not exist |
| Prometheus and Grafana | Superseded by the section above |

- **Development:** at 0031. One registered benchmark, `ac1895e4-98f2-5ea8-ad13-1f37e7ea8b4f`, linked to the v4 LoRA training result `aa6a26d6…`. Its event is delivered as 1 parent and 9 child runs. All earlier results, artifacts, comparisons and events are unchanged.
- **Tests:** full regression **480 passed, 0 failed, 0 skipped**, in one run of nine partitions. Details: `TESTING.md`.
- **Next bounded milestone:** observability, decision 0033. Not started. Downloading the Prometheus and Grafana images needs approval.

## Kaggle vLLM v1 evidence and v2 repair (2026-12-26 UTC)

The user ran the v1 experiment. The archive passes the offline validator as **valid partial evidence: 12 of 18 matrix cells and 3 of 3 reference cells complete.** Real vLLM serving and an active LoRA adapter are verified. Measurements and limits: `VLLM_KAGGLE_EVIDENCE.md`.

**Cause:** a 120-second cell limit that the slower adapter could not meet at concurrency 1 and 4, missed because the time estimate used a base-only pilot.

**Repair (decision 0031):** version 2 with a 300-second limit, an adapter pilot and a check that stops before the matrix if a cell would not fit. v1 evidence still validates unchanged. No dependency, migration, registry or MLflow change; v1 is not registered.

**Full regression: all 451 tests passed on the final code, 0 skipped, in two steps.** The first parallel pass gave 444 passed and 7 failed; the 7 passed when rerun on the normal test database. Details are in `TESTING.md`.

**Readiness (2026-12-26):** the v2 packages and notebook were reviewed again and are unchanged. 90 minutes is enough at v1 speed with about 21 minutes to spare for delays before the cells, but it is not a worst-case guarantee; the runbook has a go/no-go rule.

| Capability | Status |
|---|---|
| vLLM serving, active adapter, base-versus-adapter at concurrency 16 | GPU-verified (manual run) |
| Complete base-versus-adapter comparison | Partially completed: 12 of 18 cells |
| v2 stages, archive and validation | Simulated with a stand-in server; locally verified |
| Inference registry and MLflow import | Pending; plan in decision 0031, needs a small additive migration |

**Next bounded milestone:** the user runs v2 once on Kaggle by hand (T4 x2, one GPU used, 90-minute cap, $0). The registry importer follows only after a complete archive validates.

## Kaggle vLLM experiment prepared (2026-12-26 UTC)

The base-versus-adapter experiment is ready to run by hand: a disabled-by-default notebook, reproducible source and adapter packages, a hash-locked vLLM 0.23.0 environment, staged execution with partial export, and an offline archive validator (decision 0030, runbook `KAGGLE_VLLM_PLAN.md`).

**Rehearsed only with a scripted stand-in. No vLLM, GPU, Kaggle session or model was used, and the locked environment has never been installed.** No migration or registry change; the import into PostgreSQL and MLflow is a design.

**Full regression: 444 passed, 0 failed, 0 skipped** (240 without PostgreSQL or Docker in 79.84 s, 204 with them in 1158.11 s). The first run of the independent part covered 238 tests. One line of the GPU probe then changed and two tests were added, so that part was repeated on the final code. No database test imports the changed modules.

**Next bounded milestone:** the real Kaggle run. It is **not approved**.

## Real-server evidence class and base-versus-adapter workload (2026-12-26 UTC)

The benchmark client can now record a real vLLM server as self-reported `manual_gpu` evidence, separate from synthetic evidence (decision 0029). Also added: the training prompt layout, an 18-cell base-versus-adapter matrix with a frozen SLO plan, adapter export and verification, an adapter-applied check, a GPU-memory sampler, client CPU accounting and an overhead command. Earlier reports and workload hashes are unchanged.

**Tested only with fixtures and the fake server. No vLLM, GPU or model was used.** The real v4 step-8 LoRA adapter was exported and verified locally; it matches vLLM 0.23.0 on paper and has not been loaded there. Prompt token counts are estimates until the pinned tokenizer is available. See `INFERENCE_BENCHMARK.md`.

The first full regression had 17 failures from a reused test folder, not from the code; see `TESTING.md`.

## Synthetic inference benchmark client (2026-12-25 UTC)

Implemented a Mac-local streaming benchmark client, versioned workload and report contracts, a scripted vLLM-style fake endpoint and a CLI. **All evidence is synthetic: no vLLM, CUDA or real model server was benchmarked.** The client accepts only an explicit loopback endpoint carrying the fake server's marker, so it cannot target a real server without a reviewed change (decision 0028). No dependency, migration or registry change.

Client-side latency, TTFT, inter-chunk gaps, throughput and goodput are measured. Token counts, TPOT and token throughput are reported only from valid server usage. Inter-token latency, server queue time, GPU memory and cache state are marked unavailable. Definitions, limits and the unapproved GPU proposal are in `INFERENCE_BENCHMARK.md`.

Full regression: **309 passed, 0 failed, 0 skipped** (262 existing and 47 new). Both databases remain at 0030 with no drift, zero active reservations and zero valid credentials.

Close-out on 2026-12-26 UTC: synthetic runs at concurrency 1, 4, 16 and 32 each completed 200/200 requests. The audit found the development registry unchanged and all 1,707 running-state test jobs with expired leases. Details are in `TESTING.md`.

**Next bounded milestone:** prepare the real vLLM base-versus-adapter Kaggle experiment. It is **not approved to run**. The client still refuses real servers, so a reviewed non-synthetic evidence class is needed first.

## Validated manual LoRA/QLoRA comparison and paired registration (2026-12-25 UTC)

The user's v4 Kaggle archive passed bounded outer/nested archive inspection, both existing method validators, and the cross-method validator. All smoke, uninterrupted, interrupted and resumed stages completed for LoRA and QLoRA. The reports match the pinned model/data, workload, selected data, same-session runtime and hardware; QLoRA records 4-bit NF4 with double quantization, FP16 compute and bitsandbytes 0.50.0. Two Tesla T4s were assigned, with exactly one selected and visible to training. This was a manual pilot, not managed CUDA execution; see `QLORA_COMPARISON_EVIDENCE.md` for the full metrics, archive inventory, provenance and limitations.

Migration 0030 adds a minimal pair row linking the two method-specific comparison records without changing the existing single-method contract. The pair imported transactionally and repeated import was idempotent. Development PostgreSQL is at 0030 with no schema drift, 18 results, 122 artifact references, three method comparison rows, one pair, 11/11 tracking events delivered and zero active reservations. The original Kaggle pilot remains 3 results/18 artifacts and the earlier CUDA comparison remains 4/29. Eight pair-specific MLflow runs were checked for method/stage/pair lineage, metrics and artifact-reference parameters; no artifact bytes were uploaded. The loopback server is stopped.

Focused archive/registry/MLflow tests passed **12 tests, 0 failures, 4 warnings** against the dedicated PostgreSQL database. The complete offline regression passed **262 tests, 0 failures, 0 skips, 20 warnings in 554.46s**. Both development and test databases are at migration 0030 with no schema drift, zero active reservations and zero unrevoked, unexpired credentials. Development retains 18 results/122 artifact references, three method comparison rows, one pair and 11 delivered outbox events; the original pilot remains 3/18. The test database has 1,674 running-state jobs, all with expired leases; no historical rows were reconciled or deleted. No runtime dependency was added. The v4 run's actual Kaggle shutdown and quota debit are not evidenced; no GPU session, upload or paid service was started by Copilot.

**Next bounded milestone:** prepare and locally test a vLLM-compatible streaming benchmark client, measurement schema and fake endpoint on the Mac. Real vLLM/CUDA serving measurements require separate resource approval and verified hardware/runtime. Managed remote GPU execution remains disabled until encrypted communication, secure credential delivery, complete authorization, exclusive device isolation and independent termination/reclamation are verified.

## V4 package preparation before manual execution (historical, 2026-12-25 UTC)

Prepared `notebooks/qlora_comparison_kaggle_v4.ipynb` and `artifacts/qlora-comparison-source-v4.bin` for a user-reviewed, manually run personal Kaggle free T4 x2 session capped at 120 minutes/$0. The model, dataset, seed, original eight-update/split-4 and eight-example evaluations remain unchanged. The notebook records one or two assigned T4s while exposing one selected UUID. Training stops at least 12 minutes before the deadline, final validation/export has a bounded child and must finish with more than eight minutes remaining for manual download/shutdown. The per-invocation 1,800-second workload guard also remains unchanged. Prior artifacts and partial checkpoints are not automatically reused across sessions.

At package-preparation time, the shared comparison validator kept its 45-minute default and the v4 finalizer explicitly supplied 120 minutes to validation, export and hardware checks; existing single-method callers still keep the 45-minute default. Cross-method pair import was not yet implemented then; migration 0030 subsequently added it and the v4 pair is now registered as documented above. The new source archive differs from v2, so the existing private Dataset version required a new v4 file/version unless it already contained the exact new hash. See `KAGGLE_QLORA_PLAN.md` for hashes, measured timings, uncertainty and historical session steps.

Focused local regression: **59 passed, 9 skipped, 19 warnings**, all skips requiring the unconfigured dedicated PostgreSQL test URL. Tests exercise deadline bounds, real subprocess timeouts/reserves, packaged 120-minute validation with default-45 backward compatibility, generated finalizer publication/timeout, source hashes and safe extraction, and offline LLM comparisons. Previous preserved LoRA hardware evidence passed the strengthened 45-minute default validator. No full regression or DB audit ran; the earlier 242-passed, zero-skipped full suite remains historical. This session did not start a GPU, upload, download packages/model/data, use AWS/Bedrock, or incur spending.

## Partial QLoRA evidence and v3 notebook repair (2026-12-25 UTC)

The downloaded manual recovery ZIP is not a final comparison archive. Five individual bundles validate: QLoRA one-update smoke and all four LoRA stages, including interrupted step 4 and resumed completion. QLoRA uninterrupted timed out with valid-by-metadata/hash step-4 and step-8 checkpoints but no result or telemetry; its other comparison stages did not start. No untrusted optimizer state was loaded. The recorded session's NF4 gate passed after a manual output workaround; one QLoRA smoke passed bundle validation and reconstructed measured-admission checks. Actual account quota debit and shutdown are not evidenced. See `KAGGLE_QLORA_PLAN.md` and `BENCHMARKING.md` for precise evidence, hashes, metrics and limits.

The v3 generator uses exclusive JSON probe files separate from diagnostics, removes `--baseline` from resumed stage arguments, verifies the source mount before creating the work directory, retains source manifest and empty-file checks, rejects stage/probe overwrites, and prioritizes full QLoRA stages after the admission smokes. It keeps the original eight-step configuration, 45-minute cap and eight-minute reserve; a successful fit is unproven. Reuses the existing hash-verified v2 `.bin`; the previous package and downloaded evidence remain untouched. Local focused regression: **54 passed, 9 skipped, 19 warnings**, all skips because the dedicated PostgreSQL test URL was not configured. Full regression was not rerun; the earlier **242 passed, 0 failed, 0 skipped** result remains historical. This review made no database change or audit, download, Kaggle session/upload, GPU operation, AWS/Bedrock call or paid expenditure.

## Kaggle QLoRA preflight repair (2026-12-24 23:01 UTC)

Repaired the notebook generator and source package after the user's report of a manual Kaggle dependency-preflight failure. The generated v2 package has a hash-preserved `.bin` upload path for Kaggle's reported ZIP auto-extraction behavior; extraction now accepts manifest-listed zero-byte files while retaining archive, manifest, path, symlink, size and digest validation. Dependency setup sets source `PYTHONPATH` before the child starts. Python 3.13 selects NumPy 2.2.6; supported versions through 3.12 retain 2.0.2 and versions above 3.13 fail closed. The notebook keeps full one-or-two-T4 assignment reporting, masks its kernel and child runtime to one selected UUID, fails closed on dependency/backend/NF4 preflight, and bounds finalization to preserve the eight-minute export/shutdown reserve.

Exact generated artifacts: `notebooks/qlora_comparison_kaggle_v2.ipynb` (37,526 bytes, SHA-256 `70d86d0a542d06ba947e5c1f3728d81a3dd49b83932244e5cce1b5e4f50c6271`); `artifacts/qlora-comparison-source-v2.bin` and `.zip` (each 44,861 bytes, SHA-256 `c45419886995a48a2e27f5c18737b6d284156b49a8eb65c59dcdbb3993f7ea4d`, CRC verified). The previous package and Kaggle evidence were preserved. Since the required hash is new, use a new private Dataset version or Dataset; upload the `.bin`, not a `.zip` that Kaggle may extract.

Local tests: `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_qlora_comparison_package.py` — **10 passed**; `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q -rs tests/test_kaggle_pilot.py tests/test_managed_workloads.py tests/test_cuda_comparison.py tests/test_llm.py tests/test_managed_llm_dispatch.py` — **39 passed, 10 skipped**, all skips because the dedicated PostgreSQL test URL was not configured, with 19 warnings. `py_compile` passed for the generator, changed LLM runtime/dependency files and package test. These are local archive/generator/fixture checks; no Python 3.13 resolver, Kaggle runtime, bitsandbytes import, NF4 CUDA smoke, or QLoRA training passed. The previous manual session failure and two-T4 allocation are user-reported; the saved notebook has no failed-run logs. No package/model/data download, Kaggle upload/session, GPU, AWS/Bedrock, or spending occurred. No DB migration/state audit or full regression was run; the last full-suite result is the earlier **242 passed, 0 failed, 0 skipped**.

## Earlier one-or-two-T4 preparation (2026-12-24)

The generated notebook/runbook supports one or two assigned Tesla T4s while selecting one UUID for the only CUDA-visible device in both the notebook kernel and training subprocesses. It records full assigned GPU inventory and selected/unselected identity, fails closed if Torch was imported before masking, requires the child runtime to report the same inventory and one visible CUDA device, and runs an actual-runtime bitsandbytes/NF4 kernel gate before model/data downloads. QLoRA's measured one-update smoke runs before LoRA smoke/full work and has no fallback. The prior CUDA source ZIP hash differs from the required QLoRA package; see `KAGGLE_QLORA_PLAN.md` for the private Dataset reuse rule and exact package hash.

The earlier focused notebook/local fixture tests passed **21/21**. No full regression was repeated then; the prior full result was **242 passed, 0 failed, 0 skipped**. See the shared handoff for exact prior artifacts and results.

## Historical experiment-preparation verification (2026-12-24; before manual v4)

The QLoRA comparison notebook and source ZIP were re-hashed and match the recorded package hashes. Focused package and synthetic capability tests passed **19 tests**. The final full regression, run with workspace-contained pytest temporary storage and the already-cached CPU worker images, passed **242 tests, 0 failures, 0 skips, 20 warnings in 549.66s**. An earlier default-temp run failed because the runtime containment guard rejected pytest paths outside the workspace; no product change was made. Both PostgreSQL databases remain at migration 0029 with clean Alembic checks, zero active reservations and zero valid credentials. Development Kaggle registry evidence remains 3 results/18 artifacts. The test database's 1,641 running-state rows all have expired leases and were not reconciled or deleted.

The proposal remains a manual, approval-gated Kaggle experiment, not managed remote execution. No GPU session, upload, model/data/dependency download or external service was used. MLflow artifact-byte transfer remains unimplemented; only run metadata, metrics and artifact references were verified. See `PROJECT_HANDOFF.md`, `TESTING.md`, `MLFLOW_TRACKING.md` and `KAGGLE_QLORA_PLAN.md`.

## PostgreSQL-authoritative local MLflow tracking (2026-12-24)

Migration 0029 adds an immutable tracking outbox. Manual result, comparison-stage and managed-result commits enqueue tracking events transactionally; a standard-library loopback REST publisher and CLI perform bounded retries, duplicate reconciliation, manual/managed labeling, metadata/metrics logging and artifact-reference publication. PostgreSQL remains authoritative. Focused tracking/import/managed tests passed **8 tests, 0 failures, 3 warnings in 15.00s**; the complete offline regression passed **240 tests, 0 failures, 0 skips, 20 warnings in 552.98s**. Both databases are now at migration 0029 with clean Alembic checks.

Post-run audit before the real-evidence sync: development registry evidence remained 10 results/64 artifacts/one comparison, including the preserved original Kaggle pilot (3 results/18 artifacts) and separate CUDA comparison (4/29). Both DBs had zero active reservations and zero unexpired/unrevoked worker credentials; no TensorRamp-owned worker container remained. The test DB held 1,542 running-state rows, all with expired leases. This is 33 more than the prior shared handoff's 1,509; focused and full tests ran since that earlier count, and individual fixture provenance is not established. Current workload grouping was 1,485 synthetic-MLP/full, 53 random-Qwen/LoRA and 4 test/model/LoRA. No historical rows were deleted or reconciled. The test DB had 98 outbox rows (10 delivered to the fake server, 88 pending); development had no outbox rows because historical results had not been backfilled.

On 2026-12-24, exactly the three existing Phase 3 manual Kaggle result records were explicitly enqueued and delivered to the isolated local MLflow server. The real runs contained 56 parameters and 79/46/46 metric keys, were labeled manual, and duplicate REST publication returned the same run IDs. No backfill ran; PostgreSQL result hashes and artifact-row count were unchanged. Development outbox now has three delivered events; schema remains 0029. No artifact bytes were uploaded or retrieved. The loopback server is stopped. See `MLFLOW_TRACKING.md`.

At this point in the 2026-12-24 history, the Kaggle QLoRA notebook was prepared but not run. It accepted one or two assigned T4s, recorded all assigned identities and the selected UUID, masked the notebook and training processes to that UUID, required the actual-runtime bitsandbytes/NF4 gate and QLoRA one-update smoke, and failed without substituting LoRA. The subsequent manual v4 compatibility and comparison evidence is recorded at the top of this document. Managed CUDA, remote execution and physical GPU scheduling remain disabled.

Fixture review found that `tests/test_postgres_integration.py` creates jobs through the API with unique idempotency keys and does not clean up every created job (for example, `test_api_and_restart`). This proves general test-job accumulation, not the provenance of the expired running rows. No fixture or historical row was changed for cleanup in this milestone.

This paragraph records the 2026-12-24 pre-v4 state: the isolated local MLflow server test passed, no artifact bytes were uploaded, and both databases were then at migration 0029. At that time the matched comparison plan was not approved or executed. The later v4 comparison, migration 0030 pair registration and eight MLflow metadata/metric deliveries are recorded at the top of this document and in `QLORA_COMPARISON_EVIDENCE.md`. Remote execution, managed CUDA and physical GPU scheduling remain disabled.

## Authenticated resource-admitted managed LLM CPU fixture (2026-12-24)

The existing versioned generated-Qwen CPU LoRA workload now runs through tenant/quota admission, CPU/RAM reservation, authenticated durable worker dispatch, a fenced execution attempt and the existing isolated local Docker worker. A worker acknowledgement is attached by the trusted local broker only after worker identity, current credential, dispatch owner/epoch, launch, reservation, attempt and fencing token are revalidated. Worker authority is renewed on heartbeats; the bearer credential and PostgreSQL connection are not passed into the worker container. Generic CPU execution and legacy manifest behavior remain covered.

The local CPU fixture publishes optimizer-boundary checkpoints and the final managed result through existing fenced validators. On controlled worker termination, local Docker inspection remains the release authority; lease expiration alone does not free capacity. The retry test restores the authoritative step-2 checkpoint under fencing token 2, rejects stale attachment/renewal, completes step 3 and compares final adapter, optimizer, scheduler, scaler, RNG, cursor/sampler position and history with an uninterrupted run. Tenant job/CPU/RAM accounting and release are checked. Cancellation-specific graceful-boundary behavior and separately deployed remote-worker behavior are not established.

The local hash-locked Linux/ARM64 Python 3.11 worker image includes the checkpoint comparison helper required by complete restoration. It was built from the already-present immutable base with `--pull=false --network=none`; 39 approved PyPI wheels were 94,499,788 bytes, and the final image is 1,609,076,853 bytes at `sha256:b9fd6ff1d1e344c13a402b5e625405cf1f066d9be792d04eb790548f4e790134`. No model/data download or new base-image pull occurred.

The final complete offline suite passed **235 tests, 0 failures, 0 skips, 20 warnings in 542.02s**. Focused authenticated dispatch/resource coverage passed 30 tests; the final focused preemption/tenant/auth/dispatch subset passed 17. Both PostgreSQL databases remain at 0028 with clean Alembic checks and zero active reservations. Development registry evidence remains 10 results/64 artifacts/one comparison; the original Kaggle job remains 3 results/18 artifacts and the separate CUDA comparison 4/29. The dedicated test DB retains 1,509 expired running-state rows; they were not reconciled or deleted. It also contains 128 incomplete inventory reports, none in a scheduling pool; admission now fails closed for those old rows without cleaning them. Test-created worker credentials are revoked by their fixtures, and the final audit found no unrevoked, unexpired credential.

One local Docker CPU recovery sample measured 2.438 s submission→reservation, 0.0020 s reservation→dispatch, 1.769 s dispatch→ready, 0.201 s worker initialization, 0.00857 s training, 17,270.9 input tokens/s, 0.1762 s checkpoint serialization, 0.06275 s publication, 22,627-byte final checkpoint, 0.00140 s recovery copy, 0.00426 s restoration, 2.604 s post-reconciliation recovery and 0.329 s completion→confirmed reclamation. This is a single tiny-fixture local CPU observation, not a benchmark and not comparable with the previous physical-T4 measurements. Failure-detection, cancellation and isolated control-plane-overhead metrics remain unmeasured.

Remote execution, remote TLS, physical GPU allocation, managed CUDA and QLoRA remain disabled. The QLoRA validator is still only a synthetic CPU contract, not device support. See `PROJECT_HANDOFF.md` for exact image/dependency provenance, limits and next steps.

## Managed offline LoRA execution and QLoRA admission contract (2026-12-23 UTC; preceding integration state)

Added a bounded local process path for the generated random-Qwen CPU-FP32 fixture. `managed_workloads.classify` validates the existing versioned LLM manifest and rejects resource-bearing LLM jobs, unsupported runtimes, pretrained CUDA jobs and QLoRA execution. `managed_llm_worker` uses the existing LLM trainer/checkpoint code, reports heartbeats, pauses for broker acknowledgement at optimizer boundaries, and emits structured stage timings. `LocalWorker` selects the LLM checkpoint directory, publishes through the existing fenced immutable checkpoint store, and commits the final validated LLM result through the existing managed-result transaction. A new execution attempt restores the complete checkpoint under its current fence; a stale attempt cannot publish authoritatively. No schema migration was needed.

Focused LLM/admission tests: **28 passed, 0 failed, 14 PEFT fixture warnings in 17.13s**; focused process completion/recovery with timing capture: **2 passed, 0 failed, 2 PEFT warnings in 18.25s**. These include genuine CPU forward/backward/optimizer LoRA updates, frozen-base checks, checkpoint equivalence, controlled service stop, explicit lease expiry, new-fence restoration and final result publication. Existing fixture equivalence tests compare adapter, optimizer, scheduler, scaler, RNG, sampler/cursor and training history using the project comparison helper. The failure test revealed and fixed a checkpoint source-path mismatch before the focused rerun passed. The local scope is macOS sandbox only and has no resource reservation; authenticated worker API dispatch, tenant/quota admission for LLM jobs, cancellation-specific handling, managed retry policy and remote execution are not established by this slice.

`llm_runtime.validate_cuda_admission` defines a fail-closed QLoRA/CUDA capability contract: pinned PyTorch/runtime dependencies and driver, exactly one visible device, selected UUID among assigned GPUs, device-zero mapping, precision support, at least 8 GiB free VRAM, a caller-supplied memory estimate fitting free VRAM, pinned bitsandbytes 0.50.0, exact 4-bit NF4/double-quant configuration, a matching measured smoke-test record and checkpoint schema 2. CPU tests validate accept/reject cases using synthetic capability records; they do not prove CUDA, bitsandbytes, memory-estimation, driver or QLoRA runtime compatibility. Managed CUDA and QLoRA remain disabled.

Measured generated CPU-fixture metrics and formulas are in `BENCHMARKING.md`. No pretrained download, GPU, AWS/Bedrock, public endpoint or paid resource was used. `tests/test_managed_workloads.py` passed **15 tests**; the complete regression passed **228 tests, 0 failures, 0 skips, 20 warnings in 534.61s**. Both databases remain at 0028 with clean Alembic checks and zero active reservations. The test database retains historical expired-lease job rows; see `PROJECT_HANDOFF.md` before attempting any cleanup.

## Attempt-scoped worker checkpoint transport (2026-12-23 UTC)

The loopback worker API now supports bounded checkpoint upload and authorized retrieval for the authenticated worker's current acknowledged dispatch. Requests bind worker identity, reservation, launch, owner epoch, current running attempt, fencing token and lease; authorization is checked before streaming and again before publication. Uploaded ZIPs must match the job's exact CPU or LLM checkpoint layout, pass existing validators and SHA-256 manifest checks, and fit configured size limits. Complete validated transfers are durably staged under attempt/fence/checkpoint identity, then published through the existing immutable snapshot and authoritative `LatestCheckpoint` transaction. Matching retries are idempotent; after a process restart an authorized empty-body retry can finish metadata publication from a complete staged transfer. Retrieval returns only the named current checkpoint for the same job from the registered store. No new schema migration was needed.

The transfer tests use actual PostgreSQL transactions, generated offline CPU checkpoints, concurrent duplicate uploads, foreign-worker/stale-epoch/stale-token denial, expired/revoked credentials, corrupted/truncated archive rejection, rollback between staging and metadata commit, a separate local agent process, and API-process restart recovery. Test fixtures stub only the physical-runtime authority check; they do not prove container termination, remote security or GPU behavior. Local Docker inspection remains the authority for physical CPU release. The plaintext API remains loopback-only, the general job API remains unauthenticated, remote TLS/secret delivery and independent remote reclamation are absent, physical-GPU reservations are rejected, and orphan staged data still needs future cleanup. No remote execution or GPU scheduling is enabled.

The complete offline regression passed **210 tests, 0 failed, 0 skipped, 17 warnings in 510.74s** (`.local/worker-checkpoint-transfer-regression.log`). Afterward, the additional generated tiny-LLM checkpoint-format case passed as part of **4 focused transfer tests, 0 failed, 1 PEFT warning in 4.59s**; no production code changed after the complete regression. Test and development PostgreSQL are both at migration **0028** with clean Alembic checks. Development retains the original manual Kaggle pilot with **3 results/18 artifacts** and contains the separate comparison with 4 results/29 artifacts, one comparison record and no execution attempts. Both databases have zero active reservations after exact cleanup of 19 failed-run simulated transfer-fixture rows; no TensorRamp-owned Docker containers remain.

## Validated CUDA comparison registry (2026-12-23 UTC)

The user's T4 x2 comparison was validated and registered in migration 0028 as a separate manually executed experiment, preserving the original Phase 3 Kaggle job (3 results/18 artifacts). Detailed evidence, including measured divergence, memory, throughput, checkpoint costs, mixed eight-example evaluation, baseline reuse uncertainty, TensorFlow warnings, SDPA warning and unverified Kaggle shutdown/quota debit, is in `CUDA_COMPARISON_EVIDENCE.md`. The actual registry import was idempotent in test and development PostgreSQL. No model weights or optimizer-state files were deserialized locally. This is not a managed-worker run or production benchmark.

## Validated CUDA comparison and manual registry (2026-12-23 UTC)

The user's executed Kaggle T4 x2 comparison was validated from the preserved originals and safely unpacked copies. The combined archive matches all four separate stage downloads, pinned model/tokenizer/dataset revisions, selected GPU UUID, one PyTorch-visible T4, manifest, frozen selection/baseline, optimizer/sample progression and checkpoint ancestry. The resumed telemetry attests adapter/optimizer/scheduler/scaler/RNG/sampler restoration; optimizer-state files were not deserialized locally. Detailed measured metrics and warnings are in `CUDA_COMPARISON_EVIDENCE.md`. The saved notebook retains conditional baseline reuse; its earlier `FileExistsError` traceback is not preserved, and execution-count gaps do not prove exact rerun chronology.

Migration 0028 adds an immutable comparison relationship and composite same-job result foreign keys. `python -m tensorramp.comparison_import_cli <validated-dir> <combined-zip>` transactionally imports a separate manual experiment identity and four result stages without worker, attempt, lease or reservation records. Migration 0028 passed the dedicated PostgreSQL test upgrade and `alembic check`; the focused CUDA suite passed **5 tests, 0 failed, 4 warnings**, including rollback, concurrent duplicate import and idempotent retry. The actual validated evidence imported twice into test and development PostgreSQL with identical IDs. Both databases are now at 0028 with no Alembic drift.

Generated Kaggle/Colab notebooks now validate existing stage artifacts, completion state, baseline linkage and telemetry before reuse; partial state is preserved and rejected. Existing combined archive reruns compare against a freshly validated export. Existing baseline reuse is manifest/runtime checked in a selected-GPU subprocess. This affects notebook generation only; the executed original notebook and approved source-only ZIP are preserved.

Next: begin the bounded managed LoRA/QLoRA workload milestone using the validated manual comparison as evidence. Remote execution, remote TLS, trusted termination confirmation/reclamation and physical GPU scheduling remain disabled.

## Prior worker-bound dispatch state (before checkpoint transport, 2026-12-23 UTC)

Authenticated loopback agents explicitly bound by an operator to a scheduler inventory can discover eligible local CPU dispatches, claim with owner/epoch, acknowledge the matching reservation and launch into the existing fenced execution attempt, and renew the lease. Matching acknowledgements are idempotent; unstarted expired ownership can be reassigned. Discovery includes the same agent's active claims and running acknowledgements for restart recovery. Credential expiry at claim and renewal commit rolls back. See decision 0023. No worker-facing API launches the runtime; general job endpoints remain unauthenticated, so this is not local-user or tenant isolation.

Authenticated, attempt-scoped checkpoint upload/download and fenced publication are now implemented for the current local CPU dispatch; see the transport section above and decision 0025. Worker termination acknowledgement and independently verified remote reclamation remain **unimplemented**. Existing local Docker verification remains required before releasing physical CPU capacity; uncertain runtime state stays quarantined. No physical GPU allocation or remote deployment is enabled. Dispatch and checkpoint transport process tests use separate local agent processes on this Mac, not independent hosts.

The separate Kaggle and Colab notebooks, source-only ZIP and matched-comparison validator are described in `CUDA_COMPARISON_RUNBOOK.md`. Generated source, notebook syntax, CPU fixture lineage, integrity and archive import/export passed offline tests. No CUDA execution or platform session was performed; readiness on real Kaggle/Colab is unverified.

Full offline regression **205 passed, 0 failed, 0 skipped, 16 warnings in 504.05s**. Focused final worker/auth/comparison tests: **12 passed in 23.33s**. Migration 0027 and schema check passed on test before the full suite and the development upgrade; both databases now report 0027 head with no detected drift. Zero active reservations and zero TensorRamp-labeled worker containers; original Kaggle evidence revalidated. Additional spending $0.

The user approved one manual Kaggle experiment under a total 45-minute GPU-session cap and $0 additional spend. After the user's report that the single-T4 notebook failed preflight when Kaggle assigned two T4s, `notebooks/cuda_comparison_kaggle_t4x2_approved_45m.ipynb` was generated to accept one or two assigned T4s while exposing exactly one selected T4 to PyTorch. It records all assigned identities and the selected UUID, requires at least 8 GiB free VRAM and the fixed approved model/data revisions, and reserves eight minutes for final export/download/shutdown. The source-only upload package is unchanged. T4 x2 allocates two GPUs for the whole session; the prior failed attempt may have consumed quota, so the user must check account quota and stop any still-running session. The notebook can be paired with the existing private Kaggle dataset only if its source ZIP SHA-256 matches `fcfbbac0a86b100d2d550f720e12edd90f9816665d8392b8b61d62b5f3104998`; the account upload is not observable here. Copilot did not access Kaggle or start a workload. Wait for the user to execute manually and return the combined results archive; validate it before any further major implementation.

## Worker identity foundation (historical, 2026-12-22)

Partial local-only implementation: operator-enrolled worker UUIDs, random expiring bearer credentials, rotation and revocation, plus an isolated loopback reporting API with bounded heartbeat and identity-bound inventory. Reports do not enter scheduler inventory or grant execution authority. Remote workers, worker-bound durable dispatch, worker artifact transport, and remote physical reclamation are **not implemented**. Existing local CPU reclamation remains unchanged. The original unauthenticated job API still prevents claiming worker/job isolation on the same host. See decision 0022. Focused integration run: 57 passed; full offline regression: **199 passed, 0 failed or skipped, 14 warnings in 495.42s**. Both DBs are at 0025 with no detected drift; test migration and full regression preceded development upgrade. No active reservations or labeled worker containers; Kaggle evidence revalidated offline. See shared handoff for commands and limitations.

## Simulated multi-worker pool implementation (2026-12-22 UTC)

Migration 0024 adds explicit uniquely owned pool membership, backfilling existing anchors. Trusted callers can add compatible simulated inventories. Selection and locked admission evaluate CPU/RAM and a single exclusive GPU on each fresh, healthy worker separately; placement and rolling weighted history span compatible members, while tenant quotas and logical budgets remain global. A bounded polling reconciler releases and fences unstarted simulated launches when their worker becomes unavailable. Focused PostgreSQL tests cover heterogeneous placement, concurrent distinct-worker assignment and device exclusion, global quota/budget, fair-share history, stale inventory, reassignment, stale claims, rollback and restart. Physical CPU pools and their dispatch/reclaim protocol remain single-worker; no remote dispatch, physical GPU execution or cross-machine checkpoint compatibility is established. See decision 0021.

The pool row serializes all member admissions; final placement locks every member inventory and candidate selection still scans the complete queue. Scaling and latency under many workers are not measured. Outage recovery is polling-driven, batches 100 reservations per pass and consumes the existing launch-attempt budget. Fair-share normalization uses nominal compatible capacity, including stale/unhealthy workers, and is a heuristic; no authenticated multi-tenancy or exact dominant-resource fairness is claimed.

After test-first validation and a passing 189-test full regression, both test and development were migrated to 0024 with no Alembic drift. The expanded complete regression passed **192 tests, 0 failed, 0 skipped, 14 warnings in 482.49s**. A membership-authorization case added during that run was separately verified in a **13-test** multi-worker-focused run; no application code changed after the full run started. Both databases had zero active reservations afterward. The earlier full run exposed an unordered event assertion in the quota-preemption test; database evidence showed both initial `not_yet_eligible` and subsequent `quota_jobs`, and the assertion now checks for quota without assuming event order. See TESTING.md.

The independent seeded three-worker simulation completed 2,400 modeled workloads across 30 matched runs, with no reported model leaks or overcommit. FIFO first-fit mean wait/deadline attainment was 87.20 simulated seconds/50.62%, FIFO best-fit 81.45/51.67%, priority first-fit 70.06/54.17% and fair-share compatibility 99.05/49.79%. These aggregate trace statistics are not PostgreSQL or actual GPU measurements; see BENCHMARKING.md and its raw artifact for workload, fairness, fragmentation and outage results. A separately approval-gated CUDA experiment and worker plan is in GPU_STRATEGY.md. Additional spending $0.

The following investigation section is historical; the old statement that no multi-worker implementation existed describes the preceding session.

## Multi-worker scheduling investigation (previous session, 2026-12-22 UTC)

Multi-worker scheduling, worker-aware pool membership, cross-worker fair share and dispatch are **not implemented**. The current policy pool is keyed to one inventory worker; admission, fairness history, preemption and CPU dispatch authorization rely on that identity. Extending it safely requires coordinated membership, lock ordering, worker-specific placement and runtime fencing rather than aggregating separate hosts as one inventory. Physical GPU allocation remains disabled.

The five non-released test reservations reported below belonged to `test-simulation` inventories and `simulated-gpu` groups. Four were queued with expired startup launches; one was a claimed attempt with an expired lease on an unhealthy simulated worker. Their recorded requests and test order are consistent with resource tests which left fixtures active. The focused resource test run invoked the existing global expired-reservation reconciler, which released those five records through normal startup/lease-expiry transitions; no records were deleted. A fixture teardown now cancels only jobs created by that fixture and asserts their allocations are released. This addresses test cleanup, not a proven production resource leak; it does not establish a general absence of leaks.

Focused `tests/test_resources.py`: **17 passed**. Complete offline regression: **180 passed, 0 failed, 0 skipped, 14 existing warnings in 471.22s**. Afterward no test or development reservations remained active, and no TensorRamp-owned worker containers remained. Test and development databases remain at 0023 with clean Alembic checks; the Kaggle job retains three results and 18 artifacts and its bundle revalidated offline. No dependency, schema, multi-worker scheduler, GPU, cloud or paid-service changes were made.

## Phase 5 bounded candidate pages and cross-group CPU delivery (2026-12-22 UTC)

Policy scans now fetch queued rows in stable, keyset-paginated batches of 64 and continue through the complete queue; the batch size does not cap admissions or hide feasible jobs. The existing Python policy rank is compared across batches, preserving stable FIFO/priority ties, fair-share selection, quota/budget precedence, starvation protection and large-job draining. PostgreSQL aggregates fair-share reservation history by tenant, compatibility demand is accumulated per device, and migration 0022 replaces the group-only index with `(group_id, job_id)`. Ordinary candidate-row memory is page-bounded. Total database work and pool-lock duration remain linear/unbounded in queue length when a full scan is needed; strict-priority preemption retains its ranked candidate list to preserve proposal ordering. See decision 0020.

Cross-group dispatch discovery is durable and keyset-paged. A receiver must be configured for the same pool worker, local CPU worker, `resource-cpu` runtime and immutable image as the dispatch's source group. Receiver identity joins the owner/epoch and is checked by the broker and a PostgreSQL deferred guard. Expired ownership can be reassigned to another eligible group; stale receiver/broker claims fail. Existing polling is the fallback, so correctness does not depend on PostgreSQL notifications. A real PostgreSQL CPU process test executes a source group's job from an equivalent receiver group's service.

The dispatch-specific Docker create-response crash test kills the broker after Docker returns an ID but before identity publication commits. It observed only an inert `created` container with the test launch's deterministic name and TensorRamp owner label. Recovery held capacity through lease expiry, found and removed that exact container, confirmed termination, then released the reservation. No ambiguous physical state was released.

The first full run after adding the receiver service test had 178 passed and 2 failures caused by recursively scanning temporary worker directories in the shared test event helper. Reverting that helper to its original shallow log scan removed the race and preserved the targeted receiver test. After final receiver-poll eligibility changes, the complete regression passed **180 tests, 0 failures, 0 skips, 14 existing warnings in 468.83s** (`.local/phase5-bounded-dispatch-final2.log`). The warnings are LibreSSL/urllib3 and PEFT fixture warnings.

Test and development DBs are both at 0023 head with clean Alembic checks. The preserved Kaggle job remains queued with three results and 18 artifacts; its offline evidence bundle revalidated. There are no active physical reservations or TensorRamp-owned containers; the five remaining non-released test reservations have no runtime identity. Development has no active reservations, scheduling pools or dispatches. A rolled-back 4,096-row synthetic queue plan used `ix_supervised_group_job`, returned a 64-row index-only candidate batch in 0.149ms (64 heap fetches, 252 shared-buffer hits); raw output is `.local/phase5-bounded-candidate-explain-2026-12-22.txt`. This is a query-plan sample, not a workload benchmark. Physical GPU allocation remains disabled; no multi-worker implementation has started. No cloud, Bedrock, GPU or paid-service use; additional spend is $0.

The comparable 36-case simulated-inventory benchmark recorded 1,051 poll transactions, 192 admissions, 859 no-admission responses, 9,526 candidate rows and zero reported leaks/overcommit. It does not show a general latency improvement. The separate CPU ownership benchmark measured claim p50/p95/p99 of 29.90/53.21/63.23ms over 96 calls. Six actual equivalent-group CPU process observations measured dispatch-to-ack p50/p95/p99 of 1.071/1.100/1.100s and dispatch-to-ready of 1.909/1.926/1.926s. These are distinct paths and not a controlled speedup comparison; raw artifacts and limitations are in BENCHMARKING.md.

The next implementation milestone is simulated multi-worker inventories and worker-aware reservations, shared tenant fairness/quotas, and independent failure domains, verified with real PostgreSQL concurrency tests. Full-queue database work and pool-lock duration remain O(queue size); ordinary candidate-row materialization is page-bounded, but strict-priority preemption still retains its ranked candidate list. No simulated worker should be represented as distributed GPU execution.

## Phase 5 local CPU durable dispatch (initial group-local stage, 2026-12-22 UTC)

**Verified at the trusted, policy-bound local CPU scope.** Resource reservation and dispatch creation commit together. Pending records carry job, group, worker, reservation and launch identities. The group service claims a dispatch with a database-clock deadline and monotonically increasing ownership epoch. The broker's existing job-lease claim checks that epoch and atomically acknowledges the matching execution attempt and fencing token. Deferred commit guards reject expired ownership, and a transition guard protects immutable identity and epoch progression. A matching acknowledgement can be read repeatedly without launching another worker. After an owner disappears, a new service may claim the pending reservation after ownership expiry. An expired or superseded owner cannot claim a lease or release the new owner's reservation. Once a job has claimed its execution lease, existing container termination checks, quarantine, quotas, checkpoint recovery and preemption remain authoritative. See decision 0019.

At this initial stage, dispatch ownership was group-local. The later milestone above adds equivalent-group delivery, bounded candidate pages and the Docker create-response/identity-publication crash test. Remote worker authentication, multiple-worker scheduling and physical GPU allocation remain unimplemented. Existing conservative runtime reclaim and quarantine remain authoritative. Hard tenant quota applies while a dispatch reservation is pending.

The lease-expiry test now waits for the latest database-authoritative lease after worker termination, rather than for an earlier snapshot. A deterministic test injects a valid late renewal, proves reconciliation leaves the job running after the old deadline, then concurrently reconciles after the current deadline and verifies exact checkpoint recovery. Both original failed runs left last heartbeat timestamps 126–128 ms after the checkpoint row's transaction-start timestamp and six seconds before the final lease deadline. The earlier snapshot itself was not recorded, so the exact ordering in those runs cannot be proven. No production lease/recovery code was altered for that test correction.

Final complete offline regression **174 passed, 0 failed, 0 skipped, 14 existing warnings in 455.17s** with both approved local CPU images. The restored pre-dispatch baseline was 168 passed (449.42s), after four successful focused runs of five recovery/concurrency tests. An intermediate dispatch run passed 172 tests (454.55s) before final hardening. Six dispatch tests passed separately (15.36s), including killed scheduler before commit, killed owner after commit, concurrent claims, owner expiry, stale release and broker, acknowledgement retry, commit-time expiry rollback, cancellation and tenant quota. Existing actual broker/supervisor failures, checkpoint-aware recovery, physical reclaim/quarantine, preemption, budgets and artifact integrity passed in the final suite. The preexisting 14 warnings are one LibreSSL/urllib3 and 13 PEFT fixture warnings.

At this initial group-local stage, the test DB was upgraded 0019→0020→0021 first and development followed after the final passing suite; both were then 0021 head with no Alembic drift. The newer migration and final database verification are recorded in the bounded-candidates section above. No dependency installation, external service, AWS, Bedrock, GPU session or paid resources. Additional spending $0.

The comparable 36-case simulated GPU scheduling benchmark had 1,067 transactions/192 admissions, zero reported leaks or overcommit. Eight-poller FIFO p95/p99 228.51/307.99 ms and fair share 234.90/288.76 ms were higher than the prior peer-batched run. It does not exercise the CPU dispatch path. A separate 12-repeat CPU database microbenchmark had 12/12 admissions per mode, zero leaks/overcommit, and eight imposed polls/admission. Dispatch ownership claim p50/p95/p99 17.42/24.50/26.54 ms over 96 calls. Among 29 released actual epoch-one CPU process tests, dispatch creation→ack p50/p95/p99 .386/.395/.418 s and creation→worker-ready 1.197/1.215/1.246 s. Observational mixed-test measurements, no controlled launch baseline and no general speedup. See BENCHMARKING.md for raw files and methodology.

The next step at that stage was bounded candidate selection and cross-group delivery; both are now completed and documented above. Proceed to simulated multi-worker inventories and worker-aware admission with PostgreSQL concurrency tests. Do not present the CPU dispatch mechanism as authenticated multi-tenancy or an established performance win.

## Phase 5 scheduler contention: partial peer-query batching (earlier, 2026-12-22 UTC)

Pool arbitration now reads active running and unexpired startup launches for all recently polling peer groups in one grouped PostgreSQL query, instead of querying separately per peer. The current group's locked capacity check and final resource, tenant, budget and launch admission remain unchanged. A targeted PostgreSQL test compares grouped counts with the existing per-group calculation for running, reserved, expired and idle groups and verifies one query. Focused policy, tenant and reservation suite: **41 passed**. Two full runs each had **167 passed, 1 failed, 0 skipped, 14 warnings**, both failing the existing container natural-expiry reconciliation assertion; that case passed in isolation and the cause remains unresolved. See TESTING.md.

The unchanged real PostgreSQL continuing-poll benchmark completed 36 cases and 192 admissions both before and after, with all feasible slots filled and zero reported leaks or overcommit. Total transactions were 1,060 before and 1,027 after; eight-poller FIFO p95/p99 worsened from 142.91/162.35 ms to 152.93/185.18 ms, while fair share fell from 159.54/204.17 ms to 137.59/155.19 ms in these small runs. No general speedup is established. Raw samples, measurement limits and the preserved original baseline are in BENCHMARKING.md.

At that point durable dispatch ownership, notification-assisted discovery, bounded candidate selection and multi-worker scheduling were not implemented. The later local CPU dispatch work and its remaining process-test limits are described above.

## Phase 5 cooperative checkpoint-aware CPU preemption (2026-12-22 UTC)

**Verified at opt-in single-victim local ARM64 Docker CPU scope.** The existing strict-priority scheduling pool creates an immutable fenced request only if the urgent compatible workload fits after releasing one victim and passes quota/budget and conservative benefit checks. The capable worker cooperatively stops at a newly committed periodic checkpoint, under the current lease and fencing token. Trusted runtime exit-code-zero verification precedes voluntary attempt classification and requeue, and confirmed container removal precedes resource release. Uncertain termination retains the reservation. PostgreSQL enforces transitions and commit-time authority (migrations 0018–0019). Ordinary execution failures and confirmed voluntary preemptions have separate durable counters; retries retain original scheduling identity and resource-time. Limits include priority gap 20, minimum runtime/checkpoint freshness, estimated benefit, protected age, 15-second request deadline, 10-second pool cooldown and one successful preemption per job. Default off, strict-priority physical CPU only, requires an available polling-group slot for the requester. See decision 0018. No physical GPU execution or preemption.

Actual process tests trained the victim to step 12, preempted at a valid checkpoint, ran the urgent job and resumed to step 32 under fence 2, with exact nested model/optimizer/scheduler/RNG/sampler/loss and validation equality to uninterrupted same-image training. Validation loss 0.2722495496273041, accuracy 88.28125% on 128 examples. The victim used one voluntary preemption and zero execution failures even with max_attempts=1. Supervisor restart, broker death, independent exit-proof recovery, late/duplicate acknowledgement, cancellation/completion races, deadline timeout, checkpoint rollback and concurrent selection were exercised. Existing physical limits, quotas, simulation safety and managed result tests remain passing.

Final complete offline regression **167 passed, 0 failed, 0 skipped, 14 existing warnings in 435.32s**. Initial full run 166 passed and one legacy stale lease renewal/failure-counter FK lock inversion failed; corrected failure-counter update to clear the prior worker FK atomically and six focused lease/retry tests passed. The final complete rerun passed. Dedicated test DB migrated 0017→0018→0019 first; development upgraded only after the final pass. Both at 0019 head and Alembic detects no drift. Dev Kaggle evidence remains queued, three results/18 artifacts, verified bundle; zero dev reservations/pools/preemption requests. Test active physical reservations zero and no project-owned worker containers remain. Dedicated PostgreSQL healthy on localhost 55439.

Measured 13 CPU comparison samples, including nine matched (three per mode), three supervisor-restart stress runs and one exploratory pilot. Mean urgent queue waits 11.459 s nonpreemptive, 1.552 s restart-zero, 3.365 s cooperative; eight-second deadline 0/3, 3/3, 3/3; mean makespan 18.418, 23.521, 20.298 s respectively. Cooperative preserved 12 updates per run, mean request-to-termination 2.927 s, checkpoint publication 28.41 ms, restore 3.190 ms; restart-zero repeated 12 updates. Separate five-seed simulation 150 matched traces/450 outcomes, mean urgent waits 5.680/.200/1.697 modeled seconds. All measured comparison reservations were released and nonoverlapping. BENCHMARKING.md preserves raw results and exact method; no GPU extrapolation. Previous PostgreSQL eight-poller p95 145.81/142.40 ms remains the optimization baseline.

Additional spending $0. Source-only local worker image derived from the exact already approved parent without downloads, original image retained. No AWS, Bedrock, GPU sessions, model/data downloads or new dependencies. Next implement durable claimable dispatch and bounded queue selection to reduce shared-pool lock contention and peer polling, then repeat the identical PostgreSQL benchmark with concurrency/authority tests. Multi-worker pools, authenticated tenant/workers, physical CUDA reclaim and actual GPU benchmarking remain future work.

## Phase 5 persistent scheduling policies (2026-12-21)

**Verified for an explicitly configured local scheduling pool.** The PostgreSQL policy row dedicates one simulated inventory worker (including heterogeneous exclusive GPUs and shared CPU/RAM) or an enrolled actual CPU pool to participating groups. FIFO, strict priority, priority aging, weighted dominant resource-time, first fit, best fit and compatibility-aware placement are implemented. Priority/eligibility/deadline are trusted enrollment attributes; policy version and decision-time effective priority persist with the enrollment and audit event. Base priority is bounded 0–100. Queue age accrues only from retry/eligibility time while waiting, and delayed reclaim or startup expiry resets eligibility to at least actual release. Aged hard-fit, quota/budget-eligible jobs can drain the pool to prevent fragmentation starvation under the documented assumptions. Fairness derives from rolling durable reservation history and tenant weights. Policy changes and selection serialize per pool, with actual launch/admission transaction locks and fencing intact. Unbound groups cannot consume dedicated inventory. A bounded readiness lease gates cross-group ordering and requires continuing polls. See decision 0016.

Actual PostgreSQL tests cover deterministic ordering/deadline ties, weighted allocation and fresh-engine history, controlled continuing high-priority arrivals, large-job drain, quota/budget precedence, policy updates racing selection, cross-group contention, transaction rollback, retry history and delayed startup release, placement compatibility and simulated isolation. A genuine policy-bound local ARM64 CPU worker container was killed after checkpoint 4 and recovered with fence 2 to step 12; restore 0.003074166 s, validation loss 0.45342618227005005 and accuracy 78.125% on 128 examples. Both reservations released. No active physical test reservations or labeled worker containers remained.

Predeclared 5-seed × 3-scenario × 6-policy simulation matrix completed all 90 runs (7,200 repeated workload evaluations), zero leaks/overcommit. Strict priority achieved 53.17% aggregate deadline attainment with 293 s mean per-run p99 first-placement wait; FIFO first fit 43.08% and 222.53 s. Fair-share compatibility improved mean wait versus fair-share first fit (102.245 vs 125.600 simulated seconds) while conservative aging drain reduced throughput across these traces. Full trade-offs, per-tenant accounting and raw traces in BENCHMARKING.md. The original 80-job benchmark remains intact. Final-code actual PostgreSQL continuing-poll benchmark: 36 cases, 1,048 transactions, 192 admitted, 856 no-launch responses, all feasible slots filled, zero failures/leaks/overcommit. Ample-inventory p95 for FIFO/fair share with eight pollers was 145.81/142.40 ms. Initial one-shot and earlier continuing-poll raw sets are preserved and explained. Simulated GPU resources were used by all scheduler benchmarks; no GPU session or billed resource involved.

Test PostgreSQL migrated first to 0017. Final full regression **154 passed, 0 failed, 0 skipped, 14 existing warnings in 227.93s** (earlier complete 150 passed). Development migrated 0016→0017 after final pass. Both databases 0017 head and Alembic checks report no schema drift. Existing development Kaggle job still queued with 3 results and 18 artifacts; bundle revalidation passed, no development resource reservations or policy pools. Additional monetary spending $0.

Next implement durable fenced cooperative CPU checkpoint request and pause/requeue states, confirmed termination before capacity release, separate failure/preemption limits and cooldown, and exact interrupted-versus-uninterrupted process tests (decision 0017 design). No preemption execution yet. Further work includes efficient arbitration/queue scans, multi-worker pool fairness, authenticated tenant and priority authority, physical CUDA scheduling/reclaim, telemetry exporters and real hardware benchmarking.

## Phase 5 resource-backed local CPU and tenant admission (earlier 2026-12-21)

**Verified at the local Docker CPU and logical scheduler scope.** An explicitly enrolled local Docker pool reports actual ARM64 VM CPU and memory capacity, supports configured allocatable CPU/RAM and shares the same PostgreSQL reservation/lease lifecycle as simulation. The approved image and legacy manifests are unchanged. Resource-backed workers use durable container identity before start, cgroup v2 CPU/memory/swap limits, fenced managed completion, and explicit runtime reclamation. Direct simulated broker launch is rejected. Physical GPUs remain ineligible. See decision 0015.

Actual PostgreSQL tests cover competing CPU reservations, worker/container SIGKILL, broker and supervisor SIGKILL, restart, natural expiry, quarantine under injected runtime unavailability, stale termination rejection, pending/startup/running cancellation, and release only after confirming the owned container is removed. Both recovered CPU runs resumed at step 4 and finished step 12, with validation loss 0.4534261823 and accuracy 78.125% over 128 examples. Direct container cgroup checks showed one CPU, 1 GiB RAM and zero swap. All eight physical reservations in the final regression were released; no active physical reservation or labeled worker container remained. See BENCHMARKING.md for measured recovery events (correctness samples).

Optional trusted-operator tenant enrollment binds durable quota limits to resource reservations across supervisor groups. PostgreSQL serializes admission for job count, CPU, RAM, simulated GPU count and VRAM. Integer microusd estimated-budget reservations, release/settlement and rollback are verified under concurrency. Nonzero estimates are simulation-only; no real billed-cost provider or authenticated tenant boundary is implemented. Durable events record resource, budget, job and runtime transitions with attempt/fence lineage. No new dependency or image downloads.

Test migrations 0014–0016 applied before development. Final offline regression **137 passed, 0 failed, 0 skipped, 14 existing warnings in 209.40s**; prior complete runs 131 and 136 passed. Both dedicated databases are 0016 head and Alembic check reports no schema drift. Development Kaggle job remains queued with three results and 18 artifacts, no development resource reservations; the validated pilot recheck passed. Docker PostgreSQL remains healthy on localhost 55439. Additional monetary spending $0, no AWS, Bedrock or actual GPU workloads.

Next implement persistent priority-aware queue ordering and tenant fair-share/aging with the same atomic admission path, repeat seeded benchmark matrix and measure genuine database transaction overhead. Then checkpoint-aware preemption with confirmed termination. Host/power-loss recovery, remote worker authentication, actual pricing and billing, multi-GPU scheduling, physical GPU reclaim/isolation, managed LLM workers and telemetry exporters remain unverified or future work.

## Phase 5 initial local simulation milestone (historical)

Typed optional manifest resources, worker/device inventory and PostgreSQL 0013 exclusive GPU/CPU/RAM reservations are implemented. Explicit simulated supervisor groups reuse durable launch admission, competing group row locks and attempt fencing. Shared worker CPU/RAM and exclusive device capacity, stale/conflicting inventory, health, cancellation, failure/expiry, restart visibility and rollback are verified with actual PostgreSQL. Physical inventory is non-admissible metadata; no device runtime, physical reclaim or GPU job execution exists. Existing CPU supervision and historical manifest serialization remain compatible. See decision 0014.

Full offline regression ran twice: 117 passed in 173.88s and 120 passed in 172.89s, zero failures/skips, 14 existing warnings each, including the previously approved local CPU container and process recovery tests. Final resource isolation hardening, strengthened CPU/RAM race and cross-group expired-reservation reconciliation passed 21 focused resource/heartbeat/reconciliation tests, 0 failed, 66 other tests deselected. Dev/test migrated to 0013 after the full regression and Alembic check reported no drift. Dedicated development registry remains three Kaggle results and 18 artifacts, job queued; zero development resource reservations. Simulation benchmark compared identical seed-42 80-job traces, 16 injected failures and zero leaks/overcommit. See BENCHMARKING.md for results/limits. No actual GPU, paid or cloud activity.

Next: extend explicit reservation authority to real local CPU worker launches and confirmed process termination/reclaim, then implement tenant quotas/budgets and measured scheduler telemetry. GPU execution and external worker access require separate approval.


## Current state (2026-12-20 21:39 MST)

**Phase 4 verified at local CPU scope.** Explicitly enrolled jobs are discovered by a restartable supervisor with PostgreSQL-backed launch fencing, capacity, retries and backoff. Actual worker and broker kills trigger natural-expiry checkpoint recovery; a project-local watcher restarts a killed supervisor without a duplicate authoritative attempt. Graceful shutdown/restart, failure isolation, concurrent CPU jobs, stale fencing and the approved local ARM64 Linux container are tested. This is not a system daemon or host/power-loss recovery, and a disconnected stale process can still physically execute until stopped. Managed LLM execution, native Linux GPU and comprehensive hostile-worker isolation remain unverified.

Read-only legacy inventory classifies references, unknown paths and potential untracked candidates in isolated fixtures; it cannot adopt or delete them. No development snapshot was inventoried, enrolled or removed. Migrations 0011–0012 passed on the test database before development migration; both DBs are 0012 with no Alembic drift. Final full offline regression: **108 passed, 0 failed, 0 skipped, 14 warnings in 170.30s**. The Kaggle registry remains 3 results and 18 artifact rows, and validated evidence passed revalidation. Additional spending: $0. Phase 5 simulated GPU inventory/reservation implementation is next; no scheduler exists yet.

## Snapshot lifecycle and managed LLM results (2026-12-20)

Migrations 0009–0010 add opt-in, durable local snapshot reservations, immutable historical checkpoint deletion protection, reference guards, cleanup intents and audit events. Dry-run-by-default bounded collection protects published history and recovery readers; killed publisher/collector processes, rollback, concurrent publication/import/collectors, symlinks, unavailable resources and isolated deletion fixtures were tested. Untracked and legacy snapshots remain protected and cannot yet be collected. No existing development artifact was deleted or enrolled. The separate LLM managed-result API validates offline tiny-LoRA bundles, checkpoint hashes, metadata and fenced transactional completion; there is no managed LLM runtime or new GPU evidence. Details and limits: decisions 0010 and 0009.

Final offline suite: **98 passed, 0 failed, 0 skipped, 14 warnings in 75.65s**. Migrations 0009 and 0010 were tested first, then development upgraded; both DBs are 0010 with no Alembic drift. The existing Kaggle job retains three results and 18 artifact rows, and its validated local evidence passed revalidation. Additional spending $0. Unattended supervision was not extended or newly verified. Earlier sections below are historical session records, not the current status.

Phase 1 local backend and Phase 2 CPU training/recovery acceptance checks passed on 2026-12-20. Phase 2 measured synthetic 120-step neural network training, interruption at step 47, exact CPU restoration, final validation loss 0.177349776 and accuracy 92.1875%, with three imported results and 17 artifact records. The original evidence and configuration remain preserved.

**Phase 3 personal Kaggle pretrained LoRA pilot completed and was imported at limited scope; see the later Kaggle section and PHASE_3_KAGGLE_EVIDENCE.md.** Separate LLM modules provide pinned manifest, deterministic structured extraction preparation, strict schema and JSON evaluation, real PEFT LoRA update loop, optional QLoRA admission, checkpoint publication/restore with safetensors plus optimizer state, baseline/final evidence, GPU telemetry, safe bounded ZIP transfer, and result validation/import using existing PostgreSQL tables. Tiny randomly initialized Qwen CPU fixtures verify exact CPU resumption. The Kaggle pilot does not establish reliable quality improvement or deterministic GPU equivalence; production QLoRA remains unexecuted.

Verified public revision/size metadata only. Selected Qwen/Qwen2.5-0.5B-Instruct revision 7ae557604adf67be50417f59c2c2f167def9a775, dataset LiquidAI/structured-extraction revision 8e75ddc465f0785ff1030eb2e0aecfce695e3130 (both Apache 2.0); no model weights/tokenizer files or dataset downloaded. Colab notebook and source-only ZIP prepared and syntax-checked, no Colab access. PHASE_3_PLAN.md contains the specific 8-step FP16 LoRA pilot with 45-minute maximum proposed runtime and admission criteria. No quality improvement claimed.

Python 3.9.6 and PyTorch 2.8.0 CPU ARM64 preserved. Optional LLM stack installed: Transformers 4.51.3, Datasets 3.6.0, PEFT 0.15.2, Accelerate 1.6.0, Safetensors 0.5.3; jsonschema 4.23.0 added to core metadata validator. No CUDA or bitsandbytes dependencies installed. Backend result importer remains Torch-free. Dedicated PostgreSQL container restarted after user launched Docker Desktop, healthy at 127.0.0.1:55439; dev/test schema 0002 head, no drift; no new migration.

Final test suite: 32 passed, 0 failed, 0 skipped in 6.24 seconds. Nine PEFT warnings indicate the random fixture has no pretrained config; no network downloads occurred (offline flags). Notebook source cells parsed, source-only ZIP generated. No AWS, Bedrock, Colab, GPU execution or paid resources. No Git repository. Historical Phase 3 local verification result preserved.

## Kaggle preparation

The user approved the unchanged eight-update FP16 Qwen LoRA pilot on personal free Kaggle GPU quota, 45 minutes total and $0. The Kaggle notebook and private source-only ZIP are prepared; raw or auto-extracted Dataset mount supported, one visible GPU even on a two-T4 allocation, actual hardware/internet/dependency checks, isolated package overlay with CUDA-stack protection, manual gate and deadline-bounded subprocesses, stage and combined exports, strict lineage validation and existing registry import. GPU metadata explicitly records execution_environment=kaggle; Colab alternative remains available and distinct. Actual Kaggle runtime, packages, GPU quota, training, evaluation and import have not occurred. Local full regression suite: 38 passed, zero failed or skipped in 6.26 seconds; both databases remain 0002 (head). Next: follow KAGGLE_WORKFLOW.md, upload private source and notebook, run only preflight, review actual report and manually enable approved pilot. No Kaggle account/API access, public uploads, GPU work, AWS, Bedrock, paid resources or model/dataset downloads occurred.

## Python 3.13 Kaggle compatibility preparation

User reported Kaggle GPU preflight failed at the Python 3.10–3.12 guard on Python 3.13.16, Torch 2.11.0+cu130, two 15,360 MiB T4s and driver 580.178.04. This is user-reported preflight only; no pretrained downloads, data processing or training. Updated guard allows 3.13 provisionally while retaining the pinned 4.x overlay, protected CUDA dependency resolution, single visible GPU and an additional CPU LoRA update/checkpoint restore before GPU admission. Added CPU-only Kaggle notebook and regenerated source package. Compatibility on Kaggle remains unverified. Local full suite: 40 passed, 0 failed/skipped in 6.39 seconds. No AWS, Bedrock, paid compute or GPU activity performed by this session.

## Kaggle pilot and Phase 4 continuation

Phase 3 pilot scope completed on personal Kaggle T4 and validated/imported locally: 3 results, 18 artifact rows, job remains queued. Uninterrupted GPU equivalence, crash interruption, true frozen tensor equality and GPU utilization are not demonstrated. See PHASE_3_KAGGLE_EVIDENCE.md for actual baseline/final quality (including regressions), hashes and metrics.

At the initial Phase 4 baseline PostgreSQL 0003 added simulated worker registration, competing lease claims, monotonic fencing tokens, expired-attempt reassignment and stale completion rejection. 41 tests passed after correcting one initial lease test failure, no skips. At that point heartbeat renewal and fenced checkpoint publication were not yet implemented; the subsequent section records their implementation. Updated Kaggle notebook stage reuse is locally syntax and packaging tested only; no additional GPU session.

## Phase 4 checkpoint publication and renewal (2026-12-20)

Migrations 0004 and 0005 add managed checkpoint metadata, a per-job latest pointer, immutable metadata and a deferred commit-time lease check. CPU v1 and LLM v2 snapshots are copied into a trusted control-plane store and validated; PostgreSQL serializes publication and lease reassignment. Current-attempt identical retries are idempotent, conflicting IDs and non-advancing or incorrect parents are rejected, and recovery revalidates the selected snapshot. Manual imports are blocked after any lease, preserving existing records. A simulated-worker heartbeat primitive extends a live lease but cannot revive an expired one.

Final offline suite: **57 passed, 0 failed, 0 skipped, 13 warnings in 7.37s**. Both test and development databases are at 0005 with no Alembic drift; the test database was migrated and the complete suite passed before the development upgrade. Kaggle job retains 3 results and 18 artifact rows. Store permissions, real independent workers, automatic heartbeat/failure detection, managed final-result publication, safe orphan collection, remote storage and abrupt process/power failure are not verified. See decisions/0006-fenced-checkpoints.md. No dependency changes, cloud, Bedrock, GPU or paid operations in this session.

## Phase 4 local process recovery (2026-12-20)

Migration 0006 adds a default limit of three total lease attempts and persisted attempt expiry reason/time. A trusted broker starts a genuine CPU PyTorch child under a macOS sandbox, relays its heartbeats and publishes checkpoints with the existing fence. An explicitly started reconciliation loop requeues expired attempts or fails exhausted jobs. No service is automatically installed. Workers do not receive database credentials, a Docker socket or direct database networking.

The controlled test killed the first process after step 4, forced lease expiry using database time, reconciled, restarted the control-plane engine, acquired fence 2 and resumed through step 12. Model, optimizer, scheduler, Python/Torch RNG, sampler state, batches, loss history and validation matched an uninterrupted CPU reference exactly. Existing native CPU checkpoint recovery and the crash-after-final-checkpoint case also passed. Direct worker store operations, symlink/hard-link attacks, networking and subprocess creation were denied in the tested sandbox. These tests do not establish comprehensive adversarial isolation, natural expiry timing, power-loss recovery or remote execution; see decisions/0007-local-worker-recovery.md.

Final full offline suite: **68 passed, 0 failed, 0 skipped, 13 warnings in 19.81s**. Both databases are 0006 with no Alembic drift. The test database was upgraded and the full suite passed before development was upgraded. Original Kaggle job remains at 3 results and 18 artifacts. No dependencies installed or new cloud/GPU/paid use.

## Phase 4 local supervision and natural expiry (2026-12-20)

A fail-closed worker-runtime interface retains the macOS sandbox and explicitly rejects unavailable Linux, NVIDIA and Kubernetes runtimes before claiming. A job-scoped broker/reconciler CLI emits structured events, handles SIGTERM, and retries transient database failures with bounded backoff; it is not automatically started or restarted. Worker pipe-loss detection stops at control points. The existing macOS direct-store/network restrictions remain tested, but comprehensive hostile-worker or container isolation is not established.

One test killed a real CPU worker after step 4 and waited for natural PostgreSQL lease expiry without editing timestamps. Another killed a separate broker process at committed step 4, observed its waiting child exit, restarted an actual reconciler process, acquired fence 2 in a new broker process and resumed through step 12. It checked stale publication and completion, duplicate completion, durable attempts, idempotent reconciler restart, SIGTERM cleanup and exact model/optimizer/scheduler/RNG/sampler/history/validation equality against an uninterrupted CPU reference. No-checkpoint recovery starts at step zero; corrupted snapshots remain rejected. Earlier tests cover concurrent reconciliation, heartbeat races and retry exhaustion. A single measured local sample is retained in `artifacts/benchmarks/local-cpu-recovery-2026-12-20.json`; it is not a comparative performance study or GPU evidence.

Full offline suite: **73 passed, 0 failed, 0 skipped, 13 warnings in 49.30s**. Test and development databases remain at 0006 with no Alembic drift; no migrations or dependency changes. Linux/container isolation is blocked on an approved compatible image, and managed final-result publication and orphan cleanup remain unimplemented. MLflow, vLLM, observability, GPU scheduling, Kubernetes and optional Bedrock are roadmap items only. No additional GPU/cloud/paid use; $0 spent.

## Linux CPU container and managed results (2026-12-20)

After explicit approval, built an ARM64 Linux CPU image from the pinned Python base and locked CPU dependencies using a source-only build context. It remains local as `tensorramp-cpu-worker:local-20261220` (image ID and download/disk details in decision 0008). The broker launches that exact local image without pulling, non-root, with no network or credential/store/socket mounts, a read-only root, dropped capabilities, no-new-privileges and CPU/memory/PID limits. On Docker Desktop Apple Silicon, tests inspected the container and denied store/symlink writes and reads, root filesystem modification, credentials/socket access and network connection. This is not a native-Linux test or comprehensive hostile-worker audit. A macOS-generated synthetic dataset fingerprint differed in Linux and was rejected; generate the manifest in the same image and do not assume macOS↔Linux checkpoint compatibility.

Tests killed a real container after step 4, waited for natural DB-clock lease expiry, raced two reconcilers, resumed under fence 2 and matched all CPU model/optimizer/scheduler/RNG/sampler/history state and validation against an uninterrupted Linux reference. A separate actual broker SIGKILL test observed its container and Docker client exit, restarted the reconciler and broker processes, resumed, and rejected stale and duplicate completion. Single-sample timings are in BENCHMARKING.md; no GPU or performance improvement is claimed.

Migrations 0007 and 0008 add immutable CPU managed-result lineage, transactional result/job/attempt completion, insert and deferred lease guards, idempotent committed retries and permanent managed-completion policy. Existing Kaggle/manual results stay separate; the Kaggle job remains queued with 3 results and 18 artifacts. Tests cover conflict/concurrency, row-lock races, forged/stale credentials, corruption, rollback, commit-time expiry, policy bypass and recovery from an already-final checkpoint. Managed LLM results and transaction-safe orphan cleanup remain unimplemented.

Final full offline suite with the local worker image: **85 passed, 0 failed, 0 skipped, 13 warnings in 71.55s**. Test DB was migrated and the complete suite passed before the dev DB upgrade; both are 0008 with no Alembic drift. The pinned base and local worker image remain on disk; no test worker containers remain running. No GPU/cloud/Bedrock use; additional monetary spending $0.

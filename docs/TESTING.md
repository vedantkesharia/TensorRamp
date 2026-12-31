# Testing

## Hashes of comparison archives, sums of inference benchmarks (2026-12-31, 21:57 to about 22:45 UTC)

One Mac, CPU, no cloud, no GPU, no download, $0. **Separate runs.** Both faults were found by Codex when it verified the repairs below.

**Failed first, on the old code:** 11 test cases. Backup and restore were repaired one after the other, so each was seen to accept a changed archive on its own. The fixtures use the migrated schema with both comparison tables.

| Run | Result |
|---|---|
| Regression, `full-20261231T220629`, 17 parts | **1,127 passed, 0 failed, 4 skipped** |
| Browser suite; frontend unit tests | 97 of 97; 20 of 20 |
| Types | Clean. A first run beside the browser suite failed, because that suite was just building the files it reads |
| `recovery_drill.py`, `deployment_acceptance.py` | Passed |
| **Fresh local cluster, 10 chosen drills** | **10 of 10, 67 of 67 checks, one uninterrupted pass,** about 15 minutes, deleted |
| Three existing backups of development, restored for comparison | 127 of 127 files each, now with the hashes of all comparison archives; backups unchanged |
| The four registered comparison archives of development | Equal to their recorded hashes |
| Demo on the final code, walked through by script | Passed, no refused request, no error in the browser |
| Evidence and development data | 41 of 41 hashes; 5 jobs, schema 0035, 29 MLflow runs, 23,294 evidence files, equal to before |

| Shown in the cluster, one sample each | Observed |
|---|---|
| LoRA, QLoRA or paired archive changed in place, same name and size | No backup, recorded failure, older backups kept |
| Signed older backup with such an archive, in both older formats | Refused, services stayed stopped, nothing in the store |
| Loss of everything, then the good backup | 12 jobs and 142 files back, no difference |

**Not shown in a cluster:** the tenant rule for sums. It is tested against PostgreSQL through the real routes: the answers to another tenant are equal before and after a private benchmark is registered. The drills `upgrade` and `image` were not repeated.

## Three release blockers repaired, local cluster (2026-12-31, 03:35 to about 05:00 UTC)

One Mac, CPU, no cloud, no GPU, no download, $0. **Separate runs.** Each repair began with a test that failed on the old code: `SECURITY_REVIEW.md`, "Follow-up review by Codex".

| Run | Result |
|---|---|
| Regression, `full-20261231T034301`, 17 parts | **1,117 passed, 0 failed, 4 skipped** |
| Browser suite; frontend unit tests; types | 97 of 97; 20 of 20; clean |
| `recovery_drill.py`, `deployment_acceptance.py` | Passed |
| Cluster, first pass, from the image of `e9b0256` | 10 of 11 parts passed. **`upgrade` failed 2 checks through a mistake in the drill:** that agent already sends the last checkpoint with its result, and simply finished the job |
| **Cluster, second pass, fresh, from charts and images of `16d9b42`** | **11 of 11 drills, 73 of 73 checks, one uninterrupted pass** |
| Three existing backups of development, restored for comparison | 127 of 127 files each; backups unchanged |
| Demo, walked through by script | Passed, no error in the browser |
| Evidence and development data | 41 of 41 hashes; 5 jobs, schema 0035, 29 MLflow runs, 23,294 evidence files, equal to before |

**Shown in the cluster (second pass, one sample each):**

| Scenario | Observed |
|---|---|
| Control plane and charts replaced while the old agent runs a LoRA job | The attempt ended with its lease and the job waited. **Capacity stayed taken until the agent was updated**; then resumed from step 2, one result, equal to an uninterrupted run |
| Two places held, 20 more downloads asked | All 503, the slowest after 0.013 s; the other worker always had at least 24.4 s left of its 30 s lease |
| Broken upload of 400 MiB | The other worker kept publishing; nothing left in staging |
| Registered file missing at the source | No backup, recorded failure, alert, older backups kept |
| Older signed backup without a registered file that is no checkpoint | Refused, services stayed stopped |
| Loss of database and checkpoints | 13 jobs and 139 files back, no difference |
| One agent against the pods and volume of another | Refused by the API server |

**Not shown in a cluster:** slow readers of a download, the tenant rule for benchmarks. **Not run at all:** AWS, x86-64, GPU with this code.

## Three gaps repaired (2026-12-31, 00:50 to 02:15 UTC)

One Mac, CPU, no cluster, no cloud, no download, $0. **Separate runs.** Each repair began with a test that failed on the old code.

| Gap | Failed before | Now tested |
|---|---|---|
| Backup without a file that the database names | 11 tests in a cluster-like container, 4 outside Kubernetes | Missing, changed and foreign files, interruption at five points, repeated failures over several nights, damage to kept backups |
| Last checkpoint without its result | 6 tests; the real old agent with the old server left a stranded job | The real code of `16d9b42` as agent, updated in either order; cancellation just before the commit, in both orders |
| Downloads not counted while they are sent | 7 tests | Slow and stopped readers, broken connections, cancellation, errors, `Range`; another worker renews meanwhile |

| Run | Result |
|---|---|
| Regression, `full-20261231T012347` | 1,093 passed, **2 errors**, 4 skipped: a test helper did not know a new argument |
| Regression, `full-20261231T013617` | **1 failed, and one group stopped by hand.** The failure was a real, older fault: the job page showed the full identifier of a GPU (corrected). The group failed because of an attempt to split the slowest part: its tests share one scheduler pool per machine. Division restored |
| **Regression repeated in full, `full-20261231T014805`** | **1,095 passed, 0 failed, 4 skipped** (live drill stack not running) |
| Browser suite | 97 of 97 |
| `recovery_drill.py`, `deployment_acceptance.py` | Passed, 87 s and 68 s |
| Evidence and development data | 41 of 41 hashes (8 of them inside archives); 5 jobs, schema 0035, 29 MLflow runs, equal to before |

**One test depended on chance** outside the regression: the metrics show only the first 64 GPUs by identifier, and the test database had collected 113 invented ones. The test no longer depends on that. The limit of 64 stays; more GPUs than that would be missing from the metrics without a message.

**Not run:** a cluster with these repairs. Proposal: `LOCAL_VALIDATION_PROPOSAL.md`.

## Development restarted, demo tried again (2026-12-30, 07:14 to 07:50 UTC)

One Mac, CPU, no cloud, no download, $0. **Separate runs.**

| Run | Result |
|---|---|
| Development on the corrected code: login, 21 forbidden MLflow calls, console, API, 3 metric sources, 29 alert rules, 6 dashboards | All as intended. Data equal row by row, except two rows from a deliberate wrong login |
| Restore of all three development backups into a separate environment | First **failed** for the two older ones (they wanted exactly MLflow 2.22.1). Rule corrected, then all three restored and compared |
| `recovery_drill.py`, `deployment_acceptance.py` (remote worker killed and recovered) | Passed, 93 s and 72 s |
| Regression, `full-20261230T072112` | 1,056 passed, **1 failed**, 4 skipped |
| The failed group, four times alone | 5 of 5 each time |
| **Regression repeated in full, `full-20261230T073928`** | **1,057 passed, 0 failed, 4 skipped** |
| Demo by script in Chrome, new environment, then removed | Every scene passed, no page error. Container killed at step 40, finished after 59 s |

**The one failure is not explained.** In `test_managed_lora_recovers_from_one_agent_on_another_and_matches_the_reference` the second attempt failed too and the third succeeded; the test expects two. The job still ended, but why the second attempt failed was not recorded. The machine was busier than usual, which is a guess and not a proof. The test now prints the reason if it happens again.

## Corrected code on a local Kubernetes cluster (2026-12-30, 05:25 to 06:30 UTC)

**New and local:** kind 1.36.4, one Mac, three node containers, CPU only. No GPU, no download, $0. **The AWS runs below used older code and prove nothing about these corrections;** this run proves nothing about separate machines.

| Pass, each on a fresh cluster | Result |
|---|---|
| Development of the new drills | Several failures: mistakes in the drills, and one real fault (below) |
| First complete pass | **18 of 19 drills.** `reinstall` failed: it compared the number of delivered results while one was still on its way to MLflow. A mistake in the drill, which now waits; nothing was lost |
| **Second complete pass, uninterrupted, 19 minutes** | **19 of 19 drills, 86 of 86 checks** |

The application code was the same in both complete passes.

| Asked | Drill | Seen in the second pass |
|---|---|---|
| Separate worker identities | `identities` | Deleting, relabelling, unlocking or imitating another agent's pod: refused (422). The old shared account may do nothing |
| Pod, volume, network isolation | `bounds` | Another agent's volume, label or pod, other images: refused. A training pod reaches no service, no DNS, no Kubernetes |
| Image check before execution | `image` | A moved image name fails the attempt; the approved image then runs |
| Lease that ends during the start | `startup`, `given-up` | Kept 18 s with a lease of 10 s; without a control plane the job never gets data. Capacity came back every time |
| Loss between last checkpoint and result | `last-checkpoint` | The last checkpoint is not valid alone. A later attempt finishes; both in one transaction, equal to an uninterrupted run |
| Broken transfer, other worker's lease | `transfer` | 320 MiB sent, then broken off. The other worker's 30 s lease never fell below 24 s, and it published 7 checkpoints meanwhile. Nothing left behind |
| Signed backups, substitutes, interrupted restore | `disaster` | Four substituted backups refused. A restore killed inside its transaction left all services stopped; repeated, it brought back 22 jobs and 194 files |
| Backup alerts | `backup-alerts` | Missing, old and failed: fired, ended, delivered to the local receiver |
| MLflow login and delivery | `outside` | No or wrong password 401, foreign host name and file routes 403. 32 results, 32 finished runs |
| HTTPS console | `console` | A job submitted in a real browser, its pod deleted, finished |
| Recovery, preemption, lost node, restarts, mail, reinstallation | the other drills | Passed |

**Constructed for the alerts:** *missing* fired from a copy of the rule with 15 s in place of 26 h (the real rule was seen pending); *old* fired from an invented record of a backup 30 h ago, in this disposable database. *Failed* was a real failed backup.

**Real fault found and corrected:** a pod given up in its first 0.1 s left no proof of its end, so its capacity stayed held for good (decision 0044).

**After the cluster, on the same application code (separate runs):**

| Run | Result |
|---|---|
| Regression, `full-20261230T063016` | 1,047 passed, **1 failed**, 4 skipped. The test compared the published recovery times with the *newest* drill file, not with the drill they come from. The record was right; the test now asks for exactly that drill |
| **Regression repeated in full, `full-20261230T064618`** | **1,048 passed, 0 failed, 4 skipped** (live drill stack not running) |
| Browser suite | 97 of 97 |
| Frontend unit tests, type check | 20 passed; no error |
| `recovery_drill.py`, `deployment_acceptance.py` | Passed, 94 s and 71 s |
| Evidence and development data | 41 of 41 hashes; 5 jobs, schema 0035; 29 MLflow runs |

Evidence: `.local/k8s/evidence/20261230-pass-1` and `-pass-2`, ignored by Git. The cluster was deleted afterwards.

## Corrections after the Codex review (2026-12-30 UTC)

One Mac, no cloud, no GPU, no download, $0. What was corrected: `SECURITY_REVIEW.md`. **Separate runs; the numbers must not be added.**

| Run | Result |
|---|---|
| Regression before the MLflow login, `full-20261230T023104` | 1,045 passed, 0 failed, 4 skipped |
| **Regression on the final code**, 17 parallel parts, `full-20261230T024509` | **1,046 passed, 0 failed, 4 skipped** (live drill stack not running) |
| **Browser suite on the final code** | **97 of 97** in one run. Its MLflow runs without a password |
| `recovery_drill.py`: platform lost during a job, restored, job finished | Passed, 86 s |
| `deployment_acceptance.py`: installation, HTTPS, remote worker, killed worker, MLflow with login, mail, backup, restore | Passed, 123 s |
| Frontend unit tests, type check | 20 passed; no error |
| Evidence and development data | 41 of 41 hashes; 5 jobs, schema 0035; 29 MLflow runs |

**Not run at that time** (done later that day, see above): anything in a Kubernetes cluster. The scripts for backup and restore ran against PostgreSQL in a container, the admission rules were only rendered. **The runs on AWS and in local clusters did not contain this code.**

## Kubernetes on two AWS machines, scans, final code (2026-12-30 UTC)

**AWS:** every stage passed in the end, after repairs and repeated stages; not one uninterrupted run. Results, failures, cost: `AWS_KUBERNETES_PLAN.md`.

**Repairs of this session, each with a test that failed before**

| Fault | Test |
|---|---|
| Deadlock between a lease renewal and a new assignment | `test_dispatching_to_a_busy_worker_cannot_deadlock` |
| Private folders opened to the group at each start | `test_a_restart_leaves_private_folders_private` |
| An attempt lost because room was still being freed | `test_room_that_is_still_being_freed_does_not_cost_an_attempt` |
| Backup refused right after its pod started | `test_backup_and_restore_wait_until_the_network_rules_know_their_pod` |
| MLflow in the chart accepted foreign host names | `test_mlflow_in_the_chart_refuses_foreign_host_names` |

**Separate runs; the numbers must not be added.**

| Run | Result |
|---|---|
| Regression after the package updates, `full-20261230T004228` | 1,005 passed, 0 failed, 4 skipped |
| Browser suite after them | **96 of 97.** The failure led to the deadlock and to the open fault of `SECURITY_REVIEW.md` |
| Regression with the deadlock repaired, `full-20261230T005845` | 1,009 passed, 0 failed, 4 skipped |
| Browser suite on that code | 97 of 97 |
| Regression with the agent repaired, `full-20261230T011408` | 1,010 passed, 0 failed, 4 skipped |
| **Regression on the final code** | **1,014 passed, 0 failed, 4 skipped** (live drill stack not running), one run, 17 parallel parts, `full-20261230T014324` |
| **Browser suite on the final code** | **97 of 97** in one run |

## Two real machines in AWS (2026-12-29, 21:22 to 21:41 UTC)

`scripts/distributed_session.py`, 17 stages. **Passed at the first attempt.** Then, on the same machines and by a hand-written script: a hard reset of the worker machine during a job, passed. Results, times and limits: `AWS_DISTRIBUTED_PLAN.md`.

The stage `seen` proved then only that the alert had begun. Its end was read from the receiver's journal by hand; the stage checks it since. **That new check has not run yet.**

**Full regression on the Mac, one complete run: 1,002 passed, 0 failed, 4 skipped** (live drill stack not running), 17 parallel parts, `full-20261229T214304`. It ran before the correction below, which changed only the frontend.

**Browser suite: a first run failed in 1 of 96 tests and showed a real fault.** When two requests were refused at the same moment, the second one took the login page for the way back, and after the login the person landed on *Overview*. Corrected in `components/console/session.tsx`. The extended test failed on the old code and passes since. **Then one complete run on the corrected code: 96 of 96.** Type check and 20 unit tests passed.

**Workflow of the video**, clicked by a script in Chrome in the environment `demo`: passed; the container of the running job was killed. Times: `DEMO_RUNBOOK.md`. The first try stopped at a mistake of that script.

## Two machines, simulated on one Mac (2026-12-29)

`scripts/distributed_acceptance.py local`. Real processes, PostgreSQL, mutual TLS and CPU containers; the second machine is a process behind a relay. **Separate runs; the numbers must not be added.**

| Run | Result |
|---|---|
| Trial 1 | **Failed through a fault of the drill:** it reacted to files of the job before |
| Trial 2 | All faults passed; **failed** at the check for leftover files: its agent had started before the fix below was saved |
| **Trial 3, complete, on the fixed code** | **Passed.** Six jobs of 40 steps with equal losses, evaluation and adapter |

| Fault in trial 3 | Attempts | Seen |
|---|---|---|
| Agent killed after step 6 | `agent_restarted`, `succeeded` | Second attempt began at step 8 |
| Container killed after step 6 | `workload_failed`, `succeeded` | The same |
| 10 s without network | `succeeded` | One attempt, no loss |
| 180 s without network | `lease_expired`, `succeeded` | Quarantine; the alert `TensorRampRemoteAgentSilent` fired; released after proof; second attempt from step 8 |

Late renewal, checkpoint and result were refused (404). Restore: 480 checkpoint files, six tables and MLflow equal.

**Fault found:** after a killed agent the files of its job stayed on the worker. The extended test `test_agent_crash_restart_and_control_plane_restart` failed before the fix and passes since.

**Full regression:** a first run **failed** in 4 of 1,004 tests: two showed a real fault (the full GPU identifier in console events, fixed), one was a race with tests running beside it (the comparison now repeats), one needed the new evidence record. **Then one complete run on the corrected code: 1,001 passed, 0 failed, 4 skipped** (live drill stack not running), 17 parallel parts, `full-20261229T205915`. The browser suite passed 96 of 96, before the last correction of the console API.

## Rehearsal on a real Linux machine (2026-12-29 UTC)

One Ubuntu 24.04 machine in AWS without a GPU. Results, faults and limits: `AWS_CPU_REHEARSAL.md`. The application (`backend/`, `ml/`, `frontend/`, migrations) did not change, so the full regression of 2026-12-28 was not repeated.

| Run | Result |
|---|---|
| Installation, whole chain, restart during a job | First run **failed** (missing package) and was completed after a correction; second run from an empty state **passed** |
| Hard reset during a job | Passed |
| First evaluation of the restart drill | **Failed through a fault of the drill:** it looked for the adapter of step 12 in a job of 100 steps. Losses and evaluation were equal. Corrected, then passed three times |
| Control plane script of the GPU session | First `verify` failed because it came too early; then 19 of 19 |
| Focused tests on the Mac: AWS tool, Linux installation, repository, platform | 58 passed |
| Simulated GPU workers | 27 passed |
| CUDA validation, NVIDIA parser | 81 passed |

## Deployment on other machines (2026-12-28 UTC, evening)

Separate runs; the numbers must not be added. **No GPU, no AWS, no real Linux machine, no real mail server.**

| Run | Result |
|---|---|
| **Full regression**, one run, 17 parallel parts | **994 passed, 0 failed, 4 skipped** (live drill stack not running), 998 tests |
| One test added afterwards: a restart must not lose the AWS deadline | 26 of 26 in `test_aws_experiment.py` |
| Browser suite | 96 of 96. A first call ended at once, because its database variables were missing |
| **Whole chain** (`scripts/deployment_acceptance.py --discard`) | Passed twice, 122 s and 68 s. The five runs before failed: two through faults of the platform, three through faults of the script |
| Acceptance over HTTPS (`acceptance.py --https`) | 15 of 15 steps |
| Recovery drill, alert drill, Linux rehearsal in containers | Passed in 87 s, 169 s and 20 s |
| AWS control plane in Linux containers, now with the alert receiver | 18 of 19 checks; the last asks for Python 3.12, the local image has 3.11 |
| Frontend unit tests, type check | 20 passed; no error |

**Faults of the platform found by the chain, all fixed:** a remote worker was never "ready" before its first job; approval of capacity could end in a deadlock. Found by reading: the CPU image could be built only on the first machine, x86-64 CPU workers were refused.

**Never run:** `linux_install.sh` beyond its checks, the new images, the service file, the new chart parts in a cluster, `platform-rehearsal.sh`.

## Release readiness (2026-12-28 UTC)

Separate runs; the numbers must not be added. **No GPU and no AWS.**

| Run | Result |
|---|---|
| **Full regression**, one run, 17 parallel parts | **952 passed, 0 failed, 4 skipped** (live drill stack not running), 956 tests |
| The run before it | 1 failed: a test helper did not know Prometheus's own metric. The helper was corrected, then everything was repeated |
| Browser suite | 96 of 96. The run before had 70 failures with one cause: the test pasted its accessibility checker into the page, and the new content policy refused it. Only the test was changed |
| Acceptance from an empty platform, `http` | 13 of 13 steps, 205 s |
| Acceptance over HTTPS (`--https`) | Passed, 195 s |
| Recovery drill (`scripts/recovery_drill.py`) | Passed, 86.5 s |
| Alert drill (`scripts/alert_drill.py`) | Passed, 174 s: 19 alerts live. The run before failed on the drill's own setup |
| Linux rehearsal in containers (`scripts/linux_rehearsal.py`) | Passed, 20 s |
| Alert rules broken on purpose, three ways | All 26 noticed each time |
| Frontend unit tests, type check | 20 passed; no error |

The rehearsal used containers on Docker Desktop, not a Linux host.

## Real GPU evidence of the worker's job (2026-12-28 UTC)

| Run | Result |
|---|---|
| Offline validator on the user's Kaggle archive | **`passed`, 23 of 23 checks** (`CUDA_FIXTURE_EVIDENCE.md`) |
| Second check with a separate script, without the validator | Same result |
| Validator, notebook and ignore-rule tests, final run | 28 passed, 0 failed |

**One run in between failed** (10 passed, 17 errors, one shared cause). Its message was not kept. Most likely cause, shown separately: macOS refuses a second signal to a process that was just killed; Linux accepts it, so the Kaggle run is not affected. The test now handles it, and a test covers it. 12 repetitions before the fix did not show the fault again.

No application code changed, so no regression.

## Kaggle check and repository audit (2026-12-28 UTC)

Four separate runs. **No GPU.** No full regression: the only change to application code lets `cuda_worker.py` take the environment's name from outside, and the tests that run it passed.

| Run | Result |
|---|---|
| New: Kaggle check, validator, ignore rules | 27 passed |
| CUDA validation, NVIDIA parser, AWS tool, managed workloads | 120 passed |
| Simulated GPU workers, throwaway database | 27 passed |
| The older Kaggle packages | 108 passed |

Also run by hand: the notebook's cells in a Linux container without network. The installation refused the ARM machine, and the export still worked.

## Preparation of the first GPU session (2026-12-28 UTC)

Separate runs; the numbers must not be added. **No GPU and no AWS.** The regression was repeated because `database_roles.py` is application code.

| Run | Result |
|---|---|
| **Full regression**, one run, 16 parallel parts | **842 passed, 0 failed, 4 skipped** (live drill stack not running), 846 tests |
| Acceptance run on an empty platform | 13 of 13 steps, 198 s |
| Offline rehearsal of the AWS scripts in Linux containers, last run | 18 of 19 control plane checks; the last asks for Python 3.12, the local image has 3.11. Enrollment, approval, submission, revocation worked |
| Simulated GPU drills with the server under the scheduler role | 2 passed, no statement refused by the database |
| 19 MLflow records sent again to a copy | 19 existing runs found, 0 tables changed |

**Two earlier rehearsal runs failed.** One was a fault of the test setup (file modes). The other found that `database_roles apply` failed on every new PostgreSQL server; the monitoring role, always created first in the tests, had hidden it. A test without that role now exists.

## Operational hardening (2026-12-27)

Separate runs; the numbers must not be added.

| Suite | Result |
|---|---|
| **Full regression**, one run, 16 parallel parts | **839 passed, 0 failed, 4 skipped** (live drill stack not running), 843 tests, about 9 minutes |
| Acceptance run, `scripts/acceptance.py`, empty platform, one run of 203 s on the final code | 13 of 13 steps passed |
| Browser suite, `scripts/console_e2e.py`, one run | 96 passed, 0 failed |
| `npm run unit`, `typecheck`, production build | 13 passed; clean |
| `helm lint`, `docker compose config`, shell syntax | clean. Static checks only |

**What the acceptance run does**, with the ordinary commands and a browser: setup, administrator, tenant and quota, worker, approval, operator account, a LoRA job with checkpoints and its result in MLflow, the same request sent twice, a quota that holds a job back, a killed container, cancelling, no worker, stop and start of the whole platform with a running job, a revoked person, metrics in Prometheus.

| Measured in that run | |
|---|---|
| Setup and start of an empty platform | 2.4 s and 4.1 s, images and packages already installed |
| Job interrupted by stopping the platform | Continued from step 10, the last one saved |

**Found by these tests and fixed**

- `stop` left a part of MLflow running.
- The checklist said "ready" up to 35 s after the worker had stopped; now about 10 s.
- The running Prometheus could not reach the console: outside names do not resolve in its network.
- A changed Prometheus file had no effect until a restart; `start` now does it.
- The publisher sent old, never tracked results without being asked.

**Not tested:** Linux, a cluster, AWS, other browsers, several machines, a long time of operation, restoring a backup.

## Authenticated console (2026-12-28 UTC)

| Suite | Result |
|---|---|
| **Full regression**, one run, 16 parallel parts, 779 tests | **775 passed, 0 failed, 4 skipped** (live drill stack not running) |
| `tests/test_console_security.py`: no session, sessions, guessing, CSRF, planted cookies, sizes, roles, tenants, races, repeats, GPU and budget limits, old API, secrets in logs, undoing the migration | 40 passed. The last one, for the migration, was written after the full run and passed in its own run |
| Browser suite, `scripts/console_e2e.py`, one run of 31 s on the final build | 84 passed, 0 failed |
| `npm run unit`, `typecheck`, production build, `npm audit` | 12 passed; clean; 0 known vulnerabilities |

**Real run through the browser.** Real accounts, scheduler, containers and MLflow on this Mac; generated model and data. The supervisor waits 1.5 s after each checkpoint so that the tests can look and interrupt, so these are not performance numbers.

| Seconds since submission | Admitted | Claimed | Training starts | Last checkpoint before the end | Ended | Capacity released | In MLflow |
|---|---|---|---|---|---|---|---|
| LoRA fixture, 6 steps, 3 checkpoints | 0.05 | 1.07 | 3.69 | 7.11 | 9.40 | 9.79 | 9.88 |
| Classifier, container killed after its first checkpoint, 2 attempts | 0.33 | 1.28 | 3.21 | 15.17 | 17.07 | 17.36 | 17.23 |
| Classifier, cancelled while running (waited 9.3 s for capacity) | 9.29 | 9.81 | 11.19 | 11.21 | 12.54 | 13.12 | – |

**Found by the tests and by looking:** the name of a withdrawn target could not be used again; a failed start of the test script left its scheduling policy behind; evaluation results made the job page needlessly long; the tenant list stopped at 100. All fixed.

**Not tested:** other browsers, use over a network, TLS, the changed chart on a cluster, long-running load on the login.

## Frontend and console API (2026-12-28 UTC)

| Suite | Result |
|---|---|
| `tests/test_console_api.py`: only reading, read-only session, host names, paging, filters, errors, classification, private values, evidence | 28 passed |
| Focused run of five files, run in parallel parts: console API, exporter, inference registry, API start, Kubernetes | 127 passed, 0 failed |
| `npm run unit` | 8 passed |
| `npm run e2e`: every page at 1440 px light and 390 px dark, axe-core, filters, analytics against the registry, lost API, keyboard, refused writes | 59 passed |
| `npm run typecheck`, production build, `npm audit` | clean; 0 known vulnerabilities |

**No full regression was run for this milestone.** It adds new backend modules and changes no existing one; the last full run (708 passed, 4 skipped) is newer than every change to existing backend code.

**Visual check.** The landing page and every console area were rendered in Chrome and looked at on desktop and phone, some also at tablet width. Most were seen in both themes. Screenshots: ignored `.local/frontend/screenshots`.

Found by looking and by the tests, and fixed: QLoRA was described as saving memory although it used slightly more; both methods were compared with the base measurement of LoRA; the phone layout hid the resumed attempt; an old "in use" GPU report looked current; two quick filter changes lost the first one.

## Present charts on a local cluster (2026-12-29, 22:50 to 23:02 UTC)

**All twelve drills passed in one run on a fresh installation.** kind 0.33.0, Kubernetes 1.36.4, three node containers on one Mac, CPU only. Evidence: `.local/k8s/evidence/20261229T22….json` and `T23….json`; runs during development in `20261229-development/`. Afterwards the cluster was deleted. Downloads 204 MB, $0. One sample per fault.

| Drill | Result |
|---|---|
| `bounds`, `restarts`, `preemption`, `reinstall`, `timings`, `outside` | As in the older table below; `outside` now also looks for the passwords of all restricted accounts and of the console in the logs |
| `recovery` | Pod deleted: capacity free after 3.2 s, result after 8.3 s on the other node, equal to the uninterrupted run |
| `lost-node` | Authority ended after 8.5 s (10 s lease), quarantine after 16.7 s (8 s limit), released 2.4 s after the return |
| `console` **new** | Real Chrome over HTTPS with TLS 1.3: login, tenant with quota, approval of a node, LoRA job; its pod was deleted, and the job finished 20 s later. A copied cookie is worthless after signing out |
| `client` **new** | The same way by a program; a job above the quota is refused. For places without a browser |
| `alerts` **new** | Exporter taken away: alert after 94 s, end 19 s after its return, both by encrypted e-mail to a test server in the cluster |
| `disaster` **new** | Backup by the nightly job, volumes of database and checkpoints deleted, installed again (15 s), restored (41 s): 9 jobs, 46 checkpoints, 130 files and nine tables equal. Nobody still signed in, no worker still valid, a second restore refused, a new job runs |

**Faults found on the way, all fixed:** the landing page answered 500 in the image, because its evidence list was missing; the MLflow publisher waited for ever and silently, because its database account could not read the schema version; `helm upgrade --wait` never succeeded with backups on, because the backup volume had no user before the first night (now a test); the monitoring account was not made again after a lost database; the restore refused an empty store with an empty folder in it.

**In development, not in the final run:** `restarts` failed once and `disaster` twice for these reasons, once `disaster` compared too early and `outside` asked Prometheus too early.

## Final acceptance on this Mac (2026-12-29, 23:06 to 23:21 UTC)

| Check | Result |
|---|---|
| Backend regression, one run, 17 groups side by side (`full-20261229T230639`) | **1,005 passed, 4 skipped, 0 failed** |
| Browser suite, one run | 97 passed |
| Complete demonstration by a script, real Chrome and real container | Passed: new tenant, LoRA job, container killed at step 40, finished after 57 s, both reservations released, one finished MLflow run, Grafana |
| `deployment_acceptance.py --discard` | Passed in 69 s: recovery equal to the undisturbed job, 47 tables and 53 files restored |
| Database against the migrations | No difference |
| Original evidence | 41 of 41 hashes in five evidence documents found again in the kept files; 127 files registered in development equal |
| AWS, read-only `audit` | No resource of this project left |

**Not covered:** a rehearsal by a person, x86-64 images of the charts, Kubernetes on real machines, managed jobs on a physical GPU.

## Browser suite and pages (2026-12-29)

97 of 97 passed in one run, 36 s. Before it, a script opened 18 pages at 1440 × 900 light and dark and at 390 × 844: no error in the browser, no control without a name, one page too wide on a phone (*Observability* with an alert; fixed, with a test). By eye: cut-off environment name, first label of a time axis and tab bar on the phone, cut-off capacity table on the overview; all fixed.

## Local Kubernetes and Helm (2026-12-27 and 28 UTC)

### On the cluster: real pods, CPU only

`scripts/kubernetes_drills.py`, eight drills, each on the same new cluster. **Two complete runs, all passed.** Between them the worker chart got one more check (a node without the training image gets no agent). Evidence: `.local/k8s/evidence/`, first run in `earlier/`.

| Drill | Shows |
|---|---|
| `bounds` | 14 forbidden pods refused; the agent has no exec, log, secret or list rights; a training pod reaches nothing; an agent reaches only DNS, API server and worker server |
| `recovery` | Pod deleted after step 2, resumed on the other node; adapter, data order and loss equal to the uninterrupted run |
| `restarts` | Killed agent, restarted worker server and database, graceful stop |
| `preemption` | Pause at a checkpoint and resume |
| `lost-node` | Frozen node: authority ends, a forced delete proves nothing, quarantine, release only after the node is back |
| `timings` | Eight short jobs, see `BENCHMARKING.md` |
| `reinstall` | Uninstall and install again; jobs, results and checkpoints are still there |
| `outside` | Metrics targets, rules, dashboards, MLflow runs equal to results, no secret in the logs |

- The second `outside` run saw one *pending* alert for stuck capacity, left from the frozen node. It never fired.
- After these runs the first-message limit in `local_execution.py` changed (below). Kubernetes pods have their own limit of 90 s, so the change does not apply to them. The cluster was not built again.
- Earlier runs during development had failures; their causes were fixed before the two complete runs.

### Offline

`tests/test_kubernetes.py`: 33 tests against a **simulated** API server, plus the rendered charts. The chart tests need the project-local Helm.

### Full regression: four runs

| Run | Result | Cause and action |
|---|---|---|
| `full-20261227T234942` | 2 failed | (1) A test gave a fake command 0.3 s to answer; only the timeout case has that limit now. (2) `test_managed_llm_process_recovery…`: one extra expired attempt. The fixture had deleted the worker logs, so the cause is **likely** the first-message limit, not proven. Logs are now shown on failure |
| `full-20261228T000011` | 2 failed | (1) `test_natural_expiry…`: no message within 5 s, **proven** by the traceback; product fix below. (2) `test_only_one_of_two_machines…`: the test compared an agent ID with "401" as text, and fails when the ID starts with 0 to 3. Corrected; repeated 40 times, always one winner and one certificate |
| `full-20261228T001053` | 1 failed | `test_natural_expiry…` again: this time the 4 s lease set by the test ended while the worker was still loading. Now 10 s; repeated 5 times under load, all passed |
| `full-20261228T002006` | **708 passed, 0 failed, 4 skipped** | One complete run with the final code. The skipped tests need the live drill stack, which was not running and was not started for this milestone |

**Product fix:** a worker that is still loading its libraries was ended after 5 s. Until its first message the limit is now the lease (30 s by default). A worker that exits is still noticed at once.

**Mistake during the first run:** for 13 s a focused test used the normal test database together with the `main` partition. Both failures of that run were earlier. The script now refuses to start while another run is active.

## AWS experiment tools (2026-12-27 UTC)

No application code changed, so there was no full regression. Focused runs: `test_aws_experiment.py` 21 passed; `test_gpu_workers.py` 27 passed in three partitions. These are **simulated**; no cloud call. The control plane was also rehearsed on one real AWS machine; see `AWS_GPU_VALIDATION_PLAN.md`.

**FP16 overflow, measured on the CPU:** the exact validation job completed 12 of 12 updates for four seeds. The largest FP16 gradient was 13,080 of 65,504, about 5 times below the limit. This is an emulation and does not show how the T4 behaves.

## Native CUDA worker session (2026-12-27 UTC)

**Full offline regression: 654 passed, 0 failed, 4 skipped**, in one run of fifteen partitions. The skipped tests need the live drill stack and ran separately, see below. Logs: `.local/inference-benchmark/full-20261227T062413/`.

| Partitions | Passed | Database |
|---|---:|---|
| `free1`–`free3` | 83 + 82 + 82 | None |
| `db1`–`db4` | 50 + 51 + 51 + 50 | A separate throwaway PostgreSQL each |
| `registry`, `observe` | 29 + 36 | Throwaway PostgreSQL each |
| `remote`, `agents` | 25 + 4 | Throwaway PostgreSQL each |
| `gpu`: admission, evidence, database rules | 25 | Throwaway PostgreSQL |
| `gpuagents1`, `gpuagents2`: real agent on a simulated host | 1 + 1 | Throwaway PostgreSQL each |
| `main` | 84 | Normal test database on port 55439 |

**No test used a GPU.** GPU tests replace `nvidia-smi`, the process table and Docker; they are marked as simulated in their files. Real in these tests: TLS, PostgreSQL, processes, the agent, the training code (on the CPU).

| Requirement | Where |
|---|---|
| UUID binding, wrong identity, duplicates, missing device | `test_nvidia_host.py`, `test_gpu_workers.py` |
| Exclusive use, six concurrent schedulers, quota, budget | `test_gpu_workers.py` |
| Too little memory, stale or contradictory observation, old driver, unsupported precision or runtime | Both |
| Release by the wrong worker, without proof, with old epoch, token or generation | `test_gpu_workers.py` |
| Lost worker stays quarantined; foreign process is not touched | `test_gpu_workers.py` |
| Crash, resume under a higher token, result, tracking event; same adapter hash as the uninterrupted run | `test_gpu_workers.py` |
| Off by default | All three GPU test files |
| Real removal of a CPU container, with a simulated GPU beside it | `test_gpu_workers.py` |

**Defects found by these tests and fixed**

- A database trigger from migration 0023 refused every GPU dispatch.
- The checkpoint transfer refused every reservation with a device.
- The first package list for the CUDA image was unusable: resolved on macOS, it lacked torch's NVIDIA packages.

**Earlier focused runs with failures** came from these defects, from two older tests that had to know the new metric label and schema version, and from running agent tests beside other tests on the same database. Agent tests now always get their own database.

**Live drills, separate runs** against the temporary drill stack, normal alert thresholds. Results: `.local/obs-live/m7/`.

| Test in `test_observability_live.py` | Result |
|---|---|
| Preemption; exporter outage | 2 passed, 126 s |
| MLflow outage, then database outage | 1 passed, 246 s |
| Lost worker and supervisor | **Not run.** Two test jobs had expired leases younger than one hour, so its alerts were already active at the start. It last passed on 2026-12-27 in milestone 5; the same failure without Prometheus is part of the full regression |

**Dashboard 5** was rendered in a throwaway Prometheus and Grafana with invented numbers: all queries returned data, a simulated GPU stayed invisible, and three of the four new alerts fired.

## Remote worker session (2026-12-27 UTC)

**Full offline regression: 547 passed, 0 failed, 4 skipped**, in one run of twelve partitions (longest 8 min 43 s). The skipped tests need the live drill stack. Logs: `.local/inference-benchmark/full-20261227T043554/`.

| Partitions | Passed | Database |
|---|---:|---|
| `free1`–`free3` | 83 + 82 + 82 | None |
| `db1`–`db4` | 30 + 31 + 31 + 30 | A separate throwaway PostgreSQL each |
| `registry`, `observe` | 29 + 36 | Throwaway PostgreSQL each |
| `remote`: `test_remote_security.py` | 25 | Throwaway PostgreSQL |
| `agents`: `test_remote_agents.py` | 4 | Throwaway PostgreSQL, real processes and containers |
| `main` | 84 | Normal test database on port 55439 |

**It was the fourth attempt.** The runs are separate and are not added together:

| Start (UTC) | Result | Cause and action |
|---|---|---|
| 03:50 | Invalid | The Mac slept for 15 minutes and leases expired. Two failures after waking were real weaknesses: `reassign` could lose a race, and one test had too short a lease. Both fixed |
| 04:16 | 546 passed, 1 failed | `test_natural_expiry_after_worker_killed`: no worker message within 5 s. Most likely twelve partitions starting together; not proven. Two partitions now start later; the product limit is unchanged |
| 04:26 | 546 passed, 1 failed | `test_process_endpoints_restart_and_secrecy` used a 1-second lease across an exporter restart. Test corrected |
| 04:35 | **547 passed** | Final code |

- **What the new tests cover:** wrong CA, foreign, expired, revoked, unissued and swapped certificates; wrong server name; missing, wrong, revoked and expired credentials; forged headers; one-time invitations and races; rotation, also interrupted; another worker's requests; old epoch, token, attempt, launch and reservation; damaged and interrupted uploads; repeated acknowledgement and result; crash and restart of agent and control plane; a frozen agent; quarantine and later release; preemption.
- **Real:** TLS handshakes, PostgreSQL, processes, containers. In `test_remote_security.py` container IDs are invented, because those tests check authority and not Docker.
- **Defects found and fixed:** a resuming worker could not fetch its checkpoint; preemption was never considered for a one-slot remote group; archives lacked a file mode; a refused or crashed upload left a copy on the server.
- **Keep the computer awake:** `caffeinate -is zsh .local/inference-benchmark/regression-parallel.sh`.

## Live monitoring session (2026-12-27 UTC)

**No new full regression.** Only the exporter, its database role, dashboards, Compose files and tests changed; nothing that jobs, workers or results use. The last full run stays 516 passed (below).

| Separate runs | Result |
|---|---|
| `test_observability.py`, final code | 36 passed |
| `test_observability_drills.py`, real containers | 2 passed |
| `test_observability_live.py`, preemption and exporter outage | 2 passed |
| `test_observability_live.py`, MLflow and database outage | 1 passed |
| `test_observability_live.py`, lost worker and supervisor | 1 passed |

- The live tests are skipped unless the drill stack is running, so a normal full run now shows 4 skipped tests.
- **Corrected on the way:** one dashboard test failed after the environment filter was added, because it did not know that label; the test now requires the filter.
- Live results: `OBSERVABILITY.md`. Raw data: `.local/obs-live/`.

## Observability session (2026-12-27 UTC)

**Full offline regression: 516 passed, 0 failed, 0 skipped**, in one run of ten partitions started together (longest partition 8 min 42 s). Logs: `.local/inference-benchmark/full-20261227T020040/`.

| Partitions | Tests | Database |
|---|---:|---|
| `free1`–`free3` | 83 + 82 + 82 | None |
| `db1`–`db4` | 31 + 31 + 30 + 30 | A separate throwaway PostgreSQL each |
| `registry` | 29 | A separate throwaway PostgreSQL |
| `observe` | 34 | Its own throwaway PostgreSQL |
| `main` | 84, including 2 container drills | Normal test database on port 55439 |

**Afterwards, not part of that run:** the monitoring role was restricted to one database and one test was added. `tests/test_observability.py` was rerun alone: 35 passed. No application code changed.

**Earlier failures, fixed:** the worker-termination drill expected `container_removed` after `attempt_expired`; the logs were right and the test was corrected. Prometheus and Grafana were not part of any test.

## Inference registry session (2026-12-27 UTC)

**Full offline regression: 480 passed, 0 failed, 0 skipped**, in one run of nine partitions started together (7 min 56 s). Logs: `.local/inference-benchmark/full-20261227T003447/`.

| Partitions | Tests | Database |
|---|---:|---|
| `free1`–`free3` | 83 + 82 + 82 | None |
| `db1`–`db4` | 31 + 31 + 30 + 30 | A separate throwaway PostgreSQL each |
| `registry` | 29 | A separate throwaway PostgreSQL |
| `main` | 82 | Normal test database on port 55439, because of the supervisor's guard |

This is the first complete run of the corrected split script. No guard was relaxed. Afterwards only `scripts/measure_inference_registry.py` and documentation changed; no test uses that script.

**Earlier in the session:** the first focused run had 34 passed and 1 failed. The API test found that the stored serving settings contain folders of the server machine. The API now removes them.

**New file `tests/test_inference_registry.py` (29 tests, real PostgreSQL):** complete and partial import; corrupted, altered, synthetic and unreviewed archives; wrong model or adapter; missing cells; repeated, concurrent and conflicting imports; rollback; immutability; database constraints; run tree, outage and interrupted delivery; API; both real archives, rolled back.

**Migration 0031:** upgraded, downgraded and upgraded again on a throwaway database without drift. The downgrade refuses to run once inference evidence exists.

**Live MLflow 2.22.1 check** on a copy of the tracking store, with test data:

| Case | Result |
|---|---|
| Server down | Event kept for retry; registry unchanged |
| Server killed while writing the fourth run | 4 runs present; the next drain completed the tree to exactly 10 |
| Same event delivered again | Same runs, no change in the store |
| Server restarted on the same store | Same content |
| 12 earlier training runs | Unchanged |

**Test database growth:** registered evidence cannot be deleted, so tests that commit leave rows. After this session: 76 benchmarks (copies of the v2 measurements with random IDs), 70 undelivered inference events, 1,789 running-state jobs with no live lease. The three stale reservations below are untouched. Never run an untargeted `drain` against this database.

## v2 readiness session (2026-12-26 UTC)

No application code changed and no full regression ran. `tests/test_vllm_kaggle.py`: **75 passed**, in six parallel parts.

**Fixed test leak:** a test that failed before its own cleanup left its stand-in server and two samplers running. Two failed runs in the previous session left six such processes; they were identified by their command lines and stopped. An automatic cleanup now runs after every test in this file. A deliberately failing test confirmed that nothing stays behind.

### The three claimed test reservations: stale test state

Read-only check. Nothing was changed.

| Question | Finding |
|---|---|
| Origin | `transfer_context` in `test_worker_checkpoint_transfer.py`, during the failed regression of 2026-12-26 04:36:49 UTC. That run had exactly three setup errors in this fixture. The rows match its values: 1,000 millicores, 1,024 bytes of memory, a synthetic job |
| Why they stayed | The fixture commits its rows and then calls `register_store`. That call failed because of the reused folder, so the cleanup after `yield` never ran |
| Workers and processes | Workers are marked simulated. No process or container exists for them, and no container ID was ever recorded |
| Leases and credentials | Expired since 04:41:49 UTC; no valid credential |
| Capacity | None is really held. Each row belongs to its own random fixture worker, so it does not affect other tests |
| Development database | Not affected; no active reservation |

**Recommendation, not carried out:** leave them. If a clean count is wanted, call the fixture's own `resources.cancel_running` for exactly these three jobs, in the test database, after rechecking origin and expired leases. It ends each attempt, releases the reservation and keeps every row. Do not use a global reconciler: it would also process the 1,788 other running-state jobs and would put these three back in the queue. To prevent new ones, run the fixture's cleanup also when its setup fails.

## Kaggle vLLM v1 evidence and v2 repair (2026-12-26 UTC)

New tests reproduce the observed failure with a slow stand-in adapter: a cell cut off by its own limit gives the same records as on Kaggle, and v2 now stops at `freeze`, before the matrix. Others pin the v1 workload hashes, show that v2 changes only the time limit, apply the Kaggle latencies to both limits, refuse to run v1 sessions, reject archives whose version differs from their session, and revalidate the real private archive (skipped where it is absent).

Focused: 189 passed (`test_vllm_kaggle.py`, `test_inference_gpu_evidence.py`, `test_inference_benchmark.py`).

**Full regression: all 451 tests passed on the final code, 0 skipped, in two steps.**
1. Eight parallel parts, four of them with their own throwaway PostgreSQL: 444 passed, 7 failed, in 6.5 minutes (19 minutes before).
2. The 7 failures reran on the normal test database: 7 passed in 89 s. No code or assertion changed in between.

**Cause of the 7:** the split, not the application. These tests need the normal test database, because the supervisor accepts only port 55439 and one comparison test refuses any other test database. For one managed-LLM recovery test the log shows only a timeout, so this cause is inferred from its use of the same worker command. The split script now keeps such tests on the normal database; the corrected split has not been run as a whole.

Database audit afterwards: both at 0030, no drift, no valid credential, no live lease. Development is unchanged (18 results, 122 artifacts, 3 comparisons, 1 pair, 11/11 events). The test database gained normal fixture rows (1,788 running-state jobs, 1 more) and still has the 3 claimed reservations from an earlier failed run. Nothing was deleted.

## Kaggle vLLM experiment (2026-12-26 UTC)

Focused: `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_vllm_kaggle.py` — **70 passed**.

A scripted stand-in (`tests/fixtures/fake_vllm.py`) takes vLLM's arguments, routes and log lines, so all stages run as real processes. In that rehearsal only the installer, the two commands inside the new environment and the adapter identity are replaced. **It proves the orchestration, not vLLM.**

Coverage: a complete run and archive; repeated and changed stages; 12 kinds of inconsistent evidence with matching hashes; altered, rehashed and damaged archives; failed server start, retry and a killed server; missing token usage; session limits and CPU mode; partial matrix; package lookup, unsafe and corrupted ZIPs; wrong adapter; unsupported GPU, image and runtime; dependency conflicts; mixed output; credential removal; SLO, percentile, telemetry and saturation arithmetic; the disabled notebook; the packaged source running on its own; the probe and model commands against stand-in libraries; the lock file.

**Full regression: 444 passed, 0 failed, 0 skipped** (240 without PostgreSQL or Docker in 79.84 s, 204 with them in 1158.11 s). The first run of the independent part covered 238 tests. One line of the GPU probe then changed and two tests were added, so that part was repeated on the final code. No database test imports the changed modules.

Database audit afterwards: both at 0030, no drift. Development is unchanged: 18 results, 122 artifacts, 3 comparisons, 1 pair, 11/11 events delivered, no active reservation or valid credential. The test database has 1,787 running-state jobs, none with a live lease: 1,707 before, 47 more after the failed run and its rerun, 33 more after the final run. The failed run also left 3 claimed test reservations whose jobs have expired leases, because its aborted tests never reached their cleanup. Nothing was deleted or reconciled.


## Real-server evidence class and base-versus-adapter workload (2026-12-26 UTC)

Focused: `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_inference_gpu_evidence.py tests/test_inference_benchmark.py` — **112 passed** (65 new, 47 existing). Two existing assertions were updated: the new refusal message, and the new `client_cpu` report field.

Coverage: class separation and relabeling; a report from commit `3a7f03c` and the shipped workload hash; each missing provenance field and 17 inconsistent ones; marker refusal at preflight and mid-run; version and model checks; prompt equality with `llm_data.messages()`; cell completeness, order and pairing; plan freezing and tampering; adapter effect versus nondeterminism; adapter export, tampering, configuration and tensors; sampler start, stop, signal and failures; CPU accounting; the overhead command.

The real-server path is tested against a fake server with its marker removed, only inside tests. The sampler uses a fake `nvidia-smi`. One test exports the real v4 adapter and is skipped where that local evidence is missing.

**First full regression: 357 passed, 14 failed, 3 errors of 374.** All 17 had one cause outside the code. The local wrapper script reused a pytest folder, and the test database still had snapshot stores registered at those paths with their old inode, so the store identity check refused them. The 17 passed in a fresh folder without any code or assertion change. **Use a new `--basetemp` for every run against the same test database.**

## Synthetic inference benchmark client (2026-12-25 UTC)

Focused: `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_inference_benchmark.py` — **47 passed in 2.49s**, repeated three times. Parser and timing tests use controlled arrival times; aggregation tests use constructed records; concurrency and cancellation tests use barriers and events. Deadline, TTFT and HTTP tests use a real loopback socket and short real delays.

Coverage: every two-way split and byte-by-byte delivery for LF, CRLF and CR streams; empty events and keepalives; first non-empty content; coalesced chunks; reported, missing, invalid and partial usage; concurrency bound; total deadline with a dripping server; cancellation and run deadline; HTTP errors, redirects, malformed and interrupted streams; warmup exclusion; throughput and goodput denominators; percentile sample floors; endpoint refusal; synthetic labels, schema and tamper detection.

The first focused run had one failure. macOS drops connections to a bound but non-listening port, and the resulting OS `TimeoutError` was classified as `connection_error` on Python 3.9. The client now reports it as `timeout`, and the test covers both exception types.

**Full regression: 309 passed, 0 failed, 0 skipped.** It ran as two parallel processes, which together collect all 309 tests:

| Part | Files | Result |
|---|---:|---|
| No PostgreSQL or Docker | 7 | 105 passed, 2 warnings, 7.65s |
| PostgreSQL/Docker, serial within the part | 15 | 204 passed, 19 warnings, 559.36s |

The database part must stay serial: its tests share one test database and one CPU pool. Script: `.local/inference-benchmark/regression.sh`; logs beside it. The new tests were not run on Linux or another Python version.

**Close-out check (2026-12-26 04:15 UTC):** the regression was not rerun. Both logs end in a complete pytest summary, and code, tests, migrations and configs are unchanged since the run. Then `scripts/benchmark_inference.py --fake` ran once per level, 200 measured requests each:

| Concurrency | Failures | Peak in flight | TTFT p50 / p95 ms | Requests/s | Fake tokens/s |
|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 1 | 14.86 / 15.95 | 18.84 | 301 |
| 4 | 0 | 4 | 14.23 / 16.46 | 75.33 | 1,205 |
| 16 | 0 | 16 | 14.06 / 16.61 | 288.04 | 4,609 |
| 32 | 0 | 32 | 13.74 / 18.46 | 542.73 | 8,684 |

These are synthetic client-overhead numbers against scripted delays, not serving performance. Reports: `.local/inference-benchmark/closeout-20261226T041543Z-c*.json`.

**Read-only audit:** both databases are at 0030 with no drift, zero active reservations and zero unexpired, unrevoked credentials. Development has 18 results, 122 artifact references, 3 comparisons, 1 pair and 11/11 delivered outbox events. The test database has 1,707 running-state jobs, all with expired leases; none were deleted or reconciled. No worker container is present and the MLflow port is closed.

## Validated manual v4 evidence and paired registry (2026-12-25 UTC)

The downloaded archive passed bounded outer/nested path, member-count, size, hash and CRC checks. Both method bundles passed their existing validators, and the paired validator confirmed matching pinned settings, frozen selections, histories, runtime, assigned/selected GPU identities and session. No `state.pt` was deserialized. The executed notebook has no error cell outputs; its code differs from the generated v4 notebook only in Cell 1's session start, source mount and enabled run/download gates. Full evidence and hashes are in `QLORA_COMPARISON_EVIDENCE.md`.

Focused command `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q -rs tests/test_cuda_comparison.py tests/test_mlflow_tracking.py`: **12 passed, 0 failed, 4 warnings in 4.87s** against the dedicated PostgreSQL test DB. The first run exposed that the offline CPU registry fixture's result runtime omitted `execution_environment`; the importer correctly rejected incomplete runtime evidence. The test fixture now supplies its explicit offline CPU environment, and the rerun passed. Production validation was not weakened.

The complete offline regression passed **262 tests, 0 failures, 0 skips, 20 warnings in 554.46s**. Log: `.local/qlora-v4-full-regression-20261225T043617Z.log`. Both development and test databases are at migration **0030**; `alembic check` detected no schema drift (with the existing `dialect_options` warning). Both have zero active reservations and zero unrevoked, unexpired credentials. Development retains 18 results/122 artifact references, three comparison rows, one pair and 11 delivered outbox events; the original Kaggle pilot remains 3 results/18 artifacts. The test DB has 1,674 running-state jobs, all with expired leases; no historical rows were reconciled or deleted. Only the existing PostgreSQL container remains; no TensorRamp-owned worker container is running, and MLflow port 5105 is closed. No model/data/package download, Kaggle operation, GPU session, AWS/Bedrock use or spending occurred in local verification.

## 120-minute QLoRA notebook preparation (historical, before manual run)

`PYTHONPATH=backend:ml .venv/bin/python -m pytest -q -rs tests/test_qlora_comparison_package.py tests/test_cuda_comparison.py tests/test_kaggle_pilot.py tests/test_managed_workloads.py tests/test_llm.py`: **59 passed, 9 skipped, 19 warnings in 6.74s**. All skips required an unconfigured dedicated PostgreSQL test URL. No tests failed in the final run. `py_compile` passed for the generator, comparison validator and changed tests.

The generated session cell accepts the 120-minute setting and rejects 121; an actual local subprocess checks that the 730-second runner timeout leaves over 12 minutes, and probe timeouts preserve partial files. Tests execute the generated finalizer with controlled fixture validators/exports, checking explicit `max_session_minutes=120` propagation, CRC/atomic publish and failure before publication at the reserved boundary. A separate generated CPU comparison exercises actual method export/import. The source archive is safely extracted in an isolated subprocess, whose packaged validator rejects 120 minutes under the old default and accepts it only when explicitly passed 120. Hardware/session fixture tests cover the existing 45-minute default, exact 120-minute acceptance, 120 minutes plus one second rejection, invalid limits, and GPU UUID mismatch. The user's preserved LoRA hardware evidence passed the strengthened default check. No real Kaggle export, CUDA or end-to-end 120-minute execution was tested.

Both `artifacts/qlora-comparison-source-v4.zip` and `.bin` are 44,991 bytes with SHA-256 `78454d5727d2a3fec6e8415b8a8611550bee3eef8a329d9753f8f6fcabc3a5c4`; CRC passed and all 23 packaged source files matched the workspace. The generated `notebooks/qlora_comparison_kaggle_v4.ipynb` is 39,218 bytes, SHA-256 `4a53d0b5402a23165fcbc957c0a2cb0dd0e185c58c012039bbccdd13559a1e11`. The prior downloaded evidence hashes are unchanged. No full regression, DB/schema/reservation audit, package/model/data download, Kaggle operation or spending occurred. The last full regression remains the earlier 242 passed, zero failed/skipped.

## Partial QLoRA evidence and v3 generator (2026-12-25 UTC)

The manually recovered ZIP was bounded to 200 members, 128 MiB total and 16 MiB per file, with duplicate, path and symlink rejection. All 68 entries streamed with CRC validation and SHA-256 calculation; no pickle/PyTorch optimizer state was loaded. Existing `validate_llm_bundle` passed individually for QLoRA smoke and all four LoRA stages, and the LoRA resumed parent checkpoint digest matched the interrupted checkpoint. `validate_checkpoint` passed the partial QLoRA uninterrupted step-4 and step-8 checkpoints; the stage has no `result.json` and was not passed to full-comparison validation. `validate_cuda_admission` also passed a reconstruction from the archived preflight and validated smoke using Python 3.13 pins; the original smoke-admission JSON was not included in the partial ZIP. This validates internal evidence consistency, not producer authenticity or independently observed GPU behavior.

`PYTHONPATH=backend:ml .venv/bin/python -m pytest -q -rs tests/test_qlora_comparison_package.py tests/test_kaggle_pilot.py tests/test_managed_workloads.py tests/test_cuda_comparison.py tests/test_llm.py`: **54 passed, 9 skipped, 19 warnings in 6.02s**. All skips required the unconfigured dedicated PostgreSQL test URL. Generated-cell tests run a real local subprocess emitting stdout and stderr warnings while writing separate JSON, test partial/oversized/nonzero-exit and timeout behavior, verify the reserve and preserved partial output, exercise actual generated runner argument construction for fresh/resumed stages, refuse existing stage/telemetry outputs, and execute a generated session cell against a bad mount to ensure no work directory is created. Existing source-package tests cover manifest-listed empty files and path/symlink/size/hash guards. Python compilation passed. The v3 notebook was generated from the existing v2 source archive, and all 23 archive source files match the workspace.

These are local macOS/Python 3.9 tests and do not test v3 on Kaggle. No full regression or DB migration/drift/reservation audit ran; prior complete regression remains **242 passed, 0 failed, 0 skipped**. No packages, models or datasets were downloaded in this session.

## Kaggle QLoRA preflight repair (2026-12-24)

`PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_qlora_comparison_package.py`: **10 passed**. Coverage includes the hash-verifiable `.bin` upload with ZIP CRC/hash parity, acceptance of the legitimate empty `backend/tensorramp/__init__.py`, rejection of extracted-only ZIP input and tampered/path-unsafe/symlink/oversized archives, generated setup-cell child execution with source `PYTHONPATH` set before launch, full two-GPU inventory with one child-visible GPU, Python 3.13 NumPy pin selection, and notebook/source artifact hash parity.

`PYTHONPATH=backend:ml .venv/bin/python -m pytest -q -rs tests/test_kaggle_pilot.py tests/test_managed_workloads.py tests/test_cuda_comparison.py tests/test_llm.py tests/test_managed_llm_dispatch.py`: **39 passed, 10 skipped, 19 warnings in 4.00s**. Every skip was an integration case requiring the dedicated PostgreSQL test URL, which was not configured in this environment. Python compilation passed for the generator, changed dependency/runtime modules, and focused test. Both generated archives are 44,861 bytes with identical SHA-256 `c45419886995a48a2e27f5c18737b6d284156b49a8eb65c59dcdbb3993f7ea4d`; `ZipFile.testzip()` passed for both. The notebook is 37,526 bytes, SHA-256 `70d86d0a542d06ba947e5c1f3728d81a3dd49b83932244e5cce1b5e4f50c6271`.

These are local tests on the available macOS/Python 3.9 environment, not Kaggle or CUDA tests. PyPI metadata and wheel tags support selecting NumPy 2.2.6 for Python 3.13 with the pinned package version constraints, but no resolver/install/import was run on Python 3.13. Kaggle bitsandbytes import, NF4 smoke and training remain unverified. No full regression, PostgreSQL migration/drift check, or reservation audit was run in this repair session; prior full result remains 242 passed, 0 failed, 0 skipped.

## One-or-two-T4 notebook and runbook update (2026-12-24)

`PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_qlora_comparison_package.py tests/test_managed_workloads.py`: **21 passed**. `py_compile` passed for the notebook generator and its tests. Added local GPU-inventory fixtures verify one/two T4 acceptance, preserving both UUIDs, deterministic selection of a T4 with at least 8 GiB free, and rejection of unsupported counts/models/duplicate identities. Generation tests verify the notebook/source-package hash relationship, closed default flags, one visible device, recorded assignment, QLoRA-first smoke, stop-on-failure wording, safe explicit notebook refresh and local workload regressions.

The prior full regression remains **242 passed, 0 failed, 0 skipped, 20 warnings**; it was not repeated for this notebook/runbook-only change. No Kaggle/CUDA execution, external transfer, model/data/dependency download or paid resource was used.

## Final QLoRA-preparation regression (2026-12-24)

Focused command: `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_qlora_comparison_package.py tests/test_managed_workloads.py` — **19 passed**. The first full run with pytest's OS-default temp directory had **8 failures, 198 passes and 36 skips** because tests enforce that worker/supervisor directories stay inside the workspace. Rerunning with a workspace-contained `--basetemp` removed those path-related failures; without image IDs, 36 container tests were skipped. The final full run supplied only the already-cached TensorRamp CPU, preemption and managed-LLM image digests, set model/data libraries offline, and kept temporary files under `.local/`: **242 passed, 0 failed, 0 skipped, 20 warnings in 549.66s**. No production code change was required. Warnings were the existing LibreSSL/urllib3 and generated-PEFT fixture warnings.

Afterward, both dedicated loopback databases were confirmed at migration 0029 with clean `alembic check`, zero active reservations and zero valid worker credentials. Development registry evidence remains 10 results/64 artifacts/one comparison; its original Kaggle pilot remains 3/18. The test DB has 1,641 running-state jobs, all leases expired; no historical rows were deleted or reconciled. Only the PostgreSQL container remains; no worker/server process remains and MLflow port 5105 is stopped. The prepared notebook/package were hash-verified; no GPU or external artifact activity was performed.

## QLoRA preparation and real MLflow evidence sync (2026-12-24)

Focused command: `PYTHONPATH=backend:ml .venv/bin/python -m pytest -q tests/test_qlora_comparison_package.py tests/test_managed_workloads.py` — **19 passed, 0 failed**. The new tests validate the generated source archive allowlist/hash manifest, empty-output notebook code-cell syntax, approval-closed flags, single-T4 guard, exact source hash, and refusal to overwrite named outputs. Managed CUDA capability tests passed with the updated bitsandbytes 0.50.0 pin using synthetic reports only. This does not execute the notebook, install bitsandbytes, or verify CUDA.

The generated files are `notebooks/qlora_comparison_kaggle.ipynb` and `artifacts/qlora-comparison-source.zip`. The source package is 44,643 bytes with SHA-256 `b001849d5d8828a390b30f9e58a29beccd9a66d59aea87e9b55b8a8a8875a270`; the notebook is 29,041 bytes with SHA-256 `882937a0f46a3140691798c2fee32aabee1f5bfae9300e5e7b175f63a9a23ce4`. Both are preparation artifacts only.

Separately, a loopback MLflow 2.22.1 server synchronized only the original manual Kaggle job's three existing results (step-1 and step-4 interrupted, step-8 completed). All three runs carried manual lineage, 56 parameters and 79/46/46 metric keys. Duplicate REST publication returned the same run IDs; original PostgreSQL result hashes and artifact rows remained unchanged. No backfill ran. Artifact-byte upload/retrieval is unsupported; these were references and metrics only. The server was stopped. Details are in `MLFLOW_TRACKING.md`.

## PostgreSQL MLflow tracking outbox (2026-12-24)

The focused MLflow/manual-import/CUDA-comparison/managed-result run passed **8 tests, 0 failures, 3 warnings in 15.00s** against the dedicated PostgreSQL test database and a local fake REST server. It covers result/outbox transaction rollback and idempotency, artifact references, run metadata and manual labeling, server outage/retry, lost create response, duplicate delivery, simulated publisher restart, and explicit dead-event handling. This is not a real MLflow server integration.

The complete offline regression passed **240 tests, 0 failures, 0 skips, 20 warnings in 552.98s** after the outbox and test changes. The test URL was guarded as loopback database `tensorramp_test`; both it and development are at migration 0029 with clean Alembic checks. A later offline install into `.local/mlflow-venv/` passed `pip check`; the project `.venv` was untouched.

### Live local MLflow integration (2026-12-24)

Using the dedicated loopback test database and a generated synthetic `local-test` event, the actual MLflow 2.22.1 server accepted the TensorRamp REST publisher payload. A first delivery attempt while the server was unavailable remained pending and retried; delivery succeeded after startup. Repeated publication returned the same run ID, and the test outbox row was not redelivered once acknowledged. For restart recovery, the exact test event was made pending to simulate an uncommitted acknowledgement, the server was stopped, a retry remained pending, then the server was restarted against the same SQLite database. A fresh drain delivered it with the original run ID; MLflow search found exactly one finished run with expected lineage, **17 parameters and 7 metrics**. This verifies the actual REST contract and SQLite persistence for the tested event, not real training or artifact-byte upload.

The loopback-only server used `127.0.0.1:5105`, `--no-serve-artifacts`, and `.local/mlflow/mlflow.db`; it was stopped after the test. The synthetic fixture remains in the dedicated test DB as one queued job, one placeholder artifact reference and one delivered outbox event (`e790192b-041d-50ed-a816-5fec0edcc1b4`). It created no reservation. Both databases remain migration 0029 with clean Alembic checks; the audit found zero active reservations and usable worker credentials. The dev registry remains 10 results/64 artifacts/one comparison. No historical test rows were deleted or reconciled.

The isolated environment emitted warnings for the host's LibreSSL 2.8.3 with urllib3 2 and Python 3.9 end-of-life status; `pip check` and live API operations passed. No model/data asset, GPU session, AWS/Bedrock call, public endpoint or paid resource was used.

The test database contains 1,542 expired running-state jobs after the suite. This is 33 more than the prior shared handoff's 1,509; both the focused tests and full suite ran since that earlier count, and the added rows were not individually attributed to fixtures. No historical job rows were deleted or reconciled. This remains a test-fixture isolation issue for a separately scoped investigation.

Read-only fixture review found that `tests/test_postgres_integration.py` creates API jobs with unique idempotency keys and leaves some rows behind (including the `test_api_and_restart` submission); this establishes general test-job accumulation but not the origin of the running-state rows. No cleanup was added without positively identifying each fixture's rows.

## Authenticated resource-backed managed LLM CPU dispatch (2026-12-24)

`tests/test_managed_llm_dispatch.py` uses only the dedicated loopback `tensorramp_test` PostgreSQL database and immutable local image `sha256:b9fd6ff1d1e344c13a402b5e625405cf1f066d9be792d04eb790548f4e790134`. It creates a randomized tiny-Qwen manifest inside the image, admits the tenant's CPU/RAM request, claims and acknowledges the durable dispatch through the worker API, and starts the existing isolated local Docker runtime through the trusted broker. The test kills only its own worker after the committed step-2 checkpoint, confirms the exact container is gone, expires/reconciles that attempt, claims a new dispatch, rejects stale authority and resumes under fence 2. It compares adapter, optimizer, scheduler, scaler, RNG, cursor/sampler progress and history to an uninterrupted generated-fixture run, then checks managed-result publication, tenant settlement and reservation release. Its `finally` block revokes the fixture credential and asserts no active reservation remains.

The final full offline regression after the implementation and test-fixture changes passed **235 passed, 0 failed, 0 skipped, 20 warnings in 542.02s**. The final focused preemption/tenant/auth/dispatch run passed **17 tests**; a broader authenticated dispatch/resource run passed **30 tests**. Existing warnings are LibreSSL/urllib3 and PEFT generated-fixture warnings. The integration uses a single Mac and its local Docker VM, not independent hosts or physical GPUs.

The approved 39-wheel hash-locked ARM64/Python 3.11 wheelhouse totals **94,499,788 bytes**. The corrected image was built from the already cached base with pulls and network disabled; it is **1,609,076,853 bytes** and includes the `compare.py` module needed by checkpoint restoration. Do not pull another image or download models/datasets for this test.

Several focused failures exposed compatibility issues: old test-database inventory rows may lack required capacity fields, simulated checkpoint fixtures needed to accept the runtime-authority keyword, and one shared-pool tenant test must claim on its actual admitted worker. Incomplete inventory now fails closed without database cleanup. Worker-auth test fixtures revoke only identities they create, and subprocess failures no longer print bearer tokens. The final full suite passed after these changes. The test database still has historical expired running-state rows; do not reconcile or delete them without fixture-level proof.

## Managed offline LLM execution (2026-12-23 UTC)

Focused LLM/admission tests passed (**28 passed, 14 PEFT fixture warnings in 17.13s** before the additional legacy-compatibility assertion); the process completion/recovery tests passed (**2 passed, 2 PEFT warnings in 18.25s**) and compared the managed adapter with the uninterrupted generated-fixture run. `tests/test_managed_workloads.py` passed **15 tests** after the capability contract was hardened. The final complete offline regression passed **228 tests, 0 failed, 0 skipped, 20 warnings in 534.61s**. The first complete attempt exposed an admission compatibility regression (53 legacy generic `lora` test manifests and one early rejection that bypassed the existing CPU retry test); the classifier now recognizes only known/versioned LLM contracts and the full rerun passed.

The process tests use the dedicated PostgreSQL database and macOS sandbox, perform real CPU forward/backward/optimizer LoRA updates, publish checkpoints and a managed result, and check reservation state remains empty. Existing fixture equivalence tests compare adapter, optimizer, scheduler, scaler, RNG, sampler/cursor and training history across interrupted and uninterrupted runs using the project comparison helper. The fixture is a randomly initialized tiny Qwen model, not pretrained model quality evidence.

Capability-contract tests exercise pinned dependency and driver report checks, single-visible-GPU and selected-UUID binding, precision, VRAM floor and estimate, QLoRA 4-bit NF4 configuration, smoke-test lineage and checkpoint schema. The reports are synthetic offline fixtures, not a CUDA preflight or measured QLoRA smoke test. Managed CUDA/QLoRA remain rejected. Both databases are at 0028 with clean Alembic checks and zero active reservations; the test DB retains historical expired-lease jobs as detailed in `PROJECT_HANDOFF.md`.

The local CPU run emitted the SDPA sliding-window attention warning and the Hugging Face tokenizer fork/parallelism warning. This run completed and matched the generated fixture reference; no controlled measurement isolates the warning's effect. Neither warning establishes a PyTorch CUDA failure or any GPU behavior.

## Authenticated checkpoint transport (2026-12-23 UTC)

`tests/test_worker_checkpoint_transfer.py`: **4 passed in 4.59s, 1 PEFT fixture warning** against the dedicated PostgreSQL database. The suite races duplicate authenticated uploads, checks authorized retrieval and cache/integrity response, denies cross-worker and stale epoch/fencing-token access, tests expired and revoked credentials, rejects invalid and truncated ZIPs, injects a failure after filesystem publication but before PostgreSQL commit, retries after a new API instance, and validates both generated CPU and tiny-LLM checkpoint formats with existing validators. A separate local worker-agent subprocess uploads and retries across an actual local Uvicorn control-plane restart without receiving database credentials. Fixtures stub only the physical-runtime authority check and release simulated reservations in teardown. Existing physical CPU Docker reclamation tests separately exercise runtime termination.

Combined focused worker-transfer, dispatch, auth and CUDA-registry run: **14 passed, 3 skipped, 4 warnings in 7.09s**; the quiet run did not capture skip reasons. The complete offline regression then passed **210 tests, 0 failed, 0 skipped, 17 warnings in 510.74s** (`.local/worker-checkpoint-transfer-regression.log`). Test and development databases both report migration 0028 with no Alembic drift. The separately added LLM transfer test changed no production code and passed in the 4-test focused run above. Both databases have zero active reservations after cleaning the prior failed-run test fixtures; no TensorRamp-owned containers remain.

## CUDA comparison evidence registry and notebook recovery (2026-12-23 UTC)

`tests/test_cuda_comparison.py`: **5 passed, 0 failed, 4 warnings in 3.39s** against generated offline CPU fixtures and the dedicated PostgreSQL database. The registry integration test injects a failure after partial imports and verifies rollback; then two concurrent attempts import the same evidence and verify one identity, four correctly related stage results, exact artifact count, no execution attempts and an idempotent retry. The actual validated Kaggle archive imported twice into the test database with identical job/comparison/stage IDs. Migration 0028 upgrade and `alembic check` passed against that dedicated test database. The complete regression subsequently passed, development was upgraded to 0028, and both databases report no Alembic drift.

Generated Kaggle and Colab code cells parse after the rerun-safety changes. Existing completed stages must pass artifact, baseline, telemetry, start/end-step and status checks before reuse; partial or conflicting evidence is rejected, not overwritten. Existing comparison archives are byte-compared with a fresh validated export. The baseline runtime check executes in a child with the single-GPU mask. These are generator checks, not a second Kaggle execution. The original notebook and all downloaded evidence remain unchanged.

The last complete regression before migration 0028 and the notebook/registry changes was **205 passed, 0 failed, 0 skipped**; the latest full result is recorded above.

## Prior identity-bound dispatch state (before checkpoint transport, 2026-12-23 UTC)

Focused `tests/test_worker_dispatch.py tests/test_worker_auth.py tests/test_cuda_comparison.py`: **12 passed, 3 warnings in 23.33s**. The authenticated dispatch tests use real PostgreSQL and exercise unauthorized worker access, concurrent claims, transaction rollback, expired owner reassignment, stale epoch/token rejection, duplicate acknowledgement, credential expiry at claim and renewal commit, rotation/revocation, and lease renewal. One separately launched loopback server and two sequential agent subprocesses claim then acknowledge without worker DB credentials. A reservation is retained after cancellation and released only after the trusted local Docker reclaimer confirms the owned runtime absent; this new test did not launch a physical container. Existing regression tests exercise actual local CPU Docker execution, quarantine, preemption, recovery, quota and budget. Authenticated checkpoint transport is covered separately above; no worker termination report or remote reclamation is implemented.

The complete offline regression with both existing CPU image IDs and the test DB at 0027 passed **205 tests, 0 failed, 0 skipped, 16 warnings in 504.05s**, log `.local/worker-dispatch-regression-2026-12-22.log`. The warning count includes LibreSSL/urllib3 and PEFT fixture warnings. Test migration and Alembic check preceded the full run; development was upgraded after the pass. Both databases report 0027 head and no detected schema drift (existing SQLAlchemy dialect warning). Post-run checks found zero active reservations and zero `org.tensorramp.owner` containers. Preserved Kaggle evidence validated offline.

Offline comparison tests use generated small CPU artifacts, not Qwen weights or GPUs. They verify matched lineage and histories, adapter/loss differences, telemetry, bounded export/import, corruption rejection and source archive/notebook generation. Both generated notebooks matched the generator and all code cells parsed; all 23 archive source files matched the workspace and recorded hashes. No platform, CUDA, external upload or download was used.

After the user approved a single Kaggle T4 run capped at 45 minutes and $0, the notebook generator now emits a separate approval-specific Kaggle file that rejects multiple assigned GPUs/non-T4 hardware, caps session duration at 45 minutes and reserves eight minutes before the deadline for final export/download/shutdown. The approved notebook matches the generator; all code cells and the optional CPU-only compatibility cell parse. The focused `tests/test_cuda_comparison.py` rerun passed **3 tests, 3 warnings in 2.55s**. No Kaggle account interaction or GPU execution was performed.

Historical identity-only run: focused authentication, API, resource and policy run **57 passed in 24.86s**; full offline regression **199 passed, 0 failed, 0 skipped, 14 warnings in 495.42s**. Actual PostgreSQL coverage included enrollment, credential expiry/rotation/revocation, identity-bound inventory, rollback and bounds. Two sequential worker subprocesses contacted a separate loopback API process without database credentials; all were on one host. At that time the API did not exercise worker-bound dispatch, artifact transport or remote reclamation. Both databases were then at 0025 with clean Alembic checks; migration was tested first. See `PROJECT_HANDOFF.md` for current state.

## Simulated multi-worker pool (2026-12-22 UTC)

Focused PostgreSQL scheduler, resource, tenant and quota-preemption tests: **54 passed in 38.80s**. After that run, three further worker-capacity and placement cases were added and all **12 multi-worker cases passed in 1.60s**; concurrent global quota and budget tests were also strengthened. They exercise heterogeneous worker fit, per-worker CPU/RAM and exclusive GPU limits, cross-worker best-fit, concurrent assignment/exclusive GPU contention, global quota and budget, cross-worker fair-share history, stale inventory, unstarted launch reassignment and stale claim rejection, rollback and visibility through a new engine. A further membership-authorization case was added while the final full run was in progress; the resulting **13 multi-worker cases passed in 2.15s** afterward. Fixture teardown checks all pool members for active reservations. These are control-plane simulations, not actual multi-machine or GPU execution.

The first full run had **188 passed, 1 failed, 14 warnings in 481.02s**. The failing quota-preemption test selected an unordered first rejection, which happened to be `not_yet_eligible`; the recorded sequence then included the expected `quota_jobs`. The test now checks the quota rejection without relying on event order, while preserving its assertion that no preemption occurred. The focused rerun passed, followed by a full **189 passed, 14 warnings in 479.28s**. The expanded full run then passed **192 tests, 0 failed, 0 skipped, 14 warnings in 482.49s** (`.local/multiworker-regression-final-expanded-2026-12-22.log`). The membership case added during that run was verified separately as noted above; no application code changed after the full run started.

Migration 0024 was applied and checked on the dedicated test database before development was upgraded after the first passing full run. Both databases reported 0024 head and no Alembic drift after the expanded run, with the existing SQLAlchemy warning. Test and development each had zero active reservations after the focused authorization test; no labeled TensorRamp-owned containers remained.

## Resource-fixture cleanup investigation (2026-12-22 UTC)

Before the focused run, the five reported active test reservations all belonged to `test-simulation` / `simulated-gpu` fixtures. Four had queued jobs and expired startup launch deadlines; one had a running attempt with an expired lease and an unhealthy simulated inventory. Their request shapes and execution ordering match tests that intentionally stopped after reserving or claiming without fixture teardown. No physical runtime or container was associated with them.

`tests/test_resources.py` now tracks fixture-created jobs and cancels any remaining reserved or claimed allocation at teardown, asserting no tracked reservation remains active. Existing records were not deleted. Running `HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs tests/test_resources.py --maxfail=1` passed **17 tests**. That run also invoked the existing cross-group reconciler: the five historical holds were released as four `startup_expired` and one `lease_expired`, and retained as historical records. A read-only count after the run found zero active `test-simulation` reservations. This is not a general proof of zero production leaks.

The complete offline regression with both already-approved local CPU worker images passed **180 tests, 0 failed, 0 skipped, 14 existing warnings in 471.22s**; log `.local/multiworker-fixture-cleanup-regression-2026-12-22.log`. Afterwards there were zero non-released test reservations and no TensorRamp-owned worker containers. Test and development remain at 0023 with clean Alembic checks. The queued Kaggle job retains three results and 18 artifacts; its evidence bundle revalidated offline. No multi-worker tests or benchmark were implemented.

## Paged candidates, cross-group delivery and Docker startup crash (2026-12-22 UTC)

The dedicated PostgreSQL test and development databases are both at 0023 with clean Alembic checks. Final complete offline regression: **180 passed, 0 failed, 0 skipped, 14 existing warnings in 468.83s** (`.local/phase5-bounded-dispatch-final2.log`). This run followed the final receiver-poll eligibility change. All **9 dispatch tests** passed, including receiver reassignment/fencing, actual CPU execution by an equivalent group, and the Docker create-to-identity crash. Focused policy tests passed 20 cases, including three 65-job cross-page FIFO, priority and fair-share comparisons.

The startup crash test uses only the approved local TensorRamp CPU image and its own test reservation/container. The broker pauses after Docker's create response but before receiving the ID in the production launch method, then is killed. The test verifies the container is still only `created`, correctly launch-labeled, and unrecorded in PostgreSQL. It waits for the current lease to expire, runs normal recovery, and checks that confirmed removal of the exact inert container precedes reservation release. No GPU or external service is involved.

The selector processes all pages; no fixed `LIMIT` determines the winner. The synthetic 65-row PostgreSQL tests verify feasible candidates beyond a page and policy order across page boundaries. Existing tests retain starvation/large-job draining, concurrent scheduler decisions, quotas, budget, cancellation, rollback, preemption, and checkpoint recovery. One initial full run had 2 failures from recursive traversal of worker-created temporary directories in the test helper; that test-only traversal was reverted to the original shallow event-log read. The final full regression is recorded above.

Migrations 0022/0023 were applied and checked against the dedicated test DB before development was upgraded after the passing full suite. Both databases remain at 0023. The original Kaggle evidence bundle revalidated offline; its queued registry job retains three results and 18 artifacts. No cloud, GPU, Bedrock or paid services used.

## Local CPU dispatch and lease-expiry verification (initial group-local stage, 2026-12-22 UTC)

Final full suite **174 passed, 0 failed, 0 skipped, 14 existing warnings in 455.17s**. It includes both approved immutable worker-image configurations, actual CPU container and broker/supervisor recovery, cooperative preemption, quota/budget, artifact and LLM integrity, simulation and the six new dispatch tests. The test DB was migrated through 0020–0021 first; development followed only after the final suite. Both are 0021 head, Alembic check clean. Earlier restored baseline 168 passed in 449.42s; intermediate dispatch suite 172 passed in 454.55s before final hardening and new tests. Focused dispatch suite 6 passed in 15.36s; previous dispatch/physical/preemption suite 22 passed in 266.91s before the two final cases. No skipped tests in these suites.

```sh
set -a
source .env
set +a
TENSORRAMP_TEST_WORKER_IMAGE_ID=sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b \
TENSORRAMP_TEST_PREEMPTION_IMAGE_ID=sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6 \
TMPDIR="$PWD/.local/phase5-lease-fix-test-tmp" HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 \
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs
```

`tests/test_dispatch.py` validates concurrent ownership claims, actual expiry and epoch increment, stale broker and stale release rejection, acknowledgement replay, transaction rollback when ownership expires before commit, pending cancellation, tenant quota retention/release, a subprocess killed after uncommitted reservation flush, a killed owner followed by supervisor/CPU completion, equivalent-group delivery, and the Docker create-response/identity-publication crash window. The crash test confirmed the unrecorded container remained inert in `created`, recovery identified and removed that exact TensorRamp-owned container, confirmed termination, then released capacity. Existing process tests cover broker and supervisor failure, quarantined termination, checkpoint recovery and preemption. Remote authentication, multi-worker dispatch and physical GPU execution remain unverified.

The formerly failing `test_linux_container_natural_expiry_and_exact_recovery` recorded a deadline before killing the worker, then waited only for that saved deadline. A later valid heartbeat can extend the authoritative lease, making both correct reconcilers return no change. The test now forces a late renewal, proves the old deadline cannot expire the new lease, waits after worker exit using fresh database reads of the matching worker/token and current `clock_timestamp()`, and records current state in assertion diagnostics. Four focused runs each passed five recovery/concurrency cases. The two old logs lack the original snapshot timestamp. Retained DB rows show a last heartbeat 126–128 ms after the checkpoint row's transaction-start timestamp, consistent with a late heartbeat but insufficient to prove the original snapshot/heartbeat ordering. The actual execution recovery behavior was preserved.

The initial durable-dispatch regression log is `.local/phase5-dispatch-final-complete.log`; the later complete run is recorded at the top of this file. CPU process and database benchmark details and raw results are in BENCHMARKING.md. No AWS, Bedrock, GPU or paid resources used.

## Historical partial scheduler contention slice (earlier 2026-12-22 UTC)

Focused `tests/test_scheduling_policies.py tests/test_tenant_admission.py tests/test_resources.py`: **41 passed**. The new PostgreSQL activity-count test covers running, reserved, expired and idle peer groups and asserts the grouped preview uses one query.

The complete offline suite was run twice with both immutable approved CPU images and the documented dedicated database settings. Each run ended **167 passed, 1 failed, 0 skipped, 14 warnings** (441.47 s and 437.96 s). Both failures were `tests/test_postgres_integration.py::test_linux_container_natural_expiry_and_exact_recovery`: neither concurrent reconciler returned the expected `queued` outcome after waiting for the expiry captured before killing the worker. Its isolated rerun passed in 10.93 s. At that time the failure remained unresolved; the recorded expiry may become stale if a heartbeat renews after it is read. The later controlled diagnosis is described above. No unrelated test or lease logic was changed. Logs are `.local/phase5-peer-batching-regression.log` and `.local/phase5-peer-batching-regression-rerun.log`.

No migration was added; test and development are at 0019 head with no Alembic drift. The validated Kaggle bundle and development job's three results/18 artifacts remain intact. No active physical reservations or project-owned containers remained. Dispatch ownership and its requested process/crash test matrix were not implemented at that time.

## Current verification — cooperative CPU preemption (2026-12-22 UTC)

Final **167 passed, 0 failed, 0 skipped, 14 existing warnings in 435.32s**. This includes 13 new preemption cases and all 154 previously verified tests, including actual container and worker recovery, PostgreSQL reservation/quota/budget, artifact integrity and LLM result regression. Existing warning distribution: one LibreSSL/urllib3 and 13 PEFT fixture warnings. Test DB migrated through 0018 and 0019 before running; development migrated after the final pass. Both databases 0019 head, no schema drift.

```sh
set -a
source .env
set +a
mkdir -p .local/phase5-preemption-test-tmp
TENSORRAMP_TEST_WORKER_IMAGE_ID=sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b \
TENSORRAMP_TEST_PREEMPTION_IMAGE_ID=sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6 \
TMPDIR="$PWD/.local/phase5-preemption-test-tmp" HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 \
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs -s
```

Use the existing loopback dedicated PostgreSQL and the two immutable local images. Focused preemption run uses the same environment and `tests/test_preemption.py`. Tests include real CPU interruption/resumption with and without supervisor SIGKILL/restart, actual nonpreemptive and restart-zero controls, concurrent request polls, quota precedence, preemption limit, exact final state, stale commit guard, normal completion/cancel/timeout races, broker SIGKILL, checkpoint publication rollback, duplicate acknowledgement and independent termination proof. Completion counts only voluntary exits with authoritative checkpoint and current fence. The physical reservation is held until confirmed removal. Source-only image build requires no dependency downloads. See decision 0018 for policy limits and failure handling.

Earlier test migration 0018 rolled back because the historical backfill queued deferred trigger events before DDL. Reordered the backfill last and migrated successfully. Initial focused control run needed correction of a test assertion to scope durable historical requests to the current job. Subsequent focused preemption tests passed. First entire regression had 166 passing, one failed (legacy `test_renewal_waiting_for_reassignment_is_fenced`, a real FK lock inversion when incrementing failure count before clearing the expired worker reference). Fixed the update atomically and ran `pytest -q tests/test_postgres_integration.py -k 'renewal_waiting_for_reassignment_is_fenced or retry_limit or reconciliation_races_heartbeat or concurrent_execution_claims or reassignment_serializes' --maxfail=1` (6 passed, 66 deselected). Full suite then repeated and passed as above; logs `.local/phase5-preemption-final-rerun.log`. Test active physical reservations zero, no owned worker containers remaining. Original Kaggle evidence revalidated and three results/18 artifacts preserved. No new GPU, AWS or Bedrock activity.

## Current verification — persistent scheduling policies (2026-12-21)

Final complete offline suite **154 passed, 0 failed, 0 skipped, 14 existing warnings in 227.93s**, including all prior approved ARM64 CPU container and worker/broker/supervisor failure-recovery, PostgreSQL, CPU and LLM artifact integrity and disabled-provider regressions. Warnings are one LibreSSL/urllib3 and 13 random PEFT fixture warnings. Earlier complete run 150 passed in 226.18s. Dedicated test database migrated to 0017 first, then development 0016→0017 only after final full regression. Both report 0017 head and no Alembic drift. No new dependency installations, image pulls, GPU sessions or actual paid services.

```sh
set -a
source .env
set +a
mkdir -p .local/phase5-policy-test-tmp
TENSORRAMP_TEST_WORKER_IMAGE_ID=sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b \
  TMPDIR="$PWD/.local/phase5-policy-test-tmp" HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 \
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs
```

- `tests/test_scheduling_policies.py` (16 cases including one pure ordering test): real PostgreSQL policy binding, trusted priority vs manifest hints, FIFO/priority/aging, deadline/ID tie, future eligibility, continuously arriving high-priority workload with controlled historical eligible age, feasible large-job drain and impossible job bypass, quota-blocked aged job bypass, shared groups and synchronized scheduler competition, fresh engine history, actual weighted history with equal controlled resource-time, policy update racing a claimant, stale fencing and retry eligibility, startup expiry age accounting, legacy exclusion from dedicated inventory, transactional rollback and compatible placement. Tests use simulated inventory identifiers; no GPU processes started. Existing quota/budget and resource tests all ran.
- New policy-bound actual CPU case in `tests/test_physical_cpu.py`: approved image, real container kill after checkpoint 4, natural authority expiry, second attempt fenced recovery through step 12, validation loss .45342618227005005 and accuracy .78125 (128 examples), actual worker restore .003074166 s. Test job `0393c6f1-237f-4fde-b283-96a6b7311f19`. Both reservations fully released. The fixture detaches only its test-generated policy/group after verifying no active allocation, preserving the shared enrolled local CPU pool for existing tests. No active physical test reservations or labeled worker containers remain. Earlier exact-state recovery regressions ran, and this new case verifies policy execution, resumed step and validated managed result.

Focused runs: 7 policy cases passed; expanded policy/physical 15 passed in 36.12s; 13 passed/5 deselected in 16.40s for policy and bound CPU failure; 36 passed in 52.71s after age/reclaim hardening; final policy subset 16 passed in 1.96s. No failed executed tests. Final compilation with workspace-local bytecode cache and `pip check` passed. Simulation matrix and real PostgreSQL benchmark raw files recorded separately in BENCHMARKING.md. The final real transaction protocol held all feasible capacity and quotas correctly, with no leaks or overcommit. Original Kaggle bundle revalidation passed; development job remained queued with three results and 18 artifact records and zero policy pools or resource reservations.

## Phase 5 local CPU and tenant admission (earlier 2026-12-21)

Final complete offline suite: **137 passed, 0 failed, 0 skipped, 14 warnings in 209.40s**. All previously approved ARM64 CPU-container, process fault/recovery, PostgreSQL API/transaction, CPU/LLM fixture, artifact/import and disabled-provider tests executed. Warnings are the existing LibreSSL/urllib3 warning and 13 random-fixture PEFT warnings. No pretrained model downloads or GPU tests. The dedicated test database reached 0016 before the final suite; development migrated from 0013 to 0016 afterward. Both `alembic current` report 0016 head; `alembic check` reports no new upgrade operations.

```sh
set -a
source .env
set +a
mkdir -p .local/phase5-cpu-test-tmp
TENSORRAMP_TEST_WORKER_IMAGE_ID=sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b \
  TMPDIR="$PWD/.local/phase5-cpu-test-tmp" HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 \
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs
```

- `tests/test_physical_cpu.py` (5 real PostgreSQL/container cases): explicit pool enrollment/re-enrollment, concurrent cross-group capacity, pending cancellation, real one-CPU/1-GiB/zero-swap cgroup enforcement, broker/supervisor death with natural lease expiry and injected unconfirmed-removal quarantine, stale release rejection, actual worker container kill, checkpoint restoration, running cancel with tenant quota still held, and claimed startup cancellation before a container exists. Bare physical completion without managed result is rejected. Both recovered jobs finish step 12 from step 4. The final run created eight physical reservations across six jobs; all released and no physical reservation or TensorRamp worker container remained active. Runtime unavailability and quarantine are controlled fault injection, while the kills and CPU execution are real.
- `tests/test_tenant_admission.py` (7 real PostgreSQL cases with simulated GPUs): synchronized competing groups for job, CPU, RAM, GPU, VRAM and estimated-budget limits; unclaimed release, claimed estimate settlement, cumulative budget exhaustion, idempotent completion, durable event history and rollback after inserting reservation and event. Results are logical accounting tests, with no GPU or paid execution.
- `tests/test_resources.py` (17 simulated-resource PostgreSQL cases): prior simulation tests plus synchronized inventory refresh/claim lock-order regression and direct broker refusal of a resource-bearing simulation manifest. The latter uses a launch sentinel to ensure no actual worker process is spawned.

Intermediate results: first focus 17 passed; one subsequent test failed due to a failure-injection wrapper missing keyword arguments after the allocator signature changed (fixed without weakening rollback assertions). Focused follow-ups 19, 20, 21 and 24 passed; final two entry/lock checks passed. Complete suites 131 and 136 passed before the last safety refinements, followed by 137 final tests. Initial compileall cache write was sandbox-denied; workspace-local `PYTHONPYCACHEPREFIX` compileall succeeded. `pip check` found no broken requirements. No tests skipped or hidden. Original Kaggle bundle revalidation passed; dev job 3 results/18 artifacts unchanged.

## Phase 4 local verification (2026-12-20 21:39 MST)

The final full offline suite using the dedicated test database, workspace-local TMPDIR and existing approved image completed **108 passed, 0 failed, 0 skipped, 14 warnings in 170.30s**. Migrations 0011–0012 were applied and checked on test; a full suite passed before development was upgraded. Both databases are 0012 with no Alembic drift. The Kaggle job retained its three result and 18 artifact rows; validated evidence passed revalidation.

New process tests execute real CPU jobs, SIGKILL a test-owned worker after checkpoint 4, observe natural expiry and automatic fence-2 recovery, compare complete recovered training state with an uninterrupted reference, and reject stale checkpoint/result operations. They kill a broker and supervisor, manually restart the service, and verify recovery; a separate test SIGKILLs the service and observes a project-local watcher automatically restart it while preventing duplicate authoritative execution. Other tests cover competing leaders, transactionally bounded admission and stale launches, persisted backoff across service restarts, exhausted retries, failing/healthy job isolation, two and three concurrent CPU jobs, graceful shutdown/recovery, and unattended execution in the approved ARM64 Linux CPU container without pulling. The watcher itself and host/power failures are not automatically restarted or tested.

Read-only legacy inventory tests use newly generated fixtures only, including historical/current/result references, artifact dependencies, missing provenance, symlinks, coordination and workspace scope. A direct `reconcile_expired` test verifies that enrolled-job backoff is persisted even outside the supervision loop. No adoption or deletion is implemented. Full-suite warnings are one LibreSSL and 13 PEFT random-fixture warnings.

## Snapshot lifecycle verification (2026-12-20)

With the dedicated test PostgreSQL DB, offline flags, workspace TMPDIR and the existing pinned local ARM64 image, the final complete suite passed **98 tests, 0 failed, 0 skipped, 14 warnings in 75.65s**; one LibreSSL and 13 random-PEFT warnings. Migrations 0009–0010 were checked on test before the development upgrade; both databases are now at 0010 with no Alembic schema drift. The focused cleanup suite passed **12 tests, 0 failed** after isolation-level hardening.

Cleanup tests use only generated isolated directories and actual PostgreSQL transactions. They cover default dry run, grace, immutable historical checkpoints and active recovery reads, rollback, referenced artifacts, same-root publication exclusion, concurrent collectors, reference insertion while GC waits on a row, forced READ COMMITTED despite a repeatable-read engine, enrollment after a publisher's old repeatable-read snapshot, symlinks/traversal, unavailable DB/root, bounded batches and audit records. They SIGKILL a test-owned publisher with an uncommitted checkpoint and a test-owned collector after filesystem removal, then retry. Failures preserve authoritative metadata; untracked files and Kaggle evidence roots are protected. They do not prove power-loss, remote storage or hostile same-user isolation.

LLM managed-result tests use a randomly initialized CPU fixture, not pretrained GPU execution. They cover incomplete/corrupt/mismatched bundles, expiry and reassignment, rollback, concurrent idempotent retries, conflicting metadata and result completion from a prior final checkpoint. Existing CPU and Docker Desktop worker regressions still run; neither automatically restarting supervision nor a managed LLM worker was tested.

Run the project-local Python pytest suite with -q -rs after installing the backend/test dependencies and optional CPU extra. The dedicated local test URL must be configured for PostgreSQL cases; the API startup test requires loopback permission. See LOCAL_DEVELOPMENT.md. PostgreSQL fixture guards refuse non-test database names, non-loopback hosts and query overrides; test records are inserted without dropping tables.

Final Phase 2 run (2026-12-20): **21 passed, zero skipped, zero failed in 4.45 seconds**.

| Group | Executed | Result |
|---|---:|---|
| Phase 1 backend, safety and PostgreSQL tests | 8 | passed |
| Phase 2 CPU dataset, gradients, training, invalid specs, checkpoint restoration/corruption/incompleteness/incompatibility, exact recovery, bundle serialization and malicious path/duplicate/version/missing-file/symlink/archive rejection | 12 | passed |
| PostgreSQL validated result import, identical retry and conflicting ID rollback | 1 | passed |

Both database migrations reached revision 0002 and Alembic check found no new upgrade operations. The original Phase 1 live Uvicorn and restart verification passed. Phase 2 additionally ran separate real training processes for uninterrupted, interrupted and resumed runs; the comparison verified all states exactly. Quantitative evidence and commands are in PHASE_2_EXPERIMENT.md and LOCAL_DEVELOPMENT.md. No GPU, cloud, abrupt crash or cross-platform tests ran. If Torch is not installed, ML tests are intentionally skipped rather than requiring it for backend-only development.

## Phase 3 local verification (2026-12-20)

Final full suite with Hugging Face offline flags and the dedicated PostgreSQL test URL: **32 passed, 0 skipped, 0 failed in 6.24s**. 21 existing tests passed and 11 new tests cover strict JSON/schema/field evaluation; actual Datasets fixture, tokenizer prefix, masks, split/leakage and manifest checks; real PEFT updates of a randomly initialized tiny Qwen network; frozen tensor equality and exact CPU adapter/optimizer/scheduler/RNG recovery; versioned bundles and corruption/path/duplicate/missing rejection; real PostgreSQL idempotent version-two result import/conflict rollback; bounded ZIP transfer and traversal rejection. Nine expected PEFT warnings report absence of a pretrained config for the random fixture. Both database schemas remain 0002 and Alembic check passed. Dependency check passed; source compilation and notebook Python parsing passed. No real model weights, public dataset, Colab GPU or QLoRA tests ran. 

## Kaggle preparation (local only)

Full offline regression suite: 38 passed, 0 skipped, 0 failed in 6.26s (10 expected random PEFT warnings). New tests use the actual source package and notebook loader for both raw and extracted private Dataset layouts, verify hash rejection, reject a dependency plan that would modify CUDA packages, reject invalid outer ZIP paths, and exercise the real CPU fixture recovery chain through combined export/unpack while refusing it as a Kaggle GPU result. Both databases remain revision 0002. Notebook Python cells parse, source/ML/scripts compile. No Kaggle GPU or production dependency overlay has executed.

2026-12-20 continuation: full offline suite with dedicated PostgreSQL test DB initially 40 passed/1 failed due to SQLAlchemy interval expression in new lease claim. Corrected duration arithmetic; final full suite 41 passed, 0 failed/skipped in 6.81 s (12 existing warnings). New PostgreSQL concurrency test races two simulated workers, expires a lease and rejects stale completion. After notebook change, 7 Kaggle packaging tests passed. Both databases migrated to 0003; Alembic check passed. Real Kaggle evidence idempotent import and modified/conflicting and corrupted copies were rejected.

## Fenced checkpoints and lease renewal (2026-12-20)

`set -a; source .env; set +a; HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs`: **57 passed, 0 failed, 0 skipped, 13 warnings, 7.37s**. One warning is the existing LibreSSL/urllib3 warning; 12 are PEFT random-fixture config warnings. Actual PostgreSQL transactions cover CPU and LLM checkpoint contracts, duplicate/conflict, invalid owner/token and job/attempt state, expiration and reassignment, both row-lock orderings, parent/step ordering, missing/corrupt/symlink inputs, rollback after metadata insertion, expiry before deferred commit guard, immutable metadata, persistence and CPU restoration from the selected snapshot. They also cover manual-import blocking, live renewal, expired/stale renewal and a renewal/reassignment race. These are simulated workers and controlled transactions, not abrupt process or power-loss tests.

The dedicated test DB was upgraded to 0004, checked and tested before the dev DB upgrade; later 0005 was likewise applied and the full suite passed on test before the dev upgrade. Both databases are now 0005; `alembic check` reports no schema drift. Alembic autogeneration does not inspect trigger semantics; the commit-expiry and immutability tests exercise those triggers explicitly. The existing Kaggle job still has 3 result and 18 artifact records.

## Local worker recovery (2026-12-20)

Final full offline run with the dedicated PostgreSQL test DB and a workspace-local `TMPDIR`: **68 passed, 0 failed, 0 skipped, 13 warnings in 19.81s**. Warnings are the existing one LibreSSL/urllib3 and 12 PEFT random-fixture warnings. The test database was migrated to 0006 and the complete suite passed before the development migration; both now report 0006 and no Alembic drift.

Separate-process tests run actual CPU PyTorch training, terminate only the test-created worker after committed step 4, force the DB lease expiry, race two scoped reconcilers, instantiate a new control-plane engine, and resume under fence 2 to step 12. The complete model/optimizer/scheduler/RNG/sampler/history state and validation match an uninterrupted reference. Other tests cover fresh execution, brokered heartbeat, no checkpoint, corrupted snapshot rejection, recovery from a native checkpoint and from an already-final checkpoint, stale publication/completion, live/expired heartbeat races, repeated reconciliation, retry exhaustion (including direct-claim bypass) and restart of the database connection pool. Controlled sandbox tests deny store read/write, symlink/hard-link writes, chmod, unlink, subprocess creation and TCP database access while allowing staging.

An initial targeted run had 3 passes and 1 failure because an unscoped reconciler encountered an old inconsistent test fixture; it may have transitioned other expired records in the dedicated test DB before that failure. Tests now scope reconciliation to their own job. A later hardened-sandbox run had 6 passes and 1 failure because fork denial prevented CPU processor detection; the broker now provides trusted host processor identity, and native/sandbox checkpoint compatibility is verified. Natural lease expiry, host/power loss, unattended daemon restart and comprehensive hostile-worker isolation were not tested.

## Natural expiry and actual broker restart (2026-12-20)

With the same dedicated test database, project-local Python, offline flags and workspace-local TMPDIR, `pytest -q -rs` completed **73 passed, 0 failed, 0 skipped, 13 warnings in 49.30s** (one LibreSSL warning and 12 PEFT random-fixture warnings). Both databases remain at 0006 head; `alembic check` found no drift and no migration was applied. A prior targeted regression run passed 6 tests; the new focused run passed 5 tests.

The new tests kill only test-owned worker/broker processes. They wait for PostgreSQL lease expiration without modifying timestamps, run a new job-scoped reconciler process, start a new broker/worker process at the committed step 4 under fence 2, and verify exact final state plus validation through step 12. They test stale publication and completion, duplicate completion, persistent attempts, repeated reconciler startup, child exit after pipe closure, and graceful SIGTERM cleanup. Another test starts recovery at zero with no checkpoint; existing tests reject corruption, race reconcilers/heartbeats and exhaust retries. The intentionally killed broker tests process death, not machine or power loss. A single measured sample and methodology limitations are in BENCHMARKING.md and its referenced raw JSON.

The macOS sandbox's previously tested unauthorized store/network operations remain covered. At this earlier point the container runtime was unavailable; the subsequent section records the approved local container verification. Arbitrary hostile workers, unattended restart and remote execution remain unverified. Test cleanup targets only the processes and workspace directories created for the tests.

## ARM64 Linux container and managed results (2026-12-20)

After the user approved image/CPU-dependency downloads, an explicitly pinned ARM64 worker image was built from an allowlisted context. Tests on Docker Desktop Apple Silicon inspect non-root identity, read-only root, no network, dropped capabilities, no-new-privileges, resource limits and the sole staging mount; probes reject authoritative store/symlink access, writes outside staging, host credentials, Docker socket and network access. An unavailable image fails before claim. Native Linux, x86_64, GPU/Kubernetes and comprehensive container escape remain untested.

The container tests kill a test-owned worker, wait for real DB-clock expiry, race reconciliers, reject stale operations and resume step 4→12 under fence 2. A separate image-matched uninterrupted reference has exactly equal model, optimizer, scheduler, RNG, sampler, batch/loss history and validation. Another test SIGKILLs the test-owned broker, observes its container and Docker client exit, restarts an actual reconciler and broker, resumes, and rejects stale/duplicate completion. Linux-generated manifests are required for these tests; a native macOS manifest failed on a dataset fingerprint mismatch, correctly refusing incompatible execution.

Managed-result tests cover identical and conflicting concurrent publication, competing claim serialization, DB rejection of forged ownership, stale reassignment, no/corrupt checkpoint, invalid metrics, transaction rollback, expiration before deferred commit, update/delete immutability, prevention of bare completion, and completion after recovery from a final checkpoint. Test migration 0007 then 0008 was applied and checked first. Full test suite passed before development migration: **85 passed, 0 failed, 0 skipped, 13 warnings in 71.55s** with `TENSORRAMP_TEST_WORKER_IMAGE_ID=sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b`. Both databases then reached 0008 and `alembic check` found no drift. Warnings are one LibreSSL and 12 PEFT random-fixture warnings.

## Phase 5 simulated admission

Dedicated test PostgreSQL migrated to 0013 first; Alembic check clean. New tests in tests/test_resources.py cover typed request and inventory validation, globally unique device ownership, exact report retry and stale/conflicting generations, active inventory protection, compatible placement, incompatible VRAM/precision/CPU/RAM, concurrent same-device and shared worker CPU/RAM admission, exclusive assignment with spare VRAM, stale launch/worker/fence, fresh-engine persistence, successful completion, concurrent expiry reconciliation, launch expiry/release, rollback after reservation insertion, cancellation, physical report exclusion, stale/unhealthy worker and renewal, and READ COMMITTED enforcement. These are simulated hardware transactions with real PostgreSQL, not GPU execution.

Full command with ignored .env loaded: TENSORRAMP_TEST_WORKER_IMAGE_ID=sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b TMPDIR="$PWD/.local/phase5-test-tmp" HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs. First complete run 117 passed/0 failed/skipped in 173.88s. Second 120 passed/0 failed/skipped in 172.89s. Both had 14 existing fixture/LibreSSL warnings. Final narrow READ COMMITTED and spare-VRAM hardening plus strengthened concurrent CPU/RAM test: .venv/bin/python -m pytest -q tests/test_resources.py tests/test_postgres_integration.py -k 'test_resources or heartbeat or renewal or reconciliation' --maxfail=1 (20 passed, 66 deselected, 5.01s; not a third complete suite). Both databases migrated to 0013 with no Alembic drift. Existing approved ARM64 image reused, no pulls/builds. Kaggle chain revalidation passed, dev 3 result/18 artifact rows for preserved Kaggle job, zero resource reservations. 

Final cross-group startup-expiration reconciliation added one test after the full suite: 21 focused tests passed, 66 deselected in 5.06s using the same focused command. It releases only due simulated reservations after rechecking authority and rejects the abandoned launch; a different group then reserves the device. The final collected suite contains 123 tests (120 ran together, three subsequent additions ran in the focused suite).

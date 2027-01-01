# Package for an independent reviewer

For a person or a separate agent **who did not write this code**. Read this page first, form your own view, and only then read `SECURITY_REVIEW.md`, the internal review: its author also wrote the code.

## What it is

A control plane that runs training jobs in containers on its own and on remote machines. One organization, private network, no public address. State: `PROJECT_ACCEPTANCE.md`. Structure: `ARCHITECTURE.md`.

**To protect:** results and data of one tenant from another; the control plane from workers and training code; exclusive capacity from double use; passwords, authorities and backups.

**Assumed honest:** the machine's administrator, the database owner, whoever approves a training image. For this release also the administrator of a worker machine, for the jobs on that machine only (decision 0044). **Not assumed:** a person with an account, a stolen worker certificate, anybody on the network, a changed checkpoint or backup.

## Where to look

| Claim to disprove | Code | Tests |
|---|---|---|
| Nobody acts or reads without a valid session and the right role and tenant | `backend/tensorramp/console_auth.py`, `console_api.py`, `console_commands.py`, `console_management.py`, `console_queries.py`; views in `migrations/` | `test_console_security.py`, `test_access_review.py` |
| A session cannot be stolen or used from another site | `frontend/proxy.ts`, `frontend/server/edge.ts`, `console_tls.py` | `test_console_https.py` |
| A worker needs certificate **and** credential, and acts only for itself | `worker_auth.py`, `worker_identity.py`, `pki.py`, `remote_server.py`, `worker_api.py` | `test_remote_security.py` |
| A late or repeated message changes nothing | `remote_dispatch.py`, `worker_dispatch.py`, `resources.py` | `test_remote_agents.py`, `test_gpu_workers.py` |
| A file from outside cannot run code or leave its folder | `worker_checkpoint_transfer.py`, `ml/tensorramp_ml/checkpoint.py`, `llm_checkpoint.py`, `scripts/platform_recovery.py` | `test_access_review.py`, `test_platform_recovery.py` |
| Training code cannot reach network, host or secrets | `worker_runtime.py`, `kubernetes_runtime.py`, `deploy/kubernetes/` | `test_kubernetes.py` |
| Each service can do only its own work in the database | `database_roles.py`, `observability/monitoring_role.sql` | `test_database_roles.py` |
| Secrets appear in no log, answer, metric, file for Git | `oplog.py`, `.gitignore` | `test_repository_hygiene.py` |
| A backup gives nothing away and a changed one is refused | `scripts/platform_recovery.py` | `test_platform_recovery.py` |

## Five topics the owner wants covered

Facts first, then what to find out. **Everything here comes from the author of the code: treat it as a claim.**

### A. Between the last checkpoint and the result (known, open, kept as a limit: decision 0043)

**What happens.** A managed LoRA job publishes the checkpoint of its last step, then evaluates, then publishes its result. If its container is lost in between, each new attempt resumes at the last step, `ml/tensorramp_ml/llm_runner.py` refuses ("Invalid stop step"), and after `max_attempts` the job is failed. No false result; the checkpoints stay. The small CPU job type does not have this fault. Seen in the browser suite and twice on AWS.

**Not allowed as a remedy:** weaker rules for database or checkpoints, or a change of training code that the Kaggle evidence names by hash, without a separate versioned plan. The rules concerned:

- one immutable checkpoint per job and step; each new one names the current one as parent and advances the step (`checkpoints.py`, `models.py`, migrations 0004 and 0005);
- a result must match the current checkpoint byte for byte, under a valid lease (`managed_results.py`, migrations 0007 and 0008);
- a bundle must contain steps after its starting step (`llm_artifacts.py`).

**To find out:** is there a safe way within these limits? Form your own answer first.

<details><summary>Our own idea, untested. Read it after yours</summary>

The broker (`local_execution.py`) and the agent (`worker_agent.py`), neither pinned by evidence, could hold back the *last* checkpoint and publish it only when the finished bundle is there, in one transaction with the result. A loss before that would resume from the checkpoint before, and repeat the last part. Open: a remote agent uploads the two separately today, so the gap would only shrink without a new request that carries both; a job with a single checkpoint would start again from zero; preemption at the last checkpoint; the longer time without a saved state.
</details>

### B. Backups in Kubernetes: nobody hears of a failure

- A CronJob runs `backup.sh` nightly: two more tries, start up to an hour late, the last three failed jobs kept (`templates/backup.yaml`).
- **No alert exists for a failed backup, a missing one or an old one.** Prometheus reads only the exporter, the worker server and itself; none of them knows about backups, and the chart has no source for the state of Jobs.
- Found on 2026-12-30, when every backup on k3s failed at its first connection. The script now waits up to a minute.
- Backups are not encrypted and lie in the same cluster. A restore is tried only in the drill.

**To find out:** in which other ways can a backup fail or stop unnoticed (full volume, suspended CronJob, missed start, damaged file)? Can a bad backup push out the last good one (`KEEP`)? What is the smallest reliable signal for "the last good backup is older than N hours", without new rights for the monitoring? How is it outside Kubernetes?

### C. Published vulnerabilities that remain (scan of 2026-12-30)

Critical and high ones, for the versions now in use. The last column is **our view, to be disproved**.

| Where | Package | Critical / high | Why we think it is not reachable, or what remains |
|---|---|---|---|
| Control plane, MLflow image | anyio 4.12.1 | 1 / 0: CVE-2026-63374 | We open no TLS connection through it |
| The same | Starlette 0.49.3 | 0 / 2: CVE-2026-48818, CVE-2026-54283 | No `StaticFiles`, no Windows, no route reads a form |
| MLflow image | MLflow 2.22.5 | 7 / 15 | **At the time of the first review reachable for a program on the same machine or in the same Pod, including its files; our "serves no artifacts" was wrong.** Since then a password and a list of allowed calls (`mlflow_guard.py`). Repaired only in version 3 |
| MLflow image | Pillow 11.3.0 | 5 / many | The server did not load it when imported; we store no images. The artifact viewer code does use it |
| MLflow image | sqlparse, pyarrow, urllib3 | 0 / 3, 1, 4 | The server loads sqlparse for search texts: a local program could slow it down |
| Training images | PyTorch 2.8.0 | 0 / 1: CVE-2026-24747 | **Remaining risk:** a prepared checkpoint may run code in spite of `weights_only`. Needs a worker that is already taken over; runs in the closed container of its own job. The control plane is meant never to open such a file |
| Training images | Transformers 4.51.3, aiohttp, fsspec, pyarrow, urllib3 | 0 / 5, 12, 1, 1, 4 | No network, no server, `trust_remote_code=False`, own or pinned files |
| PostgreSQL image | Go library in `gosu` | 1 / about 29 | Runs only at the start, opens no connection |
| PostgreSQL image | libxml2 | 1 / 0: CVE-2026-6653 | Needs XML functions in SQL; we use none. Whoever may send any SQL could |
| Frontend base image | zlib1g | 1 / 0: CVE-2023-45853 | Concerns writing ZIP files with minizip; marked "will not fix" by Debian |
| Frontend base image | npm's own packages, among them cross-spawn (critical, Windows) | 1 / about 30 | npm is removed from our image. **That image was not scanned again** |
| All images | Debian packages | 16 high each; PostgreSQL 26, frontend base 7 | No fix offered by Debian. **Not examined one by one** |
| All Python images | wheel, jaraco.context | 0 / 1, 1 | Used only when packages are installed |
| Not in use | CUDA image list, vLLM notebook list | not sorted by severity | Pinned by evidence. The image was never built. To be renewed before any GPU session |

**Not scanned at all:** the images of Prometheus and Grafana, k3s and its own images, the x86-64 images built on AWS, macOS and Docker Desktop.

**To find out:** follow the path from each entry point (browser, enrolled worker, training container, another program on the machine, a website during a `port-forward`) to these packages. Which "not reachable" is wrong? Which would become reachable after one single break-in? Judge from the code; the list of numbers alone proves nothing.

### D. Kubernetes on AWS: repairs and limits

| Repair | Where | Question |
|---|---|---|
| Folders keep their private mode at a restart | `fsGroupChangePolicy` in both charts | Does a volume with wrong rights now stay wrong unnoticed? |
| The agent waits up to 10 s for room | `ROOM_SECONDS`, `kubernetes_runtime.py` | Can this hide a real double use or outlast a lease? |
| Backup and restore wait for the database | `files/backup.sh`, `files/restore.sh` | Do other short-lived pods have the same fault? |
| The admission policy knows the x86-64 image name | `scripts/kubernetes_local.py` | Is the image fixed by its content, or only by a name? |
| No attached build record; exporter on Python 3.11; retry at removal | `deploy/aws/kubernetes.sh` | Is anything left that others can reach during a session? |
| MLflow checks the host name | `docker/mlflow/Dockerfile`, `templates/mlflow.yaml` | Can the check be passed by? |

**Limits:** not one uninterrupted run. The backup scripts were repaired after the first nine drills, and those were not repeated. One sample per fault, CPU only, one control-plane node, one PostgreSQL without replica, a program instead of a browser, no load. The repaired charts were not repeated on a local cluster. Account and failures: `AWS_KUBERNETES_PLAN.md`.

### E. Recovery, concurrency, consistency: what we claim

| Claim | Decided in | Tests |
|---|---|---|
| At most one attempt of a job has authority; an older fencing token can change nothing | `leases.py`, `remote_dispatch.py`; checks at commit in migrations 0005, 0007, 0008, 0019, 0020, 0026, 0027 | `test_postgres_integration.py`, `test_worker_dispatch.py` |
| At most one result per job, published together with its end | `managed_results.py` | `test_managed_result_concurrent_retry_and_immutability` |
| Capacity is free only after proof that the container ended; else quarantine | `resources.py`, `physical_cpu.py`, `kubernetes_runtime.py` | `test_physical_cpu.py`, `test_kubernetes.py`, `test_remote_agents.py` |
| A new attempt continues from the last accepted checkpoint with an equal result, **except topic A** | `checkpoints.py`, `local_execution.py`, `worker_agent.py` | `test_postgres_integration.py`, `test_remote_agents.py` |
| Leases use the database clock, not the clock of a worker | `leases.py` | `test_reconciliation_races_heartbeat` |
| Each result reaches MLflow at least once, or its event ends as `dead`, raises an alert and waits for a person. A second run is possible but noticed (corrected 2026-12-30) | `tracking.py` | `test_mlflow_tracking.py` |
| Operations lock rows in one order: worker, job, inventory | `leases.py`, `resources.py`, `worker_dispatch.py`, `scheduling.py` | `test_dispatching_to_a_busy_worker_cannot_deadlock` |

**Not claimed:** exactly-once execution (an attempt may be repeated), survival of a lost PostgreSQL without a backup, several control planes at once, any of this on a managed GPU.

**To find out:** draw the lock order from the code and look for a third cycle. **After a deadlock or a lost connection PostgreSQL ends one transaction, and a lease renewal is not repeated: does a short database fault then cost a healthy attempt?** What happens if the control plane stops between two steps of a transition? Does a restore to an older state bring back an authority, a token or a reservation?

## Questions we would ask

1. Tenants are separated by the choice of database view in the API, not by PostgreSQL. Is there a query that takes the wrong one?
2. Can an enrolled but hostile worker fill the disk, hold capacity for ever, or publish a false result that looks real? The first is known to be possible.
3. Can capacity be released while its container still runs?
4. Is there another local service that a website can reach through the browser? That was finding 8, and it was found late.
5. Do two operations lock rows in different orders? That was finding 9, and a second case was found on 2026-12-30 by chance. Is there a third?
6. Is anything in the documents stronger than its evidence?
7. Besides topic A: is there another point in the life of a job from which it cannot recover?
8. What did the author not think of?

## How to work

- **Set up:** `LINUX_INSTALLATION.md` or `LOCAL_DEVELOPMENT.md`. **Try it:** `scripts/deployment_acceptance.py --keep` gives a running, separate platform to attack. Never use the environment `development`.
- **Tests:** `TESTING.md`. Tests make their own databases.
- **Not allowed without the owner:** cloud accounts, GPU sessions, sending the source elsewhere, changing evidence files or Git history.
- **Report** for each finding: place, how to repeat it, what an attacker gains, severity, a proposed test. Name what you did not look at.

## Final verification of two fixes, and nothing else (2026-12-31)

**State: done, 2026-12-31. Both closed; Codex approved commit `7ed9677` for the private CPU scope (`SECURITY_REVIEW.md`). No further review is planned. Kept as history.** Codex closed E2 and found two of the three fixes incomplete. Both are completed. Everything else is judged and accepted for the private CPU scope (`SECURITY_REVIEW.md`).

**Before the start (owner):** commit everything, so that `git status` is empty, and put the hash into the request.

### Request for Codex: two fixes

> Verify exactly two fixes and the code they directly touch. The commit is `COMMIT`; confirm it with `git rev-parse HEAD` and an empty `git status`, and stop if they differ. Read `AGENTS.md` for the safety rules. Compare `git diff 5bdc440 COMMIT`.
>
> Work read-only: no file change, no commit, no network, no cloud, no GPU, never the environment `development`; do not update the handoff.
>
> 1. **B3, hashes of comparison archives.** `backup.sh` and `restore.sh` in `deploy/kubernetes/tensorramp/files/`; `HASHES`, `_complete`, `back_up` and `verify` in `scripts/platform_recovery.py`. Is there a file that the database names and that any of the four ways accepts without comparing its recorded hash, or with another one, with or without `unproven`? Does a backup that was signed before this fix count for retention, although nobody compared these archives? Can a valid older backup still be restored? Tests: `test_an_archive_of_a_comparison_must_have_its_recorded_hash` (`tests/test_platform_recovery.py`); `test_an_archive_of_a_comparison_must_have_its_recorded_hash_in_a_cluster`, `test_a_backup_that_lists_archives_without_a_hash_displaces_no_checked_one` and `test_an_older_backup_is_restored_only_with_every_file_it_names` (`tests/test_kubernetes.py`). The first three use the migrated schema.
> 2. **Sums about inference benchmarks.** `_TRACKED`, `shared`, `outbox_groups`, `outbox_page` and `registry` in `backend/tensorramp/console_queries.py`; their callers `/v1/system`, `/v1/tracking`, `/v1/tracking/events`, `/v1/overview` and `/v1/readiness`. Does any answer to tenant B change when tenant A registers a private benchmark: count, cells, state, waiting time? Do tenant A, administrators and the shared Kaggle evidence see what they should? Test: `test_inference_benchmarks_belong_to_the_tenant_of_their_training_job` (`tests/test_access_review.py`; it skips without the private Kaggle archive).
>
> For each: **closed** or **open**, with the deciding file and line, what you ran and what you only read. Report anything else only if these two changes brought it in and it would block the release. Accepted limitations are not reopened. End with **release** or **hold** for the private CPU scope.

### Validated by the author, as a claim to check

| What | Result | Limit |
|---|---|---|
| New tests on the old code | 11 cases failed for the two defects | – |
| Full regression | 1,127 passed, 0 failed, 4 skipped, one run | Afterwards only documents changed |
| Browser, frontend | 97 of 97, 20 of 20 | – |
| Fresh local cluster | 10 of 10 drills, 67 of 67 checks, one uninterrupted pass, with changed comparison archives at backup and restore | One Mac, CPU, ARM64, one sample. No drill for the sums |
| The three existing backups of development | Restored and compared, 127 of 127 files each; unchanged | Two are unsigned and need `--accept-unproven` |

## Verification of three fixes (2026-12-31, done)

**State: done. E2 closed; B3 and the tenant rule incomplete, see above. Kept as history.** Codex's follow-up review of `1f76222` (`.local/codex-followup-review.md`) said **hold** for three defects. They are repaired. This is **not another open review**: everything else was judged there and accepted for the private CPU scope (`SECURITY_REVIEW.md`).

**Before the start (owner):** commit everything, so that `git status` is empty, and put the hash into the request.

### Request for Codex: three fixes

> Verify exactly three fixes. The commit is `COMMIT`; confirm it with `git rev-parse HEAD` and an empty `git status`, and stop if they differ. Read `AGENTS.md` for the safety rules and your report `.local/codex-followup-review.md`, section "Release-blocking defects". Compare `git diff 1f76222 COMMIT`.
>
> Work read-only: no file change, no commit, no network, no cloud, no GPU, never the environment `development`; do not update the handoff.
>
> 1. **E2, checkpoint download.** `download_checkpoint` in `backend/tensorramp/worker_api.py`; `retrieve_latest` and `export_checkpoint` in `worker_checkpoint_transfer.py`. Is a file read before the place is taken? Is any lock or transaction open while files are hashed? Is integrity still complete, and are lease and token asked again before the first byte? Do cancellation, disconnection and the idle limit still give the place back exactly once? Tests: `test_a_paused_check_of_a_download_delays_no_renewal_and_a_refused_download_never_begins_one` (`tests/test_remote_security.py`), `test_all_checks_busy_a_download_without_a_place_is_still_refused_at_once` and `test_no_byte_is_sent_once_the_authority_ended_during_the_check` (`tests/test_worker_checkpoint_transfer.py`).
> 2. **B3, older signed backups.** `deploy/kubernetes/tensorramp/files/restore.sh`; `verify` in `scripts/platform_recovery.py`. Can any restore, with or without `unproven`, commit or reopen services while a file that the database names is missing, changed or outside the store? Can a complete older backup still be restored? Tests: `test_an_older_backup_is_restored_only_with_every_file_it_names` (`tests/test_kubernetes.py`), `test_files_left_out_on_purpose_hide_no_other_missing_file` (`tests/test_platform_recovery.py`).
> 3. **Tenant of inference benchmarks.** `_visible` in `inference_registry.py`; the four benchmark routes in `console_api.py`; `outbox_page` in `console_queries.py`. Can tenant B learn anything about a benchmark of tenant A's job, also by status code or comparison? Do administrators and the shared Kaggle evidence still work? Test: `test_inference_benchmarks_belong_to_the_tenant_of_their_training_job` (`tests/test_access_review.py`; it skips without the private Kaggle archive).
>
> For each: **closed** or **open**, with the deciding file and line, what you ran and what you only read. Report anything else only if these changes themselves brought it in and it would block the release. End with **release** or **hold** for the private CPU scope.

### Validated by the author, as a claim to check

| What | Result | Limit |
|---|---|---|
| New tests on the old code | All failed for the defect they describe; of the restore cases, those for a complete backup and a missing checkpoint passed, as they should | – |
| Full regression | 1,117 passed, 0 failed, 4 skipped, one run | Before that run only an unused import was removed; since then drill scripts and documents changed, no application code |
| Browser, frontend | 97 of 97, 20 of 20 | – |
| Fresh local cluster, upgraded from `16d9b42` | 11 of 11 drills, 73 of 73 checks, one uninterrupted pass. The pass before had 10 passes and one failure through a mistake in the drill `upgrade` | One Mac, CPU, ARM64, one sample. Places were held by uploads, not by slow downloads. No drill for the tenant rule |
| The three existing backups of development | Restored and compared, 127 of 127 files each; unchanged | Two are unsigned and need `--accept-unproven` |

## Targeted review of the corrections after the first report (2026-12-30, done)

**State: done; answered with "hold", see above. Kept as history.** Codex reviewed `16d9b42`. Its report is `.local/codex-review.md`. The author compared it finding by finding and then repaired the three gaps found by that: `SECURITY_REVIEW.md`, "Disposition of every finding". Result, in the author's judgement: 8 closed, 5 partly closed, 2 accepted, 1 not addressed.

**Repaired on 2026-12-31, not yet run in a cluster. Look here first:**

1. **B3:** `backup.sh` signs only a backup that holds every file the database names; `platform_recovery.py` checks the same.
2. **A1:** `checkpoints.publish` refuses a last LoRA checkpoint without its result; agent and server exchange a protocol number, and an outdated agent gets no new job.
3. **E2:** a transfer keeps its place until its last byte; class `Download` and `outside()` in `worker_api.py`.

**Before the start (owner):** commit everything, so that `git status` is empty; write the hash into the request. `eb3b707` holds most of the repairs, but not the last ones.

**What to compare:** `git diff 16d9b42 COMMIT`. The first corrections are in `e9b0256`; `58a1be3` added mainly drills and documents; the repair of the three gaps comes after it.

**Validated by the author, as a claim to check** (`TESTING.md`):

| What | Result | Limit |
|---|---|---|
| Local Kubernetes 1.36.4, fresh cluster, **before the three repairs** | 19 of 19 drills, 86 checks, one uninterrupted pass; the pass before had 18 of 19 through a mistake in a drill | One Mac, CPU, ARM64, one sample per fault |
| Backup alerts | All three fired, ended and were delivered | *Missing* from a copy of the rule with 15 s, *Stale* from an invented record |
| Substituted backups, killed restore | Refused; stayed closed and repeatable | The key lies on the same Mac as the backups |
| Regression, with the three repairs | 1,095 passed, 0 failed, 4 skipped, one run | Two runs before it had failures, each explained (`TESTING.md`). **One older failure is still without a known cause:** `test_managed_lora_recovers_from_one_agent_on_another...` on 2026-12-30; it has not come back |
| All three backups of development | Really restored and compared | Two are unsigned, from before the signatures |

**Remaining limits:** the corrected code never ran on AWS, x86-64 or two machines. No managed job on a GPU. Administrators of worker machines are trusted. Known vulnerabilities remain; rebuilt images, Prometheus and Grafana were not scanned.

### Request for Codex

Start a new read-only session. Replace `COMMIT`.

> This is the final targeted review of the corrections made after your review of `16d9b42`. The present commit is `COMMIT`; first confirm it with `git rev-parse HEAD` and an empty `git status`, and stop if they differ. Read `AGENTS.md` for the safety rules, then your own report in `.local/codex-review.md`.
>
> Work read-only: no file changes, no commit, no network, no cloud, no GPU, never the environment `development`. For this review do not read or update `docs/PROJECT_HANDOFF.md`. Do not trust the documents.
>
> **Part 1, your findings.** From the code alone, mark each of these closed, partly closed, open, or accepted by the owner, with the deciding file and line. **Write this down before you open `docs/SECURITY_REVIEW.md`.** Then compare with its section "Disposition of every finding" and name each difference.
>
> | ID | Finding | Decide above all |
> |---|---|---|
> | A1 | Last checkpoint and result | `publish_llm_completion` in `managed_results.py`; `worker_api.py`, `remote_dispatch.py`, `worker_agent.py`. `_refuse_last` in `checkpoints.py`. Can either become valid alone, by any caller? Old agent with new server, and the reverse (protocol number in `worker_client.py`)? Does a missing `parent_id` of an old agent weaken anything? Cancellation or expiry just before the commit? |
> | B1, B2 | Substituted backup; interrupted restore | `restore.sh`, `platform_recovery.py`, `kubernetes_local.py`. Can a changed backup be accepted, or an incomplete restore be opened? What does `unproven` allow? Is `mlflow_fits` safe? |
> | B3 | Freshness and retention | `backup.sh`, `exporter.py`, `rules.yml`. Can a backup that cannot be restored count as good or remove a good one? Is a file overlooked that the database names, or one published between dump and archive? Can a stopped job stay silent? |
> | C1 | MLflow | `mlflow_guard.py`, `mlflow.yaml`, `deploy/aws/`. Can login or allowed calls be passed by, for example by another spelling of a path? |
> | D1 | Agents separated | `worker-rules.yaml`, `accounts.yaml`, `agent.yaml`. Can an agent touch the pod or volume of another, also by an update? Do missing rules for node and command matter? |
> | D2 | Image | `kubernetes_runtime.py`, `worker-rules.yaml`. What can the wrong image do before it is ended? |
> | D3 | Modes inside volumes | `pki.py` and the charts |
> | D4 | Lease during the start | `starting()`, `start()`, `remove()` in `kubernetes_runtime.py`. Can capacity be released without proof or be held for ever? |
> | D5, D6 | Migration; AWS handover | `control-plane.yaml`; `deploy/aws/kubernetes.sh` |
> | E1 | False reports of a worker | Trusted by decision 0044: do not report that itself. Report what an ordinary user or a stolen certificate could reach through it |
> | E2 | Transfers | `Transfers` in `worker_checkpoint_transfer.py`, `worker_api.py`, `remote_server.py`. `Download`, `outside`. Can one worker still stop the others or fill the disk, by upload, download or slow reading? Is a place ever given back too early, or never? |
> | E3, E4 | Lock order; repetition | `changing` in `console_api.py`; `_repeated` in `local_execution.py`. Can a repetition act twice or bring back authority? |
> | E5 | MLflow delivery | Is any document stronger than "at least once, or `dead`"? |
>
> **Part 2, two comparisons.**
> 1. You proposed a migration for A1; the author used `SET CONSTRAINTS ... IMMEDIATE` and no migration. For migrations 0004, 0005, 0007 and 0008: is each rule still enforced, only enforced earlier, or lost? Which of the two is safer?
> 2. In `docs/DEPENDENCY_REQUEST.md`: which entry in the column "Reachable" is wrong, or stronger than the code shows?
>
> **Part 3, new faults.** Only those that the difference `16d9b42..COMMIT` brought in.
>
> **Report** for each finding: ID or "new", place, how to repeat it, what goes wrong, severity, whether it blocks a private CPU release with trusted worker administrators, a proposed test. Separate proved from suspected. End with one word, **release** or **hold**, the findings that decide it, and what you did not look at.

Tests without a database: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_kubernetes.py tests/test_repository_hygiene.py`. Those of the backup scripts need Docker with the local image `postgres:17` and skip without it.

## First request for Codex (done)

Commit first, so that the review names one exact state; let Codex write down the result of `git rev-parse HEAD`. Start a **new** Codex session in read-only mode, without the handoff of earlier sessions as an argument for anything.

> Review this repository as an independent reviewer. You did not write the code; do not trust its documents. Read `AGENTS.md` for the safety rules and `docs/REVIEW_PACKAGE.md` for the scope. Do not read `docs/SECURITY_REVIEW.md` and `docs/PROJECT_HANDOFF.md` until your own findings are written down. For this review that replaces the handoff rules of `AGENTS.md`: do not read the handoff at the start and do not update it; the owner enters the result.
>
> Work read-only: change no file, make no commit, use no network, no cloud account and no GPU, and never touch the environment `development`. You may run the tests listed below.
>
> 1. For each claim in the table "Where to look", try to disprove it from the code. Name the file and line that decides it.
> 2. Work through the five topics A to E, each under its own heading, and answer every "To find out". Then answer the eight questions of the package.
>    - **Topic A:** say whether a safe alternative exists. It must not weaken a database or checkpoint rule, nor change files that `scripts/package_cuda_fixture_check.py` or the evidence documents name by hash. If one exists: describe it, name the files, the failure at each step, and the tests. If none exists: prove which rule stands in the way. **Do not implement it.**
>    - **Topic C:** for every critical and high entry: reachable, reachable only after another break-in, or not reachable, with the file and line that decides it. Say "not determined" where you cannot tell.
> 3. Look for races between scheduler, worker server, supervisor and console, above all around leases, fencing tokens and the release of capacity.
> 4. Compare README, the landing page (`frontend/app/page.tsx`) and `backend/tensorramp/evidence_catalogue.json` with the evidence documents: is anything claimed that was only simulated or run by hand?
> 5. Check the Helm charts and `deploy/aws/` for rights, open ports and secrets.
> 6. Look closely at the newest changes: row locks in `leases.py`, `resources.py`, `remote_dispatch.py`, `worker_dispatch.py`; the waiting time in `kubernetes_runtime.py` (`ROOM_SECONDS`); `fsGroupChangePolicy`, `backup.sh`, `restore.sh` and the MLflow guard in the charts; the raised versions in the lock files; `scripts/kubernetes_local.py` and `deploy/aws/kubernetes.sh`.
>
> Report every finding with: place, how to repeat it, what goes wrong, severity (critical, high, medium, low), a proposed test. Separate what you proved from what you suspect. End with what you did not look at. An empty list needs an explanation of what you tried.

Tests that need no database: `.venv/bin/python -m pytest -q tests/test_kubernetes.py tests/test_repository_hygiene.py tests/test_aws_experiment.py`. All others need the variables of `LOCAL_DEVELOPMENT.md`.

**Afterwards:** findings go into a new section of `SECURITY_REVIEW.md` with their source; each is confirmed by a failing test before it is corrected. **Codex is a program: such a review is independent of the author, but it is not a professional security audit and is never called one.**

Codex finished the first review on 2026-12-29 and the follow-up review on 2026-12-30 (local time). The verification of its three blockers closed one of them; the final verification closed the other two on 2026-12-31.

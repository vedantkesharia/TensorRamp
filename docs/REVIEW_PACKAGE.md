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

## Final targeted review: only the corrections (2026-12-30)

**State: prepared, not started. This is the next step.** Codex reviewed `16d9b42`. Its report is `.local/codex-review.md`. The author compared it finding by finding and then repaired the three gaps found by that: `SECURITY_REVIEW.md`, "Disposition of every finding". Result, in the author's judgement: 8 closed, 5 partly closed, 2 accepted, 1 not addressed.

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

Codex finished the first review on 2026-12-29 (local time). The final targeted review is prepared, not started.

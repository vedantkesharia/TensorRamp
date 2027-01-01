# Internal security review

Date: 2026-12-28 UTC. Scope: the code of this repository, on one Mac, with real processes, PostgreSQL and containers.

**This is not an independent audit.** The same agent that wrote much of the code did the review. It finds mistakes; it does not replace an outside professional who has no stake in the result.

## Findings

All were found by trying, not by reading alone. "Fixed" means that a test now fails if the fault returns.

| # | Severity | Finding | Evidence | State |
|---|---|---|---|---|
| 1 | **High** | Anybody who reached the enrollment port could keep new workers out with 64 silent or half-finished connections, without a login. The places were never freed, because closing waited for the other side | Enrollment answered 503 for as long as the connections stayed | **Fixed**: 10 s for the head and for the body, then a hard end. `test_silent_connections_cannot_keep_a_new_worker_out` |
| 2 | **Medium** | The frontend read request bodies without a stated length into memory, before any login | 60 MB sent, memory rose from 23 to 117 MB | **Fixed**: 32 KiB, also without a length. `test_a_body_without_a_length_is_refused_before_it_is_read` |
| 3 | **Medium** | The console had no encryption, so a password or session could be read on any network | By design until now: loopback only | **Fixed**: HTTPS mode, see `CONSOLE_SECURITY.md`. Off by default, because the default is this machine only |
| 4 | **Medium** | There was no tested way to get a lost platform back | Only a dump of the database existed | **Fixed**: `BACKUP_AND_RECOVERY.md` |
| 5 | **Low** | The MLflow client followed redirects and used proxy settings of the environment, so a false server could send it elsewhere | Read in the code | **Fixed**. `test_the_mlflow_client_follows_neither_a_redirect_nor_a_proxy` |
| 6 | **Low** | A null byte in a text field gave "database unavailable" instead of "invalid", which looks like an outage | 503 instead of 422 | **Fixed**. `test_no_input_reaches_sql_or_breaks_a_route` |
| 7 | **Low** | Node.js accepts a request with two `Host` headers and uses the first | Sent through the HTTPS edge | **Fixed**: refused with 400 |

| 8 | **Medium** | MLflow answered requests made under any host name. A website could point its own name at 127.0.0.1 and read or delete runs through the browser of someone who had the page open | Reading under a foreign name gave 200 | **Fixed**: only this machine's names and origins. `test_mlflow_answers_only_requests_for_this_machine` with the real server. The MLflow in the charts got the same guard on 2026-12-30; there the network rules keep others away |
| 9 | **Low** | Approving a worker's capacity could end in a deadlock with that worker's own request. PostgreSQL broke it off; nothing was half done | Seen twice in the PostgreSQL log | **Fixed**: one order of locks. `test_approving_capacity_waits_in_the_same_order_as_a_request` |

Numbers 8 and 9 were found on the second day of the review (2026-12-28, evening), when the tests of findings 1 to 7 were read again and run again: all pass.

No way was found to reach another tenant's data, to act as another worker, or to run code from outside.

## What was attacked

| Area | Attempt | Result |
|---|---|---|
| **Other tenants** | More than 300 combinations of route and filter, as a member of another tenant. All changing routes with foreign identifiers. Page marks of another account | Nothing foreign shown or changed. The same search finds the data as administrator, so it can detect a leak |
| **Going around the frontend** | Every route called directly at the API | Same checks there. The old job API is closed |
| **Worker impersonation** | One factor alone, forged headers, certificates of the console authority, an invitation used twice or by two machines | Refused. Identity comes from the TLS connection |
| **Replay** | Old certificate or credential after rotation; an open connection after revocation | Refused at the next request; PostgreSQL is asked every time |
| **Old fencing tokens, double execution** | Every operation with a wrong worker, epoch, attempt or token; a result sent twice; authority that ends before the commit | Refused in the database. One result |
| **Quotas and budget** | Two admissions at once, a lowered quota, demands outside the format | Admission locks and counts in one transaction |
| **Release without proof** | A lost worker, a silent agent, a cancelled job | Capacity stays held until the container is proven gone |
| **Archives and paths** | Links, `..`, absolute names, extra or missing files, in checkpoints, result archives and backups | Refused before anything is written |
| **Malicious checkpoint** | A pickle that would run code | Refused without running it. No unrestricted loading exists in the source; a test searches for it |
| **Injection** | SQL and control characters in every input; a search for `shell=True` and assembled commands | No effect. Statements have parameters, programs get lists |
| **Server-side requests** | Addresses taken from requests | None are. The console contacts only fixed local services |
| **Browser** | Other origin, missing token, planted cookie, script injection | Refused; `__Host-` cookie, one-time script marks |
| **Finding out names** | Timing of known and unknown names | No usable difference |
| **Database accounts** | Statements outside the plan of each role | Refused by PostgreSQL |
| **Secrets** | Search in answers, logs, metrics, all files Git could take, and the whole history | None. See *Repository* |

Tests: `test_access_review.py`, `test_console_https.py`, `test_console_security.py`, `test_remote_security.py`, `test_database_roles.py`, `test_platform_recovery.py`.

## Accepted risks

| Risk | Why it stays |
|---|---|
| Whoever can read this user's files has every password and key | A second user account or a secret store belongs to the machine's administration |
| The database owner can switch off the guard of the audit table; a taken-over `console_changes` role can add false audit rows, not change old ones | Proof against the owner needs a copy outside this machine |
| Database roles do not separate tenants. A fault in the API's choice of view would not be stopped by PostgreSQL | Decision 0039 |
| A taken-over scheduler role can report too much capacity | Decision 0039 |
| Uploads of a worker are limited per file, but no disk quota exists per worker | An enrolled worker is trusted this far. The disk must be watched |
| Someone who knows a login name can block it for up to 15 minutes at a time | The price of slowing down guesses; `reset-password` lifts it |
| Containers share the kernel of the host | Only approved images run. Not a barrier against hostile code of strangers |
| Prometheus also answers under foreign host names | It holds numbers and job identifiers, no secrets. This version has no setting for it. On AWS its administration interface is on, without a browser on that machine |
| Backups inside a cluster are not encrypted and lie in the same cluster | They help against a damaged database, not against a lost cluster. Copy them out and encrypt them |
| E-mails about alerts name the rule and the time, and pass through a foreign server | No tenant names, addresses or values of jobs are in them |
| `GET /metrics` of the console answers without login | Numbers only, loopback only, not passed on by the frontend |
| A backup is trusted when it is restored | Keep the printed manifest hash elsewhere and give it to `--manifest` |

## New parts, examined on 2026-12-28

| Part | Checked |
|---|---|
| E-mail | Encryption with certificate check, or loopback only. Line breaks in addresses refused. The password is in a private file and in no log. A waiting list that cannot grow beyond 500 |
| Workers of another processor type | The agent's own report decides, once; afterwards a change is refused as before |
| CPU training image | Every package has a hash; no network at run time; the same labels, user and command as before are demanded |
| Installation script | Downloads only over HTTPS, checked by digest or hash. No `sudo`, nothing outside the folder and Docker |
| Uploads of workers | Size per file and per request is limited; space on the disk is not (accepted, above) |

## Packages

Fixed versions: Python by hash (eight lock files), Node.js by `package-lock.json`, installed without install scripts, images by digest. The development environment on macOS has fixed direct versions, but not every version below them.

**Scanned for published vulnerabilities on 2026-12-30 UTC,** next section. It is a snapshot: repeat it before every release.

Python 3.9 on this Mac no longer gets security updates and has no TLS 1.3. The Linux installation uses 3.12.

## Scan for published vulnerabilities (2026-12-30 UTC)

**Our own scan, not an audit.** Tools, versions, hashes and limits: `SCAN_PLAN.md`. Trivy's Sigstore signature was checked against its release workflow before the first start. Gitleaks and Trivy saw our files only without network. Reports: `.local/scan/reports`, ignored by Git.

| Tool | Object | Result |
|---|---|---|
| `npm audit` | 223 packages of the frontend | **0** |
| Gitleaks | All files Git could take, and the whole history | 8 hits, **all false**: public file hashes and revisions of the Qwen model and dataset, and the words "token accounting" |
| Trivy | Both charts, all Dockerfiles | **0 critical, 0 high.** 4 medium, wanted: the agent may create Pods in its own namespace; official images of Prometheus and Grafana, by digest |
| `pip-audit` | Eight lock files, and the notebook's vLLM list | Many, sorted below. `exporter`: 0 |
| Trivy | Six images | Debian packages: high ones in every image, **for none does Debian offer a fix yet**. *Corrected later the same day:* two are critical, see below. Python: as `pip-audit` |

**Repaired**

| Finding | Reachable? | Repair |
|---|---|---|
| Starlette: a `Range` header costs much computing time (CVE-2025-62727, high) | **Yes, by an enrolled worker** that downloads a checkpoint | FastAPI 0.120.4, Starlette 0.49.3 |
| MLflow: code execution through the path of a model (CVE-2025-11201, high) | Only for a program on the same machine or in the same Pod | MLflow 2.22.5, the last of its line; same database layout |
| **Our own gap, found by reading the MLflow findings:** MLflow in the chart lacked the check of the host name (finding 8), so during a `port-forward` a website could have reached it | **Yes,** during that time | The chart passes the same guard. A foreign name gets 403, tried in the image |
| Faults in npm's own packages inside the frontend image (1 critical) | No, npm never runs there | npm, npx, corepack and yarn removed from the image |

**Left, with the reason**

| Finding | Why it is not repaired now |
|---|---|
| anyio, false TLS partner for names with special letters (CVE-2026-63374, **critical**) | **Not reachable:** we use anyio only below the web server and open no connection with it. The repaired version needs Python 3.10; this Mac has 3.9 |
| Starlette: limits of form data, `request.url`, Windows paths (up to high) | **Not reachable:** no route reads a form or `request.url`, no `StaticFiles`, no Windows. Same Python limit |
| MLflow 2.22: reading and writing files, webhooks, missing rights (up to critical) | Repaired only in MLflow 3. **Reachable for programs on the same machine or in the same Pod,** not from the network or a website: loopback only, host check, no artifact service. It has no login. The step to version 3 changes its database and belongs in its own milestone |
| PyTorch 2.8: a prepared checkpoint can run code in spite of `weights_only` (CVE-2026-24747, high) | **Remaining risk.** Only a worker that was already taken over could supply such a file, for its own job; it would run in the closed container of that job, without network or secrets. The control plane never opens the file. Repaired in 2.10, which changes the approved training image |
| Transformers, aiohttp, urllib3, fsspec, pyarrow, datasets in the training image (up to high) | **Not reachable:** no network, no server, `trust_remote_code=False`, own generated model or pinned files with a hash |
| `gosu` in the PostgreSQL image (Go library, 1 critical) | **Not reachable:** it only changes the user at the start. No newer image was fetched |
| *Added later the same day, missing here at first:* Pillow 11.3 in the MLflow image (5 critical) | The server did not load it when imported, and we store no images. The step to MLflow 3 is the time to renew it |
| *Added:* `libxml2` in the PostgreSQL image, `zlib1g` in the frontend base image (1 critical each) | No fix from Debian. We use no XML in SQL; the zlib fault concerns writing ZIP files with minizip. **The high Debian findings were not examined one by one** |
| *Added:* images of Prometheus and Grafana, k3s, the x86-64 images, and the frontend image after npm was removed | **Not scanned** |
| Lock file of the CUDA image, package list of the vLLM notebook | **Not changed:** evidence names them by hash. The CUDA image was never built; the notebook ran on Kaggle only. **Before a GPU session the CUDA list must be renewed** |

**Largest remaining step:** Python 3.10 or newer on the development Mac. Until then the control plane cannot take the current Starlette and anyio.

## Found after the review (2026-12-29 and 2026-12-30)

| Finding | Consequence | Fixed |
|---|---|---|
| The event "admitted" of a GPU job passed the full identifier of the device to the console | People who may see the job could read the identity of the card; the interface promises a shortened label. No real GPU was ever connected | The API now shortens it everywhere; `test_events_name_a_gpu_only_by_its_label` |
| Files of a job stayed on a worker for ever when its agent had been killed | Training data and checkpoints left behind, disk slowly full | The next agent removes them once every old container is proven gone |
| A lease renewal, or a worker's report, and a new assignment to the same worker could wait for each other in PostgreSQL. Found by the browser suite | PostgreSQL broke off one of them; a healthy job lost its attempt | Locks on the worker row no longer block the foreign key of an assignment (`key_share`); `test_dispatching_to_a_busy_worker_cannot_deadlock` failed before |
| On volumes that support group rights, Kubernetes opened private folders to the group at each start. Found with k3s in AWS | The worker agent refused its key folder and did not start again; PostgreSQL's data folder had the same setting | `fsGroupChangePolicy: OnRootMismatch` in both charts; `test_a_restart_leaves_private_folders_private` |
| In k3s mode the installation script did not give the admission policy the name of the x86-64 training image | Every training pod refused: safe, but nothing could run | `scripts/kubernetes_local.py` passes the name |
| Directly after a pod ended, Kubernetes could still count its CPU and answer "no room" to the next one. Found in AWS on two CPUs | The agent gave up at once; the job lost an attempt without having run | The agent waits up to 10 s; `test_room_that_is_still_being_freed_does_not_cost_an_attempt` |
| k3s refuses the connections of a new pod until its network rules know it, a fraction of a second. Found in AWS | **Every try of a backup failed,** because it connected at once. The nightly backup would have failed too | `backup.sh` and `restore.sh` wait up to a minute; `test_backup_and_restore_wait_until_the_network_rules_know_their_pod` |
| **Closed on 2026-12-30, see the next section:** no alert reports a failed nightly backup in Kubernetes | The fault above would have stayed unnoticed until somebody looked | Not built. Until then: `kubectl -n tensorramp-control get jobs` |
| **Closed on 2026-12-30, see the next section:** a LoRA job that loses its container after its last checkpoint and before its result cannot finish | Every further attempt resumes at the last step, is refused by `llm_runner.py` and fails, until the job counts as failed. The checkpoints stay intact; no false result | Not repaired: `llm_runner.py` and `llm_artifacts.py` are named by hash in the Kaggle evidence and are part of the approved training image. **Kept as a known limit of this release by the owner** (decision 0043); the independent review looks for a safe alternative |

## Corrections after the Codex review (2026-12-30 UTC)

Codex, a program, reviewed the code. **Its report did not reach the author while these corrections were made;** the work followed the owner's list made from it. The report arrived later on 2026-12-30: see "Disposition of every finding" below, which also names what is still open. Each fault below was first confirmed in the code. "Failed before" means that a test showed it on the old code.

| Kind | Finding | Correction | Evidence |
|---|---|---|---|
| Fault | LoRA job stuck after its last checkpoint | Last checkpoint and result in one transaction | Failed before |
| Fault | A slow disk during a transfer stopped the heartbeats of all workers (1.8 s measured) | Transfers in their own threads | Failed before |
| Fault | A worker could fill the disk, and crashed transfers left files | Limits per worker and in total, 503 with a retry; leftovers removed | Tests |
| Fault | Two administrators who change each other at the same moment: deadlock | One order of locks | Failed before |
| Fault | One deadlock or lost connection ended a healthy attempt | At most two repetitions, for these errors only; lease and token are checked again | Tests |
| Fault | Migration in the chart repeated every error for ever | Waits only for the database, for a limited time | Test |
| Security | Whoever could write to the backup folder could substitute a backup together with its hashes | Signature with a key kept elsewhere | Failed before |
| Security | An interrupted restore could be opened as if complete | Visible only when complete; sessions and workers revoked in the same transaction | Killed at several points |
| Security | Retention counted bad backups and could remove the last good one | Only proven ones count | Failed before |
| Fault | No alert for a failed, old or missing backup | Three alerts | Live in a local cluster, with the constructions named in `TESTING.md` |
| Security | In Kubernetes every agent could remove, change or imitate the pods of others and use their volumes | One account per agent, rules on volume, label and owner | Refused by a real API server (local cluster) |
| Security | The training image was known by name only until it ran | Compared before a pod is made | Local cluster |
| Security | An agent whose lease had ended while the pod started still passed on the job | Checked before the start, during it and before any data | Local cluster |
| Security | MLflow had no login | Password from a private file | Real MLflow server |
| **Security, critical** | MLflow read and wrote any file of its user, for whoever could reach it, in spite of `--no-serve-artifacts`. **Our earlier statement "no artifact service" was wrong** | Only needed calls pass the guard | Failed before |
| Fault, found in the cluster | Capacity held for good when a pod was given up in its first moments | The agent lets the container start without a job and then ends it; the proof rule is unchanged | Failed before |

**Trust that remains, accepted by the owner on 2026-12-30:** the administrator of a worker machine (decision 0044). Untrusted users and enrolled workers on trusted machines are inside the guarantees; a hostile or taken-over worker machine is not. Mutual TLS proves who speaks, not that it is true.

**Remaining vulnerabilities:** unchanged, see the tables above and `REVIEW_PACKAGE.md`, topic C. No package was changed and nothing was scanned again. Each one sorted by reachability, and the proposal: `DEPENDENCY_REQUEST.md`. The rows about MLflow above say "no login": since this correction it has one.

### Final approval by Codex (2026-12-31)

**Codex approved commit `7ed96773a8b055bef4fa2e311e59806ff57a8bca` for the agreed private, operator-controlled CPU release. The last two blockers, B3 and the tenant rule, are closed by its judgement.** The owner passed this on; the text of this last report is not in the repository or in `.local`.

- **What it is:** a review by a program that did not write the code. **Not a professional security audit.**
- **What it covers:** managed CPU execution, one organization, a private network, trusted administrators of the worker machines.
- **What it does not cover:** the internet, managed GPU execution (never run), the AWS scripts, code changed after that commit.
- **The accepted limits stay:** D2, D3, D6, E1, E5, the undetermined advisories (R4), and the list "Left on purpose" below.

### Verification by Codex and its two last blockers (2026-12-31)

*State before the approval above.*

Codex checked the three repairs below. **E2 is closed, by its own judgement.** B3 and the tenant rule were each repaired only in part:

| Blocker | What was left | Now |
|---|---|---|
| **B3** | Both comparison tables record `bundle_sha256`, but backup and restore, in the cluster and outside it, only looked whether these ZIP archives are there. A changed one passed | All four ways compare the archive with its recorded hash, as every other named file. No file is accepted without a recorded hash any more, also not with `unproven`. A cluster backup of 2026-12-31 that lists such archives without a hash can be restored if they are right, but does not count for `KEEP` |
| **Tenant** | The routes of a benchmark were limited, but sums were not: numbers of benchmarks and cells (`/v1/system`), states and longest wait of deliveries (`/v1/tracking`, `/v1/overview`) included the work of others | These sums, and the list of deliveries, use one rule: an inference record belongs to whoever sees its training result. The setup page uses the same sum and is for administrators only |

Each repair began with tests that failed on the old code, backup and restore separately. Results: `TESTING.md`. **Closed in the author's judgement; since confirmed by Codex, see above.**

**Not changed:** the alerts of the local Prometheus are shown to every signed-in account (`/v1/services`). They speak of the whole platform and name no tenant, job or benchmark, but `TensorRampOutboxOld` says that some delivery is late, whosever it is.

### Follow-up review by Codex and its three blockers (2026-12-31)

*State before the verification above.*

Codex reviewed `1f76222` (`.local/codex-followup-review.md`) and said **hold**. Its judgement replaces the author's in the older table below:

| Codex's judgement | Findings |
|---|---|
| Closed | A1, B1, B2, C1 (platform started by `local_platform.py` or the chart), D1 (agreed scope), D4, D5, E3, E4 |
| **Blocked the release** | E2, B3, and a new one: inference benchmarks ignore the tenant |
| Limitation that does not block, **accepted by the owner** for the private CPU scope | D2, D3, D6, E1, E5 |

**The three blockers are repaired, each with a test that failed on the old code, and passed the full regression. E2 and B3 were also shown in a local cluster; the tenant rule in PostgreSQL and API tests only. Closed in the author's judgement; Codex has to confirm it** (`REVIEW_PACKAGE.md`).

| Blocker | Was | Now |
|---|---|---|
| E2 | A download read and hashed its files before it had a place, and under the locks that renewals need | Only the database record is read under locks. Then a place, or 503. Then the hashing, without lock or transaction. Then lease and token are asked again, before the first byte |
| B3 | An older signed backup without a registered file that is no checkpoint could be restored | Every restore, of old and new backups, compares every file that the database names, inside the one transaction. A missing, changed or foreign path stops it and the services stay stopped. Complete older backups can still be restored. The restore outside Kubernetes does the same |
| Tenant | List, detail, cells and comparison showed the benchmark of another tenant's job | All four follow the training job. Evidence that belongs to no tenant stays visible to all. The list of MLflow deliveries showed the ID of such a benchmark and is corrected too |

**Left on purpose, and what may be claimed:**

- **Administrators of worker machines are trusted.** Results are fenced and checked for form, not attested by anybody else (E1).
- **An image that differs from the approved one never gets workload data.** That is not a promise that no wrong image can ever start: a name moved at the wrong moment starts it, and it is then ended (D2).
- **Deliveries to MLflow are repeated,** not exactly once; an event can end as `dead` and wait for a person (E5).
- **Known vulnerabilities: not determined** for the remaining grouped advisories, and the final images were not scanned at their digests. Nobody may say that every serious one is resolved (R4).
- Modes deep inside a volume that somebody changed by hand are not repaired (D3). The AWS scripts hand over images by plain HTTP, and their MLflow has no login: repair both before they are used again (C1, D6).
- **An upload** still hashes its files under the locks of its own job, after it has a place. Rows of other workers are not locked. Codex did not name this.
- Stop the old control plane before the new one starts. A job without a retry left should end before the update (A1).

### Disposition of every finding, before the follow-up review (2026-12-30, 22:00 UTC; corrected 2026-12-31 after the repair of three gaps)

**Made from Codex's original report** (`.local/codex-review.md`, commit `16d9b42`), against the present code. It replaces the provisional table below, which was too favourable: it called retention, transfers and the last checkpoint "fixed and verified". Three gaps were left there, each shown by a probe (`.local/codex-probes`). **They are repaired since 2026-12-31,** each with a test that failed before; the rows say what is still left. The repairs ran in local tests only, **not yet in a cluster**.

**16 rated findings: 8 closed, 5 partly closed, 2 accepted by the owner, 1 not addressed.** Codex blocked the release with 8 of them (all "High"): 4 closed (A1, B1, B2, E2), 3 partly closed (B3, C1, D1), 1 accepted (E1). "Closed" is the author's judgement until the final review.

| ID | Codex's finding | Severity | Now | What is left |
|---|---|---|---|---|
| A1 | Job stuck after its last checkpoint | High | **Closed** 2026-12-31 | The control plane refuses a last checkpoint without its result, whoever sends it. Old and new agents and servers meet safely in any order (decision 0044), tested with the real old code of `16d9b42`. A cancellation just before the commit is tested in both orders. **Left:** the database itself has no such rule, so an old control plane that still runs beside the new one could write such a checkpoint. A job stuck from before would stay stuck; development has none |
| B1 | A substituted backup is restored | High | Closed | `--accept-unproven` skips the proof on purpose |
| B2 | A failed restore opens the platform with old authority | High | Closed | Other way than proposed: one transaction instead of a separate target |
| B3 | Backups stop, or push out good ones, unnoticed | High | **Partly closed** | Since 2026-12-31 a backup is signed only when every file that the database names was read back from it with its recorded hash; only such backups that can still be read count for retention; incomplete ones are recorded as failures and remove nothing. **Left, conditional:** no restore-tested copy is pinned, and a full volume and a suspended job were never drilled (the alert for an old backup should show both) |
| C1 | MLflow without login | High | **Partly closed** | Login, and a list of allowed calls. **Left, conditional:** publisher and people share one password that may read and write. MLflow started by hand or by `deploy/aws` has no login: do not repeat the AWS session before that is repaired. Neither concerns the platform started by `local_platform.py` or the chart |
| D1 | One agent can use volumes and pods of another | High | **Partly closed** | Own account, volume, label and pods: refused by a real API server. **Left, conditional:** the rules do not fix node or command of a pod. A taken-over agent could start the approved image with another command, on another node, but with its own volume, without network and rights. That is what training code may do anyway; the exact node is not checked by anything |
| E1 | A taken-over worker reports a false end or result | High | **Accepted** (decision 0044) | Codex's smaller proposals are not built either: results are not marked as reported by a worker, and no test shows what a false report does |
| E2 | Transfers stop other workers or fill the disk | High | **Closed** 2026-12-31 | A transfer keeps its place from its first step to the last byte, the end of the connection, or the end of its thread after a cancellation. A reader that takes nothing for 30 s is cut off. Tested with slow readers, broken connections, cancellations and errors, while another worker renews. **Left:** a reader that takes a few bytes every 29 s keeps its own places (two at most); four such workers can use up all eight |
| D2 | The image is known by name until it runs | Medium | **Partly closed** | The name is compared before a pod is made. Pod and admission rule still use a name, not a digest. Moved in between, the wrong image starts, without data |
| D3 | A wrong mode deep inside a volume stays unnoticed | Medium | **Partly closed** | Keys and identity are checked when they are read (older code). No check inside the database folder, no test with a correct root |
| D4 | Waiting for room outlasts the lease | Medium | Closed | – |
| D5 | Migration repeats every error for ever | Medium | Closed | – |
| D6 | AWS: images handed over by plain HTTP, port 9444 | Medium | **Not addressed** | Matters only if that session is repeated. Repair or accept it before |
| E3 | Deadlock of two administrators | Medium | Closed | – |
| E4 | One database fault ends a healthy attempt | Medium | Closed | The test uses an invented error, not a real lost connection up to the end of a lease |
| E5 | MLflow delivery is not exactly once | Medium | **Accepted** (decision 0044) | An event can also end as `dead`: then nothing arrives until a person acts |

**None of the six findings left (B3, C1, D1, D2, D3, D6) blocks a private CPU release with trusted worker administrators, in the author's judgement.** Codex decides that again. C1 and D6 must be repaired or accepted before the AWS scripts are used again; B3 before anybody relies on unattended backups in a cluster.

**Found while repairing, all corrected with a test that failed before (2026-12-31):**

| Fault | Severity | Correction |
|---|---|---|
| The backup outside Kubernetes looked only for the folder of a checkpoint, not for its files | High, same as B3 | Every named file is compared with its hash |
| A cancelled transfer gave its place back while its thread still wrote; a broken download could leave its archive behind | Medium, same as E2 | Waits for the thread; always cleaned up |
| The job page of a managed GPU job showed the full identifier of its GPU, in the result. Only for signed-in people of that tenant | Low | The console shortens it everywhere |

**Without a rating:** outside Kubernetes, backups are manual, have no alert, and are not encrypted except for the secrets; nothing helps if storage and backup are both lost. Open, and stated in `BACKUP_AND_RECOVERY.md`. Codex found no third deadlock between scheduler and workers.

**Packages (Codex's topic C): open.** Codex wrote "not determined" for several entries where `DEPENDENCY_REQUEST.md` said "No". Since 2026-12-31 that document says "not determined" too:

- anyio and urllib3 in MLflow: MLflow's own outgoing connections were not followed to the end.
- Pillow and pyarrow in MLflow: Codex did not determine them. Our file routes were closed after the review.
- libxml2: also reachable through the SQL of a foreign backup, so with `--accept-unproven`.
- PyTorch: also through a restored checkpoint, not only through a taken-over worker.
- Training packages: a prepared image, input or checkpoint is a path without any network.
- `Range` requests to the checkpoint download: ignored since 2026-12-31, with a regression test. **Still missing:** each advisory by its ID against the digests of the final images. One probe with 4,000 ranges was answered in 0.8 s; that is a single try, not such a test.

### Disposition, provisional (2026-12-30), replaced by the one above

**Codex's original report is still missing, so this follows the owner's list of six phases, not Codex's findings one by one.** Findings that are only in the report are not here, and nobody can say yet how many there are.

| Point of the owner's list | Disposition | Evidence |
|---|---|---|
| Last checkpoint and result | Fixed and verified | `test_last_checkpoint_and_result_become_valid_together`; drill `last-checkpoint` |
| Signed backups, retention | Fixed and verified | `test_platform_recovery.py`; drill `disaster` |
| Interrupted restore | Fixed and verified | The same |
| Backup alerts | Fixed and verified; two of three with a constructed cause | Drill `backup-alerts` |
| Agents separated in Kubernetes | Fixed and verified | Drills `identities`, `bounds` |
| Image compared before execution | Fixed and verified | Drill `image` |
| Lease that ends while a pod starts | Fixed and verified | Drills `startup`, `given-up` |
| Transfers that stop other workers or fill the disk | Fixed and verified | `test_worker_checkpoint_transfer.py`; drill `transfer`. The limits themselves in tests only |
| Deadlock of two administrators; repeated database faults | Fixed and verified | Tests against PostgreSQL |
| Migration that repeats for ever | Fixed and verified | Test; the good case in every installation of the cluster |
| MLflow without login, and its file routes | Fixed and verified | `test_access_review.py`; drill `outside` |
| Worker that reports falsely | **Accepted limitation** | Decision 0044 |
| MLflow delivery is at least once | **Accepted limitation** | Repeated delivery finds the same run |
| Known vulnerabilities in packages | **Unresolved**; none known to be critical and reachable | `DEPENDENCY_REQUEST.md` |
| Exporter, control plane, MLflow images on x86-64 or AWS with this code | **Fixed but awaiting runtime validation** there | Local ARM64 cluster only |

"Verified" means our own tests and one local cluster on a CPU.

## Not examined

- A real network with several machines, a real Linux host, a real GPU.
- Unpublished faults inside PostgreSQL, Docker, Node.js, Next.js, Python packages.
- Load from many addresses at once.

## Repository

No key, token or password is in the files or the history. AWS account details without access rights are in older commits; see the handoff. `test_repository_hygiene.py` checks the ignore rules and every file that Git could take.

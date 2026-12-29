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

| 8 | **Medium** | MLflow answered requests made under any host name. A website could point its own name at 127.0.0.1 and read or delete runs through the browser of someone who had the page open | Reading under a foreign name gave 200 | **Fixed**: only this machine's names and origins. `test_mlflow_answers_only_requests_for_this_machine` with the real server. The MLflow in the charts is not changed; there the network rules keep others away |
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

**No scan for published vulnerabilities was possible:** none of these tools is installed, and all need the network. **Needs approval:**

| Step | Tool | For | Download | Sends out |
|---|---|---|---|---|
| 1 | `npm audit` (already here) | `frontend/package-lock.json` | none | Names and versions of packages, to npm |
| 2 | `pip-audit` in its own folder under `.local` | The Python lock files | about 30 MB | Names and versions, to PyPI |
| 3 | `gitleaks` | Whole Git history, as a second opinion | about 10 MB | Nothing |
| 4 | `trivy` | Images, Dockerfiles, Helm charts | about 50 MB, database about 100 MB or more | Nothing |

Sizes are estimates. **Scope:** read only, this folder and the local images; no upload of source, no change of packages without a further decision. Findings are sorted into *reachable*, *not reachable*, *no fix yet*, and every serious one is fixed or explained here.

**Care with `trivy`:** in March 2026 a [malicious version 0.69.4](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23) was spread through its official channels. Use a current version, one file from the release page, with checksum and signature compared before the first start; run it without access to `.env` and `.local`. The same for `gitleaks`. Steps 1 and 2 find most of what matters and do not need either.

Python 3.9 on this Mac no longer gets security updates and has no TLS 1.3. The Linux installation uses 3.12.

## Found after the review (2026-12-29)

| Finding | Consequence | Fixed |
|---|---|---|
| The event "admitted" of a GPU job passed the full identifier of the device to the console | People who may see the job could read the identity of the card; the interface promises a shortened label. No real GPU was ever connected | The API now shortens it everywhere; `test_events_name_a_gpu_only_by_its_label` |
| Files of a job stayed on a worker for ever when its agent had been killed | Training data and checkpoints left behind, disk slowly full | The next agent removes them once every old container is proven gone |

## Not examined

- A real network with several machines, a real Linux host, a real GPU.
- Faults inside PostgreSQL, Docker, Node.js, Next.js, Python packages. No scan for published vulnerabilities was run, because it needs the network.
- Load from many addresses at once.

## Repository

No key, token or password is in the files or the history. AWS account details without access rights are in older commits; see the handoff. `test_repository_hygiene.py` checks the ignore rules and every file that Git could take.

# Package for an independent reviewer

For a person or a separate agent **who did not write this code**. Read this page first, form your own view, and only then read `SECURITY_REVIEW.md`, the internal review: its author also wrote the code.

## What it is

A control plane that runs training jobs in containers on its own and on remote machines. One organization, private network, no public address. State: `PROJECT_ACCEPTANCE.md`. Structure: `ARCHITECTURE.md`.

**To protect:** results and data of one tenant from another; the control plane from workers and training code; exclusive capacity from double use; passwords, authorities and backups.

**Assumed honest:** the machine's administrator, the database owner, whoever approves a training image. **Not assumed:** a person with an account, a worker machine after a break-in, anybody on the network, a changed checkpoint or backup.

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

## Questions we would ask

1. Tenants are separated by the choice of database view in the API, not by PostgreSQL. Is there a query that takes the wrong one?
2. Can an enrolled but hostile worker fill the disk, hold capacity for ever, or publish a false result that looks real? The first is known to be possible.
3. Can capacity be released while its container still runs?
4. Is there another local service that a website can reach through the browser? That was finding 8, and it was found late.
5. Do two operations lock rows in different orders? That was finding 9, and a second case was found on 2026-12-30 by chance. Is there a third?
6. Is anything in the documents stronger than its evidence?
7. A LoRA job that fails between its last checkpoint and its result cannot finish; this is known and open. Is there another point in the life of a job from which it cannot recover?
8. The scan of 2026-12-30 left some published vulnerabilities in place as "not reachable". Is that true for each of them in this code?

## How to work

- **Set up:** `LINUX_INSTALLATION.md` or `LOCAL_DEVELOPMENT.md`. **Try it:** `scripts/deployment_acceptance.py --keep` gives a running, separate platform to attack. Never use the environment `development`.
- **Tests:** `TESTING.md`. Tests make their own databases.
- **Not allowed without the owner:** cloud accounts, GPU sessions, sending the source elsewhere, changing evidence files or Git history.
- **Report** for each finding: place, how to repeat it, what an attacker gains, severity, a proposed test. Name what you did not look at.

## Request for Codex, ready to paste

Commit first, so that the review names one exact state. Start a **new** Codex session in read-only mode, without the handoff of earlier sessions as an argument for anything.

> Review this repository as an independent reviewer. You did not write the code; do not trust its documents. Read `AGENTS.md` for the safety rules and `docs/REVIEW_PACKAGE.md` for the scope. Do not read `docs/SECURITY_REVIEW.md` and `docs/PROJECT_HANDOFF.md` until your own findings are written down.
>
> Work read-only: change no file, make no commit, use no network, no cloud account and no GPU, and never touch the environment `development`. You may run the tests listed below.
>
> 1. For each claim in the table "Where to look", try to disprove it from the code. Name the file and line that decides it.
> 2. Answer the eight questions of the package.
> 3. Look for races between scheduler, worker server, supervisor and console, above all around leases, fencing tokens and the release of capacity.
> 4. Compare README, the landing page (`frontend/app/page.tsx`) and `backend/tensorramp/evidence_catalogue.json` with the evidence documents: is anything claimed that was only simulated or run by hand?
> 5. Check the Helm charts and `deploy/aws/` for rights, open ports and secrets.
>
> 6. Look closely at the newest changes: row locks in `leases.py`, `resources.py`, `remote_dispatch.py`, `worker_dispatch.py`; the waiting time in `kubernetes_runtime.py` (`ROOM_SECONDS`); `fsGroupChangePolicy`, `backup.sh`, `restore.sh` and the MLflow guard in the charts; the raised versions in the lock files; `scripts/kubernetes_local.py` and `deploy/aws/kubernetes.sh`.
>
> Report every finding with: place, how to repeat it, what goes wrong, severity (critical, high, medium, low), a proposed test. Separate what you proved from what you suspect. End with what you did not look at. An empty list needs an explanation of what you tried.

Tests that need no database: `.venv/bin/python -m pytest -q tests/test_kubernetes.py tests/test_repository_hygiene.py tests/test_aws_experiment.py`. All others need the variables of `LOCAL_DEVELOPMENT.md`.

**Afterwards:** findings go into a new section of `SECURITY_REVIEW.md` with their source; each is confirmed by a failing test before it is corrected. **Codex is a program: such a review is independent of the author, but it is not a professional security audit and is never called one.**

Nobody has done this review yet.

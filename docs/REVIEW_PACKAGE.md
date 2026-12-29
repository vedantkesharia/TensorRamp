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
5. Do two operations lock rows in different orders? That was finding 9.
6. Is anything in the documents stronger than its evidence?

## How to work

- **Set up:** `LINUX_INSTALLATION.md` or `LOCAL_DEVELOPMENT.md`. **Try it:** `scripts/deployment_acceptance.py --keep` gives a running, separate platform to attack. Never use the environment `development`.
- **Tests:** `TESTING.md`. Tests make their own databases.
- **Not allowed without the owner:** cloud accounts, GPU sessions, sending the source elsewhere, changing evidence files or Git history.
- **Report** for each finding: place, how to repeat it, what an attacker gains, severity, a proposed test. Name what you did not look at.

Nobody has done this review yet.

# Console security

What protects the console, what does not, and how to run it. Decisions: 0038 (login and changes), 0039 (database accounts, management).

## First start

`sh scripts/tensorramp.sh setup`, `create-administrator --username NAME`, `start`: see `LOCAL_DEVELOPMENT.md`. Then create further accounts under *Accounts and audit*. A new account gets a temporary password that is shown once and must be replaced at the first login.

| Command | Use |
|---|---|
| `tensorramp.sh reset-password --username NAME` | Locked out or forgotten. Ends all sessions of the account |
| `console_admin.sh list` | Accounts, targets, groups that could become targets |
| `console_admin.sh withdraw-target --group-id ID` | No new jobs for it; its jobs continue. Also in the console |

Passwords are never accepted as an argument. `--password-stdin` is for scripts.

## A place for jobs to run

The console cannot start workers. The person at the machine offers capacity with `tensorramp.sh worker`; an administrator then approves the target under *Tenants and targets*. A quota limits a tenant and adds no capacity.

## Database accounts

Each service has its own PostgreSQL role, named `DATABASE_PURPOSE`. The plan is `ROLES` in `backend/tensorramp/database_roles.py`; `tensorramp.sh status` compares it with the server.

| Role | Used by | May | May not |
|---|---|---|---|
| `console_read` | Pages | Read | Write anything; read password hashes, session tokens or worker secrets |
| `console_auth` | Login, accounts | Read hashes, change accounts and sessions | See jobs |
| `console_changes` | Jobs, tenants, targets, policies, revoking workers | Write the listed columns | Create accounts or sessions, read hashes, delete |
| `scheduler` | Scheduler, supervisor, worker server | Run jobs | Change accounts, quotas, targets, approved pools; delete |
| `tracking` | MLflow publisher | Update the outbox | Change jobs or results |
| `registry` | Import of outside evidence | Add evidence | Change existing evidence or managed jobs |
| `tensorramp_monitor` | Exporter | Read listed columns | Read names, paths, payloads |
| `tensorramp` | Migrations, setup | Everything, also as server superuser | Is given to no service |

Workers have no database account; they use the worker API or their broker.

**What this does not do:** it does not separate tenants. `console_read` can read all of them; the API picks the restricted views. A taken-over scheduler could report too much capacity.

## Who may do what

| | Viewer | Operator | Administrator |
|---|---|---|---|
| See jobs, workers and scheduling of own tenants | yes | yes | all tenants |
| See imported results (they belong to no tenant) | yes | yes | yes |
| Submit, cancel, submit again | no | own tenants | all tenants |
| Accounts, audit trail | no | no | yes |
| Tenants, quotas, approval of targets, scheduling policy, revoking remote workers | no | no | yes |
| Offering capacity, inviting remote workers, GPU approval | command line | command line | command line |

A job of another tenant answers "not found". Capacity used by others is visible as a sum, because it is not free.

## Protections

| Risk | Protection |
|---|---|
| Stolen database copy | Argon2id hashes; sessions and login names in the throttle table are stored as SHA-256 only |
| Guessing passwords | 5 free attempts per name, then a wait of 30 s that doubles up to 15 min; 30 logins per minute in total; attempts are counted before the password is checked |
| Finding out names | Same answer and same work for unknown, disabled and wrong |
| Stolen or planted cookie | `HttpOnly`, `SameSite=Strict`, path `/api/console`, new value at each login; `Secure` when the origin is `https` |
| Requests from other sites | Exact `Origin`, JSON only, and a token bound to the session in a header |
| Lost rights during a request | Session, role and tenants are read again and locked inside the change |
| Repeated requests | `Idempotency-Key` per account; the same key with other content is refused |
| Too much | 32 KiB per request, 60 changes per minute and account, 50 open jobs per tenant, plus the tenant's quota at admission |
| Two administrators at once | A change names the version it was based on; an outdated one is refused |
| Forgotten route | Everything needs a session unless listed; unlisted changes need an administrator |
| GPU, pretrained models | Not in the request format. Only CPU container groups can be approved or used |

**Cancelling** takes the worker's right to write at once. Capacity stays reserved until the container is proven gone.

## Other ways in

| Interface | Login | State |
|---|---|---|
| Console API, 127.0.0.1:8010 | Session | Same checks as through the frontend |
| Old job API (`tensorramp.app`) | None | Closed. Opens only with `TENSORRAMP_TRUSTED_JOB_API=1`, for tests, drills and the AWS rehearsal |
| Worker API | Client certificate and worker credential | Separate. A session is no credential there, and the reverse |
| `supervisor`, `remote_admin`, `console_admin`, `tracking_cli` | None | Trusted: whoever runs them can read `.env` |
| PostgreSQL 55439, Prometheus, Grafana, exporter, MLflow | Their own | Unchanged, loopback only |

## Limits

- Local only. There is no TLS, and both servers refuse other addresses.
- Any program running as your user can read `.env` or your browser profile.
- `GET /metrics` of the console API answers without login: counts and states only. The frontend does not pass it on.
- No second factor, no e-mail reset, no identity provider.
- The limits per minute live in memory and start again with the process. The wait per name is in the database.
- Someone who knows a name can keep it blocked for up to 15 minutes at a time. `reset-password` lifts the block.
- Audit rows cannot be changed through SQL, but an owner of the database could remove the trigger.

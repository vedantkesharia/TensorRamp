# Frontend

A public landing page and an operations console with login. Both run on this machine only. Decisions: 0037 (reading), 0038 (login and changes), 0039 (management). Security and accounts: `CONSOLE_SECURITY.md`.

```
browser ── 127.0.0.1:3100  Next.js: pages, gateway with a fixed list of routes
                 └─ 127.0.0.1:8010  tensorramp.console_api: session, role, tenant
                          ├─ reading: PostgreSQL, read-only sessions, tenant views
                          ├─ changes: existing enrollment and cancellation functions
                          └─ health of Prometheus, Grafana, MLflow
```

## Start and stop

Once, after a checkout: `cd frontend && npm ci && npm run build`. Packages go to `frontend/node_modules` only (about 540 MB). Install scripts are turned off.

Start and stop: `sh scripts/tensorramp.sh start` and `stop`, see `LOCAL_DEVELOPMENT.md`. After a change to the frontend: `stop --keep-database`, `setup --build`, `start`.

For development with live reload, stop the frontend and run `cd frontend && npm run dev`.

| Variable | Default | Purpose |
|---|---|---|
| `TENSORRAMP_CONSOLE_API` | `http://127.0.0.1:8010` | Address the frontend reads. Only plain loopback addresses work |
| `TENSORRAMP_CONSOLE_ORIGIN` | `http://127.0.0.1:3100` | Address of the frontend. Changes from any other origin are refused. Also `--origin` |
| `TENSORRAMP_CONSOLE_ENVIRONMENT` | `development` | `test-fixtures` puts a "Test data" banner on every page |
| `TENSORRAMP_CONSOLE_{READ,AUTH,CHANGES}_DATABASE_URL` | `TENSORRAMP_DATABASE_URL` | The three restricted database accounts. The checklist warns if one is not restricted |
| `TENSORRAMP_CONSOLE_PROMETHEUS_URL`, `_GRAFANA_URL`, `_MLFLOW_URL` | ports 9090, 3000, 5105 | Services to check. Loopback only |

A second instance on the test database shows how busy pages look: start the API with the test database address, `--port 8011 --environment test-fixtures --origin http://127.0.0.1:3101`, and the frontend with `TENSORRAMP_CONSOLE_API=http://127.0.0.1:8011 npx next start --hostname 127.0.0.1 --port 3101`. No example data was put into the development registry.

## Pages

| Address | Content |
|---|---|
| `/` | Landing page. Built from the recorded evidence, needs no database |
| `/console` | For administrators first a checklist of what is missing before jobs can run. Job states, queue, capacity, activity, services, recent history |
| `/console/jobs`, `/console/jobs/{id}` | Search, filters, one job with timeline, attempts, checkpoints, reservations, events. A waiting job says why, next to quota and capacity |
| `/login`, `/console/account` | Sign in, change the password, sign out everywhere |
| `/console/jobs/new` | Form in four steps: workload, training, resources, review. Operators only |
| `/console/management` | Tenants with quotas and members, approval and scheduling of targets, remote workers. Administrators only |
| `/console/administration` | Accounts and audit trail. Administrators only |
| `/console/workers` | Capacity, workers, approved GPUs, reservations, tenant quotas |
| `/console/scheduler` | Refusal reasons, preemption phases, events, dispatches, preemptions, pools |
| `/console/recovery` | Recorded drill, interrupted and resumed experiments, managed recoveries, checkpoints |
| `/console/experiments` | Two experiments side by side: loss, performance, held-out quality, configuration |
| `/console/inference` | vLLM benchmark by concurrency: base, adapter, LoRA support on and off |
| `/console/observability` | Services, alerts, dashboards, delivery to MLflow |
| `/console/system` | Registry, verified results with their limits, access rules, documents |

Filters are part of the address, so a view can be reloaded or shared.

## API

Under `/v1`. Everything needs a session except `GET session` and `POST session/login`. The complete contract is `frontend/lib/openapi.json`.

| Routes | Source |
|---|---|
| `POST session/{login,logout,password}`, `GET session` | the own session |
| `GET submission`, `POST jobs/preview`, `POST jobs`, `POST jobs/{id}/{cancel,retry}` | what can be submitted; changes to jobs. `POST jobs` and `retry` need `Idempotency-Key` |
| `GET`, `POST accounts`, `POST accounts/{id}`, `POST accounts/{id}/reset-password`, `GET audit` | administrators |
| `GET readiness`, `GET management`, `POST tenants`, `POST tenants/{id}`, `POST targets/{id}`, `POST scheduler/pools/{id}`, `POST agents/{id}/revoke` | administrators: checklist, quotas, approval, policy, revocation |
| `system`, `services`, `evidence`, `overview` | registry, local services, recorded evidence |
| `jobs`, `jobs/{id}`, `checkpoints`, `recovery`, `recoveries` | jobs, attempts, checkpoints, events |
| `workers`, `capacity`, `reservations`, `tenants` | inventory, reservations, quotas |
| `scheduler`, `scheduler/{pools,events,dispatches,preemptions}` | scheduler history |
| `experiments`, `experiments/{job_id}`, `experiment-pairs` | registered training results |
| `inference/benchmarks`, `…/{id}`, `…/{id}/cells`, `…/{id}/comparison` | benchmark registry |
| `tracking`, `tracking/events` | outbox |

- Lists take `limit` (1 to 100, `recoveries` 1 to 25) and `cursor`, and return `items`, `next_cursor`, `total`, `total_is_minimum` and `as_of`.
- Errors are `{"code", "message"}`: 400 bad cursor, 401 `signed_out`, 403 not allowed, 404, 405, 409 conflict, 411 and 413 size, 415 not JSON, 429 too many, 422 invalid request, 503 `database_unavailable` or `query_too_slow`.
- `null` means "not recorded" or "not available", never zero.

After a change to the API:

```sh
PYTHONPATH=backend:ml .venv/bin/python -m tensorramp.console_api --openapi frontend/lib/openapi.json
cd frontend && npm run types
```

After new registered evidence: `scripts/build_evidence_catalogue.py`, then `npm run build`. `--check` compares only. It needs the ignored drill files in `.local/k8s/evidence`.

## Tests

```sh
PYTHONPATH=backend:ml:tests .venv/bin/python -m pytest tests/test_console_api.py tests/test_console_security.py   # Docker image postgres:17, test registry
cd frontend
npm run typecheck && npm run unit
cd .. && PYTHONPATH=backend:ml .venv/bin/python scripts/console_e2e.py --image "$(docker image inspect tensorramp-cpu-worker:managed-llm-fixture-v3 --format '{{.Id}}')"
```

The last command builds the frontend and runs the browser tests in Google Chrome against real services: a temporary copy of the development registry, and the test database with a real CPU supervisor, containers and an MLflow server of its own. Accounts get random passwords and are disabled at the end. The tests open every page at desktop width in light and phone width in dark, and check for browser errors, sideways overflow and accessibility problems (axe-core).

## Code

| Path | Content |
|---|---|
| `backend/tensorramp/console_{api,queries,schemas}.py` | routes, SQL, request and response types |
| `backend/tensorramp/console_{auth,commands,admin}.py` | accounts and sessions, changes to jobs, command line |
| `backend/tensorramp/console_{management,readiness}.py` | tenants, policies, revocation; checklist and reasons for waiting |
| `frontend/app` | pages, gateway (`app/api/console`), colours and type (`globals.css`) |
| `frontend/components/ui`, `charts`, `console` | shared controls, charts and timelines, tables and shell |
| `frontend/lib` | data hook, generated types, pure functions with unit tests |

Next.js 16.5.3, React 19.3, TypeScript 5.9, Tailwind CSS 4.3, Radix (dialog, tooltip), Recharts 3.11, Lucide icons, Archivo and JetBrains Mono (served locally). All versions are exact; `package-lock.json` pins the rest.

## Limits

- Do not publish these ports, also not through a tunnel. There is no TLS.
- Two workloads can be submitted: the small classifier and LoRA on a generated model, both on CPU.
- Progress moves with accepted checkpoints. Loss between them arrives with the result.
- A person cannot pause a job. Pauses by the scheduler are shown.
- The development registry has no managed jobs or workers. Those pages show empty states there and were checked with the test registry.
- Physical GPU execution is shown as not available until it has been verified.
- Pages refresh by asking again every 10 to 15 s while visible, an active job every 2 s. There is no push connection.
- Checked in Google Chrome only.

## Next

TLS and an identity provider before any use on a network.

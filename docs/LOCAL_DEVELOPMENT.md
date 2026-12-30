# Local development

## Daily use: one command

Everything listens on `127.0.0.1` only. Nothing is downloaded, deleted or replaced, and no GPU is used. Run in the project folder:

| Task | Command |
|---|---|
| First setup, and after every update | `sh scripts/tensorramp.sh setup` |
| Start everything | `sh scripts/tensorramp.sh start` |
| First administrator | `sh scripts/tensorramp.sh create-administrator --username NAME` (asks for the password) |
| Offer a part of this machine for jobs | `sh scripts/tensorramp.sh worker --name "Local CPU" --cpu 2 --memory-gib 2` |
| Check | `sh scripts/tensorramp.sh status` (exit code 1 if something is down) |
| Stop | `sh scripts/tensorramp.sh stop` (`--keep-database` leaves PostgreSQL and monitoring running) |
| Complete backup, asks for a passphrase | `sh scripts/tensorramp.sh backup` (`BACKUP_AND_RECOVERY.md`) |
| Alerts so far | `sh scripts/tensorramp.sh alerts` |
| HTTPS for a private network | `sh scripts/tensorramp.sh https --name NAME` (`CONSOLE_SECURITY.md`) |
| Alerts by e-mail | `sh scripts/tensorramp.sh mail --host HOST --from A --to B` (`OBSERVABILITY.md`) |
| Workers on other machines | `sh scripts/tensorramp.sh remote-workers`, `invite`, `approve-worker` (`REMOTE_WORKERS.md`) |

On an empty Linux machine follow `LINUX_INSTALLATION.md`.

**From nothing to a job:**

1. Have Docker Desktop running, the Python environment and `frontend/node_modules` installed, and the images present (sections below). These are the only downloads, and `setup` names what is missing.
2. `setup`, `create-administrator`, `start`. Open <http://127.0.0.1:3100/console> and sign in. The page shows what is still missing.
3. *Tenants and targets*: create a tenant with a quota.
4. Run the `worker` command. It offers the capacity, starts the scheduler and worker, and checks the image.
5. *Tenants and targets, Execution targets*: approve it. The overview now says "Ready to run jobs".
6. *Accounts and audit*: create an operator for the tenant, or submit a job yourself.

| Service | Address | Data |
|---|---|---|
| Console | 3100, its API 8010 | PostgreSQL |
| PostgreSQL | 55439 | Docker volume `tensorramp-postgres-data` |
| MLflow and publisher | 5105; user `tensorramp`, password in `.local/platform/development/mlflow-password` | `.local/mlflow` |
| Scheduler and worker | no port | `.local/platform/development/{store,staging,worker-logs}` |
| Prometheus, Grafana, exporter | 9090, 3000 | Docker volumes |

- **Setup** makes a backup in `.local/backups` before it changes the schema. It creates `.env` with a random password only if neither `.env` nor the database volume exists.
- **Stop** ends a running job's container. After the next start the job continues from its last checkpoint, up to a minute later, when its old lease has ended.
- **Sleep** of the Mac has the same effect. Use `caffeinate -i` for long jobs.
- **Another image or concurrency** makes a new target, which needs its own approval. Withdraw the old one.
- **Logs:** `.local/platform/development/logs`. **Passwords of the services:** `.local/platform/development/credentials`.
- **Test of the whole path** on a separate, empty platform: `caffeinate -i .venv/bin/python scripts/acceptance.py` (about 3 minutes; it removes what it created).

The rest of this page describes installation and the parts one by one.

Use Docker Engine or Docker Desktop with Compose for the dedicated PostgreSQL 17 instance. TensorRamp binds port 55439 by default and uses a separately named volume and network, and the `tensorramp_dev` and `tensorramp_test` databases. If another service owns that port or the named resources, do not stop or reuse it without verifying ownership; select an unused port for TensorRamp.

## Start Docker and check the port

From a regular Mac terminal, in the TensorRamp workspace:

```sh
open -a Docker
```

Wait for Docker Desktop to report the engine is running. Use the bundled binaries if Docker is missing from PATH:

```sh
docker_cli=/Applications/Docker.app/Contents/Resources/bin/docker
compose_cli=/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"
"$docker_cli" info --format '{{.ServerVersion}}'
lsof -nP -iTCP:55439 -sTCP:LISTEN
"$docker_cli" ps --filter publish=55439 --format '{{.Names}} {{.Ports}}'
```

Confirm that the port is unused or belongs to TensorRamp. If an unrelated service owns it, use a different free port in all TensorRamp configuration. Do not stop unrelated containers. Before first startup, check whether the resource names are already in use. For an existing resource, verify its Compose project label is `tensorramp` before reuse. A missing resource is expected on the first run.

```sh
"$docker_cli" container inspect tensorramp-postgres --format '{{index .Config.Labels "com.docker.compose.project"}}'
"$docker_cli" volume inspect tensorramp-postgres-data --format '{{index .Labels "com.docker.compose.project"}}'
"$docker_cli" network inspect tensorramp-database --format '{{index .Labels "com.docker.compose.project"}}'
```

## Local configuration and dependencies

The project declares Python `>=3.9`; the previously verified local regression used Python 3.9.6. For a fresh clone, create a project-local environment using an available supported Python version, then run the checks below.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip 'setuptools>=68'
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pip check
```

Create a project-only ignored `.env` if one does not exist. The following creates a random URL-safe password without printing it; use the same settings for the container and application.

```sh
if [ ! -e .env ]; then
  (umask 077
   tr_password=$(openssl rand -hex 24)
   cat > .env <<ENV
TENSORRAMP_POSTGRES_PASSWORD=$tr_password
TENSORRAMP_POSTGRES_PORT=55439
TENSORRAMP_DATABASE_URL=postgresql+psycopg://tensorramp:$tr_password@127.0.0.1:55439/tensorramp_dev
TENSORRAMP_TEST_DATABASE_URL=postgresql+psycopg://tensorramp:$tr_password@127.0.0.1:55439/tensorramp_test
ENV
  )
fi
```

## Start and verify

Run the Compose commands only against the local Docker Desktop engine. The official PostgreSQL 17 image may be downloaded on first use. The init SQL creates the test database only when the dedicated volume is new. A later restart keeps both databases and the original credentials.

```sh
"$compose_cli" -f compose.yaml config --quiet
"$compose_cli" -f compose.yaml up -d --wait --wait-timeout 120
"$compose_cli" -f compose.yaml ps
set -a
source .env
set +a
.venv/bin/alembic upgrade head
TENSORRAMP_DATABASE_URL="$TENSORRAMP_TEST_DATABASE_URL" .venv/bin/alembic upgrade head
.venv/bin/python -m pytest -q -rs
.venv/bin/uvicorn tensorramp.app:app --host 127.0.0.1 --port 8000
```

From another terminal, check `curl -fsS http://127.0.0.1:8000/health` and `curl -fsS http://127.0.0.1:8000/ready`. Pick another unused API port if 8000 is occupied. The tests create test records and do not drop tables. Stop the API with Ctrl-C and use `"$compose_cli" -f compose.yaml stop` to stop only TensorRamp. Keep the volume.

Do not expose the unauthenticated development API or commit the local password.

## Phase 2 CPU execution

The optional CPU dependency group installs the official PyTorch 2.8.0 wheel for the existing Apple Silicon Python 3.9 environment. No CUDA dependencies or weights are installed. The backend and result metadata importer can be imported without Torch; ML tests skip if the optional dependency is missing. Use `.venv/bin/python -m pip install -e '.[cpu,test]'` only if needed. PyTorch may warn that optional NumPy is absent; this workload uses tensors directly.

Use a fresh ignored artifact directory for each reproduction (commands below require no network, model downloads, database or GPU):

```sh
mkdir -p artifacts
run_dir="artifacts/cpu-$(date +%Y%m%d-%H%M%S)"
mkdir "$run_dir"
.venv/bin/python -m tensorramp_ml.runner manifest "$run_dir/manifest.json"
.venv/bin/python -m tensorramp_ml.runner run "$run_dir/manifest.json" "$run_dir/uninterrupted"
.venv/bin/python -m tensorramp_ml.runner run "$run_dir/manifest.json" "$run_dir/interrupted" --stop-at 47
.venv/bin/python -m tensorramp_ml.runner run "$run_dir/manifest.json" "$run_dir/resumed" --resume "$run_dir/interrupted/checkpoints/step-000047" --trust-local-checkpoint
.venv/bin/python -m tensorramp_ml.compare "$run_dir/uninterrupted" "$run_dir/interrupted" "$run_dir/resumed"
.venv/bin/python -m tensorramp_ml.runner validate "$run_dir/resumed"
```

The trust option is for checkpoints produced by your own run only. It is required even when hashes match. Submit the same manifest through POST /jobs (since 2026-12-28 this API is closed unless its process has `TENSORRAMP_TRUSTED_JOB_API=1`) and use `.venv/bin/python -m tensorramp.import_cli JOB_ID "$run_dir/resumed"` after loading the local database configuration and applying revision 0002. Repeating the same result returns the existing record; conflicting IDs fail. The importer never loads model tensors or uploads files. Keep the bundle in its ignored local directory.

## Phase 3 offline LLM tests and Colab handoff

Install project-local optional libraries with .venv/bin/python -m pip install -e '.[cpu,llm,test]' if needed. Run full local suite with HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -rs with dedicated test URL loaded. No pretrained weights are used; local tiny Qwen fixture is randomly initialized. Verify .venv/bin/python -m pip check. Prepare the source-only upload using .venv/bin/python scripts/package_colab.py and the notebook instructions in COLAB_WORKFLOW.md. Public downloads and GPU execution require specific approval.

For the approved personal Kaggle pilot use `.venv/bin/python scripts/package_kaggle.py` and KAGGLE_WORKFLOW.md. The private source archive is intentionally ignored. The combined result ZIP requires all three validated stages and actual Kaggle CUDA metadata; `.venv/bin/python -m tensorramp_ml.kaggle_pilot unpack SOURCE_ZIP OUTPUT_DIR` and `.venv/bin/python scripts/import_kaggle_pilot.py OUTPUT_DIR` validate and import into the existing local registry. Colab remains an alternative.

## Phase 4 local-only primitives

Both databases currently use Alembic revision 0008. `tensorramp.local_execution.start_local_worker` claims a CPU job on behalf of an isolated child, and its returned `LocalWorker.run()` brokers heartbeats, fenced checkpoints and transactional managed-result completion. The caller supplies existing, disjoint private-store and staging directories. `tensorramp.reconciliation.run_reconciler` is a caller-managed loop; it is not started automatically. These are experimental Python interfaces, not an authenticated API or production service. No worker database credentials are passed. The macOS sandbox applies tested restrictions but is not a comprehensively verified hostile-worker boundary; see decisions/0007-local-worker-recovery.md. Snapshots and staging may be orphaned, with no automatic garbage collection. Manual result imports are refused once a job has acquired a lease.

For explicitly scoped local supervision, after loading `.env` and providing a real job UUID, unique worker UUID, and two existing disjoint private directories:

```sh
PYTHONPATH="$PWD/backend:$PWD/ml" .venv/bin/python -m tensorramp.supervisor reconcile --job-id "$JOB_ID" --interval-seconds 1
PYTHONPATH="$PWD/backend:$PWD/ml" .venv/bin/python -m tensorramp.supervisor worker --job-id "$JOB_ID" --worker-id "$WORKER_ID" --store "$STORE" --staging-root "$STAGING"
```

Run the reconciler and worker in separately supervised terminals/processes; drain and preserve JSON-line output if needed. SIGTERM requests orderly shutdown; a crash relies on pipe closure, database expiry and fencing, not guaranteed child cleanup. The CLI only accepts the dedicated loopback PostgreSQL instance and requires job-scoping. `--checkpoint-ack` is a fault-test control that pauses the broker and must not be used as normal supervision. No service is installed or automatically restarted. GPU and Kubernetes runtime names fail closed. See decisions/0008-worker-runtime-and-supervision.md.

For the already-built local ARM64 CPU image, first generate the manifest inside that same image (macOS and Linux fingerprints differed in testing):

```sh
IMAGE_ID="$(docker image inspect --format '{{.Id}}' tensorramp-cpu-worker:local-20261220)"
docker run --rm --pull=never --network=none --read-only --user "$(id -u):$(id -g)" \
  --cap-drop=ALL --security-opt=no-new-privileges --pids-limit=128 --memory=1g --cpus=1 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m "$IMAGE_ID" python -c \
  'from tensorramp_ml.training import make_manifest; print(make_manifest().model_dump_json())'
```

Submit that manifest as the job specification, then append `--runtime linux-container --image-id "$IMAGE_ID"` to the worker command above. The broker validates an immutable image ID before claiming and never pulls automatically. The image was built only after explicit user approval; new image or dependency downloads require appropriate approval. Tested isolation is specific to Docker Desktop Apple Silicon and is not a complete hostile-code security guarantee.

## Simulated resource admission

Use only dedicated TensorRamp PostgreSQL, migration 0016 (simulation schema introduced in 0013). Local Python control-plane entry points: report_inventory(session, HardwareInventory(...)), configure_simulated_group(engine, group_uuid, concurrency), enroll(session, job_id, group_uuid), reserve_next_simulated(engine, group_uuid), and existing claim/renew/finish functions with returned launch/worker/fence. cancel_pending requires matching unclaimed launch. All session-taking functions require a caller-owned transaction. Submit a new manifest with explicit resources (cpu_millicores, ram_bytes, gpu_count 0 or 1, min_vram_bytes, precisions and optional device constraints). Enroll only new simulation jobs. A capacity miss returns None and retains the queued job. No broker process is spawned by this entry point. The simulated-gpu group is incompatible with normal service launch. Examples and actual PostgreSQL concurrency coverage are in tests/test_resources.py. Do not use historical GPU evidence jobs for simulation.

## Resource-backed CPU supervision (migration 0016)

Use the existing approved ARM64 Linux CPU image and dedicated PostgreSQL. Load the workspace `.env` without printing credentials. Prefer a small pool within the actual Docker Desktop allocation. Run only one database as a physical resource authority on this daemon at a time. The CPU pool has no physical GPU allocation path. The local CLI is a trusted operator interface.

```sh
set -a
source .env
set +a
.venv/bin/python -m tensorramp.supervisor enroll-cpu-pool \
  --cpu-millicores 1000 --ram-bytes 1073741824
```

Copy the emitted `worker_id` into `CPU_WORKER_ID`. Create a new CPU job from a manifest generated in the approved Linux worker image (see existing container manifest instructions). Never enroll the historical Kaggle job. Generate a unique group UUID, and optionally configure a new logical tenant UUID. A one-job CPU tenant with zero logical budget is sufficient for this example.

```sh
GROUP_ID=$(.venv/bin/python -c 'import uuid; print(uuid.uuid4())')
TENANT_ID=$(.venv/bin/python -c 'import uuid; print(uuid.uuid4())')
.venv/bin/python -m tensorramp.supervisor configure-tenant \
  --tenant-id "$TENANT_ID" --max-jobs 1 --max-cpu-millicores 1000 \
  --max-ram-bytes 1073741824 --max-gpus 0 --max-vram-bytes 0 --budget-microusd 0
.venv/bin/python -m tensorramp.supervisor enroll --job-id "$JOB_ID" --group-id "$GROUP_ID" \
  --tenant-id "$TENANT_ID" --cpu-millicores 1000 --ram-bytes 1073741824
mkdir -p ".local/resource-cpu-$GROUP_ID/store" ".local/resource-cpu-$GROUP_ID/staging" ".local/resource-cpu-$GROUP_ID/logs"
.venv/bin/python -m tensorramp.supervisor service --group-id "$GROUP_ID" \
  --runtime resource-cpu --cpu-worker-id "$CPU_WORKER_ID" \
  --image-id sha256:952ffb35f6e807ca0f7b8de58127757dccdda11418c98928baf5a424732ec25b \
  --store "$PWD/.local/resource-cpu-$GROUP_ID/store" \
  --staging-root "$PWD/.local/resource-cpu-$GROUP_ID/staging" \
  --log-root "$PWD/.local/resource-cpu-$GROUP_ID/logs" --concurrency 1
```

Use a matching launch ID from the group's logs to cancel a pending job with `cancel-resource --job-id "$JOB_ID" --launch-id "$LAUNCH_ID"`. For a running job also specify `--fencing-token "$TOKEN"`. The durable claim ends before the actual CPU capacity is released. Stop the service with SIGTERM and restart using identical arguments. If Docker becomes unavailable, reservations remain active; once the same daemon is available, run `python -m tensorramp.supervisor reconcile-cpu-pool --cpu-worker-id ...` using the project venv and dedicated database. Inspect the `resource_reservations` and `scheduling_events` tables using read-only queries. Never forcibly release a quarantined reservation or stop an unrelated container. Tenant limits and pool configuration are immutable while allocated. Simulated nonzero cost estimates are hypothetical integer microusd and do not enable paid services.

## Persistent scheduling policy (migration 0017)

Use the trusted local supervisor CLI. Select an existing simulated inventory worker UUID or enrolled physical CPU pool worker UUID. Initial dedication requires no active resource reservations. Configure the pool explicitly; its policy applies to all newly created bound groups. Existing unbound groups remain compatible with undedicated inventory. The CPU image and job manifests remain unchanged.

```sh
.venv/bin/python -m tensorramp.supervisor configure-scheduler \
  --worker-id "$CPU_WORKER_ID" --ordering fair_share --placement compatibility \
  --aging-seconds 10 --starvation-seconds 120 --window-seconds 3600
```

When enrolling a new resource job, add `--base-priority 50` to the existing `enroll` command, and optionally `--eligible-at 2026-12-21T09:00:00+00:00` or `--deadline-at 2026-12-21T10:00:00+00:00`. These are trusted-operator properties; priority hints in job manifests do not set them. Configure a new tenant with `--weight 2` if desired (existing tenant weights default to one and are immutable). The next-attempt timestamp remains the retry authority.

For the existing CPU service or watcher command add `--scheduler-pool-id "$CPU_WORKER_ID"` when first creating its group, alongside `--cpu-worker-id`. All groups sharing this CPU pool must use its policy. For simulated inventory only, use `configure-simulation-group --group-id "$GROUP_ID" --scheduler-pool-id "$SIM_WORKER_ID"` and poll with the existing trusted Python `reserve_next_simulated(engine, group_id)` interface. It returns only simulation launch metadata; never send it to a training broker. A group returns no launch when a higher-ranked active peer, retry eligibility, capacity, quota or budget blocks selection. Continue bounded polling. Inspect `scheduling_events` for decision reasons. Updating the policy with `configure-scheduler` changes its version and affects later reservations, preserving current execution authority.

## Cooperative local CPU preemption (migrations 0018–0019)

The original approved CPU worker image remains available. The new source-only image derives from that exact local parent and supports the periodic-checkpoint pause acknowledgement protocol. It does not install or download dependencies. The existing local tag `tensorramp-cpu-worker:preemption-20261221` has immutable ID `sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6`. To reproduce the build with the already approved parent and a fresh unused project tag, use `.venv/bin/python scripts/build_preemption_worker.py --tag tensorramp-cpu-worker:preemption-reproduction`. Verify the emitted image ID and capability label with scoped `docker image inspect`. Never pull a different parent as fallback.

After enrolling an explicit CPU pool with no active reservations, configure its policy with `configure-scheduler --worker-id "$CPU_WORKER_ID" --ordering priority --placement first_fit --enable-preemption` using the existing supervisor CLI. The default stays disabled. Enroll new CPU jobs with trusted `--base-priority` values separated by at least 20, positive CPU/RAM requirements, and use a capable image in new policy-bound CPU service groups. Keep at least one polling group slot available for an eligible urgent requester while the victim runs (e.g. a service concurrency of two with one CPU resource slot, or separate active groups sharing the pool). Configure checkpoint cadence appropriate to the 15-second request deadline. This is a nonpreemptive scheduler except for optional voluntary stop at the existing periodic boundary. Quota, budget, priority, runtime, cooldown, protected-wait and estimated benefit checks apply. The normal scheduler reranks after confirmed release. Use read-only queries of `preemption_requests`, `execution_attempts`, `resource_reservations` and `scheduling_events` for audit. No operator kill or forced release is needed for cooperative preemption.

Policy-bound `resource-cpu` services use durable dispatch records after migrations 0020–0021. A committed launch can be recovered by the same supervisor group after dispatch ownership expiry while its original reservation is pending. Inspect `dispatches`, `execution_attempts` and `resource_reservations` together when diagnosing startup. An acknowledged dispatch is historical and does not authorize another worker start. If a worker has claimed its lease, continue to use the existing CPU pool reconciler and confirmed container-removal path. Decision 0019 describes the local trust boundary and recovery limits.

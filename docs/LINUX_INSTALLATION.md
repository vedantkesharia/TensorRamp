# Installation on an empty Linux machine

**Status (2026-12-28 UTC): not yet done on a real Linux host.** Rehearsed in Linux containers with `scripts/linux_rehearsal.py`: Python 3.11, empty PostgreSQL, all migrations twice, restricted roles, first account and login, certificates checked by OpenSSL 3, Prometheus through the Linux overlay, an alert and its end, nothing reachable from another network.

**Not rehearsed:** the package manager, Docker Engine of a real host, the frontend and its HTTPS server (no Linux image with Node.js is here), Grafana and the exporter under your user number, jobs in containers, a restart of the machine. Treat the first real installation as a test and note every deviation.

## 1. Requirements

| | |
|---|---|
| System | Ubuntu 24.04 or similar, x86-64 or ARM64, 4 cores, 8 GB memory, 20 GB disk |
| Docker Engine with Compose **2.24.4 or newer** | Older versions do not know `!override` in the Linux overlay |
| Python 3.9 or newer with `venv` (used so far: 3.9 on macOS, 3.11 in Linux containers); Node.js 22.18 or newer with npm; Git | Node.js runs the HTTPS server's TypeScript directly |
| Network | Only for steps 2 and 3 |

Use an ordinary user. **Membership in the group `docker` equals root**, so this user must be used for nothing else. Do not run the platform as root.

## 2. Code and packages

```sh
git clone REPOSITORY TensorRamp && cd TensorRamp
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pip check
python3 -m venv .local/mlflow-venv && .local/mlflow-venv/bin/pip install --no-deps --only-binary=:all: --require-hashes -r LOCK
(cd frontend && npm ci --ignore-scripts)
```

`LOCK` depends on the machine: `deploy/aws/mlflow.lock` for x86-64 with Python 3.12, `docker/mlflow/requirements.lock` for ARM64 with Python 3.11. For anything else install `mlflow==2.22.1` and note that its packages were not locked. The packages of the platform itself have version ranges, not a lock file, except on AWS and in the images.

## 3. Images

```sh
docker pull postgres:17
grep -h 'image: .*@sha256' compose.observability.yaml | awk '{print $2}' | xargs -n1 docker pull
TENSORRAMP_UID=$(id -u) TENSORRAMP_GID=$(id -g) docker compose -f compose.observability.yaml -f compose.observability.linux.yaml build exporter
```

The training image for CPU jobs is built from `docker/cpu-worker/Dockerfile`, see `LOCAL_DEVELOPMENT.md`. Without it everything except running jobs works.

## 4. Set up and start

```sh
sh scripts/tensorramp.sh setup
sh scripts/tensorramp.sh create-administrator --username NAME
sh scripts/tensorramp.sh start
sh scripts/tensorramp.sh status        # exit code 0 when everything runs
```

`setup` works in this order: `.env` with a random password, PostgreSQL, databases, migrations, monitoring role, restricted roles, folders, frontend. Every step looks first, so repeating it is safe. It names a missing download and stops.

On Linux the overlay `compose.observability.linux.yaml` is added automatically.

## 5. HTTPS for other machines

```sh
sh scripts/tensorramp.sh https --name console.internal --address 10.0.0.5 --private-network
sh scripts/tensorramp.sh stop --keep-database && sh scripts/tensorramp.sh start
```

Public addresses are refused. Details and trust of the certificate: `CONSOLE_SECURITY.md`. Allow only this port, and only from your network. Docker opens published ports past `ufw`; here all of them are bound to 127.0.0.1.

## 6. Check before use

| Check | Expected |
|---|---|
| `ss -Hltn` | Everything on 127.0.0.1, except the HTTPS port you chose |
| `sh scripts/tensorramp.sh status` | Exit code 0 |
| Sign in, submit a CPU job | `succeeded`, a result in MLflow |
| Stop the console API for 6 minutes, `tensorramp.sh alerts` | `TensorRampConsoleDown` firing, then resolved after the start |
| `backup`, `check-backup`, `--environment restored restore` | All tables and files equal |

## Update, rollback, restart

- **Update:** `backup`, `stop`, `git pull`, packages as in step 2, `setup --build`, `start`. `setup` copies the database before a migration.
- **Rollback:** the old code does not run on a newer schema. Check out the old version and restore the backup into `restored`. Migrations are not run backwards on real data.
- **After a restart of the machine** nothing starts by itself. Run `start`. A service manager may call it later; that is not tested.
- **Interrupted jobs** continue from their last accepted checkpoint.

## State of all deployment paths

| | One command | Kubernetes charts | AWS experiment |
|---|---|---|---|
| Schema 0035, restricted roles | yes | yes; rendered since the change, not run | yes; rehearsed offline |
| Services without the owner's account | yes | yes | yes |
| Order: database, migration, roles, services | `setup` | Init containers wait for each other | `start` |
| Console with login | yes | **no** | **no**, on purpose |
| HTTPS or mutual TLS | Console: optional. Workers: always | Workers | Workers |
| Health and readiness | `status` | Probes | `verify` |
| Limits for memory and processor | Containers yes, host processes no | yes | Containers yes, host processes no |
| Alerts are delivered | Local receiver | **no**, rules only | **no**, rules only |
| Backup | yes | **no** | Evidence only |
| Stopping | Jobs continue from a checkpoint | 60 s grace time | 45 s grace time |

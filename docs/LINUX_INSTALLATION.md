# Installation on an empty Linux machine

**Status: verified on 2026-12-29 UTC on an empty Ubuntu 24.04 machine** (x86-64, 2 cores, 8 GB), with exactly the commands below, including a restart. Results and limits: `AWS_CPU_REHEARSAL.md`. ARM64 and other distributions were not tried; neither was a worker on a second machine.

## 1. Requirements

Ubuntu 24.04, x86-64, 2 cores or more, 8 GB of memory, 20 GB of free disk. As administrator:

```sh
sudo apt-get install docker.io docker-compose-v2 docker-buildx python3.12-venv curl xz-utils git
sudo usermod -aG docker USER      # then sign in again
```

Use an ordinary user for TensorRamp only: **membership in the group `docker` equals root.** The platform must not run as root.

ARM64 works too, but its Python packages are not locked; `packages` says so and stops until you set `ALLOW_UNLOCKED=1`.

## 2. Packages and images

```sh
git clone REPOSITORY TensorRamp && cd TensorRamp
sh scripts/linux_install.sh check       # changes nothing; exit code 0 when all is there
sh scripts/linux_install.sh node        # only if Node.js is missing or older than 22.18
sh scripts/linux_install.sh packages    # Python, MLflow, frontend
sh scripts/linux_install.sh images      # PostgreSQL, Prometheus, Grafana; builds exporter and training image
```

Together about 2 GB. All stays in this folder and in Docker. Images are pinned by digest, Node.js by SHA-256, Python packages by the hashes in `docker/cuda-worker/host-requirements.lock`, `deploy/aws/mlflow.lock` and `docker/cpu-lora-worker/requirements.lock`, frontend packages by `package-lock.json`. Every step may be repeated. Later starts need no network.

## 3. Set up and start

```sh
sh scripts/tensorramp.sh setup
sh scripts/tensorramp.sh create-administrator --username NAME
sh scripts/tensorramp.sh start
sh scripts/tensorramp.sh status        # exit code 0 when everything runs
```

`setup` works in this order: `.env` with a random password, PostgreSQL, databases, migrations, monitoring role, restricted roles, folders, frontend. Every step looks first, so repeating it is safe.

Then try the machine itself, in a separate environment that is removed afterwards:

```sh
.venv/bin/python scripts/deployment_acceptance.py --discard
```

## 4. Workers

```sh
# This machine:
sh scripts/tensorramp.sh worker --name "Local CPU" --cpu 2 --memory-gib 2

# Other machines, over mutual TLS:
sh scripts/tensorramp.sh remote-workers --name tensorramp.internal --address 10.0.0.5 --private-network
sh scripts/tensorramp.sh invite --output FOLDER          # move it over a channel you trust, then delete it
sh scripts/tensorramp.sh approve-worker --agent-id AGENT --name "Worker 1" --cpu 2 --memory-gib 4 --image tensorramp-cpu-worker:lora-py312
sh scripts/tensorramp.sh remote-workers --close-enrollment
```

What to run on the worker: `REMOTE_WORKERS.md`. An administrator then approves the target in the console.

## 5. HTTPS for other machines

```sh
sh scripts/tensorramp.sh https --name console.internal --address 10.0.0.5 --private-network
sh scripts/tensorramp.sh stop --keep-database && sh scripts/tensorramp.sh start
```

Public addresses are refused. Details and trust of the certificate: `CONSOLE_SECURITY.md`. Allow only this port, and only from your network. Docker opens published ports past `ufw`; here all of them are bound to 127.0.0.1.

## 6. Alerts by e-mail

```sh
sh scripts/tensorramp.sh mail --host mail.example.org --from tensorramp@example.org --to you@example.org --username NAME
sh scripts/tensorramp.sh mail --test
```

It asks for the password and keeps it in a private file. Encryption is required (`--security tls` for port 465). Meaning of the messages: `OBSERVABILITY.md`.

## 7. Start with the machine

`deploy/linux/tensorramp.service` calls `start` and `stop`. Its first lines say how to install it. Verified with an orderly restart and with a hard reset during a job.

## 8. Check before use

| Check | Expected |
|---|---|
| `ss -Hltn` | Everything on 127.0.0.1, except the HTTPS port you chose |
| `sh scripts/tensorramp.sh status` | Exit code 0 |
| Sign in, submit a CPU job | `succeeded`, a result in MLflow |
| `mail --test` (section 6) | The message arrives |
| Stop the console API for 6 minutes, `tensorramp.sh alerts` | `TensorRampConsoleDown` firing, then resolved after the start |
| `backup`, `check-backup`, `--environment restored restore` | All tables and files equal |

## Update, rollback, restart

- **Update:** `backup`, `stop`, `git pull`, packages as in step 2, `setup --build`, `start`. `setup` copies the database before a migration.
- **Rollback:** the old code does not run on a newer schema. Check out the old version and restore the backup into `restored`. Migrations are not run backwards on real data.
- **After a restart of the machine** run `start`, unless the service of section 7 is installed.
- **Interrupted jobs** continue from their last accepted checkpoint.

## State of all deployment paths

| | One command | Kubernetes charts | AWS experiment |
|---|---|---|---|
| Schema 0035, restricted roles | yes | yes; rendered since the change, not run | yes; rehearsed offline |
| Services without the owner's account | yes | yes | yes |
| Order: database, migration, roles, services | `setup` | Init containers wait for each other | `start` |
| Console with login | yes | yes, off by default; rendered, not run | **no**, on purpose: the experiment is operated by command |
| HTTPS or mutual TLS | Console: optional. Workers: always | Console and workers: always | Workers |
| Health and readiness | `status` | Probes | `verify` |
| Limits for memory and processor | Containers yes, host processes no | yes | Containers yes, host processes no |
| Alerts are delivered | File, and e-mail if set up | Same receiver; rendered, not run | File only; rehearsed offline |
| Backup | yes | Nightly job, **not encrypted**, same cluster; script tested with a restore, job not run | Evidence only |
| Remote workers | One command each for invitation and approval | Script and chart | Runbook |
| Stopping | Jobs continue from a checkpoint | 60 s grace time | 45 s grace time |

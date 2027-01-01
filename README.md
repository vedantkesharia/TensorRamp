# TensorRamp

**A small, self-hosted control plane for training and evaluating open-weight language models.** It decides which job may use which processor or GPU, starts it in an isolated container, keeps its checkpoints, recovers it after a failure, and records what happened.

> **State, 2026-12-31: approved for a private CPU release** run by its own operator, after an independent review by Codex, a program (commit `7ed9677`). Not a professional audit, and not for the internet.
>
> | | |
> |---|---|
> | **Managed CPU jobs** | Run, killed and recovered: present code on one Mac (ARM64) and in a local Kubernetes cluster; **an earlier state** on Linux machines in AWS (x86-64) |
> | **GPU experiments** | LoRA, QLoRA and vLLM measured on a real Tesla T4, **by hand on Kaggle, outside TensorRamp's control** |
> | **Managed GPU jobs** | **Never run.** Tested with simulated GPUs only |
>
> Details: [What is verified](#what-is-verified), [Limits](#limits).

![A job whose container was killed at step 40 and that continued from there](docs/images/console/recovery.png)

*A real CPU job in the console: its container was killed after step 40, and the second attempt continued from that checkpoint.*

| | |
|---|---|
| Backend | Python, FastAPI, PostgreSQL 17, SQLAlchemy, Alembic |
| Training | PyTorch, Transformers, PEFT (LoRA), bitsandbytes (QLoRA, manual runs) |
| Frontend | Next.js, React, TypeScript |
| Operation | Docker, Helm, MLflow, Prometheus, Grafana |

## Architecture

```mermaid
flowchart LR
  person([Browser]) -- HTTPS --> edge[HTTPS server]
  edge --> web[Next.js console] --> api[Console API<br/>login, roles, tenants]
  api --> db[(PostgreSQL<br/>only authority)]
  scheduler[Scheduler and<br/>worker server] --> db
  agent1[Worker agent] -- mutual TLS + credential --> scheduler
  agent1 --> box1[Training container<br/>no network, no secrets]
  scheduler --> store[(Checkpoint store)]
  db --> publisher[Publisher] --> mlflow[MLflow]
  exporter[Exporter] --> db
  prometheus[Prometheus] --> exporter
  prometheus --> grafana[Grafana]
  prometheus --> receiver[Alert receiver] -- SMTP, optional --> operator([Operator])
```

PostgreSQL decides. MLflow, Prometheus and the console only show; if they fail, jobs go on. More: [ARCHITECTURE.md](docs/ARCHITECTURE.md) and 44 [decision records](docs/decisions).

## What was hard, and what came out

| Problem | Answer | Measured or shown |
|---|---|---|
| A worker dies in the middle of training | Verified checkpoints, leases, a new attempt | Container killed at step 40 of 100: attempt 2 continued from 40, job finished 52 s after submission (one Mac) |
| A silent worker may still be computing | Fencing tokens; its capacity stays in quarantine until its end is proven | 3 minutes without network between two AWS machines: capacity held for 155 s on purpose, then an equal result |
| A resumed job must not differ | Model, optimizer, random state and data position in each checkpoint | Same adapter, bit by bit, after five faults on two AWS machines and, with a tiny model, after a kill on a real T4 (by hand). The earlier T4 run with Qwen 0.5B was not equal bit by bit; [why is open](docs/CUDA_COMPARISON_EVIDENCE.md) |
| A pod or a node disappears | Same rules under Kubernetes | Pod deleted on one AWS machine: result from the other after 9.9 s |
| Everything is lost | Signed backups; a restore is complete or stays closed | On AWS: 18 jobs, 56 checkpoints and 138 files back, all equal, in 53 s |
| Claims need tests | Each repair began with a test that failed | 1,127 backend and 97 browser tests passed; 67 of 67 checks in a local cluster |

One sample per fault; all on CPUs except the T4. Sources: [demonstration](docs/DEMO_RUNBOOK.md), [two machines](docs/AWS_DISTRIBUTED_PLAN.md), [Kubernetes on AWS](docs/AWS_KUBERNETES_PLAN.md), [T4](docs/CUDA_FIXTURE_EVIDENCE.md), [tests](docs/TESTING.md).

## Scheduling and resources

- **Admission in one transaction:** capacity, tenant quota and estimated budget are checked and reserved together, so two jobs can never get the same capacity.
- **Order:** priorities, aging against starvation, and fair shares between tenants. Placement is a separate, exchangeable policy.
- **Preemption** only at a checkpoint, and only for jobs that support it.
- **Exclusive GPUs:** a GPU is reserved by its UUID. It is given back only with proof that the container and its processes ended; otherwise it stays in quarantine. *Shown with simulated GPUs.*

## Checkpoints and recovery

```mermaid
sequenceDiagram
  participant S as Scheduler
  participant A as Worker, attempt 1
  participant B as Worker, attempt 2
  S->>A: start, fencing token 1
  A->>S: checkpoint step 2, 4 (hashed, atomic)
  Note over A: worker is killed
  S->>S: lease ends, container proven gone
  S->>B: start from step 4, fencing token 2
  A--xS: late message with token 1 is refused
  B->>S: result, accepted once
```

Leases find a lost worker. A fencing token makes its late messages worthless. Each checkpoint holds model, optimizer, random state and data position, so a resumed job reaches the **same final adapter bytes** as an undisturbed one (12 of 12 losses equal, CPU). The FP16 training program showed the same on a real T4, run by hand.

## Training, tracking and serving benchmarks

Manual runs on one Tesla T4, `Qwen2.5-0.5B-Instruct`:

| LoRA against QLoRA, 8 steps, one run each | LoRA (FP16) | QLoRA (NF4) |
|---|---:|---:|
| Input tokens per second | 3,200 | 2,362 |
| GPU memory reserved | 6.04 GiB | 5.97 GiB |
| Run with evaluation | 125 s | 221 s |

**For a model this small QLoRA saves almost nothing and is slower.** Eight steps say nothing about training quality.

| vLLM 0.23.0, 2,640 requests, all successful | Base | With LoRA adapter |
|---|---:|---:|
| Output tokens/s, 1 request at a time | 147 | 46 |
| Output tokens/s, 16 at a time | 1,082 | 416 |
| p95 latency, 1 at a time | 884 ms | 2,807 ms |
| p95 latency, 16 at a time | 1,875 ms | 4,851 ms |

**Serving the adapter cost 62 to 69% of the throughput** on this GPU and version. The KV cache was not the limit: at most 1.2% of it was used. With LoRA support switched on, vLLM had 9.46 instead of 9.91 GiB for it (one start each). Median of three repeats, 128 output tokens, closed loop. Methods and limits: [vLLM](docs/VLLM_KAGGLE_EVIDENCE.md), [LoRA and QLoRA](docs/QLORA_COMPARISON_EVIDENCE.md), [FP16 job of the CUDA worker](docs/CUDA_FIXTURE_EVIDENCE.md).

Every result goes to MLflow through an outbox in the database: delivery is repeated until it succeeds or, after 12 failed tries, waits for a person. A repetition looks for the run first, but MLflow cannot promise exactly one run after an ambiguous failure. PostgreSQL stays the record.

## Console, monitoring, security

- **Console:** login with roles, tenants, quotas, submitting and cancelling jobs, live state, analytics of the runs above. [FRONTEND.md](docs/FRONTEND.md)
- **Monitoring:** 29 alert rules and Grafana dashboards. The receiver tells *ended* from *no data*: missing telemetry is reported as `UNKNOWN`, never as an all-clear. Optional e-mail over standard SMTP. [OBSERVABILITY.md](docs/OBSERVABILITY.md)
- **Security:** HTTPS with `__Host-` cookies, Argon2id, mutual TLS plus a revocable credential for workers, six restricted database roles, containers without network or rights, signed backups with encrypted secrets. **Administrators of worker machines are trusted.** Reviewed internally, then independently by Codex, a program: its reviews found defects, the blocking ones were repaired, and it approved commit `7ed9677` for private CPU use. No professional audit. [SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md)
- **Backup and restore** of the whole platform into an empty environment, with every table and file compared. [BACKUP_AND_RECOVERY.md](docs/BACKUP_AND_RECOVERY.md)

| Finished job | Manual GPU experiments |
|---|---|
| ![Result of a managed CPU job with its loss curve](docs/images/console/result.png) | ![LoRA against QLoRA, run by hand on Kaggle](docs/images/console/experiments.png) |
| **vLLM benchmark, run by hand** | **Grafana after the killed container** |
| ![vLLM benchmark analysis](docs/images/console/inference.png) | ![Grafana dashboard for reliability and recovery](docs/images/console/grafana-reliability.png) |
| **GPU and KV cache during that benchmark** | **The managed job in MLflow** |
| ![GPU use, memory and highest KV cache use, base model against adapter](docs/images/console/kv-cache.png) | ![Training loss of the recovered job in MLflow](docs/images/console/mlflow-metrics.png) |

Pictures of 2026-12-29 and 2026-12-31 from the demonstration environment, without edits. The job is a small generated model on the CPU.

## Set up

You need Docker with Compose, Python, Node.js 22.18 or newer, 8 GB of memory and about 15 GB of disk. No GPU.

**Linux** (verified on an empty Ubuntu 24.04 machine, see [LINUX_INSTALLATION.md](docs/LINUX_INSTALLATION.md)):

```sh
sh scripts/linux_install.sh check       # says what is missing, changes nothing
sh scripts/linux_install.sh node        # only if Node.js is missing or old
sh scripts/linux_install.sh packages    # locked Python and Node.js packages
sh scripts/linux_install.sh images      # pinned images; builds the training image
```

**macOS:** follow [LOCAL_DEVELOPMENT.md](docs/LOCAL_DEVELOPMENT.md) for packages and images.

**Then, on both:**

```sh
sh scripts/tensorramp.sh setup
sh scripts/tensorramp.sh create-administrator --username NAME
sh scripts/tensorramp.sh start          # console: http://127.0.0.1:3100/console
sh scripts/tensorramp.sh worker --name "Local CPU" --cpu 2 --memory-gib 2
```

The console then lists what is still missing until the first job can run. Everything listens on this machine only.

**Try the whole path** in a separate, empty environment (about 2 minutes; it removes only what it created):

```sh
.venv/bin/python scripts/deployment_acceptance.py --discard
```

It installs, sets up HTTPS, enrolls a worker over mutual TLS, trains a small LoRA model, kills the worker, compares the recovered result, checks MLflow, metrics and mail, makes a backup, and restores it elsewhere.

| More | |
|---|---|
| Workers on other machines | [REMOTE_WORKERS.md](docs/REMOTE_WORKERS.md) |
| Kubernetes and Helm | [KUBERNETES_RUNBOOK.md](docs/KUBERNETES_RUNBOOK.md) |
| Tests | `.venv/bin/python -m pytest -q` with the variables of [LOCAL_DEVELOPMENT.md](docs/LOCAL_DEVELOPMENT.md); results in [TESTING.md](docs/TESTING.md) |

## What is verified

| Claim | Evidence |
|---|---|
| Scheduling, fencing, recovery, checkpoints, remote workers, console, backup, on the present code | **Locally verified:** real processes, PostgreSQL and CPU containers on one Mac |
| Helm charts: recovery on another node, lost node, preemption, console over HTTPS in a browser, alert by e-mail, loss of all data and restore | **Locally verified** on 2026-12-30 on a cluster of three node containers, CPU only; upgrade, isolation, transfers, recovery and restore again on 2026-12-31 with the last repairs: [KUBERNETES_RUNBOOK.md](docs/KUBERNETES_RUNBOOK.md) |
| Installation on an empty Linux machine, restart and hard reset during a job | **Verified** on one Ubuntu 24.04 machine in AWS on 2026-12-29: [AWS_CPU_REHEARSAL.md](docs/AWS_CPU_REHEARSAL.md) |
| Control plane and worker on two machines: five faults, a 3-minute network loss, a machine reset, restore | **Verified** on two AWS machines on 2026-12-29, CPU only: [AWS_DISTRIBUTED_PLAN.md](docs/AWS_DISTRIBUTED_PLAN.md) |
| Helm charts on two machines with k3s: recovery, network loss, machine reset, alert, loss of all data and restore | **Verified** on two AWS machines on 2026-12-30, CPU only, after repairs and repeated stages: [AWS_KUBERNETES_PLAN.md](docs/AWS_KUBERNETES_PLAN.md) |
| Control plane for the GPU session on AWS | Verified there too, without a GPU, on earlier code |
| Reservation, isolation and release of GPUs | **Simulated** |
| LoRA, QLoRA, vLLM, FP16 recovery on a T4 | **GPU-verified by hand**, not managed by TensorRamp |

The complete list: [PROJECT_ACCEPTANCE.md](docs/PROJECT_ACCEPTANCE.md).

## Limits

- **No managed GPU job yet.** Pretrained LoRA, QLoRA and vLLM serving are not available as managed jobs. No machine with a GPU is available to the project, so this stays open: [RELEASE_PLAN.md](docs/RELEASE_PLAN.md), [GPU_ROADMAP.md](docs/GPU_ROADMAP.md).
- Control plane and worker ran on two machines once, with one worker and one sample per fault: [AWS_DISTRIBUTED_PLAN.md](docs/AWS_DISTRIBUTED_PLAN.md).
- No professional security audit. Our own scan for published vulnerabilities (2026-12-30) led to repairs and left some known ones, each with its reason, in `docs/SECURITY_REVIEW.md`. **Do not put it on the internet.**
- Whoever administers a worker machine is trusted: they could report false results or a false end of a container. [Decision 0044](docs/decisions/0044-corrections-after-the-codex-review.md) says what this means.
- The corrections of 2026-12-30 and 2026-12-31 were tested on one Mac. **The runs on AWS came before them and were not repeated.**
- An image that differs from the approved one gets no workload data; a wrong one can still start for a moment. Whether all remaining published vulnerabilities matter is not determined.
- One organization, one PostgreSQL without a standby, no second factor. Containers share the kernel, so run only images you trust.
- Benchmarks are single pilots on one GPU type, not general statements.

## Repository

| Folder | Content |
|---|---|
| `backend/`, `ml/`, `frontend/` | Control plane and agents, training and evaluation, console |
| `migrations/`, `tests/` | Database schema, tests |
| `deploy/`, `docker/`, `observability/` | Helm charts, AWS and Linux files, images, alert rules and dashboards |
| `notebooks/`, `docs/` | Reviewed Kaggle notebooks without outputs, documents |

Secrets, model weights, checkpoints, raw results, backups and executed notebooks are ignored by Git, so the evidence documents hold their hashes instead. Before a push: `git status`, `git diff --cached`, and `pytest tests/test_repository_hygiene.py`. An ignore rule does not protect a file that is already tracked.

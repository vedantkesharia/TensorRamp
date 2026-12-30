# Kubernetes on two machines in AWS: proposal

**Status (2026-12-29): prepared, NOT approved, nothing created.** CPU only, no GPU, no EKS, account stays on the Free plan. Scripts: `deploy/aws/kubernetes.sh`, `scripts/kubernetes_session.py`; **they have never run on a real machine.**

**What it adds to the local run:** a real network between two machines, x86-64, Ubuntu, a different Kubernetes distribution with its own enforcement of network rules, a machine that really disappears.

## Faults this session found

| Fault | Seen in | State |
|---|---|---|
| The lock file of the metrics exporter belongs to Python 3.11, the script built with 3.12 | `build` | Repaired |
| Docker attached a build record; Kubernetes then saw another image ID than the approved one | `images` | Repaired, record switched off |
| The admission policy did not know the name of the x86-64 training image: every training pod refused | `bounds` | Repaired |
| Volumes with group rights: a restarted agent refused its own key folder; PostgreSQL's data folder had the same setting | `recovery` | Repaired in both charts |
| "Insufficient cpu" for a moment after a pod had ended cost the next attempt | `reset`, twice | Repaired, the agent waits up to 10 s |
| k3s refuses a new pod's connections for a fraction of a second; every backup failed on that | `disaster` | Repaired, backup and restore wait for the database |
| **A LoRA job cut off after its last checkpoint and before its result cannot finish** | `reset`, twice | **Open**, `SECURITY_REVIEW.md` |
| Mistakes of the drill itself: the power cut came too late; a used transfer service blocked its successor | `reset`, `images` | Corrected |

A local cluster on one Mac had shown none of these.

## Frame

| | |
|---|---|
| Region, machines | `us-east-2`, one zone, two `m7i-flex.large`: 2 vCPU, 8 GiB, Ubuntu 24.04, 30 GB encrypted disk each. The tool checks again before the start that the Free plan allows the type |
| Expected | About 2 hours, **about $0.50**; the full 3 hours $0.71 by list prices, before tax |
| Limit | **3 hours, $2.** The tool refuses to start if the full time would cost $1 or more |
| Kubernetes | [k3s v1.36.6+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.36.6%2Bk3s1), the same line as locally (1.36.4). Without its proxy, load balancer and metrics server |
| Where things run | Machine 1: the Kubernetes server and all TensorRamp services, agent `one`. Machine 2: only agent `two` |
| Room on machine 1 | Services ask for 0.72 CPU and 2.9 GiB, agent 0.1 CPU, cluster DNS 0.1, one training pod 1.0: **1.92 of 2 CPUs.** Tight; if a pod finds no place, that is a result, not a reason for a larger machine |

## Downloads, by the machines, not by the Mac

| What | Size | Check |
|---|---|---|
| k3s and its own images, both machines | 278 MB each | SHA-256, fixed in the script |
| Helm 4.3.3 | 20 MB | SHA-256, fixed |
| Python packages, base images, Node.js and npm packages, CPU PyTorch, PostgreSQL, Prometheus, Grafana; machine 1 only | about 2 GB (estimate) | Lock files with hashes, images by digest |
| Ubuntu packages, both | about 0.2 GB each (estimate) | Signed by Ubuntu |

**About 3 GB together, limit 5 GB.** From the Mac go only about 1 MB of project files from a fixed list: no `.env`, key, database, evidence, document.

## Security

| | |
|---|---|
| From the Internet | **Nothing is reachable.** No SSH. Commands go through AWS Systems Manager |
| Machine 2 to machine 1 | TCP 6443 (Kubernetes) and TCP 9444 (the images, once, for ten minutes, compared by SHA-256) |
| Both ways | UDP 51820: traffic between pods, encrypted by WireGuard |
| Join token, passwords | Made on machine 1. The token travels encrypted for a one-time key of machine 2 and is deleted there after use. Nothing secret goes into a command, because AWS keeps commands for 30 days |
| Kubernetes | Its secrets encrypted at rest; "restricted" pods; closed network by default; at most 256 processes per pod |
| Rights in AWS | One role for Systems Manager; one that may only end machines with this session's tag |
| Other things in the account | **Never touched.** The tool changes only what carries this session's tag and compares the other machines before and after |

## If everything else fails

1. Three timers on each machine shut it down after 2 h 36 min, and that deletes it with its disk. They survive a restart; the machine is not reset unless they are set.
2. Six minutes later a schedule inside AWS ends it, even if the machine hangs.
3. `teardown` at any time. The Mac may be off for 1 and 2.

## Passed when

| Stage | Condition |
|---|---|
| `cluster` | Both nodes ready, traffic between them through WireGuard, secrets encrypted |
| `images` | The training image has the approved ID on both machines |
| `install` | All services ready, both agents joined with one-time invitations |
| `bounds` | Every forbidden action refused; training pods reach nothing; **k3s enforces our network rules** |
| `recovery` | Pod deleted on one machine, continued on the other from the last checkpoint, result equal to an undisturbed run |
| `restarts`, `preemption` | As locally: no second result, no double use of capacity |
| `client` | Login over HTTPS, quota, approval and a job, **by a program. Not a browser; that is shown locally** |
| `partition` | Machine 2 without network: its attempt ends, capacity stays in quarantine although the pod was deleted by force, is released only with proof, job finishes |
| `reset` | Machine 2 loses power in the middle of a job, comes back by itself, job continues with an equal result |
| `alerts` | An alert begins and ends, both by encrypted mail to a test pod; nothing leaves the cluster |
| `disaster` | Backup, loss of database and checkpoints, new installation, restore: tables and files equal |
| `reinstall`, `outside`, `timings` | Data kept over a new installation; Prometheus, Grafana, MLflow answer; times recorded |
| `remove` | Charts and k3s gone from both machines |
| Afterwards | Audit empty, other machines unchanged |

**One sample per fault. Not covered:** a GPU, several control nodes, load, a public address, a real browser, a real mail server.

**A stage that fails** may be repaired twice within the time. After 2 h 15 min nothing new is started. What did not pass is reported as not passed.

## Commands

`T=".venv/bin/python scripts/aws_gpu_experiment.py"`; in zsh run `setopt shwordsplit` first. Mac on its charger, lid open. `$` starts billing.

```sh
$T preflight                                      # the only problem named may be the missing GPU on the Free plan
$T create control --kubernetes --approved         # $
$T create worker  --kubernetes --approved         # $
.venv/bin/python scripts/kubernetes_session.py    # all stages; stops at the first failure, --from STAGE goes on
$T teardown                                       # always, also after a failure
$T audit                                          # must be empty; repeat after 10 minutes
```

Evidence: `.local/aws/kubernetes-session.json` and `kubernetes-control.tar.xz`, ignored by Git.

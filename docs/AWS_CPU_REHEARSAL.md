# Rehearsal: the whole platform on an empty Linux machine

**Status: PASSED on 2026-12-29 UTC** on one machine, removed afterwards. It answered what no container on a Mac can: a person who follows `LINUX_INSTALLATION.md` on an empty Ubuntu machine gets a working platform. No GPU. The approval for it has ended; a repetition needs a new one.

## Result

Ubuntu 24.04.5, x86-64, Python 3.12.3, Docker 29.1.3. **The first run needed one correction and therefore counts as failed.** Then user, database, volumes and built images were deleted, and the whole procedure ran again on the same machine without any correction. Only downloaded packages and base images were kept for it, so its times contain little downloading.

| Step | Second run |
|---|---|
| Packages of the system, Node.js, check | 5 s |
| Python, MLflow and frontend packages | 50 s (first run 53 s) |
| Images, with the CPU training image built for x86-64 for the first time | 17 s (first run about 1.5 minutes) |
| `setup`, `start`, `status` | 57 s |
| Whole acceptance chain | **Passed**, 151 s |
| Restart in the middle of a training job | **Passed**: systemd started everything, the job went on from a checkpoint and reached the same result |

**The chain on Linux:** HTTPS, account, tenant and quota; a worker enrolled over mutual TLS; a LoRA job of 12 steps; a second one whose worker was killed, with equal losses, evaluation and adapter bytes; MLflow; Prometheus; mail to a test receiver; backup; restore with all tables and 48 checkpoint files equal.

**Checked besides, on the first installation:**

| | Result |
|---|---|
| Hard reset without any shutdown, in the middle of a job | Data intact, job finished with the same result |
| Reachable on the machine's private address | Nothing |
| Passwords in logs, reports, system journal, process list | None found |
| Grafana | 6 dashboards, live data through its own login |
| Training container (second run) | Only a loopback network, no capabilities, unprivileged user, read-only, limits set |
| Control plane script of the GPU session | 19 of 19 checks; enrollment over the private address, revocation |

**Faults found, all fixed:**

| Fault | Would have meant |
|---|---|
| The image builders needed a Python package that is not in the lock | Installation stops. **The CUDA build would have stopped too, on the paid GPU machine** |
| A restart ends both shutdown timers | A restarted machine would run and cost without end. Now a third timer is on the disk from the first start, and `create` checks it |
| `verify` ran before the services were ready | A false alarm right after `start`. It now waits up to 90 s |
| The sleeping Mac stopped sending commands for half an hour | Lost time on a paid machine. The tool now keeps the Mac awake while it runs; the lid must stay open |

**Cost:** 1 hour 14 minutes, about **$0.13** by the list prices. Afterwards nothing was left: no machine, disk, snapshot, address, network rule or role. Other resources of the account were unchanged.

**Not shown:** a network between two machines (worker and control plane shared one), a GPU, a real mail server, a restore on a second machine, load.

## Plan

| | |
|---|---|
| Machine | One `m7i-flex.large` in `us-east-2`: 2 vCPU, 8 GiB, x86-64, Ubuntu 24.04, 30 GB encrypted disk |
| Needs a GPU quota | No |
| Hard limits, enforced by the tool | 2 hours, $1. The machine removes itself |
| Expected before the run | About 1 hour, **about $0.15**; the full 2 hours cost about $0.21, before tax |
| Reachable from outside | Nothing. No inbound rule; commands go through Systems Manager |
| Downloads onto the machine | About 2 GB: system packages, Python and Node.js packages, container images |
| Copied to the machine | The reviewed source listed by `bundle platform`, including uncommitted changes. No `.env`, key, database, evidence, document or test |

Rates: $0.0958 per hour, disk $0.08 per GB-month, address $0.005 per hour. Check them on the day.

## Steps

`T=".venv/bin/python scripts/aws_gpu_experiment.py"`, `R="bash /opt/tensorramp/src/deploy/aws/platform-rehearsal.sh"`. With zsh run `setopt shwordsplit` first. `$` starts billing.

| | Command | Must show |
|---|---|---|
| 1 | `aws login`, by you; `$T preflight` | Sign-in, prices, no leftovers. The tool lets only GPU problems pass |
| 2 `$` | `caffeinate -i $T create control --approved --platform` | Reachable, disk encrypted |
| 3 | `$T push control` | `verified_on_machine: true` |
| 4 | `$T run control "$R prepare" --timeout 900` | `apt exit=0` |
| 5 | `$T run control "$R install" --timeout 2400` | Every step `exit=0`; the list of open ports holds nothing of TensorRamp |
| 6 | `$T run control "$R accept" --timeout 900` | `acceptance exit=0` |
| 7 | `$T run control "$R service"`, `$T run control "$R reboot"`, wait a minute, `$T run control "$R after" --timeout 600` | Deadline still set; every service runs again by itself; the interrupted job has the same result. `crash` in place of `reboot` does it without a shutdown |
| 8 | `$T run control "$R collect"`, `$T pull control /srv/tensorramp/report.tar.xz .local/aws/platform-report.tar.xz` | Same SHA-256 on both sides |
| 9 | `$T teardown`, `$T audit` | Nothing remains |

## Passed when

- All steps ran without a manual correction. **Every correction is a fault of the guide:** write it down, fix the guide, and count the run as failed.
- `deployment-acceptance.json` says `passed`: HTTPS, worker over mutual TLS, a real LoRA job, a killed worker, equal result, MLflow, metrics, mail to a test receiver, backup, restore, equal files.
- After the restart everything runs without a person.

## Stop

Any failed step that is not understood within 15 minutes; more than 90 minutes in total; anything reachable from outside. Then step 9.

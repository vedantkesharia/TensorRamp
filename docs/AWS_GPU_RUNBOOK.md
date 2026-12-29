# First managed GPU session: runbook

> **On hold since 2026-12-29** by decision of the owner (0042): the account stays on the Free plan. Kept complete for a later machine with a GPU.

**Status (2026-12-29 UTC): prepared, NOT approved, not run.** Section 1 passed on a real machine without a GPU (`AWS_CPU_REHEARSAL.md`). Reasons and design: `AWS_GPU_VALIDATION_PLAN.md`. A command marked `$` starts or continues billing.

**Limits:** 4 hours from the first machine, $10 in total, stop and ask at $5. **Expected: about 3¼ hours and $2.10**; the full 4 hours cost $2.60. Running both machines costs $0.65 per hour. Before tax; check prices on the day.

## Before the day

| | Who | Done when |
|---|---|---|
| GPU quota "Running On-Demand G and VT instances", `us-east-2`: 4 vCPU | You | **Done:** 4 vCPU, checked on 2026-12-29 |
| Paid account plan. **Still the Free plan on 2026-12-29.** AWS [states](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html) that remaining credits then go on to pay the bills until they expire. Do not do it by joining an AWS Organization: then they end at once | You | `preflight` no longer names it |
| Budget alarms at $5 and $10; a phone alarm for 3 h. **No budget existed on 2026-12-29.** AWS updates them only a few times a day, so they warn late and stop nothing | You | Set |
| Mac on its charger, lid open. It slept during the rehearsal and half an hour was lost | You | - |
| Approval of this session: machines, 4 h, $10, about 4 GB of packages on the worker, copying uncommitted source | You | Written in the chat that day |
| Kaggle check of the same job | You | **Done on 2026-12-28: `passed`** (`CUDA_FIXTURE_EVIDENCE.md`). Repeat only if the job, packages or training code change |
| Tests and offline rehearsal on the final source | Agent | Both pass, same day |

## Shortcuts

In the project folder. `T` runs a command on a machine through Systems Manager. AWS keeps the text of commands for 30 days: **no secret in a command**.

```sh
T=".venv/bin/python scripts/aws_gpu_experiment.py"
C="bash /opt/tensorramp/src/deploy/aws/control-plane.sh"; W="bash /opt/tensorramp/src/deploy/aws/worker.sh"
E=/srv/tensorramp/evidence
V="cd /opt/tensorramp/src; sudo -u tensorramp env PYTHONPATH=backend:ml /opt/tensorramp/venv/bin/python"     # on the worker
GPUV="scripts/cuda_validation.py --physical-gpu-approved"
```

With zsh, run `setopt shwordsplit` first.

## 1. Control plane, about 15 minutes, $0.04

Times count from the first `create`. The rehearsal in AWS took 5 minutes for all of this.

| | Command | Must show |
|---|---|---|
| 1.1 | `aws login`, by you | - |
| 1.2 | `$T preflight` | `"problems": []`. **Otherwise stop: nothing has cost anything** |
| 1.3 `$` | `$T create control --approved` | `encrypted: true`, reachable, `deadline_on_disk` names the right time. The same for the worker in 2.1 |
| 1.4 | `$T push control` | `verified_on_machine: true` |
| 1.5 | `$T run control "$C install"` | `installed` |
| 1.6 | `A=$(.venv/bin/python -c 'import json;print(json.load(open(".local/aws/experiment.json"))["instances"]["control"]["address"])')`, then `$T run control "$C start $A"` | `All roles have exactly the intended rights`, `started` |
| 1.7 | `$T verify` | `passed: true`, 19 checks; waits up to 90 s for services that are starting. The tool refuses a GPU machine without it |

## 2. Worker, about 45 minutes

| | Command | Must show |
|---|---|---|
| 2.1 `$` | `$T create gpu --approved` | Reachable. No capacity: once more with `--zone OTHER`, then stop |
| 2.2 | `$T push gpu`; `$T run gpu "$W inspect"` | Tesla T4, **CUDA 12.8 or newer**, cgroup 2, over 40 GB free |
| 2.3 | `$T run gpu "$W install"` | `installed` |
| 2.4 | `$T run gpu "$V $GPUV host --output $E"` | `passed: true`. **Physical discovery.** Do this before the long build |
| 2.5 | `$T run --timeout 2700 gpu "$W build"` in a second terminal | `sha256:…`, the image ID. 10 to 20 minutes expected: the packages alone took 152 s on Kaggle, Docker also downloads the base image and writes the layers |
| 2.6 | Meanwhile step 3 | |
| 2.7 | `$T run gpu "$V $GPUV isolation --image-id $IMAGE --gpu $GPU --output $E"` | `passed: true`. **UUID, isolation, forced stop, release.** Otherwise stop |

## 3. Enrollment and approval, during the build

```sh
$T run gpu "$W key" > .local/aws/cert.pem
$T run control "cat > /root/cert.pem <<'X'
$(cat .local/aws/cert.pem)
X
$C invite /root/cert.pem" > .local/aws/invite.txt                 # encrypted; the first line names the agent
AGENT=$(sed -n 's/^agent //p' .local/aws/invite.txt)
$T run gpu "cat > /root/invite.pem <<'X'
$(grep -v '^agent' .local/aws/invite.txt)
X
$W enroll $A /root/invite.pem"                                    # within 15 minutes
$T run gpu "$V -m tensorramp.worker_agent gpus" > .local/aws/gpus.json
GPU=$(.venv/bin/python -c 'import json;print(json.load(open(".local/aws/gpus.json"))["devices"][0]["uuid"])')
```

After 2.5 and 2.7, with `IMAGE` from the build. **Look at `gpus.json` before approving it: exactly one T4.** The pool comes before the agent; the server refuses the agent until it exists.

```sh
$T run control "install -o tensorramp -m 600 /dev/stdin $E/approved.json <<'X'
$(cat .local/aws/gpus.json)
X
$C operate -m tensorramp.remote_admin add-pool --agent-id $AGENT --cpu-millicores 2000 --ram-bytes 8589934592 --image-id $IMAGE --store /srv/tensorramp/store --gpus $E/approved.json"
GROUP=...                                                         # printed as "group"
$T run control "$C operate deploy/aws/control.py tenant"          # TENANT
$T run control "$C close-enrollment $A"; $T close-enrollment      # restarts the server, so before the agent
$T run gpu "$V deploy/aws/probe.py network --server https://$A:9443"
$T run gpu "$W agent $A $IMAGE 5"                                 # active; waits 5 s after each checkpoint, so that there is time to interrupt
```

## 4. Jobs and drills, about 75 minutes

One at a time. Submit and look:

```sh
$T run control "$C operate $GPUV submit --group-id $GROUP --tenant-id $TENANT"     # the last line is the job ID
$T run control "$C operate deploy/aws/control.py state"                            # repeat until the wanted state
```

**The jobs are short.** Training takes a third of a second; only the 5 s pause after each checkpoint makes a job last about 70 s. From checkpoint 2 about 50 s remain for a drill, so **have its command ready before you submit**. If a drill comes too late, submit again.

**After each one, save:** `$T run control "$C operate $GPUV evidence --job-id JOB --output $E"` and `… deploy/aws/control.py timeline --job JOB`.

| | Drill | Command on the worker, after checkpoint 2 | Must show |
|---|---|---|---|
| 4.1 | Reference run, FP16 | `… probe.py sample --seconds 60` while it runs | `succeeded`; 12 checkpoints; `hardware_evidence: true`; result delivered to MLflow |
| 4.2 | Agent killed | `systemctl kill --kill-whom=main -s KILL tensorramp-agent; sleep 5; systemctl start tensorramp-agent` | Attempt 2, higher token, continues from a checkpoint; a release record for attempt 1 |
| 4.3 | Container killed | `docker kill $(docker ps -q --filter label=org.tensorramp.agent)` | The same |
| 4.4 | Connection lost | `$W block 150 $A` | The container is gone before the lease ends (30 s); **the GPU stays held** until the agent reports; then the job continues |
| 4.5 | Foreign process | `docker run -d --name foreign --network none --gpus device=$GPU $IMAGE python -c "import torch,time;x=torch.ones(1,device='cuda');time.sleep(900)"`; after the job has ended: `docker rm -f foreign` | Result accepted, GPU `quarantined` until the foreign container is gone, then released. The agent never touched it |
| 4.6 | Second job | Submit two at once | One waits. This shows the one slot of the group, not more; exclusive use of the GPU is shown in 2.7 |
| 4.7 | Old token | `control.py authority --job JOB` of 4.2, then on the worker `probe.py stale --server https://$A:9443 --authority 'JSON'` | Every operation refused |
| 4.8 | Comparison | `control.py compare --job REFERENCE --other JOB` for 4.2 to 4.4 | Same data order. **On a Kaggle T4 this job was equal bit by bit**, also after a kill. Expect the same here. A difference does not stop the session, but it must be explained |
| 4.9 | Monitoring | On the control plane as root: `cd /opt/tensorramp/src; PYTHONPATH=backend:ml /opt/tensorramp/venv/bin/python deploy/aws/control.py observe --private /srv/tensorramp > $E/observe.json`, once during a job and once at the end | GPU metrics in Prometheus and through Grafana, runs in MLflow. **Expect almost no GPU load and about 170 MB of memory**; the job is too small for more, that is no fault |

**If time is short, this order counts:** 4.1, 4.2, 4.7, 4.9, 4.4, 4.5, 4.3, 4.8, 4.6.

## 5. Finish, about 25 minutes

1. Worker: `systemctl stop tensorramp-agent; docker ps -a --filter label=org.tensorramp.agent -q; nvidia-smi` shows no container and no process.
2. Control: `control.py state` shows no reservation other than `released`.
3. `$T run control "$C operate -m tensorramp.remote_admin revoke --agent-id $AGENT"`. A `network` probe on the worker then answers 401.
4. Pack the evidence on both machines, without identity, keys, secrets or roles: `docker exec tensorramp-postgres pg_dump -U tensorramp --exclude-table-data=worker_credentials --exclude-table-data=worker_identities tensorramp_gpu > /root/db.dump` and `tar -czf /root/evidence.tgz -C /srv/tensorramp evidence`. Fetch with `$T pull ROLE /root/FILE .local/aws/FILE`; it checks the hash. About 5 MB per minute: do not fetch the Prometheus store.
5. **`$T teardown`**, `passed: true`, then **`$T audit`**, every list empty.
6. Look at the bill after 24 and 48 hours. Move `.local/aws/experiment.json` into a folder of its own.

## What the session covers

| Capability | Step | Evidence |
|---|---|---|
| Physical GPU discovery | 2.4 | `host` report, source `nvidia-smi` |
| Exact GPU UUID | 2.7, 4.1 | The same UUID in approval, reservation, container and result |
| NVIDIA container isolation | 2.7 | `isolation` report: one device visible, no network, not root |
| Resource reservation | 4.1, 4.6 | Reservations in the job evidence |
| Real FP16 LoRA | 4.1 | `hardware_evidence: true`. **Small generated model**, not Qwen |
| Checkpoints published and restored | 4.2 to 4.4 | Accepted hashes; attempt 2 starts from one |
| Recovery | 4.2 to 4.4, 4.7 | Attempts, tokens, refused old token |
| Proven stop, GPU given back | 2.7, 4.2 to 4.5 | One release record per reservation; quarantine |
| MLflow | 4.1, 4.9 | Delivered event, run in `observe` |
| Prometheus and Grafana | 4.9 | `observe` during and after a job |

**Not covered:** several GPUs, a machine that dies completely, pretrained models, QLoRA, preemption on a GPU.

## Clock

| After the first `create` | Then |
|---:|---|
| 0:15 | Control plane verified. At 0:30 without success: teardown |
| 1:15 | Isolation passed. At 1:45 without an image: teardown |
| 1:25 | First job submitted |
| 2:45 | Start no new drill |
| 3:15 | Evidence is on the Mac, teardown runs |
| 3:30 | The GPU machine removes itself |
| 3:45 | The control plane removes itself |
| 4:00 | Nothing may exist |

## Stop

| If | Then |
|---|---|
| Isolation fails, a GPU is released without a record, a result is accepted twice, an old token is accepted | **Stop everything.** Evidence, teardown |
| `inspect` shows CUDA below 12.8, or `host` fails | Teardown. Do not replace the driver |
| The build fails | Read the log. One second try only for a network error |
| FP16 overflow | Not expected after the Kaggle run, so look for a difference in packages, driver or image first. Record it; repair at home |
| GPU stays quarantined | Do not release it by hand. Evidence, teardown |
| Systems Manager is not reachable | No SSH. Teardown |
| `status` shows $5, or an unknown resource appears | Teardown, ask |
| The Mac or the network fails | The machines end by themselves. Then `teardown` and `audit` |

**Teardown always works from the record in `.local/aws/experiment.json` and the experiment's tag.** It touches nothing else in the account.

## Checked offline on 2026-12-28

`.local/aws/offline/rehearse.py` runs the packaged source with the real `start`, `verify`, `invite`, `enroll`, `operate` and `close-enrollment` on Linux containers of the Mac. Systemd, sudo and Docker are stand-ins there.

| Would have failed on the paid machine | Now |
|---|---|
| **CUDA image unreadable for the training user**, because it was built with `umask 077`. The build would have reported success after 4 GB; every job would have failed | Modes set; the check in the image runs as that user. Fault reproduced with a small image |
| **`start` stopped on every new PostgreSQL server**: the check of the roles found the standard right to enter all databases | `apply` removes it. The same fault was in Helm and in a first local setup |
| `add-pool`, `submit`, `evidence`: no documented way to the database since the restricted roles | `control-plane.sh operate` |
| The mark "control plane verified" had to be typed into a file | `verify` sets it, only on success |
| Free plan noticed only when the GPU machine was refused, with the control plane already running | Part of `preflight` |
| No second zone possible | `create gpu --zone` |
| System updates could restart Docker or change the driver during a drill | Turned off at `install` |

| Checked without finding a fault | How |
|---|---|
| GPU request and isolation check | Real Docker 29, container created and inspected, never started |
| GPU claim, training, crash, resume, release, foreign process under the restricted scheduler role | Real server and agent, **simulated GPU**; 2 passed, no statement refused |
| The exact job in FP16 with the exact packages, killed and resumed | **Real T4 on Kaggle, by hand:** passed (`CUDA_FIXTURE_EVIDENCE.md`) |
| Control plane checks | 18 of 19; the last asks for Python 3.12, the local image has 3.11 |

## Learned on a real machine on 2026-12-29

- **The CUDA image build would have failed at 2.5**, with both machines running: its script needed a package that is not in the lock. Fixed; a test now allows only locked packages.
- **After a restart both shutdown timers were gone.** Now a third one is on the disk from the first start.
- `verify` failed when it ran right after `start`. It waits now.
- Real numbers for section 1: `install` 44 s, `start` 12 s, `verify` 13 s. Docker, systemd, TLS 1.3, encrypted invitation, enrollment over the private address and revocation worked.

**With time left, before 2:45:** repeat 4.2 and 4.4 once each. One pass of a recovery drill can be luck; two cost about $0.10 more.

## Remaining risks, largest first

| Risk | Found at | If it happens |
|---|---|---|
| Paid plan missing, or AWS has no T4 free in this zone | 1.2, 2.1 | Without the plan nothing has cost anything. Without capacity: another zone, then stop; about $0.05 |
| **The agent cannot see GPU processes or match them to the container.** Proof of release depends on it; tested only with invented process lists | 2.7 | Stop. About $0.70 spent by then |
| NVIDIA runtime together with our limits: read-only, no network, no privileges, other user, 8 GiB of memory | 2.7 | Stop |
| Docker build on x86: base image, image size, time | 2.5 | One second try for a network error |
| `nvidia-smi` of driver 595 differs from what was seen (580) | 2.4 | Stop before the build; about $0.20 |
| systemd unit of the worker never ran on a real machine. Those of the control plane did | 3 | Read the log; repair at home if it is not obvious |
| First start of a container from a cold disk is slow | 4.1 | The agent waits 120 s for the first message, then 5 s between messages. Kaggle: at most 0.8 s |
| First TLS connection between two machines | 3 | Check the security group with `$T status`; no SSH |

**Step 2.7 decides.** If isolation passes, the rest is managed behaviour that was rehearsed with simulated GPUs.

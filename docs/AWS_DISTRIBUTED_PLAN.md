# Session with two machines: control plane and worker

**Status: run once on 2026-12-29, 21:22 to 21:41 UTC. Every stage passed at the first attempt; everything was removed.** CPU only, no GPU. The approval for it has ended; another session needs a new one.

It answers what the rehearsal on one machine (`AWS_CPU_REHEARSAL.md`) could not: everything between control plane and worker holds over a real network, and a backup works on a different machine.

## Results

Two `m7i-flex.large` in one zone. **One sample per fault**, a small generated model, 40 steps with a checkpoint every 2 steps and a pause of 1 s after each. Times are from the control plane's own records.

| Fault, after step 6 | Attempts | Training again after | Capacity released after the end of the attempt | Result |
|---|---|---|---|---|
| Agent killed | `agent_restarted`, `succeeded` | 5.6 s after the failure was recorded | 0.64 s | Equal |
| Container killed | `workload_failed`, `succeeded` | 4.9 s after the failure was recorded | 0.12 s | Equal |
| 10 s without network | `succeeded` | No interruption | – | Equal |
| 180 s without network | `lease_expired`, `succeeded` | 4.3 s after the release | **155 s, on purpose:** quarantined 60 s after the expiry, released only when the worker was back and proved the end | Equal |
| **Whole worker machine reset**, after step 28 | `lease_expired`, `succeeded` | 10.9 s after the release | 73 s; the operator's script started the agent again | Equal |

"Equal" means the same losses, evaluation and adapter as the undisturbed job. Reading a checkpoint back took 8 ms, 27 ms after the reset. No job was ever in two places; at the end all 11 reservations were released.

| Check | Measured |
|---|---|
| Lease ran out | 28 and 29 s after the last accepted checkpoint |
| Agent without control plane | Ended its container by itself after about 30 s |
| Late renewal, checkpoint, result | All refused (404) |
| Transport | TLS 1.3. Connection 0.25 ms, with TLS 1.8 ms; authenticated request 6.0 ms, 95th percentile 9.9 ms (120 requests) |
| HTTPS console from the other machine | Answers; 401 without login; a client without our authority does not trust it; nine other ports closed |
| Quota and scheduling | A job above the quota refused (422). Two jobs, room for one: ran one after the other |
| MLflow | One run per result, none twice: 6 before the added drill, all 7 delivered after it |
| Alert `TensorRampRemoteAgentSilent` | **Began 21:34:54, ended 21:35:54 UTC**, both in the receiver's journal |
| Grafana | Answered with the connected worker |
| Restore on the other machine | 480 checkpoint files, six tables and MLflow equal; login works. 55 s with transfer |
| Installation | 4 min 24 s, both machines at once |
| Deadline | Active on both machines, **still active after the reset**; both schedules in AWS enabled |
| Cost, downloads | **About $0.07** by list prices, the bill comes later. 3.98 GB received by both machines, including what they sent each other |
| Removal | Audit empty; a second look by hand found no machine, disk, address, group, schedule, role or bucket of the session. Other machines in the account unchanged |

**Limits:** one worker, one zone, one sample per fault. Jobs were submitted by a script over HTTPS, **not by a person in a browser**. The machine reset and the end of the alert were checked by hand-written additions, `.local/aws/worker_reset.py` and `measure.sh`; the stage `seen` has the second one built in since. After a restart the agent did not start by itself: its test service is not enabled at boot.

## Frame that was approved

| | |
|---|---|
| Machines | Two `m7i-flex.large` in one zone of `us-east-2`: 2 vCPU, 8 GiB, x86-64, Ubuntu 24.04, 30 GB encrypted disk each. AWS lists the type as eligible for this account (checked on 2026-12-29) |
| Expected | 1 to 1½ hours, **about $0.40**; the full 3 hours $0.71 by list prices, before tax |
| Limit | 3 hours, **$2**. The tool refuses to start if the full time would cost $1 or more |
| End without anybody | Three timers on each machine at 2 h 36 min; a schedule in AWS that terminates it 6 minutes later |
| Reachable from outside | Nothing. The worker may reach three ports of the control plane: 9443 (work), 9444 (enrollment, then two file transfers), 3443 (console). The control plane never connects to the worker. Each machine has a public address for its own downloads |
| Downloads | About 2 GB per machine, 4 GB in all |
| Copied | The files of `bundle platform`, including uncommitted ones; no `.env`, key, database, evidence, document |
| Rights in AWS | One role for Systems Manager; one that may only terminate machines with this session's tag |

## What is tried

| Requirement | Stage | Passed when |
|---|---|---|
| Enrollment, mutual TLS between machines | `enroll`, `network` | Joined over 9444; the invitation works once; TLS 1.3; times recorded |
| Console over HTTPS from the other machine | `console` | Page answers, jobs refuse without login, certificate unknown to strangers, nine other ports closed |
| Submission through the console, quota | `baseline` | Jobs submitted with login over HTTPS **by a client on the control machine**; a job above the quota is refused |
| Scheduling by resources | `baseline` | Two jobs, room for one: never at the same time |
| CPU LoRA, checkpoints across machines | `baseline` | 40 steps, 20 checkpoints per job, equal results |
| Worker process killed | `agent` | Second attempt continues from the last accepted checkpoint; result equals the undisturbed job |
| Container killed | `container` | The same |
| Short loss of the network, 10 s | `short` | The same attempt goes on |
| Long loss, 180 s | `long` | The agent ends its container by itself before the lease is over; attempt `expired`; capacity in **quarantine**; the alert fires; after the return: proof, release, second attempt, equal result |
| Late messages | `stale` | Renewal, checkpoint and result of the ended attempt refused; no files left on the worker |
| Results, MLflow, Prometheus, Grafana | `seen` | One run per result; the worker visible through Grafana; the alert began and ended |
| Backup and restore between machines | `restore` | Encrypted for the other machine; tables, checkpoint files and MLflow equal; sign-in works; old worker identity void |

**Not covered:** a GPU, a real mail server, a restart of the control machine (done in the rehearsal before), a public address, a real browser, load, a worker that never returns.

## Commands

`T=".venv/bin/python scripts/aws_gpu_experiment.py"`; in zsh run `setopt shwordsplit` first. Mac on its charger, lid open. `$` starts billing.

```sh
$T preflight                                       # the only problem named may be the missing GPU on the Free plan
$T create control --distributed --approved         # $
$T create worker  --distributed --approved         # $
.venv/bin/python scripts/distributed_session.py    # all stages; stops at the first failure, --from STAGE goes on
$T close-enrollment
$T teardown
$T audit
```

- After a failure: `$T run control|worker "journalctl -u tensorramp-agent -n 50 --no-pager"` or the logs in `.local/platform`. Repair, then `--from STAGE`. **If no cause is found within 30 minutes: teardown.**
- `$T status` shows time and cost. An old finished record in `.local/aws/experiment.json` must be moved away first.
- The training image is built on the control machine and handed to the worker, checked by SHA-256, so that both have the same ID. The backup travels encrypted for a key that only the worker machine has.
- Commands stay visible in the AWS account for 30 days, so none holds a secret.

## The trial on one computer

```sh
.venv/bin/python scripts/distributed_acceptance.py local      # about 7 minutes; separate environments, removed afterwards
```

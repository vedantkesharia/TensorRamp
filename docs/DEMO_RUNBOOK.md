# Demonstration and video: runbook

**Status (2026-12-31): environment prepared and running, ready for a rehearsal by a person. A script clicked through scenes 1 and 3 to 6, and opened the pages of the others, on the final code with all repairs, without an error. NOT recorded.** Recording comes after Codex has confirmed the last two repairs (R5) and that rehearsal, and only with the owner's word. Release criterion R9 is met only when the video has been **rehearsed, recorded and reviewed**: `RELEASE_PLAN.md`.

**One rule above all: what is on the screen happens, or is called a recording.** No cut inside the recovery scene, no invented number, no replayed animation presented as live.

## What the viewer must understand

| Said and shown as | Applies to |
|---|---|
| **Live, managed by TensorRamp, on a CPU** | The job of the video: real service, real container, real checkpoints. The model is tiny and has random weights: **it shows the path, not model quality** |
| **Recorded, run by hand on Kaggle GPUs** | LoRA against QLoRA, vLLM benchmark, FP16 recovery. TensorRamp did not start them |
| **Recorded, AWS, CPU** | Two machines, 2026-12-29, **on the code before the review** |
| **Recorded, Kubernetes, CPU** | Local cluster of three node containers, 2026-12-31, on the present code; two AWS machines with k3s, 2026-12-30, **on the code before the review** |
| **Simulated** | GPU reservation and quarantine. In the video only as part of the limitations |

## Environment

`scripts/demo.py` runs a second platform, `demo`, beside the daily one: own database, accounts, ports, files, worker, Prometheus and Grafana. At the start it copies the registered experiments out of development, **reading only**; accounts are not used from there. Nothing in the video changes the development data.

| Service | Address on this computer |
|---|---|
| Landing page, console | `http://127.0.0.1:3150` |
| MLflow | `http://127.0.0.1:5150` |
| Grafana, user `admin` | `http://127.0.0.1:3050` |

## What changed on 2026-12-30

- **MLflow asks for a password.** Sign in before recording. Show the list of runs and the metrics of one run. **Do not open *Artifacts*:** that way is closed on purpose and shows an error or nothing.
- **A fresh demo environment was prepared on 2026-12-31 on the final code and runs.** After Docker or the Mac was restarted, Prometheus and Grafana of the demo are gone: `remove`, then `prepare`. Account `presenter`; its password is in the private file `.local/demo-private/presenter-password`. No worker has joined yet: that is scene 3. Skip step 4 below for the first rehearsal; after it, `remove` and `prepare`.
- **Wait 15 seconds between the approval (scene 4) and *Submit job* (scene 5).** The scheduler first needs fresh numbers from the new worker. A job sent after 3 s waited 13 s.
- **Say about AWS that it was an earlier state of the code.** The present code ran on this Mac and in a local cluster.
- **Do not say** that no wrong image can ever start (say: "a wrong image never gets the data"), that MLflow gets everything exactly once, or that no serious vulnerability is left.
- **One sentence may be added in scene 11,** because it is true and asked for: "We trust the administrators of our worker machines. A hostile one could falsify its own jobs."
- **Do not say** that the review was a security audit, or that the corrected code ran on AWS.

**Rehearse once in full before recording,** and compare the times below. If a step shows something else, correct this page first.

## Before the recording

1. Mac on its charger, *Do not disturb* on, notifications off, other programs closed. About 4 GB of free memory for Docker.
2. A new browser profile without bookmarks, extensions, history or saved passwords. Window 1600 × 900, zoom 100 %, light mode. **Record the browser window or a region, never the whole desktop.**
3. A terminal with large type, an empty scrollback and a short prompt that shows no name and no folder: `PS1='$ '`. In it, go to the project folder **before** recording.
4. Prepare the platform. The password is typed blind and appears nowhere:

```sh
caffeinate -i sh                                   # keeps the Mac awake; leave it open
.venv/bin/python scripts/demo.py remove            # only if an old demo exists; deletes that demo and nothing else
.venv/bin/python scripts/demo.py prepare           # about 1 minute; asks for a new password for "presenter"
```

5. Sign in to Grafana and MLflow in two further tabs, choose the last 15 minutes and the environment `demo`. Do this **before** recording, so that no password is ever filmed. The Grafana password is in the private file `.local/platform/demo/monitoring/grafana-password`, that of MLflow (user `tensorramp`) in `.local/platform/demo/mlflow-password`.
6. `.venv/bin/python scripts/demo.py check` after scene 3 shows whether everything answers.

**Tabs, in this order, open before the recording:**

| Tab | Address | Shows at the start |
|---|---|---|
| 1 | `http://127.0.0.1:3150` | Landing page, top. **Reload just before scene 1:** the recovery picture draws itself once |
| 2 | `http://127.0.0.1:3150/login` | Empty login form |
| 3 | `http://127.0.0.1:5150` | MLflow, list of experiments |
| 4 | `http://127.0.0.1:3050` | Grafana, signed in, *Control plane*, last 15 minutes, environment `demo` |
| 5 | `http://127.0.0.1:3050` | Grafana, *Remote workers* |

**Never in the picture:** passwords, private keys, invitation files, `.env`, `.local`, the folder with your name, e-mail addresses, the AWS console, account numbers, instance IDs. `demo.py` prints none of them.

## Storyboard, 7 minutes

Times are targets for the finished video. "Hold" means: stop moving the mouse.

| | Scene | Time | On the screen |
|---|---|---|---|
| 1 | The promise | 0:00–0:25 | Landing page, top. Scroll to the recovery picture |
| 2 | How it is built | 0:25–1:00 | *Architecture* on the landing page |
| 3 | A worker joins | 1:00–1:35 | Terminal: `demo.py invite`. Then the console: login, *Overview* |
| 4 | Tenant, quota, approval | 1:35–2:15 | *Tenants and targets*: new tenant, then approve the worker. *Workers and resources* |
| 5 | A LoRA job from the browser | 2:15–2:55 | *Training jobs*, *New job*, four steps, submit |
| 6 | It runs, it breaks, it recovers | 2:55–4:15 | Job page and terminal side by side: `demo.py kill-container` |
| 7 | The result | 4:15–4:50 | Loss, checkpoints, attempts, *Released*; then *Workers*: nothing reserved |
| 8 | Seen from outside | 4:50–5:30 | MLflow run; Grafana *Control plane* and *Remote workers* |
| 9 | Real GPUs, by hand | 5:30–6:05 | *Experiments*, *Inference* |
| 10 | Two machines, a cluster | 6:05–6:35 | Landing page *Evidence*; *Checkpoints and recovery* |
| 11 | What is missing | 6:35–7:00 | *New job*, list "Not available"; closing picture |

## Narration

Calm, about 130 words a minute. Text in brackets is an instruction.

**1.** "Training jobs run for hours, and machines fail. TensorRamp is a platform that loses the worker and keeps the training. Everything you will see live runs on this computer, on the CPU. Recorded results are named as such."

**2.** "PostgreSQL holds the truth: jobs, reservations, checkpoints. A scheduler decides what runs. Workers are separate programs. They connect over mutual TLS and prove who they are with every request. MLflow, Prometheus and Grafana look on, but decide nothing."

**3.** "A new worker needs an invitation. It is valid once, for fifteen minutes. [run `invite`] The worker makes its own key, which never leaves it. Then enrollment closes. In the console we now see what is still missing before a job can run."

**4.** "A tenant gets a name and a limit: one job, one core, two gigabytes. The worker offers its capacity, but offering is not enough. An administrator has to approve it. [approve] Now there is one worker with one free core. It is real hardware; simulated hardware would be listed apart."

**5.** "We submit a LoRA job. The model is tiny and has random weights, because this shows the platform, not a good model. One hundred steps, a checkpoint every five. Submitting reserves nothing. The scheduler decides."

**6.** "The job got its reservation and a container of its own, without a network. Every mark is a checkpoint that the control plane has checked, file by file. [at about 40 of 100] Now I kill the container. [run `kill-container`, hold] The attempt has failed. The core is released only after the container is proven gone. A second attempt starts with a higher number, the fencing token, and any late message of the first one is refused. It continues from the last checkpoint. Not from zero."

**7.** "Done. The loss falls; its curve arrives with the result. Two attempts, one result. Both reservations are released, and the core is free again."

**8.** "The same job from outside. MLflow has exactly one run for it. In Grafana we see the queue, the reservation and the worker. And the alert for the failed attempt fired, as it should."

**9.** "These results come from real GPUs, and they were run by hand on Kaggle, not by TensorRamp. LoRA against QLoRA on a Tesla T4: here QLoRA was slower and saved no memory at this small size. And vLLM: serving our adapter cost more than half of the throughput."

**10.** "An earlier version ran with control plane and worker on two machines in AWS, on CPUs. We cut the network for three minutes and reset the whole worker. Each time the job ended with exactly the same result. We repeated that with Kubernetes on two machines: a deleted pod continued on the other one, and we deleted the whole database and brought it back from the backup. That run found faults which one computer had never shown."

**11.** "And what is missing? TensorRamp has never managed a job on a real GPU. The code for it exists and is tested with simulated GPUs only. That is the next step. Thank you."

## Commands and clicks

| Scene | Do |
|---|---|
| 3 | `.venv/bin/python scripts/demo.py invite`, then sign in as `presenter`. **Cut the typing of the password** |
| 4 | *Tenants and targets* → *New tenant*: `Applied research`, 1 job, 1 core, 2 GiB → *Create tenant*. *Execution targets* → *Approve Remote CPU worker* → *Approve target* |
| 5 | *New job* → *LoRA on a generated model*. Optimizer steps `100`, Learning rate `0.01`, LoRA rank `16`, LoRA alpha `64`, LoRA dropout `0`, Save a checkpoint every `5`. → *Continue*: 1 core, 1 GiB → *Review* → *Submit job* |
| 6 | At about 40 of 100: `.venv/bin/python scripts/demo.py kill-container` |
| 6, longer version | `scripts/demo.py kill-agent` with a second job: the whole worker program is killed and started again |
| 8 | Reload MLflow and Grafana. **MLflow opens the empty experiment "Default":** choose `TensorRamp/` with the first characters of the job's ID, which stands under the title of the job page. MLflow shows the run a few seconds after the job ended, Prometheus reads every 15 s |

## Measured in the rehearsal

A script clicked through scenes 1 to 10 in Chrome on 2026-12-29, twice; the table shows the second run, on the final code. **That was no recording and no rehearsal by a person.**

| Moment | Seconds after *Submit job* |
|---|---:|
| First checkpoint visible | 2.3 |
| Step 40 of 100, container killed | 21 |
| Finished, loss curve visible | 57 |
| Same job without a failure, checkpoint every 10 steps | about 27 |

- The loss went from 2.63 to 2.47. Its axis does not start at zero, and the page says so.
- Every page answered in about a second, without an error in the browser. `prepare` took about 30 s, `invite` about 10 s.
- **So scene 6 has 57 s of real time for 80 s of film: speak first, then submit, or hold longer on the timeline of both attempts.**
- Scene 3 (`invite`) and scene 4 were tried separately, `kill-agent` not yet.

- **One alert fires because of the kill,** `TensorRampJobsFailed`, for about 15 minutes: Grafana and the console show it. Say so; it is genuine. `TensorRampAlertDelivery` means that the platform was restarted some minutes ago: wait until it ends before recording.

**Expected on the screen:** `invite` ends with "Agent runs. Capacity offered: 1 core, 2 GiB"; `kill-container` prints "Training container … killed. Last accepted checkpoint: step …". The job page then shows *Failed* for attempt 1, *continues from step …* for attempt 2, and at the end *Succeeded* with two released reservations.

**On the corrected code (2026-12-30, one run by script):** first checkpoint after 8.4 s, container killed at 24 s, finished at 59 s. The first checkpoint came later than before (2.3 s), because the worker had only just been approved: wait a few seconds after the approval.

**On the present code (2026-12-31, by script):**

| Seconds after *Submit job* | 3 s after the approval | Worker ready |
|---|---:|---:|
| First checkpoint visible | 18.5 | 4.3 to 6.4 |
| Container killed at step 40 | 32.8 | 20.6 |
| Finished | 66.5 | 52 to 54 |

## Highlight, 75 seconds

Cut only from the same recording as the long video. No new claims, no music over the narration, and the caption "CPU, live" or "recorded" stays visible.

| Time | Picture, scene of the long video | Spoken |
|---|---|---|
| 0:00–0:08 | Landing page, headline and recovery picture (1) | "Machines fail in the middle of training. TensorRamp loses the worker and keeps the training." |
| 0:08–0:18 | *Review*, then *Submit job* (5) | "A LoRA job, submitted in the browser. The scheduler reserves a real worker, on the CPU." |
| 0:18–0:40 | Checkpoints appear; terminal: `kill-container`; attempt 1 fails (6). **Uncut** | "Every mark is a verified checkpoint. Now I kill the container. The core is released only after the container is proven gone." |
| 0:40–0:52 | Attempt 2, "continues from step …", then *Succeeded* and the loss curve (6, 7). One cut, marked "about 20 seconds later" | "The second attempt continues from the last checkpoint. Late messages of the first are refused." |
| 0:52–1:02 | MLflow run, Grafana (8) | "One result, in PostgreSQL and in MLflow, watched by Prometheus." |
| 1:02–1:10 | *Inference* with "Real GPU, run by hand" (9) | "Benchmarks on real GPUs were run by hand on Kaggle." |
| 1:10–1:15 | Closing picture with the limits (11) | "Managing a physical GPU is still to be shown." |

## Pictures to keep

Take them during the final rehearsal, 1600 × 900, light mode, into the ignored folder `recordings/`:

1. Landing page, top. 2. Architecture. 3. *Overview* with "Ready to run jobs". 4. New tenant. 5. Approval dialog. 6. Review before submitting. 7. Job running, with checkpoints. 8. **Both attempts, "continues from step …"**: the main picture. 9. Loss curve and files of the checkpoint. 10. MLflow run. 11. Grafana control plane. 12. vLLM throughput with "run by hand". 13. AWS and Kubernetes evidence. 14. "Not available" list.

## If a step fails

**Stop the recording, say nothing false, repeat the scene from its beginning.** Scenes 1–2, 3–4, 5–7 and 8–11 can be recorded separately. Never join two halves of different jobs.

| What happens | Do |
|---|---|
| `kill-container` says there is no checkpoint yet, or no job | Wait a few seconds, or submit again |
| The job ended before it was killed | Submit it again. The old one stays visible, which is honest |
| Job waits | Its page names the reason: approval, quota, or a worker that is away |
| Worker away | `demo.py check`. If `agent` is false, `demo.py kill-agent` does not help: remove and prepare again, about 2 minutes |
| Invitation expired, or `invite` stopped half-way | Remove and prepare again |
| MLflow shows nothing | Up to 10 s of patience, then `sh scripts/tensorramp.sh --environment demo status` |
| Grafana shows nothing | Check the environment `demo` and the time range; wait 15 s |
| A page shows an error | Reload once. If it stays: stop, look into `.local/platform/demo/logs`, not in the picture |
| Anything secret was filmed | **Delete that recording completely** and change what was visible. Blurring is not enough |

## Longer walkthrough, optional, 15 to 20 minutes

The same scenes, plus: `kill-agent`; a job above the quota and its refusal; cancelling; two jobs that wait for one core; the audit trail; the HTTPS console; backup and restore into `restored`; reading one fencing refusal in the code.

## After the recording

1. Watch it completely, once without sound (secrets, names, paths) and once with a second person (is anything unclear or overstated?).
2. Compare every spoken number with its source: `QLORA_COMPARISON_EVIDENCE.md`, `VLLM_KAGGLE_EVIDENCE.md`, `AWS_DISTRIBUTED_PLAN.md`, `AWS_KUBERNETES_PLAN.md`, `KUBERNETES_RUNBOOK.md`.
3. **Clean up:** `.venv/bin/python scripts/demo.py remove` stops the demo and deletes its database, files, containers and passwords, nothing else. `sh scripts/tensorramp.sh status` shows that the daily platform is untouched. End `caffeinate` with `exit`. Raw material stays in the ignored `recordings/`; video files are ignored everywhere in the repository.
4. The owner decides whether and where it is published.

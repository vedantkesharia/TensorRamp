# Demonstration and video: runbook

**Status (2026-12-31): environment prepared on the approved code and running. Every scene was clicked through by script twice that evening, without an error in the browser. NOT yet rehearsed by a person, NOT recorded.** Release criterion R9 (`RELEASE_PLAN.md`) is met only when the video has been rehearsed, recorded and reviewed. Recording and publishing are the owner's decision.

**One rule above all: what is on the screen happens, or is called a recording.** No cut inside the recovery scene, no invented number.

| Said and shown as | Applies to |
|---|---|
| **Live, managed by TensorRamp, on a CPU** | The job of the video: real service, container and checkpoints. The model is tiny with random weights: **it shows the path, not model quality** |
| **Recorded, run by hand on Kaggle GPUs** | LoRA against QLoRA, vLLM with its KV cache, FP16 recovery. TensorRamp did not start them; it checked and registered the files |
| **Recorded, AWS, CPU** | Two machines, 2026-12-29; two machines with k3s, 2026-12-30. **An earlier state of the code** |
| **Recorded, local Kubernetes, CPU** | Three node containers on one Mac, last on 2026-12-31, on the approved code |
| **Simulated** | Exclusive GPU reservation and quarantine |

## 1. Prepare, camera off (about 15 minutes)

`scripts/demo.py` runs a second platform beside the daily one, with its own database, account, ports, worker, Prometheus and Grafana. It copies the registered experiments from development, reading only.

**1.1 Computer.** Charger in. *Do not disturb* on. Quit mail, chat, calendar and clipboard managers. Docker Desktop must run, with about 4 GB free.

**1.2 Terminal A, never filmed.** In the project folder:

```sh
caffeinate -di &                              # keeps Mac and screen awake; `kill %1` ends it
.venv/bin/python scripts/demo.py check        # everything true, except "agent": it joins in scene 3
```

If a worker has already joined (after every rehearsal), or if Docker or the Mac was restarted, start afresh. About one minute; it deletes the old demo and nothing else:

```sh
.venv/bin/python scripts/demo.py remove
.venv/bin/python scripts/demo.py prepare --password-stdin < .local/demo-private/presenter-password
```

This keeps the password of `presenter`. **Those of Grafana and MLflow are new each time:** sign in again.

**1.3 Terminal B, filmed.** A new window, large type (18 pt or more), about 100 × 10 characters. Go to the project folder, then hide name and folder:

```sh
PROMPT='$ '; printf '\033]0;TensorRamp\007'; clear
```

Look at the title bar of the window: if it still shows your name or a folder, leave it outside the recorded region.

**1.4 Browser.** Chrome, profile menu → *Guest*: no bookmarks, extensions, history or name. Window 1600 × 900 or the largest 16:9 size that fits, zoom 100 %, light mode. If Chrome offers to save a password: *Never*.

**1.5 Tabs, in this order.** Copy passwords from terminal A; nothing is shown:

```sh
tr -d '\n' < .local/platform/demo/mlflow-password | pbcopy                 # tab 3, user: tensorramp
tr -d '\n' < .local/platform/demo/monitoring/grafana-password | pbcopy    # tab 4, user: admin
tr -d '\n' < .local/demo-private/presenter-password | pbcopy              # last: tab 2, during scene 3
```

| Tab | Address | Must show before you start |
|---|---|---|
| 1 | `http://127.0.0.1:3150` | Landing page, top |
| 2 | `http://127.0.0.1:3150/login` | *Sign in*, empty. **Do not sign in yet** |
| 3 | `http://127.0.0.1:5150` | MLflow, signed in, empty experiment *Default* |
| 4 | `http://127.0.0.1:3050/d/tensorramp-reliability?from=now-15m&to=now&var-environment=demo&kiosk` | Grafana, signed in, *Collection* OK. Sign in at `http://127.0.0.1:3050/login` first, then open this address |
| 5 | `http://127.0.0.1:9150/targets` | Prometheus, four targets, all *UP* |

**1.6 Recorder.** `Cmd+Shift+5` → *Record Selected Portion*, exactly around the page of the browser: without the menu bar, the Dock and, best, without the tab strip. *Options:* your microphone, *Show Mouse Clicks*, save to the ignored folder `recordings/`. Record ten seconds, play them, check sound and sharpness.

**1.7 Terminal B lies over the lower third of the recorded region.** `Cmd+Tab` brings it to the front and hides it again.

## 2. The video, about 7½ minutes

Say the text calmly, about 140 words a minute. **Hold** means: stop moving the mouse. Commands go into terminal B. Scenes 1–2, 3–4, 5–7 and 8–12 may be recorded as separate pieces; 5–7 must be one piece.

### Scene 1: the promise (0:00–0:25) · tab 1

| Do | You see |
|---|---|
| Reload the page | "Lose the worker. Keep the training." The recovery picture draws itself once |
| Hold | Two attempts, "continues from step 2" |

> "Training jobs run for hours, and machines fail. TensorRamp is a control plane for machine learning jobs that loses the worker and keeps the training. What you see live today runs on this computer, on the CPU. Recorded results are named as recorded."

### Scene 2: architecture (0:25–1:00) · tab 1

| Do | You see |
|---|---|
| Click *Architecture* at the top | "One database decides. Workers only ask." and the diagram |
| Point at PostgreSQL, *Scheduler*, *Worker gateway*, *Worker agent* | |

> "PostgreSQL holds the truth: every job, lease and reservation. The scheduler decides what runs. Workers are separate programs without access to the database. They connect over mutual TLS, and each message must carry a valid lease and token. Training runs in its own container, without a network. MLflow, Prometheus and Grafana watch, but decide nothing."

### Scene 3: sign in, a worker joins (1:00–1:40) · tab 2, terminal B

| Do | You see |
|---|---|
| Name `presenter`, paste the password, *Sign in* | Only dots. Then *Overview*: "4 steps are missing before jobs can run" |
| Terminal: `.venv/bin/python scripts/demo.py invite` | After about 6 s, last line: "Agent runs. Capacity offered: 1 core, 2 GiB. An administrator must now approve it in the console" |

> "This is the operations console. It has accounts, roles, and a log of every change. It also says what is still missing before a job can run. First, a worker. Its invitation is valid once, for fifteen minutes. The worker makes its own private key, which never leaves it. Then enrollment closes again."

**Do not return to *Overview* or stop at *Service: Stopped* now.** Those lines describe a worker service on this machine, not the remote worker that has just joined.

### Scene 4: tenant, quota, approval (1:40–2:30) · tab 2

| Do | You see |
|---|---|
| Left: *Tenants and targets* → *New tenant* | The form |
| Name `Applied research`, Jobs at the same time `1`, CPU cores `1`, Memory in GiB `2` → *Create tenant* | "Saved." and the tenant with its limits |
| Above: *Execution targets* → *Approve* → *Approve target* | *Waits for approval* becomes *Approved* |
| Left: *Workers and resources* | First *Unhealthy* and "none usable" |
| **Wait about 20 s after the approval**, until *Healthy* and "1 of 1 known" | Speak meanwhile, or cut the wait |

> "A tenant gets a quota: one job, one core, two gigabytes. The worker has offered its capacity, but offering is not enough: an administrator approves it. [approve, open Workers] A new worker counts only after a fresh health report. Until then, nothing is scheduled on it. [Healthy] Now there is one usable worker with one free core. Simulated hardware would be listed apart."

### Scene 5: submit a real job (2:30–3:10) · tab 2

**Before *Submit job*, type `.venv/bin/python scripts/demo.py kill-container` in terminal B, without Enter.**

| Do | You see |
|---|---|
| Left: *Training jobs* → *New job* | Two workloads and the list *Not available* |
| *LoRA on a generated model* → *Continue* | Settings |
| Optimizer steps `100`, Learning rate `0.01`, LoRA rank `16`, LoRA alpha `64`, LoRA dropout `0`, Save a checkpoint every `5` → *Continue* | Resources: 1 core, 1 GiB. Leave them → *Review* |
| Hold two seconds on *Check and submit* | "Checkpoints 20, every 5 steps" |
| *Submit job* | The job page, *Queued*, a moment later *Running* |

> "We submit a LoRA training job. The model is tiny and has random weights, because this shows the platform, not a good model. One hundred steps, a checkpoint every five. Submitting reserves nothing. The scheduler checks quota, capacity and health, and then reserves everything in one transaction."

### Scene 6: it runs, it breaks, it recovers (3:10–4:20) · tab 2, terminal B. **No cut**

| Seconds after *Submit job* | Do | You see |
|---:|---|---|
| 5 | Scroll until *Execution* is at the top | First diamond: a checkpoint |
| about 20 | At step 40: `Cmd+Tab`, Enter, `Cmd+Tab` | "Training container … killed. Last accepted checkpoint: step 40" |
| 23–27 | **Hold** | Attempt 1 *Failed*. Attempt 2 *Running*, "continues from step 40" |
| 52–54 | Hold | Attempt 2 *Succeeded* |

> "The job has its reservation and its own container. Each diamond is a checkpoint, and it counts only after the control plane has verified the hash of every file. [step 40] Now I kill the container. [Enter, two seconds of silence] The first attempt has failed. Its core is given back only after the container is proven gone. The second attempt gets a higher number, the fencing token, so a late message from the first one is refused. And it continues from the last checkpoint, not from zero."

The kill works from step 5 to about step 90; a different step is fine, say the one on the screen.

### Scene 7: the result (4:20–4:50) · tab 2

| Do | You see |
|---|---|
| Scroll to the top | *Succeeded*, 100 of 100 steps, the loss curve, the files with their hashes |
| Left: *Workers and resources* | CPU cores "0 of 1": the core is free again |

> "Finished. Two attempts, one result. The training loss falls from about 2.63 to 2.47, across the interruption. The files of the final checkpoint are listed with their hashes. And the worker is free again: nothing stays reserved."

### Scene 8: MLflow (4:50–5:10) · tab 3

| Do | You see |
|---|---|
| Reload. Left: the experiment `TensorRamp/` with the first characters of the job's ID (under the title of the job page) | One run, `managed-…` |
| Click the run, then **at once** *Model metrics* | |
| Type `loss` into *Search metric charts* | `training.loss`, the same curve |

> "The result was delivered to MLflow through an outbox in the database, so an outage of the tracking server loses nothing. One job, one run, the same curve."

**Never scroll on the run's *Overview*, never open *Artifacts*, never point at the ⓘ beside an experiment's name. They show folders of this computer, with your user name.** Best: open the run during a pause and start this piece on *Model metrics*.

### Scene 9: Prometheus and Grafana (5:10–5:35) · tabs 5, 4

| Do | You see |
|---|---|
| Tab 5, hold two seconds | Four targets, *UP* |
| Tab 4 | *Finished attempts per minute*: one failed, one succeeded. *TensorRamp alerts firing*: **1** |

> "Prometheus reads the platform through an account that can only read. Grafana shows the failed and the succeeded attempt. No lease was lost, nothing is quarantined. And one alert is firing. That is correct: an attempt did fail."

### Scene 10: real GPUs, run by hand (5:35–6:35) · tab 2

| Do | You see |
|---|---|
| Left: *Experiments* | "Real GPU, run by hand"; loss curves; LoRA 3,200 and QLoRA 2,362 input tokens per second |
| Left: *Inference* | Output tokens per second, base and adapter |
| Click *GPU*, scroll a little | *Highest KV cache use*: 0.1 %, 0.3 %, 1.2 % |
| Scroll to *Server start* | KV cache 9.91 and 9.46 GiB |

> "These results come from a real Tesla T4. I ran them by hand on Kaggle. TensorRamp did not schedule them; it checked the files and registered them. For this small model, QLoRA trained about a quarter slower and saved almost no memory. With vLLM, sixteen requests at once: 1,082 tokens per second from the base model, 416 with the LoRA adapter. The KV cache was not the limit: at most 1.2 percent of it was used. Switching LoRA support on left the server about half a gigabyte less for that cache."

### Scene 11: AWS and Kubernetes (6:35–7:10) · tab 1

| Do | You see |
|---|---|
| Click *Evidence* at the top, scroll slowly to "Kubernetes on two machines" | Each line with its label, "AWS rehearsal, no GPU" or "Kubernetes, CPU only" |

> "This is recorded evidence. An earlier version ran on two machines in AWS, on CPUs. We cut the network for three minutes and reset the whole worker machine. Each time, the job ended with exactly the same result. We did it again with Kubernetes, deleted the database and all checkpoints, and restored them from the backup. The current version passed its drills on a local cluster."

### Scene 12: what is missing (7:10–7:35) · tab 1

| Do | You see |
|---|---|
| Scroll to *Not shown yet*, hold | Its text |

> "And what is missing? TensorRamp has never managed a job on a physical GPU. The code for exclusive GPUs exists, but was tested only with simulated ones. That is the next step. Thank you."

Stop the recording.

## 3. Highlight, 75 seconds

Cut only from the same recording. A caption, "Live, CPU" or "Recorded", stays visible.

| Time | Picture (scene) | Spoken |
|---|---|---|
| 0:00–0:08 | Landing page (1) | "Machines fail in the middle of training. TensorRamp loses the worker and keeps the training." |
| 0:08–0:18 | *Check and submit*, *Submit job* (5) | "A LoRA job, submitted in the browser. The scheduler reserves a real worker, on the CPU." |
| 0:18–0:38 | Checkpoints, the kill, attempt 1 fails (6). **Uncut** | "Every diamond is a verified checkpoint. Now I kill the container. Its core is released only once the container is proven gone." |
| 0:38–0:50 | "continues from step 40"; cut with caption "20 seconds later"; *Succeeded*, loss curve (6, 7) | "The second attempt continues from the last checkpoint. Late messages from the first are refused." |
| 0:50–0:58 | MLflow, Grafana (8, 9) | "One result, tracked in MLflow, watched by Prometheus and Grafana." |
| 0:58–1:08 | *Inference* with "Real GPU, run by hand" (10) | "LoRA, QLoRA and vLLM were measured on a real GPU, by hand, on Kaggle." |
| 1:08–1:15 | *Not shown yet* (12) | "Managing a physical GPU is still to be shown." |

## 4. Never in the picture

- [ ] Passwords, also in the clipboard history. After signing in: `pbcopy < /dev/null`
- [ ] The contents of `.local`, `.env`, invitations, keys, certificates
- [ ] The folder of the project, your user name on the computer, terminal A, the title bar of terminal B
- [ ] MLflow: the run's *Overview* below the first screen, *Artifacts*, the ⓘ of an experiment
- [ ] E-mail address, other tabs, bookmarks, notifications, Dock, desktop
- [ ] The AWS console, account numbers, machine IDs, addresses. **The video needs none of them**
- [ ] The Kaggle account page

Searched by script on 2026-12-31: the landing page, all console pages, MLflow's *Model metrics*, the two Grafana dashboards and Prometheus' targets show no private path, name or account number. MLflow's run *Overview* does. The landing page links to the public GitHub address, which contains the owner's GitHub name.

**If anything secret was filmed, delete that recording completely** and change what was visible. Blurring is not enough.

## 5. Do not say

- that TensorRamp managed or scheduled the Kaggle runs, or any GPU;
- that the current version ran on AWS;
- that the review was a professional security audit. It was done by Codex, a program;
- that MLflow gets everything exactly once, that no wrong image can ever start, or that no known vulnerability is left;
- that the loss shows a good model, or that QLoRA is worse in general.

## 6. If a step fails

**Stop, say nothing false, repeat the piece from its beginning.** Never join halves of different jobs.

| What happens | Do |
|---|---|
| `invite` stops with an error | Terminal A: `remove`, then `prepare` (1.2), sign in everywhere again. An invitation works once |
| Worker stays *Unhealthy* longer than a minute | `demo.py check`. If `agent` is false: `remove`, `prepare` |
| *Submit job* is refused | The message names the reason: usually the target is not approved, or the quota is smaller than the job |
| Job stays *Queued* | Its page says why. Right after the approval: wait for *Healthy* |
| "No job is running" | The job has ended or not started. Submit it again; the old one stays visible, which is honest |
| "The job has no checkpoint yet" | Wait five seconds, press ↑ and Enter |
| Job finished before the kill | Submit again |
| Session ended (30 minutes without use) | Sign in again, camera off |
| MLflow shows no new experiment | Wait 10 s, reload |
| Grafana shows nothing | Environment `demo`, last 15 minutes; new values come every 15 s |
| *TensorRampAlertDelivery* fires | The platform was restarted a few minutes ago. Wait until it ends |
| A page shows an error | Reload once. If it stays: stop, look into `.local/platform/demo/logs` with the camera off |
| Docker or the Mac was restarted | `remove`, then `prepare` |

`TensorRampJobsFailed` fires for about 15 minutes after the kill. It is genuine; scene 9 uses it.

## 7. Pictures for README and portfolio

Taken from the demonstration environment, 1600 × 900, unedited, in `docs/images/console/`:

| File | Shows | Use |
|---|---|---|
| `recovery.png` | **Both attempts, "continues from step 40"** | Main picture, thumbnail |
| `landing.png` | Headline and recovery picture | Portfolio cover |
| `overview-ready.png` | Console, "Ready to run jobs" | Portfolio |
| `result.png` | Loss curve, files with hashes | README |
| `mlflow-metrics.png` | The same curve in MLflow | README |
| `grafana-reliability.png` | Failed and succeeded attempt, one alert | README |
| `experiments.png` | LoRA and QLoRA, "run by hand" | README |
| `inference.png`, `kv-cache.png` | vLLM throughput; GPU and KV cache | README |

Under every GPU picture write "run by hand on Kaggle". Finished videos stay out of Git (`.gitignore`).

## 8. Afterwards

1. Watch the video once without sound (secrets, names, paths) and once with a second person (unclear or overstated?).
2. Compare every spoken number with `QLORA_COMPARISON_EVIDENCE.md`, `VLLM_KAGGLE_EVIDENCE.md`, `AWS_DISTRIBUTED_PLAN.md`, `AWS_KUBERNETES_PLAN.md`.
3. Clean up. The first command deletes the demo's database, files, containers and passwords, nothing else:

```sh
.venv/bin/python scripts/demo.py remove
kill %1                                       # caffeinate, in terminal A
sh scripts/tensorramp.sh status               # the daily platform, untouched
docker stop tensorramp-postgres               # only if you do not need the daily platform; its data stays
```

4. The owner decides whether and where it is published.

## Measured

By script in Chrome on 2026-12-31, on the approved code, seconds after *Submit job*:

| Moment | Run 1 | Run 2 |
|---|---:|---:|
| First checkpoint | 4.5 | not measured |
| Container killed | 20.9 (step 45) | 20.8 (step 40) |
| Finished | 52.1 | 52.3 |

`invite` 6.0 s; approval until *Healthy* 20.2 s (one sample). Optional extra, also tried: a second job and `demo.py kill-agent`, which kills the whole worker program and starts it again: killed after 22.4 s, finished after 54.5 s.

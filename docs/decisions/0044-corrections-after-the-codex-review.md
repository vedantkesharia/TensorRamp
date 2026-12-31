# 0044: Corrections after the Codex review

Status: **accepted 2026-12-30 (UTC). The owner accepted trusted administrators of worker machines for this release.** Replaces the first and last point of decision 0043.

## Last checkpoint and result

The broker holds back the **last** checkpoint of a LoRA job and publishes it in one transaction with the result. A container lost before that resumes from the checkpoint before. No migration; no rule of the database, of checkpoints or of leases is weaker; no file named by the Kaggle evidence is changed.

- An exact repetition changes nothing, a different one is refused.
- A job with a single checkpoint starts again from zero.
- A job that is **already** stuck at its last step stays stuck. Submit it again.
- **Since 2026-12-31 the control plane itself refuses a last LoRA checkpoint without its result,** whoever sends it (`checkpoints.publish`). Nothing of it is copied, and the checkpoint before stays the valid one.

### Updating: any order, enforced

Agent and control plane tell each other the number of their protocol: 2 since the last checkpoint comes only inside the result. No number means 1.

| Meeting | What happens |
|---|---|
| New control plane, old agent | The agent gets no new job, and its claims are refused (426). A job that it runs goes on; it may renew, save earlier checkpoints and prove its end. Its last LoRA checkpoint is refused: that attempt ends, and the job waits for an updated agent and resumes from the checkpoint before. **In Kubernetes, coming from `16d9b42`:** the new rules no longer let the old shared account touch its pod. The old agent can then not prove the end, so its capacity stays taken until the agent is updated; the new one proves it (seen in a cluster, 2026-12-31) |
| Old control plane, new agent | The agent takes no job and reports itself as unhealthy |
| Control plane replaced between the last checkpoint and the result of an old agent | The result is accepted if lease, token and every byte of the checkpoint fit |

**Recommended:** control plane first, then the agents, one after the other. No job has to be stopped before. **What it can cost:** one attempt of a LoRA job in its last steps, and one launch that the old control plane gave out in its last moment. A job that may only be tried once can end as failed through that.

The list of current agents is kept in the memory of the worker server and filled by their first request, so there must be only one worker server at a time, as before. The database has no rule of its own against a last checkpoint without a result: **an old control plane or old local supervisor that still runs against the same database can write one.** So stop the old one before the new one starts. The chart does that itself (`Recreate`). With `local_platform.py` it takes `stop` and then `start`: `start` alone leaves processes that already run on the old code.

**Why no rule was weakened.** Migrations are unchanged. The rule for checkpoints (migration 0005) normally runs at commit and wants a *running* job. Here the job ends in the same transaction, so that rule is run right after the checkpoint is written, under row locks that last until the commit. What it asks for is asked again at commit by the rule for results (0007):

| Checked | Checkpoint rule, now inside the transaction | Result rule, at commit |
|---|---|---|
| Fencing token of job and attempt | Yes | Yes |
| Worker of the attempt | Yes | Yes |
| Lease still valid by the database clock | Yes | Yes, with the end of the lease noted when the result was written |
| State of job and attempt | Both `running` | Both `succeeded` |
| Checkpoint is the latest of this job | It is this one | Yes |

And the rule that a managed job may only succeed with a result (0008) is untouched. `test_last_checkpoint_and_result_become_valid_together` lets a lease run out between the last check and the commit: the database refuses both.

**This differs from the database migration that Codex is said to have proposed.** **Compared on 2026-12-30, with the original report:** both hold back the last checkpoint and publish it with the result in one transaction. Codex wanted a new branch in the checkpoint rule, checked at commit, that asks for the matching result. We run the unchanged rule earlier and rely on the result rule at commit. Ours needs no migration, but the database itself does not forbid a last checkpoint *without* a result; the control plane does since 2026-12-31. Which is safer is a question for the final review.

## Backups

- Whoever can write to the backup folder must not be able to make a backup that is restored. So each backup carries an HMAC. Its key lies elsewhere: `.local/backup-key`, or the secret `tensorramp-backup-key`.
- **The key is part of what must be kept.** Without it: the written-down manifest hash, or `--accept-unproven` as a deliberate choice.
- **A backup is signed only if it is complete (2026-12-31).** The finished archive is read back, and every file that the database names must be in it with its recorded hash. Otherwise there is no backup, the failure is recorded, and nothing older is removed. The same check now guards backups outside Kubernetes, which looked only for the folder of a checkpoint.
- **Archives of comparisons too (later on 2026-12-31):** their hash stands in `bundle_sha256` of the two comparison tables. Before, only their presence was checked.
- **A restore asks for the same completeness, also of older signed backups (2026-12-31).** Every file that the database names must be there with its recorded hash before anything becomes visible. An older backup that lacks one is refused; a complete one is restored. `--accept-unproven` does not switch this off. Existing backups are never changed.
- **Only complete and readable backups count for `KEEP`.** Each night the kept ones are read again. One that was damaged later does not count, and neither does a signed one from before this check, because nobody looked whether it is complete. Both are removed only when `KEEP` good ones exist.
- A restore becomes visible only when it is complete. Until then the services stay stopped, and the same command repeats it.

## Transfers

- **A transfer keeps its place from its first step to the last byte sent,** until the client is gone, or until the request was cancelled and its thread has really ended. Limits: 8 at once, 2 per worker, uploads and downloads together. Who asks beyond that gets 503 and asks again.
- **The place comes before the work (2026-12-31, after the follow-up review).** A download first reads only its record and authority, then takes its place, and only then reads and hashes files, without a lock or an open transaction. Lease and token are asked again before the first byte. So a refused download costs no disk work, and a slow check delays no renewal.
- A reader that takes nothing for 30 s loses its download and its connection. One that takes a few bytes every 29 s keeps its place, but never more than two.
- Requests for a part of a checkpoint (`Range`) get the whole one. Our agent never asks for parts, and sorting thousands of ranges would hold up all workers.

## Workers: what we trust

| Who | Trusted? | What holds them |
|---|---|---|
| Person with an account | No | Session, role, tenant, approved images and targets |
| Training code | No | Container without network, token, secrets or foreign files |
| Agent, stolen certificate or credential | Not for others' work | Lease, fencing token, own jobs only; in Kubernetes own account, own volume, own pods |
| **Administrator of a worker machine** | **Yes** | Nothing technical: see below |

**Mutual TLS proves who speaks, not that it is true.** Whoever controls a worker machine can report an end that did not happen, false measurements, or a false result in the right form for a job of that worker. The database checks form, order, authority and hashes, not the truth.

| Situation | In this release |
|---|---|
| An untrusted user of a tenant | Guaranteed: cannot leave the tenant, choose an image or reach a worker |
| An enrolled worker on a trusted machine, also when its certificate and credential are stolen | Guaranteed: acts only for its own jobs, under a valid lease; nothing of another worker or tenant |
| **A worker machine whose administrator is hostile or whose system was taken over** | **Outside the guarantees.** It can falsify the results and measurements of its own jobs, read their data, and report an end that did not happen. It still cannot act for other workers |

Protection against the last case would need a new design: a witness outside the machine, attested hardware, or each job computed twice. **Not built, not claimed.** Consequence: add only machines whose administrators you trust.

**In Kubernetes** the kubelet reports the end of a pod, not the agent, but the agent passes it on. The control plane could read the pod itself. It would then need access to the cluster of the workers, which it deliberately does not have. **Not built: the owner accepted this trust on 2026-12-30.** Fencing, authorization, quarantine and isolation stay as they are.

## A pod that is given up while it starts

Found on 2026-12-30 in the local cluster, older than these corrections. Kubernetes reports a pod that is deleted before its container exists as `ContainerStatusUnknown`, exactly like a container that a node lost. That is no proof, so the capacity stayed held for good. On a healthy node it happened in 10 of 10 tries within about 0.1 s after the pod was assigned, and in 0 of 10 after 0.3 s or more.

**The proof rule stays.** Instead the agent does not delete such a pod yet. It lets the node start the container, which waits and gets no job, and ends it then: that end is a real proof. A container that a node cannot start within 60 s is given up as before, and its capacity stays held.

## Image

The agent compares the approved image ID with the one its own pod got under this name on the same node, before it creates a pod, and with the pod's own once it runs, before any data is passed. **Left:** if the name is moved in between, the other image starts, without data or network, and is then ended.

## MLflow

- **Login:** MLflow's own needs a package that is not installed, so our guard in front of it checks one password (user `tensorramp`). Each environment has its own file `mlflow-password`; in the chart it is the secret `tensorramp-mlflow`. Only `/health` answers without it. A program of the same user can read the file: this is a lock against other accounts and containers, not against the owner's own programs.
- **MLflow's file routes are closed.** The documents said that MLflow "serves no files". That was wrong: even with `--no-serve-artifacts` it reads and writes files as its own user, in a place that whoever creates an experiment chooses. Shown by a test. The guard now lets pass only looking at experiments and runs, and what the publisher writes.
- MLflow started by hand without `TENSORRAMP_MLFLOW_PASSWORD_FILE` has no login, as before. The scripts in `deploy/aws` start it so.

- **At least once, not exactly once.** A run carries the ID of its event and is looked up before it is created. A lock in PostgreSQL lets only one publisher work at a time. Two runs are still possible if an answer is lost while MLflow is still creating the run, because MLflow has no rule that an event ID occurs once. The publisher then reports `tracking-duplicate-event-runs` and stops for that event instead of choosing one.
- PostgreSQL stays the truth. An event that failed too often is `dead`, raises an alert and waits for a person.

# Remaining GPU work

**A plan for review, written 2026-12-27. Nothing here is approved or started.** Every step needs its own approval. Blocker for all of them: the AWS quota for G instances is 0 vCPU (4 needed) and the account is on the Free plan, whose list has no GPU machine.

| Step | Depends on | GPU machine time | Expected cost | Hard limit to ask for |
|---|---|---:|---:|---:|
| **A** First managed CUDA worker | GPU quota, account plan | 3–4 h | about $3 | 4 h, $10 |
| **B** Managed pretrained LoRA | A passed | 2–3 h | about $2–3 | 3 h, $8 |
| **C** Managed QLoRA | B passed | 2–3 h | about $2–3 | 3 h, $8 |
| **D** One GPU node on Kubernetes | A passed; B not needed | 4–5 h | about $4 | 5 h, $10 |
| **E** Managed vLLM serving | B passed, and a decision that it is wanted | 3–4 h | about $3 | 4 h, $10 |
| **F** Final deployment and security validation | A, and every step that is kept | 2–4 h | about $3 | 4 h, $10 |

**As six separate sessions about $17–19; as the three sessions below about $8–10,** if everything passes the first time. A repeated session costs about the same again. All times and costs are estimates before tax. They use the rates of `AWS_GPU_VALIDATION_PLAN.md`: `g4dn.xlarge` $0.526/h, `m7i-flex.large` $0.0958/h, disks $0.08 per GB-month. Check prices on the day.

**Order:** A, B, C, then D or E as wanted, F last. Local preparation for B to E needs no GPU, costs nothing and can be done while the quota is open.

## What Kaggle already answered

These questions need no new GPU session. The runs were manual, so they say nothing about managed execution.

| Question | Recorded answer | Source |
|---|---|---|
| Does pretrained Qwen LoRA fit on a T4? | Yes: at most 6.04 GiB reserved of 15 GiB | `QLORA_COMPARISON_EVIDENCE.md` |
| Does QLoRA with NF4 work there? | Yes: 5.97 GiB reserved. For this small model it saves nothing and trains slower (2,362 against 3,200 input tokens/s) | same |
| How long is one 8-step run? | 125 s for LoRA, 221 s for QLoRA, evaluation included, setup excluded | same |
| Does resuming give the same result? | Compared for both methods, with limits | same, `CUDA_COMPARISON_EVIDENCE.md` |
| How fast is vLLM, and what does an adapter cost? | 18 of 18 cells, base against adapter | `VLLM_KAGGLE_EVIDENCE.md` |

## Sessions: what can share machines (reviewed 2026-12-28)

| Session | Steps | GPU machine time | Expected | Why together or apart |
|---|---|---:|---:|---|
| **1** | A alone | about 3¼ h | about $2 | Everything else depends on its result, and a failure must not cost more time. B is not built yet |
| **2** | B and C | about 4 h | about $2.60 | Same machines, model and data. **One image** with bitsandbytes for both saves the second build |
| **3** | D and F | about 5 h | about $3.30 | The final check needs a new installation anyway. The tool allows 4 h today; its limits would have to be changed and approved |
| | E, only if wanted | 1 to 2 h more | about $1 | Its own image is large |

- **Saved by sharing:** about one hour of setup and build per session, and one more teardown to get right.
- **A, B and C in one session do not fit:** about 245 minutes against the 210 after which the GPU machine removes itself.
- **Keeping machines between sessions is not worth it:** the disks cost about $0.47 per day, and a forgotten machine costs much more. An image kept in a registry would save the build but needs a new service and its own approval.
- Durations of the build are estimates. Session 1 measures them; plan 2 and 3 again afterwards.

## What needs AWS, and what Kaggle or Colab can answer

**The rule:** a notebook gives no Docker daemon with the NVIDIA runtime under our control and no view of the host's processes. So it can test the training code on a real GPU, but **never** isolation, reservation, recovery by the agent or release. Its results stay "GPU-verified by hand".

| Question | Where |
|---|---|
| Discovery, exact UUID per container, isolation, reservation, release with proof (A) | **AWS** (or any Linux machine of your own with an NVIDIA GPU and root) |
| Recovery of managed jobs; managed LoRA, QLoRA and serving (A, B, C, E) | **AWS** |
| GPU on Kubernetes, final deployment check (D, F) | **AWS** |
| Does the small validation job overflow in real FP16? | **Answered: no**, with a fivefold margin |
| Does our parser read the output of a real `nvidia-smi`? | **Answered: yes** for driver 580 on an idle GPU. AWS has 595 |
| Checkpoint written and restored on a GPU | **Answered: yes**, equal bit by bit |
| Do the 69 locked packages install on x86 Linux with Python 3.12? | **Answered: yes**, in 152 s |
| Pretrained LoRA and QLoRA: memory and speed | Answered on Kaggle; again only if the model or the packages change |
| Memory for a larger QLoRA model (C) | Kaggle, before paying for it |

**Budget:** $15 to 20 for all remaining sessions (set by the user on 2026-12-28), each approved separately. The quota of 4 vCPU was requested and is not granted yet. The three sessions cost about $8 to 10 together, which leaves room to repeat one.

**Done on 2026-12-28: the free Kaggle run of the validation job passed** (`CUDA_FIXTURE_EVIDENCE.md`). It gave the four answers above. No further notebook run is needed before session 1. For Colab Pro, check first that the university's terms allow it.

## A. First managed CUDA worker

Details: `AWS_GPU_VALIDATION_PLAN.md`. The control plane part was rehearsed in AWS.

| | |
|---|---|
| Still to implement | Nothing known. The control plane setup was rehearsed offline in a Linux container on 2026-12-28; faults found and fixed: `AWS_GPU_RUNBOOK.md` |
| Prerequisites | GPU quota of 4 vCPU in `us-east-2`; a paid account plan; sign-in by you; about 4 GB of packages on the worker |
| Hardware | One `g4dn.xlarge` (T4, 16 GB), one `m7i-flex.large` |
| Accepted when | One approved GPU is found by UUID and visible to one container only. The small job finishes in FP16. After a killed agent, a killed container and a lost connection the job continues on the same GPU with a new fencing token. No GPU is released without proof. A stale token is refused. Both machines are gone at the end |
| Main risks | Quota refused; the agent does not see or match GPU processes on the real host; the Docker build fails. FP16 is no longer one of them |

## B. Managed pretrained LoRA

| | |
|---|---|
| Still to implement, all testable locally | 1. A model store: files by SHA-256 from the existing pinned revision, mounted read-only into the container. 2. The same for the dataset. 3. The managed path in place of today's refusal, with the pinned manifest and a memory estimate at admission. 4. Workload, limits and texts in the console, shown only when an approved GPU target exists. 5. Larger checkpoint uploads: size limits and time limits |
| Prerequisites | A passed. Approval of the model download (about 1 GB) on the worker |
| Hardware | As A |
| Accepted when | One LoRA run of 8 steps and one interrupted run that resumes, both managed. Peak memory within the estimate. Evaluation close to the Kaggle values, with the allowed difference written down before the run. Result and lineage in MLflow |
| Not shown | Useful training quality: 8 steps are too few |

## C. Managed QLoRA

**Feasible on a T4**, as the manual run shows. For this small model it has no memory advantage; its value here is proving the path for larger models.

| | |
|---|---|
| Still to implement | bitsandbytes 0.50.0 in the worker image (**it is not in today's lock**) with a new lock file and image ID; the existing contract check connected to admission, including its measured smoke run on the exact GPU; NF4 and compute type in manifest and result |
| Prerequisites | B passed. A local test that the image builds without network access during the run |
| Hardware | As A. The contract asks for at least 8 GiB free GPU memory |
| Accepted when | The smoke run is recorded and required. A job without it is refused. One full and one resumed run finish. The base model stays unchanged and only the adapter is stored |
| Decide first | Whether a larger model is wanted, because only then does QLoRA pay off. That changes download, disk and time |

## D. GPU on Kubernetes

Background: `KUBERNETES_PLAN.md`. **Recommendation: a single-node cluster on the GPU machine of step A, not EKS.** It answers the same questions for less: EKS adds $0.10 per hour and a node group, load balancer and roles that are not part of the question.

| | |
|---|---|
| Still to implement | 1. A trusted agent for GPU nodes that sees the host's processes, in its own namespace and with its own decision record. 2. `verify_gpu_isolation` for pods. 3. Device request and comparison of the UUID that the pod really got. 4. Then remove the refusal in `KubernetesRuntime.create` |
| Prerequisites | A passed on the plain machine. A pinned Kubernetes distribution for one node and the NVIDIA device plugin, both downloads that need approval |
| Hardware | One `g4dn.xlarge` with exactly one GPU, one `m7i-flex.large` |
| Accepted when | A pod gets exactly the reserved GPU. A deleted pod, a killed agent and a stopped kubelet are survived. An unreachable node leads to quarantine, never to release. A second pod cannot get the same GPU |
| Main risk | The agent needs rights that the present "restricted" rules forbid. This is a real loss of isolation and has to be accepted knowingly |

## E. Managed vLLM serving

**Optional.** The roadmap names serving as a possible extension; measuring vLLM is already done. Do this only if TensorRamp should run models and not just train them.

| | |
|---|---|
| Still to implement | A new kind of workload: it has no last step, so lease, health, stop and reservation need their own rules. An image with the pinned vLLM 0.23.0 package list. Access to the server through the control plane with login, never an open port. Adapters from accepted checkpoints only |
| Prerequisites | B passed, since it provides model store and adapter |
| Hardware | As A. Kaggle: 12.4 GiB of GPU memory at the setting 0.80 |
| Accepted when | A server starts from a stored adapter, passes its health check, answers through the authenticated path, ends on request within its limit and gives its GPU back with proof. One comparison with the recorded Kaggle numbers |

## F. Final deployment and security validation

| | |
|---|---|
| Still to implement | TLS for the console and `Secure` cookies; an identity provider or a decision against it; the control plane as a normal service with backups and a tested restore; alert delivery to a person |
| Prerequisites | Steps A to E as far as they are kept; the uncommitted work committed and reviewed |
| Hardware | One `m7i-flex.large`; the GPU machine for at most one hour |
| Accepted when | Installation from an empty account by the written guide only. An outside port scan finds nothing unplanned. Database roles have exactly their planned rights. A restored backup continues a job. Revoked workers and people are refused. Cost alarms and the shutdown timers fire |
| Not a replacement for | An independent security review, which is needed before anybody else uses it |

## Before the first step

1. You request the quota and change the account plan. No agent does this.
2. Approve step A again on the day, with prices checked: the earlier approval ended with its session.
3. Approve copying the current source to the two machines.

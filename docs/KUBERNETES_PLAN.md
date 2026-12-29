# Kubernetes and Helm: plan

**Status (2026-12-27): steps 2 and 3 are implemented and locally verified, CPU only.** GPU parts are a profile for review. Operation: `KUBERNETES_RUNBOOK.md`. Decision: 0036.

| Part of this plan | Status |
|---|---|
| Charts, namespaces, probes, policies, secrets | Implemented; **locally verified** on Kubernetes 1.36.4 |
| Agent that creates pods | Implemented; **locally verified** with real CPU pods |
| Recovery, preemption, lost node, restarts | **Locally verified** on two node containers of one Mac |
| GPU profile | **Partially completed**: renders and is tested offline; the agent refuses it |
| GPU pod, device plugin, GPU release on Kubernetes | **Pending**; needs hardware and approval |

## Next local run (proposal of 2026-12-29, NOT approved)

**Goal:** the present charts, for the first time: console over HTTPS, alert receiver, nightly backup, restricted database roles. Then all eight drills again. CPU only, on the Mac, **$0**.

**Downloads: about 270 MB (an estimate); stop above 500 MB.** Only for the console image, which was never built:

| What | Size |
|---|---|
| `node:22-bookworm-slim`, ARM64, fixed by SHA-256 `c88745c2…` | 80 MB (read from the registry) |
| npm packages exactly as in `package-lock.json`, checked by its hashes | about 190 MB (estimate: 75 MB for what is measured locally, the rest for the Linux builds) |
| kind 0.33.0, Helm 4.3.3, `kindest/node` 1.36.4, Python packages for both other images | **0, still here** from last time |

**Resources:** one control and two further node containers. With console and two agents the pods request about 4 GiB (3.2 GiB without them); their limits add up to more than the 7.7 GiB that Docker has, so memory is watched during the run. 10 CPUs. So **the development monitoring and the demo are stopped for that time** and started again afterwards. Disk about 5 GB, 330 GB are free. Expected 1 to 2 hours, most of it for repairs of what was never installed.

**Steps:** build three images; create the cluster; install; two workers; console through a forward, with login and a job; alert that begins and ends; backup, then a restore into an empty database and volume; the eight drills; `helm uninstall`, install again with the old data; delete.

**Work needed first, no approval needed:** `scripts/kubernetes_local.py` must build and load the console image, create its certificate and account, and get stages for console, alert and backup.

**Cleanup:** `kubernetes_local.py delete --yes` removes the cluster with its data and secrets. Then the built console image and the Node.js image are removed, unless they are to be kept for the AWS session. Tools and evidence stay in the ignored `.local/k8s`. Development database, MLflow and monitoring are not part of the cluster.

**AWS stays separate:** the k3s session of `RELEASE_PLAN.md` needs its own approval after this run.

## Missing before a GPU pod may run

1. **Physical proof on a plain machine** first (`AWS_GPU_VALIDATION_PLAN.md`, on hold, decision 0042).
2. **The agent must see the node's processes and GPUs.** The release proof compares driver processes with the workload. In a pod this needs `hostPID` and the driver's tools, which the "restricted" level forbids. It needs its own namespace and decision.
3. **Name the exact GPU.** The profile allows only nodes with one GPU and compares the UUID. More GPUs need Dynamic Resource Allocation.
4. **`verify_gpu_isolation` for pods**, and the removal of the refusal in `KubernetesRuntime.create`.
5. **Quota, server and agent switches** are all off. Each must be turned on separately.

## Earlier recommendation: AWS validation first

*The local CPU part was moved ahead on 2026-12-27, while the AWS quota request is open.* Run the small AWS test in `AWS_GPU_VALIDATION_PLAN.md` before any Kubernetes GPU work.

- **Fewer unknowns.** If a GPU is not released on a plain machine, the cause is TensorRamp, Docker or the driver. In a cluster the kubelet, the device plugin and the pod lifecycle are added.
- **The hard part is the same.** Proof that a workload ended is needed in both. The present code gets it from the process table of the host.
- **Cost.** Two machines for four hours are cheaper than a managed cluster with a GPU node.
- **Nothing is lost.** The image, contracts, evidence rules and dashboards are reused.

A local cluster without GPU can follow directly afterwards.

## One scheduler decides

| Decision | Owner |
|---|---|
| Which job runs next; quotas, budget, fairness, preemption | **TensorRamp** |
| Which GPU a job gets; fencing token; accepted checkpoint and result | **TensorRamp** (PostgreSQL) |
| Keeping the control plane running, volumes, secrets, network rules | **Kubernetes** |
| Starting and stopping the one pod that TensorRamp ordered | **Kubernetes**, on order |
| When a GPU is free again | **TensorRamp**, using evidence from the node |

To avoid two schedulers:

- **One agent per node** (*now a StatefulSet per node, see decision 0036*) owns that node's GPUs. TensorRamp chooses the node; a pod is bound to it by node name or affinity.
- No Kubernetes Job retries: `restartPolicy: Never`, no backoff. TensorRamp starts every new attempt with a new token.
- No autoscaling, no Kueue or Volcano, no pod priorities that could displace another pod.

## The open problem: exact GPU identity

The usual request, `nvidia.com/gpu: 1`, gives *any* free GPU of the node. TensorRamp reserves an exact UUID.

| Option | Assessment |
|---|---|
| Nodes with exactly one GPU | **Start here.** The node fixes the UUID; the agent still checks it |
| Dynamic Resource Allocation, stable since Kubernetes 1.35 | Can select a device by attributes. The better long-term way; to be tested |
| Agent keeps using Docker or containerd beside the kubelet | **No.** The device plugin would not know about it and could give the same GPU away twice |

## Parts

| Part | Form |
|---|---|
| Control plane API and worker server | Deployment, one replica at first. Several are possible, since PostgreSQL holds all state |
| PostgreSQL | *Now a single instance in the chart, for tests.* For real use: managed or an operator |
| GPU agent | DaemonSet on GPU nodes. Needs the host's process table and the right to create pods in one namespace. **It is highly trusted** |
| Training | One pod per attempt, in its own namespace: no service account token, non-root, read-only root, no network, one GPU |
| NVIDIA device plugin | Installed by the cluster operator, not by our chart. It runs privileged |
| Checkpoints | A persistent volume for the control plane only. Workers keep uploading through the authenticated API |
| Prometheus, Grafana, MLflow | *Now part of the chart*, each can be switched off |

- **Health probes:** the worker server gets readiness (database reachable) and liveness (process answers). A database outage must not restart it. Training pods get none: TensorRamp's heartbeat is the only judge.
- **Secrets:** CA key in a separate secret that only the worker server mounts. Agents enroll as they do today.
- **Network policy:** deny everything, then allow agents to the worker server and the server to PostgreSQL. Policies need a network plugin that enforces them.

## Reclamation

**A deleted pod is not proof.** If a node is unreachable, the API can remove the pod object while the process still runs. "Force delete" makes this worse.

1. The agent on the node confirms that the pod's container is gone and the GPU is clear, as today.
2. An unreachable node means quarantine, never release.
3. A node that the cloud provider confirms as terminated *could* count as proof. That is a new rule and needs its own decision.
4. If the device plugin marks a GPU as unhealthy, the agent reports it as blocked. Pods already assigned to it keep running.

## Order

1. AWS validation on plain machines, separately approved.
2. Local cluster without GPU: chart, probes, policies, simulated GPU agent. Goal: every existing failure drill passes.
3. Agent that creates pods instead of Docker containers, behind the existing runtime interface.
4. One GPU node, one GPU. Separately approved.
5. Nodes with several GPUs through Dynamic Resource Allocation.

## Sources

[Schedule GPUs](https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/), [Device plugins](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/device-plugins/), [Dynamic Resource Allocation](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/), [NVIDIA device plugin](https://github.com/NVIDIA/k8s-device-plugin), [Force deletion](https://kubernetes.io/docs/tasks/run-application/force-delete-stateful-set-pod/).

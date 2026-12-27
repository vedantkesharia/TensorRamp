# Kubernetes and Helm: plan

**Status (2026-12-27): design only.** No manifest, chart or cluster exists.

## Recommendation: AWS validation first

Run the small AWS test in `AWS_GPU_VALIDATION_PLAN.md` before any Kubernetes work.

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

- **One agent per GPU node** (a DaemonSet) owns that node's GPUs. TensorRamp chooses the node; a pod is bound to it by node name or affinity.
- No Kubernetes Job retries: `restartPolicy: Never`, no backoff. TensorRamp starts every new attempt with a new token.
- No autoscaling, no Kueue or Volcano, no pod priorities for training at first.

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
| PostgreSQL | Managed or an operator. Not part of the chart |
| GPU agent | DaemonSet on GPU nodes. Needs the host's process table and the right to create pods in one namespace. **It is highly trusted** |
| Training | One pod per attempt, in its own namespace: no service account token, non-root, read-only root, no network, one GPU |
| NVIDIA device plugin | Installed by the cluster operator, not by our chart. It runs privileged |
| Checkpoints | A persistent volume for the control plane only. Workers keep uploading through the authenticated API |
| Prometheus, Grafana, MLflow | Existing installations. The chart only offers a scrape object and the dashboards |

- **Health probes:** the worker server gets readiness (database reachable) and liveness (process answers). A database outage must not restart it. Training pods get none: TensorRamp's heartbeat is the only judge.
- **Secrets:** CA key in a separate secret that only the issuing job can read. Agents enroll as they do today.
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

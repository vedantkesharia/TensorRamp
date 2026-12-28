# 0036: Training pods on Kubernetes

**Accepted and implemented 2026-12-27. Verified on a local CPU cluster only.** Carries out steps 2 and 3 of `../KUBERNETES_PLAN.md`; GPU execution on Kubernetes stays disabled.

## Decision

- **TensorRamp decides, Kubernetes carries out.** Admission, quotas, reservations, dispatch, fencing and preemption stay in PostgreSQL. Kubernetes gets one pod per attempt, for one named node, and never retries, moves or replaces it.
- **Same agent, second runtime.** `kubernetes_runtime.py` offers the operations of the Docker runtime. Protocol, database and migrations are unchanged.
- **A pod starts gated.** Its scheduling gate goes only after the control plane has committed the pod's identity.
- **A finalizer keeps the pod's record** until the agent has read from the node's own report that the container ended, or that no node ever had the pod.
- **Lines travel through named pipes** on the volume that agent and workload share. The agent has no exec, attach or log permission.
- **One release of the worker chart per node**, as a StatefulSet: an operator approves each node's capacity, and two processes must never share one identity.
- **The rules of the worker namespace outlive the control-plane chart.**

## Rejected

| Rejected | Because |
|---|---|
| Kubernetes Jobs | They retry by themselves: a second authority for attempts |
| Kueue, Volcano, autoscaling | A second scheduler |
| `spec.nodeName` | Skips the scheduler, so a full node would accept the pod and then fail it. A required node affinity is refused cleanly |
| "The pod no longer exists" as proof | A forced delete or a lost node removes the record while the process still runs |
| `kubectl exec` or attach as transport | Needs a right that could enter any pod of the namespace |
| DaemonSet | Cannot give each node its own identity volume and approval |
| Running Docker beside the kubelet | Two owners of the same CPUs, memory and GPUs |

## Consequences

- A container that the node cannot account for (`ContainerStatusUnknown`) keeps its capacity quarantined for good. So does a node that never returns.
- The agent's own pod runs the training image once before it starts. Without this, a node that lacks the image would lose its capacity to the rule above at the first job.
- An administrator who removes the finalizer by hand loses the proof; the capacity then stays quarantined.
- All agents of one namespace share a service account. A compromised agent could stop another agent's pods, but could not read their files or act for them in TensorRamp.
- The pod identity in the database is a SHA-256 of namespace, node and pod UID, because the existing column holds 64 hexadecimal digits.

Use: `../KUBERNETES_RUNBOOK.md`.

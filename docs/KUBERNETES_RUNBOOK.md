# Kubernetes runbook

**Scope: a local test cluster, CPU only;** also shown with k3s on two AWS machines. No GPU. Why it works this way: decision 0036. What is still missing for GPUs: `KUBERNETES_PLAN.md`.

**Status (2026-12-29): locally verified with the present charts** on Kubernetes 1.36.4: console over HTTPS in a real browser, restricted database accounts, alerts by e-mail, backup and restore, all earlier drills. Results: `TESTING.md`. **2026-12-30:** also on two AWS machines with k3s, with the code before the review: `AWS_KUBERNETES_PLAN.md`. **The corrected code then ran on a fresh local cluster: 19 of 19 drills.** It has not run on AWS.

## Parts

| Path | Content |
|---|---|
| `deploy/kubernetes/namespaces.yaml` | Three namespaces, each with the "restricted" pod security level |
| `deploy/kubernetes/tensorramp/` | Chart: PostgreSQL, API, worker server, checkpoints, MLflow, Prometheus, Grafana, and the rules for the worker namespace |
| `deploy/kubernetes/tensorramp-worker/` | Chart: one agent on one node. `values-gpu.yaml` is a GPU profile for review only |
| `deploy/kubernetes/kind.yaml`, `values-local.yaml` | Local cluster and its settings |
| `docker/control-plane/`, `docker/mlflow/` | Two images, built without network |
| `docker/frontend/` | Console and its HTTPS edge. Building downloads Node.js (80 MB) and packages (124 MB) |
| `scripts/kubernetes_local.py`, `scripts/kubernetes_drills.py` | Operation and verification |

## Preparation: 588 MB, once, only with approval

Everything stays in the ignored folder `.local/k8s`. No global install, no `~/.kube`, no change to Docker Desktop.

| What | Version | Size | SHA-256 |
|---|---|---|---|
| kind (darwin-arm64) | 0.33.0 | 10 MB | `0c8c7dbe…61f4b4f` |
| Helm (darwin-arm64 archive) | 4.3.3 | 19 MB | `f9159afc…2ef27f5462` |
| `kindest/node` | 1.36.4 | 352 MB | `099e0493…e3cbfaed` |
| 30 wheels, control plane | `docker/control-plane/requirements.lock` | 18 MB | in the lock |
| 74 wheels, MLflow | `docker/mlflow/requirements.lock` | 189 MB | in the lock |

`kubectl` comes with Docker Desktop. The images of the CPU worker, exporter, PostgreSQL, Prometheus and Grafana must already be in the local Docker. The Python locks are for Linux ARM64 and CPython 3.11; an x86-64 cluster needs its own.

```sh
bash deploy/kubernetes/fetch.sh   # downloads and checks everything above
docker build --build-context wheels=.local/k8s/wheels/control-plane -f docker/control-plane/Dockerfile -t tensorramp-control:local .
docker build --build-context wheels=.local/k8s/wheels/mlflow        -f docker/mlflow/Dockerfile        -t tensorramp-mlflow:local .
docker build -f docker/frontend/Dockerfile -t tensorramp-frontend:local .   # needs the network
```

## Install

```sh
P=.venv/bin/python
$P scripts/kubernetes_local.py create
$P scripts/kubernetes_local.py images
$P scripts/kubernetes_local.py install
$P scripts/kubernetes_local.py administrator     # password in .local/k8s/private/console-password
$P scripts/kubernetes_local.py worker --name one --node control
$P scripts/kubernetes_local.py worker --name two --node second
$P scripts/kubernetes_local.py status
```

- `install` creates passwords and a certificate authority in `.local/k8s/private` and passes them to the cluster as secrets. The charts contain only their names.
- `worker` creates a one-time invitation, approves one CPU and 1 GiB, starts the agent and deletes the invitation. It also tries the training image and offers the worker as a target; an administrator approves it in the console. **That check needs Docker, so it runs on the operator's machine, not in a pod.**
- Both can be repeated. An existing secret is never replaced.
- **A cluster from before 2026-12-30:** first `install` (makes the secrets `tensorramp-backup-key` and `tensorramp-mlflow`, and the new rules), then `worker` again for each agent. Between the two an old agent cannot create or remove pods, because each agent now has its own account.
- A migration that fails ends the pod with the kind of its error. A database that is missing is awaited for three minutes, then Kubernetes starts the pod again.

**On another cluster:** apply the namespaces, create the secrets named in `values.yaml`, and set `workers.apiServer` to the addresses behind the `kubernetes` service. The network plugin **must** enforce network policies, and the kubelets need `podPidsLimit`; the `bounds` drill checks both.

## Look inside

Nothing is published. Use a forward, for example:

```sh
export KUBECONFIG=$PWD/.local/k8s/kubeconfig
kubectl -n tensorramp-control port-forward deploy/api 8000
kubectl -n tensorramp-control port-forward deploy/mlflow 5105            # user tensorramp, .local/k8s/private/mlflow-password
kubectl -n tensorramp-monitoring port-forward deploy/grafana 3001:3000   # user admin, .local/k8s/private/grafana-password
```

Console: `kubectl -n tensorramp-control port-forward deploy/console 3443`. The browser must find the name `console.internal` at 127.0.0.1 and trust `.local/k8s/private/console/ca.pem`. The drill `console` does both only for its own browser.

## Upgrade

1. Let jobs without a retry left finish. Load the new images.
2. Upgrade the control plane chart; the old control plane must be gone. Then upgrade every agent.
3. In between, old agents get no new job. One that runs a job may be unable to prove its end; its capacity stays taken until it is updated, and the job then goes on from its last accepted checkpoint.

Tried on 2026-12-31 from commit `16d9b42` during a LoRA job: drill `upgrade`, one Mac, one sample.

## Console, alerts, backup

| Value | Effect |
|---|---|
| `console.enabled`, `console.name`, `console.allowedCidrs` | Console over HTTPS under this name, only for these addresses. Needs a secret with certificate and key, named in `values.yaml` |
| `alerts.mail.enabled`, `serverCidrs`, `port` | E-mail; settings and password come from a secret. The receiver itself always runs with monitoring |
| `backup.enabled`, `backup.schedule`, `backup.keep` | Nightly dump and checkpoint copy. Limits and restore: `BACKUP_AND_RECOVERY.md` |

In a cluster the console's *System* page shows Prometheus, Grafana and MLflow as unreachable, because network rules forbid the way. Its own metrics are not collected.

## Verify

```sh
for d in backup-alerts bounds identities image recovery last-checkpoint transfer given-up startup restarts preemption lost-node console client alerts disaster reinstall timings outside; do $P scripts/kubernetes_drills.py $d; done
```

About 17 minutes together. Run `backup-alerts` first: it needs a cluster that never had a backup. `alerts` and `disaster` take about three minutes each, the others less than two. **`disaster` really deletes database and checkpoints of the test cluster.** Each writes JSON to `.local/k8s/evidence`. `lost-node` freezes the second node's container and always resumes it. Run `outside` last: it judges everything the others left behind.

## Operate

| Task | How |
|---|---|
| Upgrade | Build and load the image, then `install`. For an agent: the worker chart again, or delete its pod. Agents stop their workload first. **Control plane first, then the agents;** an outdated agent gets no new job until then (decision 0044) |
| Close enrollment | `helm upgrade … --set workerServer.enrollment=false` |
| End a worker | `remote_admin revoke` in the worker-server pod, then `helm uninstall NAME -n tensorramp-workers` |
| Move a job after a loss | `remote_admin reassign`; refused until the old pod is proven gone |
| New server certificate | Issue `server.pem`, replace the secret `tensorramp-worker-server`, restart the worker server. The local one is valid for 7 days |

**Quarantined capacity.** Look at the pod named `tensorramp-<launch ID>`.

- *Node away:* bring it back. The agent proves the end within seconds.
- *Pod still starting:* the agent waits up to 60 s for the container, then ends it, which gives the proof.
- *`ContainerStatusUnknown`:* the node lost track of the container, or the training image was removed by hand while the agent was running. There is no command to release it, on purpose.
- *Never remove the finalizer by hand.* It is the only link to the proof.

## Remove

`helm uninstall tensorramp` keeps all volumes, secrets and the rules of the worker namespace. `kubernetes_local.py install` brings the services back with their data.

`kubernetes_local.py delete --yes` deletes the cluster **with all its data and secrets**. Evidence and downloads stay. The development database, MLflow and monitoring are separate and are not touched.

## Limits

- One Mac, one Docker, three node containers: two nodes are separate kubelets, not separate machines.
- The volumes are directories of one node. On network storage a volume can get a new device number, and TensorRamp then refuses the registered store. This must be solved before cloud use.
- PostgreSQL traffic inside the cluster is limited by network policy but not encrypted. Worker traffic uses mutual TLS.
- An agent can still **read** the pods of other agents in its namespace (names, sizes, image). It cannot change, remove or create them.
- PostgreSQL is a single instance. Its nightly backup stays in the same cluster and is not encrypted.

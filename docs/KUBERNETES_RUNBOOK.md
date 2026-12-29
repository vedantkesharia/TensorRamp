# Kubernetes runbook

**Scope: a local test cluster, CPU only.** No GPU, no cloud. Why it works this way: decision 0036. What is still missing for GPUs: `KUBERNETES_PLAN.md`.

> Since 2026-12-28 the job API in the chart is closed (`jobApi.trusted: false`). `values-local.yaml` opens it for the drills. The changed chart was rendered and checked, not installed again.

> Since migration 0035 only the init containers use the owner of the database. API and worker server use the role `scheduler`, the publisher `tracking` (secret `tensorramp-database-roles`). Rendered and checked offline; **not installed on a cluster**. The control-plane image must be rebuilt first.

> Since the evening of 2026-12-28 the chart also has an alert receiver with optional e-mail, a nightly backup, and the console with HTTPS (off by default). **Rendered and checked offline; never installed.** Before an installation: rebuild both images. The console also needs the frontend image, `docker/frontend/Dockerfile`, which was never built (it downloads a Node.js image).

## Parts

| Path | Content |
|---|---|
| `deploy/kubernetes/namespaces.yaml` | Three namespaces, each with the "restricted" pod security level |
| `deploy/kubernetes/tensorramp/` | Chart: PostgreSQL, API, worker server, checkpoints, MLflow, Prometheus, Grafana, and the rules for the worker namespace |
| `deploy/kubernetes/tensorramp-worker/` | Chart: one agent on one node. `values-gpu.yaml` is a GPU profile for review only |
| `deploy/kubernetes/kind.yaml`, `values-local.yaml` | Local cluster and its settings |
| `docker/control-plane/`, `docker/mlflow/` | The two new images, built without network |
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
```

## Install

```sh
P=.venv/bin/python
$P scripts/kubernetes_local.py create
$P scripts/kubernetes_local.py images
$P scripts/kubernetes_local.py install
$P scripts/kubernetes_local.py worker --name one --node control
$P scripts/kubernetes_local.py worker --name two --node second
$P scripts/kubernetes_local.py status
```

- `install` creates passwords and a certificate authority in `.local/k8s/private` and passes them to the cluster as secrets. The charts contain only their names.
- `worker` creates a one-time invitation, approves one CPU and 1 GiB, starts the agent and deletes the invitation.
- Both can be repeated. An existing secret is never replaced.

**On another cluster:** apply the namespaces, create the six secrets named in `values.yaml`, and set `workers.apiServer` to the addresses behind the `kubernetes` service. The network plugin **must** enforce network policies, and the kubelets need `podPidsLimit`; the `bounds` drill checks both.

## Look inside

Nothing is published. Use a forward, for example:

```sh
export KUBECONFIG=$PWD/.local/k8s/kubeconfig
kubectl -n tensorramp-control port-forward deploy/api 8000
kubectl -n tensorramp-control port-forward deploy/mlflow 5105
kubectl -n tensorramp-monitoring port-forward deploy/grafana 3001:3000   # user admin, .local/k8s/private/grafana-password
```

## Console, alerts, backup

| Value | Effect |
|---|---|
| `console.enabled`, `console.name`, `console.allowedCidrs` | Console over HTTPS under this name, only for these addresses. Needs a secret with certificate and key, named in `values.yaml` |
| `alerts.mail.enabled`, `serverCidrs`, `port` | E-mail; settings and password come from a secret. The receiver itself always runs with monitoring |
| `backup.enabled`, `backup.schedule`, `backup.keep` | Nightly dump and checkpoint copy. Limits and restore: `BACKUP_AND_RECOVERY.md` |

In a cluster the console's *System* page shows Prometheus, Grafana and MLflow as unreachable, because network rules forbid the way. Its own metrics are not collected.

## Verify

```sh
for d in bounds recovery restarts preemption lost-node timings reinstall outside; do $P scripts/kubernetes_drills.py $d; done
```

Each takes under a minute and writes JSON to `.local/k8s/evidence`. `lost-node` freezes the second node's container and always resumes it. Run `outside` last, 30 seconds after the others, so that Prometheus has fresh data.

## Operate

| Task | How |
|---|---|
| Upgrade | Build and load the image, then `install`. For an agent: the worker chart again, or delete its pod. Agents stop their workload first |
| Close enrollment | `helm upgrade … --set workerServer.enrollment=false` |
| End a worker | `remote_admin revoke` in the worker-server pod, then `helm uninstall NAME -n tensorramp-workers` |
| Move a job after a loss | `remote_admin reassign`; refused until the old pod is proven gone |
| New server certificate | Issue `server.pem`, replace the secret `tensorramp-worker-server`, restart the worker server. The local one is valid for 7 days |

**Quarantined capacity.** Look at the pod named `tensorramp-<launch ID>`.

- *Node away:* bring it back. The agent proves the end within seconds.
- *`ContainerStatusUnknown`:* the node lost track of the container, or the training image was removed by hand while the agent was running. There is no command to release it, on purpose.
- *Never remove the finalizer by hand.* It is the only link to the proof.

## Remove

`helm uninstall tensorramp` keeps all volumes, secrets and the rules of the worker namespace. `kubernetes_local.py install` brings the services back with their data.

`kubernetes_local.py delete --yes` deletes the cluster **with all its data and secrets**. Evidence and downloads stay. The development database, MLflow and monitoring are separate and are not touched.

## Limits

- One Mac, one Docker, three node containers: two nodes are separate kubelets, not separate machines.
- The volumes are directories of one node. On network storage a volume can get a new device number, and TensorRamp then refuses the registered store. This must be solved before cloud use.
- PostgreSQL traffic inside the cluster is limited by network policy but not encrypted. Worker traffic uses mutual TLS.
- PostgreSQL is a single instance. Its nightly backup stays in the same cluster and is not encrypted.

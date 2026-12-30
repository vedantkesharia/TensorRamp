# Remote workers

A worker machine runs training for the control plane over an encrypted connection. Both sides prove who they are.

**Status (2026-12-27): locally verified.** Real TLS, real separate processes, real CPU containers, one Mac.

| Claim | Status |
|---|---|
| Encrypted transport, certificates, credentials, revocation | Locally verified |
| Separate worker agent, dispatch, training, recovery, reclamation on CPU | Locally verified |
| Two worker machines | **Simulated**: two agents on one Mac share one Docker daemon |
| Two real machines, a real network between them | Prepared, pending approval: `AWS_DISTRIBUTED_PLAN.md` |
| CUDA, GPU isolation, GPU reclamation | Implemented, **simulated** only; see `CUDA_WORKER.md` |

Code: `backend/tensorramp/` (`pki.py`, `worker_identity.py`, `remote_server.py`, `remote_dispatch.py`, `worker_client.py`, `worker_agent.py`, `remote_admin.py`). Migration 0032. Decision 0034.

## How it fits together

```text
control machine                                   worker machine
  remote_server                                     worker_agent
    worker port      <-- mutual TLS --------------    own key, own credential
    enrollment port  <-- TLS, server proves itself    local Docker
    metrics port (loopback HTTP)                        training container (no network, no secrets)
  PostgreSQL, checkpoint store, CA key
```

- The agent always opens the connection. The control plane never connects to a worker.
- PostgreSQL stays the only authority. The agent has no database address and refuses to start if one is in its environment.
- The public job API, documentation pages and operator commands are not reachable through these ports.
- A remote worker is an ordinary CPU pool owned by one agent. Admission, quotas, fairness, dispatch epochs, fencing tokens and preemption are the same code as for local workers.

## Two proofs for every request

1. **Client certificate.** Its name contains the worker's identity and enrollment generation. The server takes it from the TLS connection, never from a header.
2. **Credential.** A random secret. The server knows only its SHA-256 hash.

Both must belong to the same worker. Both are checked in PostgreSQL on every request, so a revocation also ends connections that are already open. Changes to dispatches and leases are checked again when the transaction commits.

After that, each operation must match the worker, dispatch, epoch, attempt, fencing token, launch and reservation. A wrong value gets the same `404` as an unknown dispatch.

**TLS version:** at least 1.2, with forward secrecy. Python 3.9 on this Mac uses LibreSSL 2.8.3, which has no TLS 1.3. With TLS 1.2 an eavesdropper can read the certificate, which contains the worker's random ID, but not the credential or any content. Use a Python with OpenSSL 3 on real machines.

## Set up

**Short way on the control machine** (2026-12-28), with folders, roles and certificate handled for you:

```sh
sh scripts/tensorramp.sh remote-workers --name tensorramp.internal --address 10.0.0.5 --private-network
sh scripts/tensorramp.sh invite --output FOLDER
sh scripts/tensorramp.sh approve-worker --agent-id AGENT --name "Worker 1" --cpu 2 --memory-gib 4 --image IMAGE
sh scripts/tensorramp.sh remote-workers --close-enrollment      # after the last worker has joined
```

`start` then also starts the worker server. Without `--address` it listens on this machine only. The worker itself uses `worker_agent enroll` and `run`, as below. CPU workers may be x86-64 or ARM64; the worker needs the same image, by the same ID. The long way, step by step:


Keep the CA directory in an ignored folder such as `.local/`. All directories are created with mode 0700 and files with 0600; other modes are refused.

```sh
export PYTHONPATH=backend:ml          # and TENSORRAMP_DATABASE_URL on the control machine
A=".venv/bin/python -m tensorramp.remote_admin"

${=A} init-ca --pki .local/pki
${=A} server-certificate --pki .local/pki --name 127.0.0.1 --name localhost --days 30

${=A} register-store --store /absolute/registered/store   # new deployment only; the directory must exist

.venv/bin/python -m tensorramp.remote_server --pki .local/pki --store /absolute/registered/store \
  --port 9443 --enrollment-port 9444 --metrics-port 9465
```

`${=A}` is zsh; in other shells write the command out. Loopback is the default. `--private-network` also allows a private address; public, link-local and wildcard addresses are always refused. Using it on a real network is a separate decision.

### Enroll a worker

```sh
# Control machine. Prints the agent ID; the secret goes only into the directory.
${=A} invite --pki .local/pki --output .local/invitation

# Move .local/invitation to the worker over a channel you already trust, such as SSH. Then on the worker:
.venv/bin/python -m tensorramp.worker_agent enroll --invitation .local/invitation \
  --identity .local/worker --server https://127.0.0.1:9444

# Control machine: approve what the worker may use.
${=A} add-pool --agent-id AGENT --cpu-millicores 1000 --ram-bytes 1073741824 \
  --image-id sha256:... --store /absolute/registered/store     # add --priority for cooperative preemption

# Worker:
.venv/bin/python -m tensorramp.worker_agent run --identity .local/worker --server https://127.0.0.1:9443 \
  --staging .local/worker-staging --image-id sha256:...
```

- **Whom you trust with a worker:** its administrator. The certificate proves which machine speaks, not that it tells the truth. A hostile administrator could falsify the results of the jobs on that machine and report an end that did not happen, but not act for other workers. Decision 0044.
- **Where trust starts:** the invitation directory holds the CA certificate and a one-time token. Whoever moves it must protect it. Everything later depends on this step.
- The worker creates its private key and credential itself. Only a signing request and a hash leave it.
- The server uses only the public key of the request. Requested names or extra rights are ignored.
- The token works for 15 minutes and for one key. The same worker may repeat the request after a lost answer; any other second use is refused.
- The certificate only works for its confirmation until the worker has confirmed it. The agent does this when it starts.
- Delete the invitation directory afterwards.

### Rotation and revocation

| Case | What to do |
|---|---|
| Normal renewal | Nothing. The agent replaces key, certificate and credential after two thirds of the certificate's life. The old ones stop working at the next successful confirmation |
| Interrupted renewal | Nothing. The agent finishes it at the next start |
| Stolen or retired worker | `revoke --agent-id AGENT`; effective immediately |
| Worker replaced or its identity expired | `invite-again --agent-id AGENT --pki ... --output ...`; ends the old generation at once |
| Server certificate, at most 90 days | Issue it again and restart the server |
| CA, one year, or a stolen CA key | Create a new CA in a new directory and enroll every worker again. There is no overlap mechanism |

`list` shows identities, generations and valid certificates without secrets.

## A job on a remote worker

1. The scheduler reserves capacity and creates a dispatch, only for an agent seen in the last 10 seconds.
2. The agent claims and acknowledges it. The acknowledgement creates the attempt and its fencing token.
3. The agent fetches the specification and, for a resumed job, the last accepted checkpoint.
4. It creates the container but does not start it, records the container ID, and only then starts it. A crash at any point leaves a container that can be found again.
5. It renews the lease every sixth of its length and uploads checkpoints. Uploads are limited in size, unpacked by fixed file names, hashed, and published atomically. Model files are not unpickled by the server.
6. It publishes the result once, removes the container, and reports the removal.

The container has no network, no Docker socket, no credential and no key. It sees only its own staging directory. The agent does not follow links that a workload places there.

**The agent stops by itself.** It counts its lease from the moment it *sent* the last successful renewal and kills the workload one second before that ends. It does not need the control plane for this.

## When something fails

**An expired lease ends authority, not execution.** Capacity becomes free only after the owning agent confirms that the container is gone.

| Situation | Attempt | Capacity |
|---|---|---|
| Workload crashes, agent alive | `failed`; the job is queued again | Free after confirmed removal, 0.18 s measured |
| Agent stopped normally | `failed` (`agent_stopping`) | Free after confirmed removal |
| Agent killed and restarted | Expired or `agent_restarted` | The new process finds and removes the old container, and then the files of that job |
| Connection lost | `expired` when the lease ends | Occupied, then **quarantined** after 60 s |
| Agent returns later | Its old token is refused | Free once it confirms removal |
| Certificate or credential revoked during work | Expires | The agent stops the container but can no longer prove it: stays quarantined |
| Control plane restarts within the lease | Continues | Unchanged |
| Upload interrupted or damaged | Continues and retries | Unchanged; no partial copy remains |

- The control plane never asks its own Docker about a remote container. "No such container" on the wrong machine would be false proof.
- **Move a waiting job to another worker:** `reassign --job-id JOB --group-id GROUP`. Both groups must use the same image. It is refused while any reservation of the job is still occupied, and once the old worker has taken the job again. To retire a worker, stop its agent first (it ends its work and reports), wait about 40 seconds for the scheduler to give up on it, then move the job.
- **Lost for good:** if a worker never returns, its job and capacity stay blocked. Invite the same machine again and start the agent there; it reconciles and reports. There is no command that declares a machine dead, because nothing could check that claim.

## Threats

| Threat | Answer |
|---|---|
| Eavesdropping, changed traffic, false server | TLS with a private CA; server name is checked; no retry against an impostor |
| Stolen credential or stolen certificate alone | Useless without the other, also on the older loopback API |
| Worker acting for another worker | Identity comes from the connection; every row is checked against it |
| Replayed or late message | Epoch, attempt and fencing token; repeats return the first answer or are refused |
| Harmful training code | No network, no secrets, read-only container, bounded resources |
| Stolen CA key | **Not limited by design:** the attacker can create certificates. They still fail without a database entry and a credential |

**Not protected against:** an administrator of a worker machine. That person can read its keys and jobs, and can report a false removal. Also not covered: hardware attestation, a hostile workload that escapes its container, denial of service, and separation of tenants. This is not a complete defence against hostile workloads.

The CA key is stored unencrypted, readable only by its owner, on the machine that issues certificates.

## Monitoring

`--metrics-port` serves Prometheus text on loopback. Names start with `tensorramp_worker_server_`:

| Metric | Shows |
|---|---|
| `tls_handshakes_started_total`, `tls_connections_total` | Started, and completed with a valid client certificate. The difference is refused or broken handshakes |
| `authentication_failures_total{reason}` | Refusals after the handshake |
| `enrollments_total{outcome}`, `certificates_issued_total{kind}`, `certificates{status}`, `agents{status}` | Identity life cycle |
| `requests_total{result}`, `request_seconds{operation}`, `transfer_bytes_total{direction}` | Traffic and failures |
| `acknowledgement_seconds`, `readiness_seconds`, `reclamation_seconds`, `terminations_total{outcome}`, `reservations{status}` | Dispatch and reclamation |

Labels have fixed values and never contain IDs, serial numbers or names. Counters restart with the process; the totals by `status` come from the database.

`readiness_seconds`, `initialization_seconds`, `restore_seconds` and `reclamation_seconds` have the label `resource` (`cpu` or `gpu`). GPU metrics additionally name the device.

Dashboard 5, four alerts and the scrape job exist; the target list is empty by default. How to fill it: `OBSERVABILITY.md`. The monitoring database role was not extended.

## Tests

```sh
. .local/obs-env.sh
ONLY="tests/test_remote_security.py tests/test_remote_agents.py" zsh .local/inference-benchmark/regression-parallel.sh
```

- `test_remote_security.py`: real sockets, certificates and PostgreSQL. No transport or authentication is replaced.
- `test_remote_agents.py`: control plane and agents as separate processes with real containers.

Both helper files are local and ignored by Git. Do not run `test_worker_auth.py` against the same database at the same time: its cleanup revokes every worker created meanwhile. Keep the computer awake (`caffeinate -is`), because leases expire during sleep.

Measurements: `scripts/measure_remote_worker.py`; results in `BENCHMARKING.md`.

## Before a machine outside a private network, or a GPU

1. Approval for a network address, plus a firewall rule for the worker port only.
2. A current Python with TLS 1.3 on both sides, and synchronized clocks (certificates allow 60 seconds).
3. ~~A test of real network loss between two machines.~~ Done on 2026-12-29: `AWS_DISTRIBUTED_PLAN.md`.
4. For CUDA: `CUDA_WORKER.md` and, for AWS, `AWS_GPU_VALIDATION_PLAN.md`.

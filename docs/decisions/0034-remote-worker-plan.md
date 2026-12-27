# 0034: Authenticated remote workers and CUDA reclamation

**Steps 1–3 accepted and implemented 2026-12-27, locally verified.** Steps 4–6 stay a plan (step 6 in part done) and need approval. The original plan follows the decision. No cloud resource, GPU session or paid service was used.

## Decision (2026-12-27)

The user chose client certificates **combined with** the existing credentials, and the `cryptography` package.

- **Transport:** Python `ssl` with a project-local ECDSA P-256 authority. Separate enrollment port. Only loopback addresses are accepted.
- **Identity:** the certificate is read from the TLS connection and checked in PostgreSQL on every request, together with the credential.
- **A remote pool is a normal CPU pool with an owning agent.** Admission, dispatch, fencing and preemption were reused, not copied. Migration 0032 adds two tables, one column and stricter commit-time checks.
- **Reclamation:** only the owning agent can confirm that a container is gone. The control plane's own Docker is never asked.
- **Dependency:** `cryptography==51.0.1` (with `cffi` and `pycparser`), installed from the approved local wheel folder. Nothing was downloaded.

**Changed from the plan**

| Plan | Now | Reason |
|---|---|---|
| TLS 1.3 | TLS 1.2 or newer | Python 3.9 here uses LibreSSL 2.8.3 without TLS 1.3. The certificate, which holds a random worker ID, is visible to an eavesdropper; the credential and content are not |
| Short overlap during rotation | Old and new certificate are valid until the new one is confirmed | Survives a lost answer without a time window |
| Tests in containers | Agents as separate processes that start containers | The agent has to control Docker; giving a container that control would be weaker |

**Consequences**

- A worker that never returns blocks its job and capacity until its machine reports. This is intended.
- A stolen CA key means enrolling every worker again.
- An administrator of a worker machine can still report a false removal.

Use and threat model: `../REMOTE_WORKERS.md`.

# Original plan (2026-12-27)

## What exists

- A separate worker API on `127.0.0.1:8001` that rejects non-loopback clients: heartbeat, inventory, dispatch claim, renew and checkpoint transfer.
- One expiring, revocable credential per worker, stored as a SHA-256 hash (0022). Dispatch epochs and fencing tokens checked at commit (0023, 0025).
- Physical CPU reclamation: a reservation is released only after the container's removal is confirmed; otherwise it is quarantined.
- GPUs exist only as simulated inventory. A database constraint forbids a container on a reservation that has a device.

## What is missing

| Gap | Risk |
|---|---|
| No encryption | A bearer credential could be read on the network |
| Credentials are handed over by a local function call | No safe first contact with a remote machine |
| Inventory is only declared | A worker can claim hardware that it does not have |
| Only local Docker can confirm termination | A lost remote worker may still be using its GPU |

## Rules

1. **An expired lease ends authority, not execution.** A device becomes free only after confirmed termination. No confirmation means quarantine, never reuse.
2. The control plane never opens a connection to a worker. Workers connect to it.
3. PostgreSQL stays the authority; workers get no database access.
4. Every new step fails closed.

## Steps

| Step | Content | Done when |
|---|---|---|
| 1. Encrypted transport | TLS 1.3 with a private CA for the worker API; client certificates per worker; loopback stays the default; a non-loopback bind needs both | Plain HTTP, a wrong CA, an expired, revoked or swapped certificate are all refused |
| 2. Credential delivery | One-time enrollment token (minutes, single use, stored hashed). The worker creates its own key and sends a signing request. Rotation with a short overlap; immediate revocation | Replay, a second use and a race of two workers fail; no secret in logs, arguments or images |
| 3. Remote worker agent | Separate process, no database driver; bounded retries; stops its own job when it cannot renew before the lease ends | Network cut, delayed renewals and a restarted control plane never give two accepted results |
| 4. Device isolation | One GPU by UUID per container; exclusive reservation; inventory compared with `nvidia-smi` on the worker; lift the database constraint through a migration | A second job on the same device is refused; a changed UUID quarantines the device |
| 5. Trusted reclamation | Agent stops the container, confirms removal, then checks that no process and no unexpected memory remain on the GPU; signed report bound to attempt and fencing token | Kill, hang, driver error, lost agent and reboot (new boot ID) end in either confirmed release or quarantine |
| 6. Monitoring | Counts for refused authentication, certificate expiry and quarantined devices | Existing drills plus one per new failure |

**Order and scope:** steps 1–3 can be built and tested on this Mac with two separate containers and no GPU. They are the next bounded milestone. Steps 4–5 can be coded against a stand-in for `nvidia-smi`, which counts only as **Simulated**; a separately approved session on a real NVIDIA machine is needed for **GPU-verified**.

## Decisions for the user (the first two are decided, see above)

- **Client certificates plus the existing credential** (recommended: a stolen token alone is useless), or TLS with bearer credentials only.
- **`cryptography` as a new dependency** to issue certificates, or the `openssl` command. The package needs download approval.
- **Where a real GPU test could run.** Kaggle cannot accept incoming connections and has short sessions; it can only act as a worker that connects out, which would need a publicly reachable control plane. That is not recommended before steps 1–3 have been reviewed.

## Not included

Kubernetes, AWS, autoscaling, several tenants on one GPU, MIG, and hardware attestation. A malicious administrator of a worker machine can still falsify its reports; the design limits what such a worker can affect, not what it can claim.

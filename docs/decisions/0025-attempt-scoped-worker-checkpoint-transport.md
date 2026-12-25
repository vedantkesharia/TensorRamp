# Decision 0025 — attempt-scoped worker checkpoint transport

## Status

Accepted and implemented as a local-only extension to the identity-bound worker API; no schema migration is required.

## Decision

Enrolled, currently authorized worker agents may upload and retrieve a checkpoint only through their acknowledged dispatch. Each request binds the bearer identity to the dispatch, owner ID and epoch, reservation, launch, running attempt, fencing token, current job lease, and registered snapshot store in PostgreSQL. The transaction rechecks authority after the bounded request body is received and before publishing metadata. Physical-device reservations are rejected.

Uploads accept a bounded ZIP containing exactly the checkpoint files required by the job manifest. The service validates entry names and types, expands within configured limits, and reuses the existing CPU or LLM checkpoint validators and SHA-256 artifact manifest checks. A complete validated transfer is fsynced in private attempt/fence/checkpoint-scoped staging before the authoritative transaction. Publication reuses `checkpoints.publish`, which snapshots immutable files and updates `ManagedCheckpoint` and `LatestCheckpoint` under the existing lease/fencing checks. Duplicate matching uploads are idempotent; conflicting content, stale authority, partial archives and corruption are rejected. If the process stops after staging but before metadata commit, an authorized retry can publish the staged content without retransmitting it. The stage directory is removed after successful publication.

Retrieval requires the same current dispatch authority and the requested checkpoint to be the job's current authoritative checkpoint. It revalidates the artifact manifest and confines the file URI to the registered store before producing a bounded ZIP with a SHA-256 response header and `Cache-Control: no-store`. The API does not expose database credentials or arbitrary filesystem paths to workers.

## Trust and limitations

The worker API remains plaintext and bound to loopback. This is not a local-user isolation boundary: the general job API remains unauthenticated, bearer credentials are not remotely deliverable, and local processes may reach loopback. Do not deploy workers remotely or enable GPU scheduling. Remote use requires authenticated encrypted transport, secure enrollment/secret delivery, complete API authorization and independently verified runtime/device reclamation.

The routes accept only local CPU reservations and create no execution state machine or resource-release path. Existing trusted Docker inspection remains the authority for local physical CPU termination. A worker heartbeat, successful checkpoint upload, expired lease or authenticated claim cannot prove hardware release; uncertain physical resources remain quarantined. No S3 backend, transfer throughput benchmark, worker termination acknowledgement, remote execution or physical GPU scheduling is implemented. A complete staged upload left by a fenced-off worker is non-authoritative and may need later orphan cleanup; it cannot change the published checkpoint pointer.

## Verification

PostgreSQL integration tests exercise authenticated publication/retrieval, cross-worker and stale-epoch/fence denial, concurrent duplicate uploads, credential expiry/revocation, corrupt and partial archive rejection, idempotent retry, transaction rollback between staging and metadata publication, a separate local worker process and API restart. Transfer tests use generated CPU fixtures and stub only the physical-runtime authority check; they do not prove Docker termination or remote runtime security. Existing CPU runtime/reclamation tests remain separate.

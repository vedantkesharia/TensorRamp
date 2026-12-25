# Local PostgreSQL control plane
Use PostgreSQL uniqueness for idempotency and retain manifests alongside job records. The control plane does not require a GPU. Atomic publication, fencing and distributed execution require separate designs and tests before implementation.

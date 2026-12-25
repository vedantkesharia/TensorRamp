# Future GPU admission design

Original design record. The first simulated exclusive reservation implementation is described in decision 0014. Physical GPU scheduling, quota service, pricing integration and cloud resources remain unimplemented.

Authenticated workers should register stable hardware identity, device/partition IDs, total VRAM, capabilities and fresh inventory with an expiry and generation. Workloads should declare minimum VRAM, GPU count, device/precision capabilities, priority and a bounded runtime/cost estimate. PostgreSQL should atomically lock the relevant inventory and tenant quota/budget rows, create fenced attempt-scoped reservations, and admit only if allocatable capacity and persistent budget are sufficient. Treat observed free VRAM as telemetry, not a race-free reservation; never trust stale inventory or sum incompatible devices.

Queue selection needs deterministic priorities, aging/fairness and tenant quotas, with tests for starvation and concurrent overcommit. Persist allocation, usage, rate assumptions, charges, limits and idempotent settlement; fail closed if price or budget data is unavailable. For preemption, publish and verify a fenced checkpoint before releasing resources, then requeue with explicit retry and fairness policy. Reconciliation must fence expired attempts, release their reservations exactly once and avoid reallocating a device until the old process is confirmed stopped or isolated. A disconnected worker is not proof its GPU is free.

Before any real GPU scheduling, implement capability authentication, transactional reservation/release, failure-injection and concurrency tests, telemetry and local simulation clearly labeled as such. Kubernetes, AWS and any paid execution remain separately approved future work.

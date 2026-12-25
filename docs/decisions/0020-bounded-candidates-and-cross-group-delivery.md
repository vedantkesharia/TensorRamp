# Decision 0020 — paged candidate scans and cross-group CPU dispatch

Status: implemented for the trusted, single-inventory local CPU pool and simulated scheduling paths. This extends decisions 0016 and 0019. Subsequent simulated multi-worker admission is described in decision 0021; remote worker authentication is not implemented.

## Historical design boundary for a multi-worker domain

At this decision's original scope the pool key was also its only worker identity. Decision 0021 now describes simulated-worker membership, worker-specific admission, heuristic fair-share normalization and the remaining cross-worker delivery limitations. The existing physical CPU receiver authorization and termination confirmation remain unchanged.

## Candidate selection

Policy arbitration reads queued `(Job, SupervisedJob)` rows in stable `job_id` keyset pages of 64, using the composite `(group_id, job_id)` index. The page size limits rows materialized by one candidate query; it is not an admission `LIMIT`. The cursor advances until the queue is exhausted, and the best eligible candidate is selected by the existing complete policy key, including FIFO/job-ID tie-breaking, trusted priority, deadlines, fair-share score, quota/budget rejection, compatible placement, protected-job draining and preemption. A feasible job after any number of pages remains visible in the same decision. A newly submitted job behind the cursor is considered on the next poll.

Fair-share reservation history is aggregated by PostgreSQL per tenant rather than materializing every historical reservation in Python. Compatibility-placement demand is counted per inventory device while candidates are scanned. The selected candidate is still revalidated in the existing locked reservation transaction.

This bounds candidate-row memory to one page in the ordinary policy path, plus O(tenant count), O(device count) and fixed rejection counters. The strict-priority preemption path retains its ranked candidate list so existing proposal ordering and side effects remain unchanged; its memory remains O(candidate count). Total database work and the time holding the pool lock remain O(number of queue rows), and tenant quota previews may issue per-candidate reads. Statement and lock timeouts bound individual SQL statements, not total arbitration duration. A complete nonbackfilling scan is still required when no candidate fits or when the earliest protected job is capacity-blocked. These are explicit remaining limits, not an implied fixed-time guarantee.

## Durable delivery to equivalent groups

An enrolled `resource-cpu` group may receive a dispatch from another group only when both groups are bound to the same scheduling-pool worker, reference that same local CPU worker, use the same immutable worker image, and retain the same runtime. PostgreSQL rechecks this relationship at commit. A claim records `receiver_group_id`; the broker must present it with the owner and epoch to claim execution. Reassignment changes receiver and advances the epoch, fencing the prior broker. Existing job authorization, launch, reservation, execution lease and physical reclamation checks remain in force.

Discovery uses ordered 64-row keyset batches over pending and expired-owner dispatches. It is durable in PostgreSQL and requires no notification. The local service's existing periodic polling is the bounded fallback for missed signals, disconnects and duplicate wake-ups. Only a claimable database row grants work; a notification, group membership alone, expired ownership or ambiguous Docker state does not. No remote authentication boundary is claimed.

## Startup crash window

The dispatch-specific test kills a broker after the local Docker daemon has returned the create response but before the container ID is committed. The name and `org.tensorramp.owner` launch label identify only that test's inert `created` container. It cannot start without the durable identity transaction. After lease expiry, recovery finds the exact labeled container by deterministic name, removes it on the enrolled daemon, confirms absence, and only then releases the reservation. Failed or ambiguous inspection continues to quarantine and hold physical capacity.

## Verification and evidence

At the time of this decision the dedicated PostgreSQL test DB was at migration 0023. See `TESTING.md` and `BENCHMARKING.md` for current results, query-plan evidence, comparable scheduler measurements, cross-group CPU process observations and their limits. Physical GPU allocation remains disabled. Actual CUDA execution, AWS, Bedrock and paid services are outside this decision.

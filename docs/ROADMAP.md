# Roadmap

## Completed manual QLoRA evidence and next milestone (2026-12-25 UTC)

The user manually completed the v4 eight-step LoRA-versus-QLoRA experiment on Kaggle. Both method archives and the cross-method report validated; the registered evidence is linked as one pair while preserving the original pilot and CUDA comparison rows. The reported accelerator assignment was two Tesla T4s, with exactly one selected and visible. Detailed results and limits are in `QLORA_COMPARISON_EVIDENCE.md`. This is a manually executed pilot, not managed CUDA, remote worker execution or independent hardware attestation. Actual account quota debit and shutdown are unknown.

Migration 0030 adds the minimal pair row. Development is at 0030 without schema drift, with 18 results/122 artifact references, three method comparison rows, one pair, 11 delivered outbox events, and zero active reservations. The eight new MLflow runs contain pair/method/stage lineage, metrics and artifact references only; no artifact bytes were transferred. The local tracking server is stopped. The latest full regression result and final post-test audit are recorded in `TESTING.md` and `PROJECT_HANDOFF.md`.

**Completed locally (2026-12-25) — vLLM benchmark preparation:** the streaming client, workload and report contracts, fake endpoint and tests are implemented with synthetic evidence only. No vLLM, CUDA or real model server was benchmarked. See `INFERENCE_BENCHMARK.md` and decision 0028.

**Completed locally (2026-12-26) — real vLLM experiment prepared:** real-server evidence class, 18-cell matrix, notebook, packages, result archive and offline validator. Rehearsed with a stand-in only. See decisions 0029 and 0030.

**Completed (2026-12-27) — real vLLM comparison:** run v2 completed all 18 cells; v1 stays as partial history. See `VLLM_KAGGLE_EVIDENCE.md`.

**Completed locally (2026-12-27) — inference evidence registry and MLflow runs:** migration 0031, importer, read-only API and run tree. See decision 0032.

**Completed locally (2026-12-26) — observability foundation:** read-only exporter, metrics, JSON logs, restricted role (tested on disposable databases only), alert rules, dashboards, Compose stack, drills and overhead. Prometheus and Grafana have not been run. See `OBSERVABILITY.md`.

**Completed locally (2026-12-27) — live monitoring:** Prometheus 3.17.0, Grafana 13.4.1 and the exporter run on this Mac against development with a restricted role; alerts and dashboards were checked in live drills. See `OBSERVABILITY.md`.

**Completed locally (2026-12-27) — authenticated remote workers:** mutual TLS plus credentials, enrollment, rotation, a separate worker agent, recovery on a second agent, confirmed reclamation. CPU only; two agents on one Mac. See `REMOTE_WORKERS.md` and decision 0034.

**Completed locally (2026-12-27) — native CUDA worker preparation:** GPU discovery, exclusive reservation, container isolation, GPU-aware managed training for the small generated model, proof of release, validation package, dashboard and alerts. **Simulated only; no GPU has run it.** See `CUDA_WORKER.md` and decision 0035.

**Completed locally (2026-12-27) — Kubernetes and Helm:** two charts, an agent that runs training as pods, isolation, recovery, preemption, lost node and reinstall verified on a local CPU cluster. The GPU profile is only for review. See `KUBERNETES_RUNBOOK.md` and decision 0036.

**Completed locally (2026-12-27) — frontend and read-only console:** landing page, nine console areas and 27 read-only routes on loopback. See `FRONTEND.md` and decision 0037.

**Authenticated job management in the console:** **completed locally (2026-12-28):** login, roles, tenant limits, audit trail, and submitting, cancelling and repeating CPU jobs, verified in the browser with real containers. See `CONSOLE_SECURITY.md` and decision 0038.

**Operational hardening for daily use:** **completed locally (2026-12-27):** restricted database roles, one command for the platform, quotas and targets in the console, readiness checklist, more metrics and alerts, and an acceptance run from an empty platform. See `LOCAL_DEVELOPMENT.md` and decision 0039.

**Remaining GPU work, not approved:** six steps with requirements, cost and acceptance criteria in `GPU_ROADMAP.md`. TLS for the console exists since 2026-12-28; an identity provider was decided against for now (0040).

**Completed locally (2026-12-28) — preparation of the first GPU session:** offline rehearsal, faults fixed, runbook, acceptance checklist, and the six GPU steps grouped into three sessions (`GPU_ROADMAP.md`).

**Completed (2026-12-28) — free Kaggle check of the worker's FP16 job, run by the user:** passed, resumed run equal bit by bit. Not a managed run. See `CUDA_FIXTURE_EVIDENCE.md`.

**Completed locally (2026-12-28) — release readiness:** HTTPS for the console, backup and restore, alert delivery, internal security review, Linux guide rehearsed in containers. See `SECURITY_REVIEW.md` and decision 0040. Open: a real Linux host, a channel that reaches a person, an independent review.

**Completed locally (2026-12-28, evening) — deployment on other machines:** portable images and Linux installation, one chain from installation to restore, e-mail alerts, console, receiver and backup in the charts, review package, README. See decision 0041.

**Completed (2026-12-29 UTC) — installation on an empty Linux machine in AWS**, with the whole chain, a restart and a hard reset. See `AWS_CPU_REHEARSAL.md`.

**Next, not approved — release without a managed GPU** (decision of 2026-12-29, 0042): two CPU machines on AWS (**done** 2026-12-29), the present Helm charts and the scans (**done** 2026-12-30), then independent review, final regression and the demonstration video (R9). Order, criteria and cost: `RELEASE_PLAN.md`.

**On hold — first AWS GPU validation** (the quota of 4 vCPU is active; the account plan is still the Free plan)**:** one session, one T4, at most 4 hours and $10. Commands: `AWS_GPU_RUNBOOK.md`; design: `AWS_GPU_VALIDATION_PLAN.md`. **Control plane verified in AWS; the GPU part is on hold: the account stays on the Free plan.** Afterwards, each separately approved: pretrained LoRA on a managed GPU and one GPU node on Kubernetes (`KUBERNETES_PLAN.md`).

*Before this, the milestone read:* CUDA worker preparation: native CUDA worker discovery, physical GPU isolation, GPU-aware execution and trustworthy device termination and reclamation. **Not approved, not started.** A real GPU test and any network exposure need their own approval. Later, in this order: authenticated remote GPU execution, native CUDA worker verification, Kubernetes, AWS deployment and the frontend. Managed CUDA remains disabled until encrypted communication, secure credential delivery, complete authorization, exclusive physical-device isolation and independent runtime termination/reclamation are verified. No scheduler simulation expansion is planned.

## Historical managed LLM execution status

The generated random-Qwen CPU-FP32 LoRA fixture now completes the local authenticated managed lifecycle: tenant/quota admission, CPU/RAM reservation, worker-bound durable dispatch, attempt fencing, isolated Docker launch, checkpoint recovery, managed-result publication and confirmed local runtime reclamation. Existing training, dispatch, checkpoint and result contracts are reused. The full offline suite passes 235 tests; see `IMPLEMENTATION_STATUS.md`, `TESTING.md` and `BENCHMARKING.md` for exact results and limits. This remains a single-host CPU fixture, not remote execution or GPU support. The QLoRA validator has synthetic CPU contract tests only.

At the time of this historical v2 entry, the previous attempt had stopped at dependency setup and the backend gate/training had not run. That status was superseded by the separately validated manual v4 experiment documented in `QLORA_COMPARISON_EVIDENCE.md`; the v2 source hashes and preflight notes remain historical. The v4 run does not establish future-image compatibility, managed CUDA or remote execution.

The local MLflow outbox/publisher is implemented with PostgreSQL authority. The loopback server was stopped after verifying the original Kaggle results and the later v4 pair; no artifact bytes were transferred. The v4 manual comparison is complete and validated, not merely prepared. Managed CUDA and remote execution remain disabled. Keep the readiness checklist finite: authenticated encrypted remote communication, secure credential delivery, complete worker/job/tenant authorization, trustworthy NVIDIA UUID/device/VRAM inventory, actual device isolation, runtime/driver/precision/quantization compatibility, independent termination and reclamation, checkpoint/result transport, and admission/budget/shutdown controls. The next local milestone is vLLM benchmark-client preparation; any CUDA serving experiment requires separate approval. Prometheus/Grafana, frontend, Kubernetes and controlled AWS remain later scope; Bedrock remains optional.

Phase 1 local backend and Phase 2 CPU checkpoint recovery verified. Phase 3 personal Kaggle pretrained Qwen LoRA adaptation, controlled checkpoint continuation, artifact import and one matched eight-update CUDA comparison are validated at pilot scope; no GPU deterministic equivalence or statistical quality claim. The comparison is manually executed, not a managed-worker run. Phase 4 now includes a macOS sandboxed local CPU worker, fenced checkpoint recovery after a controlled process kill, brokered heartbeats, expired-lease reconciliation and bounded attempts. Specific sandbox restrictions were tested, not a comprehensive hostile-worker security boundary.

Natural expiry and real broker-process restart have been tested locally on macOS and in an ARM64 Linux container, with bounded reconciler retries and structured events. Specific non-root container, store, credential and networking restrictions passed on Docker Desktop, not native Linux or a comprehensive hostile-code audit. Fenced CPU and offline-fixture LLM result publication and opt-in local orphan cleanup now have targeted tests; see IMPLEMENTATION_STATUS.md. The subsequent local supervision and legacy-inventory work is described below. GPU admission, reservation, quota, budget and preemption design is in decisions/0011-gpu-admission-design.md.

**Phase 4 verified at local CPU scope:** explicitly enrolled jobs now have restartable process supervision, persistent retry/admission state, actual worker/broker/service kill recovery and project-local watcher restart tests, including the approved Linux CPU container. Legacy inventory is read-only and adoption remains deferred. This scope excludes managed LLM workers, hostile-worker security, native Linux GPU and power-loss durability. Phase 5 initial simulated inventory and exclusive resource reservations are verified with PostgreSQL concurrency, failure/expiry, stale launch fencing, restart visibility and rollback tests (decision 0014). The current local slice integrates real CPU resource reservations, confirmed container removal, tenant quotas, logical estimated-budget admission and durable telemetry (decision 0015). Persistent priority, aging, rolling weighted resource-time and independent placement policies coordinate groups through dedicated pools (decision 0016). The cooperative checkpoint-aware single-victim CPU slice is implemented with confirmed termination and separate preemption accounting (decisions 0017–0018). Bounded candidate pages and equivalent-group durable delivery are verified at local CPU scope; their remaining queue-work limits are documented in IMPLEMENTATION_STATUS.md and decision 0020. Simulated multi-worker admission now extends the pool (decision 0021); cross-worker delivery remains future work. Physical CUDA workers, GPU telemetry, multi-device allocation and real hardware benchmarking require separately approved execution.

An earlier contention slice batched peer activity counts; subsequent work added durable equivalent-group CPU dispatch and bounded candidate pages. Notifications remain optional and are not implemented.

Future MLflow work is validated artifact-byte transfer and, only if useful, separately scoped Model Registry versioning/promotion; PostgreSQL remains the sole execution authority. Plan vLLM serving with the specialized comparisons in BENCHMARKING.md. Kubernetes starts locally; controlled AWS EC2/S3/ECR deployment and only justified EKS require separate approval and verified quotas, GPU/VRAM availability, credit eligibility, total costs including idle resources and shutdown plans.

Bedrock is an optional future hybrid-inference extension, disabled by default and not a replacement for self-hosted vLLM. Any eventual gateway must use capability/availability-aware routing, circuit breakers, explicit authorization before paid-provider failover, quota/cost admission and comparable provider telemetry. No silent chargeable fallback. No live MLflow server, inference, monitoring, Kubernetes or cloud deployment is verified.

The local CPU policy service has epoch-fenced durable dispatch with equivalent-group delivery, and pool arbitration scans all candidates in bounded memory pages while preserving the complete policy ranking. Simulated multi-worker pool membership and worker-specific admission are implemented as described in decision 0021; simulation is not remote dispatch or GPU execution. The matched CUDA comparison is complete, and local worker checkpoint transfer closes the current transport gap without enabling remote execution. Avoid further scheduler micro-optimizations unless correctness requires them. Before any remote worker or physical GPU scheduling, implement and validate encrypted transport, secure enrollment/secret delivery, complete API authorization and independently verified termination/reclamation.

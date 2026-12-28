from sqlalchemy import Column, String, JSON, DateTime, ForeignKey, ForeignKeyConstraint, func, Integer, Boolean, BigInteger, CheckConstraint, UniqueConstraint, Index, Text, Identity, text
from sqlalchemy.orm import declarative_base

Base = declarative_base()

class Job(Base):
    __tablename__ = 'training_jobs'
    __table_args__ = (CheckConstraint("max_attempts >= 1", name="job_max_attempts_positive"), CheckConstraint("execution_failures >= 0", name="job_execution_failures_nonnegative"))
    id = Column(String(36), primary_key=True)
    idempotency_key = Column(String(128), unique=True, nullable=False)
    request_hash = Column(String(64), nullable=False)
    state = Column(String(32), nullable=False)
    lease_token = Column(BigInteger, server_default="0", nullable=False)
    lease_worker_id = Column(String(36), ForeignKey("workers.id"))
    lease_expires_at = Column(DateTime(timezone=True))
    max_attempts = Column(Integer, server_default="3", nullable=False)
    execution_failures = Column(Integer, server_default="0", nullable=False)
    managed_result_required = Column(Boolean, server_default="false", nullable=False)
    specification = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

class ModelVersion(Base):
    __tablename__ = 'model_versions'
    id = Column(String(36), primary_key=True)
    reference = Column(String, nullable=False)
    revision = Column(String, nullable=False)

class DatasetVersion(Base):
    __tablename__ = 'dataset_versions'
    id = Column(String(36), primary_key=True)
    reference = Column(String, nullable=False)
    fingerprint = Column(String, nullable=False)

class ExperimentSpecification(Base):
    __tablename__ = 'experiment_specifications'
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey('training_jobs.id'), nullable=False, unique=True)
    manifest = Column(JSON, nullable=False)

class Worker(Base):
    __tablename__ = "workers"
    __table_args__ = (CheckConstraint("gpu_memory_mb >= 0", name="worker_memory_nonnegative"),)
    id = Column(String(36), primary_key=True)
    gpu_memory_mb = Column(Integer, nullable=False)
    simulated = Column(Boolean, nullable=False)
    heartbeat_at = Column(DateTime(timezone=True), nullable=False)


class WorkerAgent(Base):
    __tablename__ = "worker_agents"
    id = Column(String(36), primary_key=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    heartbeat_at = Column(DateTime(timezone=True))
    inventory = Column(JSON)
    inventory_at = Column(DateTime(timezone=True))


class WorkerCredential(Base):
    __tablename__ = "worker_credentials"
    worker_id = Column(String(36), ForeignKey("worker_agents.id"), primary_key=True)
    secret_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True))


class WorkerAgentBinding(Base):
    __tablename__ = "worker_agent_bindings"
    agent_id = Column(String(36), ForeignKey("worker_agents.id"), primary_key=True)
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), nullable=False, unique=True)


class WorkerIdentity(Base):
    """An agent that must present a client certificate. generation increases with every new invitation."""
    __tablename__ = "worker_identities"
    __table_args__ = (
        CheckConstraint("generation > 0 AND length(invitation_hash) = 64", name="worker_identity_values"),
        CheckConstraint("confirmed_at IS NULL OR invitation_used_at IS NOT NULL", name="worker_identity_order"),
    )
    agent_id = Column(String(36), ForeignKey("worker_agents.id"), primary_key=True)
    generation = Column(Integer, nullable=False)
    invitation_hash = Column(String(64), nullable=False)
    invitation_expires_at = Column(DateTime(timezone=True), nullable=False)
    invitation_used_at = Column(DateTime(timezone=True))
    confirmed_at = Column(DateTime(timezone=True))
    revoked_at = Column(DateTime(timezone=True))


class WorkerCertificate(Base):
    """Issued client certificates. Public data only; private keys never reach the control plane."""
    __tablename__ = "worker_certificates"
    __table_args__ = (
        CheckConstraint("generation > 0 AND length(fingerprint) = 64 AND length(public_key_sha256) = 64",
                        name="worker_certificate_values"),
        Index("ix_worker_certificates_agent", "agent_id", "generation"),
    )
    fingerprint = Column(String(64), primary_key=True)
    agent_id = Column(String(36), ForeignKey("worker_identities.agent_id"), nullable=False)
    generation = Column(Integer, nullable=False)
    serial = Column(String(40), nullable=False, unique=True)
    public_key_sha256 = Column(String(64), nullable=False)
    certificate = Column(Text, nullable=False)
    not_after = Column(DateTime(timezone=True), nullable=False)
    issued_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    revoked_at = Column(DateTime(timezone=True))


class ExecutionAttempt(Base):
    __tablename__ = 'execution_attempts'
    __table_args__ = (UniqueConstraint("job_id", "fencing_token", name="attempt_job_token_unique"),)
    fencing_token = Column(BigInteger)
    worker_id = Column(String(36), ForeignKey("workers.id"))
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey('training_jobs.id'), nullable=False)
    state = Column(String(32), nullable=False)
    ended_at = Column(DateTime(timezone=True))
    failure_reason = Column(String(64))


class SupervisedJob(Base):
    __tablename__ = "supervised_jobs"
    __table_args__ = (
        CheckConstraint("retry_base_seconds >= 0 AND retry_base_seconds <= 3600", name="supervised_retry_base"),
        CheckConstraint("launch_count >= 0", name="supervised_launch_count"),
        CheckConstraint("preemptions_completed BETWEEN 0 AND 1", name="job_preemption_limit"),
        CheckConstraint("base_priority BETWEEN 0 AND 100 AND queued_age_us >= 0 AND (last_effective_priority IS NULL OR last_effective_priority BETWEEN 0 AND 100)", name="scheduler_job_priority"),
        Index("ix_supervised_group_job", "group_id", "job_id"),
    )
    job_id = Column(String(36), ForeignKey("training_jobs.id"), primary_key=True)
    group_id = Column(String(36), nullable=False)
    retry_base_seconds = Column(Integer, nullable=False)
    launch_count = Column(Integer, server_default="0", nullable=False)
    preemptions_completed = Column(Integer, server_default="0", nullable=False)
    next_attempt_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    launch_id = Column(String(36))
    launch_worker_id = Column(String(36))
    launch_expires_at = Column(DateTime(timezone=True))
    cpu_request = Column(JSON)
    tenant_id = Column(String(36), ForeignKey("tenant_quotas.id"))
    estimated_cost_microusd = Column(BigInteger, server_default="0", nullable=False)
    last_admission_reason = Column(String(64))
    base_priority = Column(Integer, nullable=False, server_default="0")
    submitted_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    eligible_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    deadline_at = Column(DateTime(timezone=True))
    queued_age_us = Column(BigInteger, nullable=False, server_default="0")
    last_effective_priority = Column(Integer)
    last_policy_version = Column(Integer)


class SupervisorGroup(Base):
    __tablename__ = "supervisor_groups"
    __table_args__ = (CheckConstraint("concurrency >= 1 AND concurrency <= 16", name="supervisor_group_concurrency"),)
    id = Column(String(36), primary_key=True)
    store = Column(String, nullable=False)
    staging = Column(String, nullable=False)
    logs = Column(String, nullable=False)
    runtime = Column(String(32), nullable=False)
    image_id = Column(String(71))
    concurrency = Column(Integer, nullable=False)
    cpu_worker_id = Column(String(36), ForeignKey("local_cpu_pools.worker_id"))
    scheduler_pool_id = Column(String(36), ForeignKey("scheduling_pools.worker_id"), index=True)
    scheduler_poll_until = Column(DateTime(timezone=True))
    preemption_capable = Column(Boolean, server_default="false", nullable=False)


class ManagedCheckpoint(Base):
    __tablename__ = "managed_checkpoints"
    __table_args__ = (
        UniqueConstraint("id", "job_id", name="checkpoint_id_job_unique"),
        UniqueConstraint("job_id", "step", name="checkpoint_job_step_unique"),
        ForeignKeyConstraint(["parent_id", "job_id"], ["managed_checkpoints.id", "managed_checkpoints.job_id"], name="checkpoint_parent_job_fk"),
        CheckConstraint("step >= 0", name="checkpoint_step_nonnegative"),
    )
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False)
    attempt_id = Column(String(36), ForeignKey("execution_attempts.id"), nullable=False)
    worker_id = Column(String(36), ForeignKey("workers.id"), nullable=False)
    fencing_token = Column(BigInteger, nullable=False)
    parent_id = Column(String(36))
    step = Column(Integer, nullable=False)
    format_version = Column(String(1), nullable=False)
    metadata_sha256 = Column(String(64), nullable=False)
    artifact_manifest = Column(JSON, nullable=False)
    uri = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class LatestCheckpoint(Base):
    __tablename__ = "latest_checkpoints"
    __table_args__ = (
        ForeignKeyConstraint(["checkpoint_id", "job_id"], ["managed_checkpoints.id", "managed_checkpoints.job_id"], name="latest_checkpoint_job_fk"),
    )
    job_id = Column(String(36), ForeignKey("training_jobs.id"), primary_key=True)
    checkpoint_id = Column(String(36), nullable=False)


class SnapshotStore(Base):
    __tablename__ = "snapshot_stores"
    id = Column(String(36), primary_key=True)
    root = Column(String, nullable=False, unique=True)
    device = Column(BigInteger, nullable=False)
    inode = Column(BigInteger, nullable=False)


class SnapshotReservation(Base):
    __tablename__ = "snapshot_reservations"
    __table_args__ = (
        CheckConstraint("state IN ('staging', 'ready', 'deleting', 'failed', 'deleted')",
                        name="snapshot_reservation_state"),
    )
    id = Column(String(36), primary_key=True)
    store_id = Column(String(36), ForeignKey("snapshot_stores.id"), nullable=False)
    uri = Column(String, nullable=False, unique=True)
    state = Column(String(16), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    bytes_reclaimed = Column(BigInteger, server_default="0", nullable=False)
    last_error = Column(String(256))


class SnapshotCleanupRun(Base):
    __tablename__ = "snapshot_cleanup_runs"
    id = Column(String(36), primary_key=True)
    store_id = Column(String(36), ForeignKey("snapshot_stores.id"), nullable=False)
    dry_run = Column(Boolean, nullable=False)
    grace_seconds = Column(Integer, nullable=False)
    batch_size = Column(Integer, nullable=False)
    started_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    completed_at = Column(DateTime(timezone=True))


class SnapshotCleanupEvent(Base):
    __tablename__ = "snapshot_cleanup_events"
    id = Column(String(36), primary_key=True)
    run_id = Column(String(36), ForeignKey("snapshot_cleanup_runs.id"), nullable=False)
    reservation_id = Column(String(36), ForeignKey("snapshot_reservations.id"), nullable=False)
    action = Column(String(16), nullable=False)
    bytes_reclaimed = Column(BigInteger, server_default="0", nullable=False)
    error = Column(String(256))
    created_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)


class ManagedResult(Base):
    __tablename__ = "managed_results"
    __table_args__ = (
        ForeignKeyConstraint(["checkpoint_id", "job_id"], ["managed_checkpoints.id", "managed_checkpoints.job_id"],
                             name="managed_result_checkpoint_job_fk"),
        CheckConstraint("fencing_token > 0", name="managed_result_token_positive"),
    )
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False, unique=True)
    attempt_id = Column(String(36), ForeignKey("execution_attempts.id"), nullable=False)
    worker_id = Column(String(36), ForeignKey("workers.id"), nullable=False)
    fencing_token = Column(BigInteger, nullable=False)
    checkpoint_id = Column(String(36), nullable=False)
    result_sha256 = Column(String(64), nullable=False)
    result_metadata = Column(JSON, nullable=False)
    lease_expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Artifact(Base):
    __tablename__ = 'artifacts'
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey('training_jobs.id'), nullable=False)
    uri = Column(String, nullable=False)
    sha256 = Column(String(64), nullable=False)


class ExperimentResult(Base):
    """Immutable imported evidence associated with an existing job."""
    __tablename__ = "experiment_results"
    __table_args__ = (
        UniqueConstraint("id", "job_id", name="experiment_result_id_job_unique"),
    )
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False)
    result_sha256 = Column(String(64), nullable=False)
    result_metadata = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ExperimentComparison(Base):
    __tablename__ = "experiment_comparisons"
    __table_args__ = (
        UniqueConstraint("job_id", name="experiment_comparison_job_unique"),
        ForeignKeyConstraint(
            ["smoke_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_smoke_result_job_fk",
        ),
        ForeignKeyConstraint(
            ["control_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_control_result_job_fk",
        ),
        ForeignKeyConstraint(
            ["interrupted_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_interrupted_result_job_fk",
        ),
        ForeignKeyConstraint(
            ["resumed_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_resumed_result_job_fk",
        ),
        CheckConstraint(
            "smoke_result_id <> control_result_id AND "
            "smoke_result_id <> interrupted_result_id AND "
            "smoke_result_id <> resumed_result_id AND "
            "control_result_id <> interrupted_result_id AND "
            "control_result_id <> resumed_result_id AND "
            "interrupted_result_id <> resumed_result_id",
            name="experiment_comparison_distinct_results",
        ),
        CheckConstraint(
            "length(report_sha256) = 64 AND length(bundle_sha256) = 64",
            name="experiment_comparison_hash_length",
        ),
    )
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False)
    smoke_result_id = Column(String(36), nullable=False)
    control_result_id = Column(String(36), nullable=False)
    interrupted_result_id = Column(String(36), nullable=False)
    resumed_result_id = Column(String(36), nullable=False)
    report_sha256 = Column(String(64), nullable=False)
    bundle_sha256 = Column(String(64), nullable=False)
    bundle_uri = Column(String, nullable=False)
    comparison_metadata = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ExperimentComparisonPair(Base):
    """Link separately registered LoRA and QLoRA continuations."""
    __tablename__ = "experiment_comparison_pairs"
    __table_args__ = (
        UniqueConstraint("lora_comparison_id", name="comparison_pair_lora_unique"),
        UniqueConstraint("qlora_comparison_id", name="comparison_pair_qlora_unique"),
        CheckConstraint(
            "lora_comparison_id <> qlora_comparison_id",
            name="comparison_pair_distinct_methods",
        ),
        CheckConstraint(
            "length(report_sha256) = 64 AND length(bundle_sha256) = 64",
            name="comparison_pair_hash_length",
        ),
    )
    id = Column(String(36), primary_key=True)
    lora_comparison_id = Column(
        String(36), ForeignKey("experiment_comparisons.id"), nullable=False,
    )
    qlora_comparison_id = Column(
        String(36), ForeignKey("experiment_comparisons.id"), nullable=False,
    )
    report_sha256 = Column(String(64), nullable=False)
    bundle_sha256 = Column(String(64), nullable=False)
    bundle_uri = Column(String, nullable=False)
    comparison_metadata = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class InferenceBenchmark(Base):
    """One validated, manually executed inference experiment. Immutable; see migration 0031."""
    __tablename__ = "inference_benchmarks"
    HASHES = ("run_sha256", "archive_sha256", "evidence_sha256", "source_package_sha256", "adapter_package_sha256",
              "plan_sha256", "adapter_config_sha256", "adapter_model_sha256")
    __table_args__ = (
        UniqueConstraint("archive_sha256", name="inference_benchmark_archive_unique"),
        UniqueConstraint("run_sha256", "completeness", name="inference_benchmark_run_unique"),
        CheckConstraint("evidence_class = 'manual_gpu'", name="inference_benchmark_evidence_class"),
        CheckConstraint("completeness IN ('complete','partial')", name="inference_benchmark_completeness"),
        CheckConstraint("completeness = 'partial' OR cell_count = 21", name="inference_benchmark_complete_cells"),
        CheckConstraint("cell_count > 0 AND archive_bytes > 0", name="inference_benchmark_positive"),
        CheckConstraint(" AND ".join(f"length({name}) = 64" for name in HASHES), name="inference_benchmark_hash_length"),
        Index("ix_inference_benchmarks_history", "created_at", "id"),
        Index("ix_inference_benchmarks_class", "evidence_class", "completeness", "created_at"),
    )
    id = Column(String(36), primary_key=True)
    schema_version = Column(Integer, nullable=False)
    experiment_version = Column(String(16), nullable=False)
    evidence_class = Column(String(16), nullable=False)
    completeness = Column(String(16), nullable=False)
    run_sha256 = Column(String(64), nullable=False)
    archive_sha256 = Column(String(64), nullable=False)
    evidence_sha256 = Column(String(64), nullable=False)
    source_package_sha256 = Column(String(64), nullable=False)
    adapter_package_sha256 = Column(String(64), nullable=False)
    plan_sha256 = Column(String(64), nullable=False)
    adapter_config_sha256 = Column(String(64), nullable=False)
    adapter_model_sha256 = Column(String(64), nullable=False)
    archive_name = Column(String(200), nullable=False)
    archive_bytes = Column(BigInteger, nullable=False)
    archive_uri = Column(String, nullable=False)
    archive_created_at = Column(DateTime(timezone=True), nullable=False)
    session_started_at = Column(DateTime(timezone=True), nullable=False)
    model_reference = Column(String(500), nullable=False)
    model_revision = Column(String(200), nullable=False)
    adapter_name = Column(String(200), nullable=False)
    training_result_id = Column(String(36), ForeignKey("experiment_results.id"), nullable=False)
    training_artifact_id = Column(String(36), ForeignKey("artifacts.id"), nullable=False)
    hardware = Column(JSON, nullable=False)
    runtime = Column(JSON, nullable=False)
    serving = Column(JSON, nullable=False)
    workload = Column(JSON, nullable=False)
    slo = Column(JSON, nullable=False)
    problems = Column(JSON, nullable=False)
    warnings = Column(JSON, nullable=False)
    cell_count = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class InferenceBenchmarkCell(Base):
    """Summary of one measured cell; its raw requests stay in the archive at `report_path`."""
    __tablename__ = "inference_benchmark_cells"
    __table_args__ = (
        UniqueConstraint("benchmark_id", "server", "target", "concurrency", "repeat", name="inference_cell_identity"),
        CheckConstraint("server IN ('lora','base') AND target IN ('base','adapter') "
                        "AND (server = 'lora' OR target = 'base')", name="inference_cell_target"),
        CheckConstraint("state IN ('complete','cut_off')", name="inference_cell_state"),
        CheckConstraint("concurrency > 0 AND repeat > 0 AND succeeded >= 0 AND succeeded <= offered",
                        name="inference_cell_counts"),
        CheckConstraint("length(workload_sha256) = 64 AND length(report_sha256) = 64", name="inference_cell_hash_length"),
        Index("ix_inference_cells_level", "target", "concurrency", "benchmark_id"),
    )
    benchmark_id = Column(String(36), ForeignKey("inference_benchmarks.id"), primary_key=True)
    name = Column(String(32), primary_key=True)
    server = Column(String(8), nullable=False)
    target = Column(String(8), nullable=False)
    concurrency = Column(Integer, nullable=False)
    repeat = Column(Integer, nullable=False)
    state = Column(String(16), nullable=False)
    problems = Column(JSON, nullable=False)
    workload_id = Column(String(64), nullable=False)
    workload_sha256 = Column(String(64), nullable=False)
    report_path = Column(String(200), nullable=False)
    report_sha256 = Column(String(64), nullable=False)
    offered = Column(Integer, nullable=False)
    succeeded = Column(Integer, nullable=False)
    failures = Column(JSON, nullable=False)
    metrics = Column(JSON, nullable=False)
    unavailable = Column(JSON, nullable=False)


class TrackingOutbox(Base):
    __tablename__ = "tracking_outbox"
    __table_args__ = (
        CheckConstraint(
            "result_kind IN ('manual','managed','inference')",
            name="tracking_outbox_result_kind",
        ),
        CheckConstraint("(result_kind = 'inference') = (job_id IS NULL)", name="tracking_outbox_job_required"),
        CheckConstraint(
            "state IN ('pending','leased','delivered','dead')",
            name="tracking_outbox_state",
        ),
        CheckConstraint("attempts >= 0 AND attempts <= 12", name="tracking_outbox_attempts"),
        CheckConstraint(
            "(state = 'leased' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'leased' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="tracking_outbox_lease",
        ),
        CheckConstraint(
            "(state = 'delivered' AND delivered_at IS NOT NULL AND remote_run_id IS NOT NULL) "
            "OR (state <> 'delivered' AND delivered_at IS NULL)",
            name="tracking_outbox_delivery",
        ),
        Index("ix_tracking_outbox_ready", "state", "available_at", "created_at"),
    )
    id = Column(String(36), primary_key=True)
    event_key = Column(String(200), nullable=False, unique=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"))
    result_kind = Column(String(16), nullable=False)
    result_id = Column(String(36), nullable=False)
    payload = Column(JSON, nullable=False)
    payload_sha256 = Column(String(64), nullable=False)
    state = Column(String(16), nullable=False, server_default="pending")
    attempts = Column(Integer, nullable=False, server_default="0")
    available_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    lease_owner = Column(String(36))
    lease_expires_at = Column(DateTime(timezone=True))
    remote_run_id = Column(String(64))
    delivered_at = Column(DateTime(timezone=True))
    last_error = Column(String(128))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())


class WorkerInventory(Base):
    __tablename__ = "worker_inventories"
    worker_id = Column(String(36), ForeignKey("workers.id"), primary_key=True)
    report = Column(JSON, nullable=False)
    reported_at = Column(DateTime(timezone=True), nullable=False)


class SchedulingPool(Base):
    __tablename__ = "scheduling_pools"
    __table_args__ = (
        CheckConstraint("ordering IN ('fifo','priority','aging','fair_share') AND placement IN ('first_fit','best_fit','compatibility')", name="scheduler_policy_names"),
        CheckConstraint("version > 0 AND aging_seconds > 0 AND starvation_seconds >= aging_seconds AND window_seconds > 0", name="scheduler_policy_settings"),
    )
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), primary_key=True)
    ordering = Column(String(16), nullable=False)
    placement = Column(String(20), nullable=False)
    version = Column(Integer, nullable=False)
    aging_seconds = Column(Integer, nullable=False)
    starvation_seconds = Column(Integer, nullable=False)
    window_seconds = Column(Integer, nullable=False)
    preemption_enabled = Column(Boolean, server_default="false", nullable=False)


class SchedulingPoolMember(Base):
    __tablename__ = "scheduling_pool_members"
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), primary_key=True)
    pool_id = Column(String(36), ForeignKey("scheduling_pools.worker_id", ondelete="CASCADE"), nullable=False, index=True)


class TenantQuota(Base):
    __tablename__ = "tenant_quotas"
    __table_args__ = (CheckConstraint("max_jobs > 0 AND max_cpu_millicores >= 0 AND max_ram_bytes >= 0 AND max_gpus >= 0 AND max_vram_bytes >= 0 AND budget_microusd >= 0", name="tenant_quota_limits"),
                      CheckConstraint("weight BETWEEN 1 AND 100", name="tenant_weight_range"),
                      CheckConstraint("version >= 1", name="tenant_quota_version"),
                      Index("uq_tenant_quotas_name", "name", unique=True))
    id = Column(String(36), primary_key=True)
    max_jobs = Column(Integer, nullable=False)
    max_cpu_millicores = Column(BigInteger, nullable=False)
    max_ram_bytes = Column(BigInteger, nullable=False)
    max_gpus = Column(Integer, nullable=False)
    max_vram_bytes = Column(BigInteger, nullable=False)
    budget_microusd = Column(BigInteger, nullable=False)
    weight = Column(Integer, nullable=False, server_default="1")
    name = Column(String(64))
    version = Column(Integer, nullable=False, server_default="1")  # grows with every change made in the console


class LocalCPUPool(Base):
    """CPU capacity behind one container runtime. With agent_id set, only that remote agent can operate it."""
    __tablename__ = "local_cpu_pools"
    __table_args__ = (UniqueConstraint("agent_id", name="local_cpu_pool_agent_unique"),
                      CheckConstraint("agent_id IS NULL OR socket = ''", name="local_cpu_pool_remote_socket"))
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), primary_key=True)
    daemon_id = Column(String(128), nullable=False, unique=True)
    socket = Column(String, nullable=False)
    detected_cpu_millicores = Column(Integer, nullable=False)
    detected_ram_bytes = Column(BigInteger, nullable=False)
    agent_id = Column(String(36), ForeignKey("worker_identities.agent_id"))


class GPUDevice(Base):
    __tablename__ = "gpu_devices"
    id = Column(String(128), primary_key=True)
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), nullable=False)


class ResourceReservation(Base):
    __tablename__ = "resource_reservations"
    __table_args__ = (
        CheckConstraint("state IN ('reserved','claimed','released')", name="resource_reservation_state"),
        CheckConstraint("cpu_millicores > 0 AND ram_bytes >= 0 AND vram_bytes >= 0", name="reservation_nonnegative"),
        CheckConstraint("(device_id IS NULL AND vram_bytes = 0) OR (device_id IS NOT NULL AND vram_bytes > 0)", name="reservation_device_memory"),
        UniqueConstraint("launch_id", name="resource_launch_unique"),
        CheckConstraint("estimated_cost_microusd >= 0 AND committed_cost_microusd >= 0 AND committed_cost_microusd <= estimated_cost_microusd", name="reservation_cost_bounds"),
        CheckConstraint("(runtime_state IS NULL AND container_id IS NULL) OR (runtime_state IS NOT NULL AND (runtime_state NOT IN ('created','running') OR container_id IS NOT NULL) AND (runtime_state <> 'pending' OR container_id IS NULL) AND (state <> 'released' OR runtime_state = 'terminated'))", name="reservation_runtime_identity"),
        CheckConstraint("(tenant_id IS NOT NULL OR estimated_cost_microusd = 0) AND (runtime_state IS NULL OR device_id IS NOT NULL OR estimated_cost_microusd = 0)", name="reservation_cost_scope"),
        CheckConstraint("(runtime_generation IS NULL OR (device_id IS NOT NULL AND runtime_state IS NOT NULL)) AND (device_id IS NULL OR runtime_state IS NULL OR runtime_state NOT IN ('created','running') OR runtime_generation IS NOT NULL)", name="reservation_runtime_generation"),
        CheckConstraint("runtime_state IS NULL OR runtime_state IN ('pending','created','running','reclaiming','quarantined','terminated')", name="reservation_runtime_state"),
    )
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False)
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), nullable=False)
    device_id = Column(String(128), ForeignKey("gpu_devices.id"))
    launch_id = Column(String(36), nullable=False)
    attempt_id = Column(String(36), ForeignKey("execution_attempts.id"))
    fencing_token = Column(BigInteger)
    cpu_millicores = Column(Integer, nullable=False)
    ram_bytes = Column(BigInteger, nullable=False)
    vram_bytes = Column(BigInteger, nullable=False)
    state = Column(String(16), nullable=False)
    reserved_at = Column(DateTime(timezone=True), nullable=False)
    released_at = Column(DateTime(timezone=True))
    release_reason = Column(String(64))
    runtime_state = Column(String(16))
    container_id = Column(String(64), unique=True)
    tenant_id = Column(String(36), ForeignKey("tenant_quotas.id"), index=True)
    estimated_cost_microusd = Column(BigInteger, server_default="0", nullable=False)
    committed_cost_microusd = Column(BigInteger, server_default="0", nullable=False)
    runtime_generation = Column(String(64))  # physical GPUs only: boot, container runtime and driver of the worker host


class GPUObservation(Base):
    """What the owning agent last saw of an approved physical GPU."""
    __tablename__ = "gpu_observations"
    __table_args__ = (
        CheckConstraint("source IN ('nvidia-smi','simulated')", name="gpu_observation_source"),
        CheckConstraint("status IN ('ready','in_use','blocked','missing')", name="gpu_observation_status"),
        CheckConstraint("(status IN ('ready','in_use')) = (reason IS NULL)", name="gpu_observation_reason"),
    )
    device_id = Column(String(128), ForeignKey("gpu_devices.id"), primary_key=True)
    agent_id = Column(String(36), ForeignKey("worker_identities.agent_id"), nullable=False)
    source = Column(String(16), nullable=False)
    runtime_generation = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False)
    reason = Column(String(32))
    report = Column(JSON, nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)


class GPURelease(Base):
    """Evidence that one attempt gave its GPU back. A trigger refuses to free the reservation without it."""
    __tablename__ = "gpu_releases"
    __table_args__ = (CheckConstraint("device_confirmed_at IS NULL OR device_confirmed_at >= workload_ended_at", name="gpu_release_order"),)
    reservation_id = Column(String(36), ForeignKey("resource_reservations.id"), primary_key=True)
    device_id = Column(String(128), ForeignKey("gpu_devices.id"), nullable=False)
    agent_id = Column(String(36), ForeignKey("worker_identities.agent_id"), nullable=False)
    attempt_id = Column(String(36), ForeignKey("execution_attempts.id"), nullable=False)
    fencing_token = Column(BigInteger, nullable=False)
    container_id = Column(String(64))
    runtime_generation = Column(String(64), nullable=False)
    workload_ended_at = Column(DateTime(timezone=True), nullable=False)
    device_confirmed_at = Column(DateTime(timezone=True))


class Dispatch(Base):
    __tablename__ = "dispatches"
    __table_args__ = (
        CheckConstraint("state IN ('pending','claimed','acknowledged','abandoned')", name="dispatch_state"),
        CheckConstraint("epoch >= 0 AND ((state = 'pending' AND owner_id IS NULL AND owner_expires_at IS NULL) OR (state = 'claimed' AND owner_id IS NOT NULL AND owner_expires_at IS NOT NULL) OR state IN ('acknowledged','abandoned'))", name="dispatch_owner_state"),
        CheckConstraint("state NOT IN ('claimed','acknowledged') OR receiver_group_id IS NOT NULL", name="dispatch_receiver_state"),
        Index("ix_dispatch_delivery_state_time", "state", "owner_expires_at", "created_at", "id"),
    )
    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False)
    group_id = Column(String(36), ForeignKey("supervisor_groups.id"), nullable=False, index=True)
    reservation_id = Column(String(36), ForeignKey("resource_reservations.id"), nullable=False, unique=True)
    worker_id = Column(String(36), ForeignKey("workers.id"), nullable=False)
    launch_id = Column(String(36), nullable=False, unique=True)
    state = Column(String(16), nullable=False)
    epoch = Column(BigInteger, nullable=False, server_default="0")
    owner_id = Column(String(36))
    owner_expires_at = Column(DateTime(timezone=True))
    receiver_group_id = Column(String(36), ForeignKey("supervisor_groups.id"))
    agent_id = Column(String(36), ForeignKey("worker_agents.id"))
    attempt_id = Column(String(36), ForeignKey("execution_attempts.id"))
    fencing_token = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    acknowledged_at = Column(DateTime(timezone=True))


class PreemptionRequest(Base):
    __tablename__ = "preemption_requests"
    __table_args__ = (
        CheckConstraint("state IN ('requested','stopping','termination_confirmed','completed','cancelled','failed')", name="preemption_request_state"),
        CheckConstraint("victim_job_id <> requester_job_id AND deadline_at > requested_at AND fencing_token > 0", name="preemption_request_identity"),
        CheckConstraint("state NOT IN ('stopping','termination_confirmed','completed') OR (checkpoint_id IS NOT NULL AND checkpoint_accepted_at IS NOT NULL)", name="preemption_checkpoint_required"),
        CheckConstraint("state NOT IN ('termination_confirmed','completed') OR termination_confirmed_at IS NOT NULL", name="preemption_termination_required"),
    )
    id = Column(String(36), primary_key=True)
    victim_job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False, index=True)
    requester_job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False)
    attempt_id = Column(String(36), ForeignKey("execution_attempts.id"), nullable=False, unique=True)
    reservation_id = Column(String(36), ForeignKey("resource_reservations.id"), nullable=False)
    worker_id = Column(String(36), ForeignKey("worker_inventories.worker_id"), nullable=False)
    launch_id = Column(String(36), nullable=False)
    fencing_token = Column(BigInteger, nullable=False)
    policy_version = Column(Integer, nullable=False)
    state = Column(String(24), nullable=False)
    requested_at = Column(DateTime(timezone=True), nullable=False)
    deadline_at = Column(DateTime(timezone=True), nullable=False)
    checkpoint_id = Column(String(36), ForeignKey("managed_checkpoints.id"))
    checkpoint_accepted_at = Column(DateTime(timezone=True))
    termination_confirmed_at = Column(DateTime(timezone=True))
    termination_lease_expires_at = Column(DateTime(timezone=True))
    completed_at = Column(DateTime(timezone=True))
    reason = Column(String(64))
    decision = Column(JSON, nullable=False)


class SchedulingEvent(Base):
    __tablename__ = "scheduling_events"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    job_id = Column(String(36), ForeignKey("training_jobs.id"), nullable=False, index=True)
    reservation_id = Column(String(36), ForeignKey("resource_reservations.id"))
    kind = Column(String(48), nullable=False)
    details = Column(JSON, nullable=False)
    occurred_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)


from sqlalchemy import Index
Index("one_active_resource_job", ResourceReservation.job_id, unique=True,
      postgresql_where=ResourceReservation.state.in_(("reserved", "claimed")))
Index("one_active_exclusive_gpu", ResourceReservation.device_id, unique=True,
      postgresql_where=ResourceReservation.state.in_(("reserved", "claimed")))

Index("ix_reservation_worker_time", ResourceReservation.worker_id, ResourceReservation.reserved_at)

Index("one_active_pool_preemption", PreemptionRequest.worker_id, unique=True,
      postgresql_where=PreemptionRequest.state.in_(("requested", "stopping", "termination_confirmed")))


class ConsoleAccount(Base):
    """A person who may use the console. Never related to worker identities."""
    __tablename__ = "console_accounts"
    __table_args__ = (
        CheckConstraint("role IN ('administrator','operator','viewer')", name="console_account_role"),
        CheckConstraint("username ~ '^[a-z][a-z0-9._-]{2,63}$'", name="console_account_username"),
        CheckConstraint("password_hash LIKE '$argon2id$%'", name="console_account_hash"),
    )
    id = Column(String(36), primary_key=True)
    username = Column(String(64), nullable=False, unique=True)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(16), nullable=False)
    must_change_password = Column(Boolean, nullable=False)
    password_changed_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    disabled_at = Column(DateTime(timezone=True))


class ConsoleAccountTenant(Base):
    __tablename__ = "console_account_tenants"
    account_id = Column(String(36), ForeignKey("console_accounts.id"), primary_key=True)
    tenant_id = Column(String(36), ForeignKey("tenant_quotas.id"), primary_key=True)


class ConsoleSession(Base):
    """Holds the hash of the cookie, never the cookie."""
    __tablename__ = "console_sessions"
    __table_args__ = (
        CheckConstraint("length(token_hash) = 64 AND expires_at > created_at", name="console_session_values"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="console_session_end"),
        Index("ix_console_sessions_account", "account_id", "ended_at"),
    )
    id = Column(String(36), primary_key=True)
    account_id = Column(String(36), ForeignKey("console_accounts.id"), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    last_active_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    ended_at = Column(DateTime(timezone=True))
    end_reason = Column(String(32))


class ConsoleLoginLimit(Base):
    """Failed logins per name. The key is a hash, because people type passwords into the name field."""
    __tablename__ = "console_login_limits"
    __table_args__ = (CheckConstraint("failures >= 0 AND length(key) = 64", name="console_login_limit_values"),)
    key = Column(String(64), primary_key=True)
    failures = Column(Integer, nullable=False)
    window_started_at = Column(DateTime(timezone=True), nullable=False)
    blocked_until = Column(DateTime(timezone=True))


class ConsoleAuditEvent(Base):
    """Append-only; a trigger refuses changes."""
    __tablename__ = "console_audit_events"
    __table_args__ = (
        CheckConstraint("origin IN ('browser','command_line') AND outcome IN ('done','refused')", name="console_audit_values"),
        Index("ix_console_audit_target", "target_id"),
    )
    id = Column(BigInteger, Identity(), primary_key=True)
    occurred_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    account_id = Column(String(36), ForeignKey("console_accounts.id"))
    origin = Column(String(16), nullable=False)
    action = Column(String(48), nullable=False)
    outcome = Column(String(16), nullable=False)
    reason = Column(String(64))
    target_id = Column(String(36))
    tenant_id = Column(String(36))


class SubmissionTarget(Base):
    """A supervisor group for jobs from the console, with the dataset fingerprints its image computed.

    checked: its image was tried on this machine. approved: an administrator allows new jobs. withdrawn: no longer.
    """
    __tablename__ = "submission_targets"
    __table_args__ = (Index("uq_submission_targets_active_name", "name", unique=True, postgresql_where=text("withdrawn_at IS NULL")),
                      CheckConstraint("withdrawn_at IS NULL OR approved_at IS NOT NULL", name="submission_target_withdrawal"))
    group_id = Column(String(36), ForeignKey("supervisor_groups.id"), primary_key=True)
    name = Column(String(64), nullable=False)
    image_id = Column(String(71), nullable=False)
    workloads = Column(JSON, nullable=False)
    checked_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    approved_at = Column(DateTime(timezone=True))
    withdrawn_at = Column(DateTime(timezone=True))


class JobSubmission(Base):
    __tablename__ = "job_submissions"
    __table_args__ = (
        CheckConstraint("length(request_hash) = 64 AND retry_of <> job_id", name="job_submission_values"),
        Index("ix_job_submissions_retry", "retry_of"),
    )
    job_id = Column(String(36), ForeignKey("training_jobs.id"), primary_key=True)
    account_id = Column(String(36), ForeignKey("console_accounts.id"), nullable=False)
    tenant_id = Column(String(36), ForeignKey("tenant_quotas.id"), nullable=False)
    group_id = Column(String(36), ForeignKey("submission_targets.group_id"), nullable=False)
    workload = Column(String(32), nullable=False)
    request_hash = Column(String(64), nullable=False)
    retry_of = Column(String(36), ForeignKey("training_jobs.id"))
    submitted_at = Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)

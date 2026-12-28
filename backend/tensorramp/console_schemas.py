"""Contracts of the console API. The frontend's TypeScript types are generated from these."""
from datetime import datetime
from typing import Any, Dict, Generic, List, Literal, Optional, TypeVar, Union

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

# managed: executed or scheduled by TensorRamp. imported: a manual run whose results were registered afterwards.
# unscheduled: a stored specification that was never given to the scheduler.
Origin = Literal["managed", "imported", "unscheduled"]
Status = Literal["queued", "running", "lease_expired", "stale", "succeeded", "failed", "cancelled", "imported", "not_scheduled"]
Classification = Literal["physical", "simulated"]
Scope = Literal["manual_gpu", "local_cpu", "kubernetes_cpu", "simulated_gpu", "aws_rehearsal"]


class Model(BaseModel):
    model_config = ConfigDict(protected_namespaces=())


class Error(Model):
    code: str
    message: str


class Page(Model, Generic[T]):
    items: List[T]
    next_cursor: Optional[str] = None
    total: int
    total_is_minimum: bool  # counting stops at a limit
    as_of: datetime


class Count(Model):
    key: str
    count: int


class System(Model):
    environment: str
    environment_note: str
    as_of: datetime
    schema_revision: Optional[str]
    read_only: bool
    api_version: str
    registry: Dict[str, int]


class JobSummary(Model):
    id: str
    created_at: datetime
    origin: Origin
    status: Status
    stored_state: str
    method: Optional[str]
    model: Optional[str]
    dataset: Optional[str]
    device: Optional[str]
    steps_planned: Optional[int]
    steps_checkpointed: Optional[int]
    attempts: int
    failures: int
    max_attempts: int
    preemptions: int
    tenant_id: Optional[str]
    tenant_name: Optional[str]
    priority: Optional[int]


class Attempt(Model):
    id: str
    fencing_token: Optional[int]
    state: str
    failure_reason: Optional[str]
    worker_id: Optional[str]
    simulated: Optional[bool]
    claimed_at: Optional[datetime]  # null: no event was recorded for this attempt
    ready_at: Optional[datetime]
    ended_at: Optional[datetime]
    restore_step: Optional[int]
    restore_seconds: Optional[float]
    first_checkpoint_step: Optional[int]
    last_checkpoint_step: Optional[int]


class Checkpoint(Model):
    id: str
    job_id: str
    attempt_id: str
    step: int
    fencing_token: int
    parent_id: Optional[str]
    parent_step: Optional[int]
    is_latest: bool
    files: int
    bytes: Optional[int]
    metadata_sha256: str
    created_at: datetime


class Reservation(Model):
    id: str
    job_id: str
    worker_id: str
    classification: Classification
    state: str
    runtime_state: Optional[str]
    occupancy: str
    cpu_millicores: int
    ram_bytes: int
    vram_bytes: int
    gpu: Optional[str]
    fencing_token: Optional[int]
    tenant_id: Optional[str]
    reserved_at: datetime
    released_at: Optional[datetime]
    release_reason: Optional[str]


class Dispatch(Model):
    id: str
    job_id: str
    worker_id: str
    state: str
    epoch: int
    fencing_token: Optional[int]
    remote: bool
    created_at: datetime
    acknowledged_at: Optional[datetime]


class Preemption(Model):
    id: str
    victim_job_id: str
    requester_job_id: Optional[str]  # null if it belongs to a tenant this account cannot see
    state: str
    reason: Optional[str]
    fencing_token: int
    checkpoint_step: Optional[int]
    requested_at: datetime
    deadline_at: datetime
    checkpoint_accepted_at: Optional[datetime]
    termination_confirmed_at: Optional[datetime]
    completed_at: Optional[datetime]


class Event(Model):
    id: int
    job_id: str
    kind: str
    occurred_at: datetime
    details: Dict[str, Any]


class RunMetrics(Model):
    """One imported stage of a training experiment."""
    id: str
    job_id: str
    stage: Optional[Literal["smoke", "uninterrupted", "interrupted", "resumed"]]
    status: Optional[str]
    starting_step: Optional[int]
    final_step: Optional[int]
    duration_seconds: Optional[float]
    restore_seconds: Optional[float]
    restore_verified: List[str]
    checkpoint_steps: List[int]
    checkpoint_seconds: List[Dict[str, float]]
    parent_checkpoint_sha256: Optional[str]
    training_seconds: Optional[float]
    input_tokens: Optional[int]
    input_tokens_per_second: Optional[float]
    peak_allocated_bytes: Optional[int]
    peak_reserved_bytes: Optional[int]
    gpu_total_bytes: Optional[int]
    trainable_parameters: Optional[int]
    total_parameters: Optional[int]
    platform: Optional[str]
    hardware: Optional[str]
    gpus_assigned: Optional[int]
    gpus_used: Optional[int]
    runtime: Dict[str, str]
    history: List[Dict[str, float]]
    evaluation: Dict[str, Dict[str, float]]
    baseline: Dict[str, Dict[str, float]]
    result_sha256: str
    registered_at: datetime


class ResultFile(Model):
    name: str
    bytes: Optional[int]
    sha256: str


class Delivery(Model):
    state: str
    attempts: int
    delivered_at: Optional[datetime]


class ManagedResult(Model):
    id: str
    job_id: str
    attempt_id: str
    fencing_token: int
    checkpoint_step: Optional[int]
    result_sha256: str
    created_at: datetime
    metrics: Dict[str, Any]
    history: List[Dict[str, float]]
    evaluation: Dict[str, Dict[str, float]]
    baseline: Dict[str, Dict[str, float]]
    files: List[ResultFile]
    tracking: Optional[Delivery]


class Submission(Model):
    submitted_at: datetime
    submitted_by: str
    workload: str
    target: str
    retry_of: Optional[str]
    retried_as: Optional[str]


class Decision(Model):
    occurred_at: datetime
    action: str
    username: Optional[str]


class Fit(Model):
    """What a waiting job asks for, next to the tenant's limit and the target's capacity."""
    resource: Literal["jobs", "cpu_millicores", "ram_bytes"]
    requested: int
    quota: int
    quota_used: int
    capacity: Optional[int]
    capacity_reserved: Optional[int]


class Waiting(Model):
    code: str
    title: str
    detail: str
    until: Optional[datetime]
    fit: List[Fit]


class JobDetail(Model):
    job: JobSummary
    as_of: datetime
    explanation: str
    configuration: Dict[str, Any]
    lease_expires_at: Optional[datetime]
    fencing_token: int
    eligible_at: Optional[datetime]
    deadline_at: Optional[datetime]
    last_admission_reason: Optional[str]
    waiting: Optional[Waiting]  # only while the job is queued
    attempts: List[Attempt]
    checkpoints: List[Checkpoint]
    reservations: List[Reservation]
    dispatches: List[Dispatch]
    preemptions: List[Preemption]
    events: List[Event]
    managed_result: Optional[ManagedResult]
    imported_runs: List[RunMetrics]
    submission: Optional[Submission]
    decisions: List[Decision]
    actions: List[Literal["cancel", "retry"]]  # what this account may do now
    truncated: List[str]  # sections that hold more rows than returned here


class Worker(Model):
    id: str
    classification: Classification
    environment: Optional[str]
    architecture: Optional[str]
    health: str
    heartbeat: Literal["fresh", "late", "historical"]
    heartbeat_at: datetime
    reported_at: Optional[datetime]
    usable: bool
    cpu_millicores: Optional[int]
    ram_bytes: Optional[int]
    gpus: int
    vram_bytes: int
    reserved_cpu_millicores: int
    reserved_ram_bytes: int
    reserved_gpus: int
    quarantined: int
    authority: Literal["valid", "expired", "revoked", "local"]  # local: no remote credential is involved


class CapacityRow(Model):
    classification: Classification
    usable: bool
    workers: int
    cpu_millicores: int
    ram_bytes: int
    gpus: int
    vram_bytes: int


class OccupancyRow(Model):
    classification: Classification
    occupancy: str
    reservations: int
    cpu_millicores: int
    ram_bytes: int
    gpus: int
    vram_bytes: int


class GPU(Model):
    label: str
    classification: Classification
    status: Optional[str]
    reason: Optional[str]
    source: Optional[str]
    observed_at: Optional[datetime]


class Capacity(Model):
    as_of: datetime
    inventory: List[CapacityRow]
    occupancy: List[OccupancyRow]
    approved_gpus: List[GPU]
    gpu_execution: Literal["available", "unavailable"]
    gpu_execution_note: str


class Tenant(Model):
    id: str
    name: Optional[str]
    version: int
    weight: int
    max_jobs: int
    max_cpu_millicores: int
    max_ram_bytes: int
    max_gpus: int
    max_vram_bytes: int
    budget_microusd: int
    active_jobs: int
    active_cpu_millicores: int
    active_ram_bytes: int
    active_gpus: int
    active_vram_bytes: int
    committed_microusd: int


class Pool(Model):
    id: str
    ordering: str
    placement: str
    policy_version: int
    aging_seconds: int
    starvation_seconds: int
    window_seconds: int
    preemption_enabled: bool
    members: int
    classification: Classification
    heartbeat_at: datetime


class Phase(Model):
    phase: str
    samples: int
    average_seconds: Optional[float]


class SchedulerSummary(Model):
    as_of: datetime
    queue: List[Count]
    oldest_ready_seconds: Optional[float]
    events: List[Count]
    rejections: List[Count]
    dispatches: List[Count]
    preemptions: List[Count]
    preemption_phases: List[Phase]
    policies: List[Count]
    polling_groups: int
    first_admission_samples: int
    first_admission_average_seconds: Optional[float]


class Recovery(Model):
    job: JobSummary
    attempts: List[Attempt]
    checkpoints: List[Checkpoint]
    kept_updates: Optional[int]  # updates that a restore did not have to repeat; null: no restore was recorded


class RecoverySummary(Model):
    as_of: datetime
    checkpoints: int
    attempts: List[Count]
    restores: int
    restore_average_seconds: Optional[float]
    kept_updates: int
    next_claim: List[Phase]


class Experiment(Model):
    job_id: str
    comparison_id: Optional[str]
    pair_id: Optional[str]
    title: str
    method: Optional[str]
    model: Optional[str]
    dataset: Optional[str]
    scope: Scope
    hardware: Optional[str]
    runs: int
    steps: Optional[int]
    interruption_step: Optional[int]
    registered_at: datetime


class ExperimentDetail(Model):
    experiment: Experiment
    configuration: Dict[str, Any]
    runs: List[RunMetrics]
    loss_absolute_differences: Optional[List[float]]
    adapter_max_absolute_difference: Optional[float]
    limitations: List[str]


class ExperimentPair(Model):
    id: str
    lora_job_id: str
    qlora_job_id: str
    quantization: Dict[str, Any]
    limitations: List[str]
    execution_mode: str
    created_at: datetime


class OutboxRow(Model):
    id: str
    result_kind: str
    result_id: str
    state: str
    attempts: int
    has_remote_run: bool
    created_at: datetime
    delivered_at: Optional[datetime]
    last_error: Optional[str]


class OutboxGroup(Model):
    kind: str
    state: str
    count: int
    oldest_seconds: Optional[float]


class OutboxSummary(Model):
    as_of: datetime
    groups: List[OutboxGroup]


class ActivityDay(Model):
    day: str
    outcomes: Dict[str, int]


class Overview(Model):
    as_of: datetime
    jobs: List[Count]
    queue: List[Count]
    workers: List[Count]
    capacity: Capacity
    activity: List[ActivityDay]
    activity_days: int
    latest_attempt_ended_at: Optional[datetime]
    recent_events: List[Event]
    recent_jobs: List[JobSummary]
    recent_recoveries: List[Recovery]
    recent_experiments: List[Experiment]
    outbox: List[OutboxGroup]


class Alert(Model):
    name: str
    state: str
    severity: Optional[str]
    summary: Optional[str]
    active_at: Optional[str]


class Link(Model):
    title: str
    url: str


class Service(Model):
    name: str
    status: Literal["up", "down"]
    detail: str
    url: Optional[str]


class Services(Model):
    checked_at: datetime
    services: List[Service]
    alerts_available: bool
    alert_rules: int
    alerts: List[Alert]
    dashboards: List[Link]


class Fact(Model):
    label: str
    value: str
    note: Optional[str] = None
    number: Optional[float] = None  # for drawing; value is what people read


class RecordedEvent(Model):
    kind: str
    seconds: float


class RecordedAttempt(Model):
    fencing_token: int
    place: str
    outcome: str
    start_seconds: float
    ready_seconds: Optional[float]
    end_seconds: float
    restored_step: Optional[int]
    checkpoint_steps: List[int]


class RecordedTimeline(Model):
    title: str
    events: List[RecordedEvent]
    attempts: List[RecordedAttempt]
    steps: int


class Evidence(Model):
    id: str
    title: str
    scope: Scope
    date: str
    summary: str
    facts: List[Fact]
    limitations: List[str]
    source: str
    timeline: Optional[RecordedTimeline] = None


class EvidenceCatalogue(Model):
    scopes: Dict[str, str]
    records: List[Evidence]


class BenchmarkSummary(Model):
    id: str
    experiment_version: str
    evidence_class: str
    completeness: str
    execution: str
    model_reference: str
    adapter_name: str
    archive_sha256: str
    session_started_at: datetime
    cell_count: int
    created_at: datetime


class Benchmark(BenchmarkSummary):
    gpu: Optional[str]
    gpus_assigned: int
    runtime: Dict[str, Any]
    serving: Dict[str, Any]
    workload: Dict[str, Any]
    slo: Dict[str, float]
    problems: List[Any]
    warnings: List[str]
    training_job_id: Optional[str]


class Cell(Model):
    name: str
    server: Literal["lora", "base"]
    target: Literal["base", "adapter"]
    concurrency: int
    repeat: int
    state: str
    offered: int
    succeeded: int
    failures: Dict[str, Any]
    metrics: Dict[str, Optional[float]]
    unavailable: Dict[str, str]  # metric: why there is no value
    report_sha256: str


class Comparison(Model):
    benchmark_id: str
    slo_attainment_threshold: float
    adapter_relative_to_base: Dict[str, Any]
    lora_server_minus_base_only_server: Dict[str, Any]
    base_requests_with_lora_enabled_relative_to_without: Dict[str, Any]
    notes: Dict[str, str]


# Accounts, sessions and commands --------------------------------------------------------------------------------------

Role = Literal["viewer", "operator", "administrator"]


class Request(BaseModel):
    """Unknown fields are refused, and a string is never taken for a number."""
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Login(Request):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1000)


class Logout(Request):
    everywhere: bool = False


class PasswordChange(Request):
    current: str = Field(min_length=1, max_length=1000)
    new: str = Field(min_length=1, max_length=1000)


class NewAccount(Request):
    username: str = Field(min_length=1, max_length=64)
    role: Role
    tenants: List[str] = Field(default_factory=list, max_length=100)


class AccountChange(Request):
    role: Optional[Role] = None
    tenants: Optional[List[str]] = Field(default=None, max_length=100)
    disabled: Optional[bool] = None
    expected_tenants: Optional[List[str]] = Field(default=None, max_length=1000)  # what the caller saw before the change


class Nothing(Request):
    pass


class TenantLimits(Request):
    """Limits, never capacity. The upper bounds only catch typing errors."""
    max_jobs: int = Field(ge=1, le=1000)
    max_cpu_millicores: int = Field(ge=0, le=10_000_000)
    max_ram_bytes: int = Field(ge=0, le=2**50)
    max_gpus: int = Field(default=0, ge=0, le=1000)
    max_vram_bytes: int = Field(default=0, ge=0, le=2**50)
    budget_microusd: int = Field(default=0, ge=0, le=10**12)
    weight: int = Field(default=1, ge=1, le=100)


class NewTenant(Request):
    name: str = Field(min_length=1, max_length=64)
    limits: TenantLimits


class TenantChange(NewTenant):
    expected_version: int = Field(ge=1)


class TenantChanged(Model):
    tenant_id: str
    version: int
    notes: List[str]


class TargetDecision(Request):
    approved: bool


class TargetChanged(Model):
    target_id: str
    changed: bool


class PolicyChange(Request):
    expected_version: int = Field(ge=1)
    ordering: Literal["fifo", "priority", "aging", "fair_share"]
    placement: Literal["first_fit", "best_fit", "compatibility"]
    aging_seconds: int = Field(ge=1, le=86400)
    starvation_seconds: int = Field(ge=1, le=86400)
    window_seconds: int = Field(ge=1, le=86400)
    preemption_enabled: bool


class PolicyChanged(Model):
    pool_id: str
    version: int


class Agent(Model):
    id: str
    state: Literal["invited", "invitation_expired", "active", "revoked"]
    heartbeat_at: Optional[datetime]
    revoked_at: Optional[datetime]
    certificates: int
    worker_id: Optional[str]


class AgentChanged(Model):
    agent_id: str
    changed: bool


class ManagedTarget(Model):
    """An execution target as an administrator sees it."""
    id: str
    name: str
    state: Literal["awaiting_approval", "approved", "withdrawn"]
    service: Literal["running", "stopped"]
    worker_current: bool
    polling: bool
    running: int
    queued: int
    workloads: List[str]
    image: str
    image_changed: bool
    checked_at: datetime
    approved_at: Optional[datetime]
    withdrawn_at: Optional[datetime]
    concurrency: int
    pool_id: Optional[str]
    policy_version: Optional[int]
    ordering: Optional[str]
    placement: Optional[str]
    aging_seconds: Optional[int]
    starvation_seconds: Optional[int]
    window_seconds: Optional[int]
    preemption_enabled: Optional[bool]
    cpu_millicores: Optional[int]
    ram_bytes: Optional[int]
    detected_cpu_millicores: Optional[int]
    detected_ram_bytes: Optional[int]
    reserved_cpu_millicores: int
    reserved_ram_bytes: int
    quarantined: int
    reported_at: Optional[datetime]


class Management(Model):
    as_of: datetime
    targets: List[ManagedTarget]
    agents: List[Agent]


class Step(Model):
    key: str
    title: str
    state: Literal["done", "needed", "attention"]
    detail: str
    required: bool  # without it no job can start
    command: Optional[str]
    href: Optional[str]


class Readiness(Model):
    as_of: datetime
    accepts_jobs: bool
    missing: int
    steps: List[Step]


class JobRequest(Request):
    """Everything a browser can decide about a job. Images, models, datasets, paths and commands are not among it."""
    workload: Literal["cpu-mlp", "lora-fixture"]
    tenant_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    target_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    settings: Dict[str, Union[int, float]] = Field(default_factory=dict, max_length=20)
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    checkpoint_every: int = Field(ge=1, le=2000)
    cpu_millicores: int = Field(ge=1, le=1_000_000)
    ram_bytes: int = Field(ge=1, le=2**50)
    priority: int = Field(default=0, ge=0, le=100)
    max_attempts: int = Field(default=3, ge=1, le=5)


class SessionAccount(Model):
    id: str
    username: str
    role: Role
    tenants: List[str]
    must_change_password: bool


class SessionState(Model):
    environment: str
    environment_note: str
    setup_required: bool  # no account exists yet
    account: Optional[SessionAccount]
    csrf_token: Optional[str]
    idle_minutes: int


class Account(Model):
    id: str
    username: str
    role: Role
    tenants: List[str]
    created_at: datetime
    disabled: bool
    must_change_password: bool
    password_changed_at: datetime
    last_active_at: Optional[datetime]
    sessions: int


class IssuedPassword(Model):
    account_id: str
    username: str
    temporary_password: str  # shown once; only its hash is stored


class Changed(Model):
    account_id: str


class AuditEvent(Model):
    id: int
    occurred_at: datetime
    origin: str
    action: str
    outcome: str
    reason: Optional[str]
    username: Optional[str]
    target_id: Optional[str]
    target_name: Optional[str]
    tenant_id: Optional[str]
    tenant_name: Optional[str]


class SubmissionTenant(Model):
    id: str
    name: Optional[str]
    max_jobs: int
    max_cpu_millicores: int
    max_ram_bytes: int
    active_jobs: int
    active_cpu_millicores: int
    active_ram_bytes: int
    budget_microusd: int
    remaining_microusd: int
    open_jobs: int


class Target(Model):
    id: str
    name: str
    workloads: List[str]
    cpu_millicores: int
    ram_bytes: int
    ordering: str
    preemption: bool
    ready: bool


class Setting(Model):
    kind: Literal["integer", "number"]
    label: str
    default: float
    minimum: Optional[float]
    maximum: Optional[float]
    choices: Optional[List[float]]
    help: Optional[str]


class Workload(Model):
    id: str
    title: str
    summary: str
    method: str
    precision: str
    device: str
    model: str
    dataset: str
    runtime_limit: str
    settings: Dict[str, Setting]


class Unavailable(Model):
    title: str
    reason: str


class SubmissionOptions(Model):
    tenants: List[SubmissionTenant]
    targets: List[Target]
    workloads: List[Workload]
    unavailable: List[Unavailable]
    max_open_jobs: int
    minimum_cpu_millicores: int
    minimum_ram_bytes: int


class Preview(Model):
    manifest: Dict[str, Any]
    target: Target
    checkpoints: int
    notes: List[str]


class Submitted(Model):
    job_id: str
    created: bool  # false if this request had already been accepted


class Cancelled(Model):
    job_id: str
    changed: bool
    capacity_held: bool  # true until the container is proven to be gone

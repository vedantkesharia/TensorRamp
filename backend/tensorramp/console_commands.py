"""What a signed-in person may change about jobs. No execution path of its own: jobs enter through `enroll`, end through the
cancellation functions of `resources`, and the scheduler, leases, fencing and termination proof stay as they are.

Every function takes an ORM session inside one READ COMMITTED transaction of the caller and an identity from `console_auth`.
"""
import hashlib
import json
import subprocess
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select, text

from . import admission, oplog, resources
from .console_auth import Refused, allows, audit
from .domain import Manifest
from .local_supervision import enroll
from .managed_workloads import CPU_RUNTIME, classify
from .models import (ExperimentSpecification, Job, JobSubmission, LocalCPUPool, SchedulingPool, SubmissionTarget, SupervisedJob,
                     SupervisorGroup, TenantQuota, WorkerInventory)
from .resource_contracts import ResourceRequirements

MIB, GIB = 1024**2, 1024**3
MAX_OPEN_JOBS = 50       # queued or running per tenant, from any source
COPIES = "0" * 40        # revision of the generated model and dataset


def _field(kind, label, default, low=None, high=None, *, choices=None, help=None):
    return {"kind": kind, "label": label, "default": default, "minimum": low, "maximum": high, "choices": choices, "help": help}


# The complete list of what the console can start. A setting that is not here cannot be sent; the fixed ones are in _manifest.
WORKLOADS = {
    "cpu-mlp": {
        "title": "Small classifier", "method": "full", "precision": "fp32", "device": "cpu",
        "summary": "Trains a small neural network on generated data. Finishes in seconds. Good for checking the platform.",
        "model": "tensorramp/synthetic-mlp", "dataset": "tensorramp/generated-nonlinear-v1",
        "runtime_limit": "This workload has no time limit of its own. Its size is limited by the number of steps.",
        "settings": {
            "steps": _field("integer", "Training steps", 120, 1, 2000),
            "batch_size": _field("integer", "Batch size", 32, choices=[8, 16, 32, 64, 128, 256]),
            "learning_rate": _field("number", "Learning rate", 0.02, 0.00001, 1),
            "hidden_size": _field("integer", "Hidden units", 24, 4, 128),
            "dropout": _field("number", "Dropout", 0.15, 0, 0.9),
        }},
    "lora-fixture": {
        "title": "LoRA on a generated model", "method": "lora", "precision": "fp32", "device": "cpu",
        "summary": "Runs the complete LoRA path on a tiny model with random weights. It shows that the path works, not model quality.",
        "model": "tensorramp/random-qwen-fixture", "dataset": "tensorramp/fixture-extraction",
        "runtime_limit": "The worker stops the attempt when the limit is reached.",
        "settings": {
            "steps": _field("integer", "Optimizer steps", 3, 1, 100),
            "batch_size": _field("integer", "Batch size", 1, choices=[1, 2, 4]),
            "accumulation": _field("integer", "Gradient accumulation", 2, 1, 16, help="Batches added up before one optimizer step"),
            "learning_rate": _field("number", "Learning rate", 0.0002, 0.0000001, 0.01),
            "rank": _field("integer", "LoRA rank", 2, 1, 16),
            "alpha": _field("integer", "LoRA alpha", 4, 1, 64),
            "dropout": _field("number", "LoRA dropout", 0.1, 0, 0.9),
            "max_runtime_seconds": _field("integer", "Runtime limit in seconds", 600, 60, 3600),
        }},
}
UNAVAILABLE = [
    {"title": "GPU training", "reason": "No physical GPU worker is approved. A GPU job needs an approved device, its driver report and an approved "
                                        "image, and GPU execution under the scheduler has not been verified yet."},
    {"title": "LoRA on a pretrained model", "reason": "The scheduler does not run pretrained models. The recorded results were started by hand."},
    {"title": "QLoRA", "reason": "It needs a GPU with 4-bit support. No managed runtime for it is enabled."},
]
CPU_MINIMUM, RAM_MINIMUM = 250, 1 * GIB  # both workloads were tested with 1 GiB

# Runs inside the approved image. The generated dataset differs between processors, so only the image knows its fingerprint.
PROBE = """
import json
found = {}
try:
    from tensorramp_ml.training import make_manifest
    found["cpu-mlp"] = make_manifest().dataset_fingerprint
except ImportError:
    pass
try:
    from tensorramp_ml.llm_fixture import create_fixture
    found["lora-fixture"] = create_fixture()[2].fingerprint
except ImportError:
    pass
print(json.dumps(found))
"""


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


# Execution targets ----------------------------------------------------------------------------------------------------

def probe_image(image_id):
    """Ask the image itself, without network or write access, which workloads it can run."""
    answer = subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--user", "65534:65534", "--cap-drop=ALL",
                             "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=1g", "--cpus=1", "--tmpfs",
                             "/tmp:rw,noexec,nosuid,nodev,size=64m", image_id, "python", "-c", PROBE],
                            capture_output=True, text=True, timeout=120)
    if answer.returncode:
        raise ValueError("The image of this group could not be started for the check")
    found = json.loads(answer.stdout.strip().splitlines()[-1])
    if not found or any(key not in WORKLOADS or len(value) != 64 for key, value in found.items()):
        raise ValueError("The image supports none of the console's workloads")
    return found


def check_target(session, group_id, name, probe=probe_image):
    """Try the image of a group on this machine and offer the group for approval. Needs Docker, so only the command line can do it.

    Only isolated CPU containers behind a scheduling pool are eligible. An approval stays valid while image and workloads stay the same.
    """
    group = session.get(SupervisorGroup, group_id)
    if group is None:
        raise ValueError("Unknown supervisor group. Start its service once, then approve it.")
    if group.runtime != CPU_RUNTIME or group.scheduler_pool_id is None or group.cpu_worker_id != group.scheduler_pool_id:
        raise ValueError("Only a CPU container group with a scheduling pool can receive jobs from the console")
    if not 1 <= len(name.strip()) <= 64:
        raise ValueError("A target needs a name with at most 64 characters")
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('console-targets', 0))"))
    if session.scalar(select(SubmissionTarget.group_id).where(SubmissionTarget.name == name.strip(), SubmissionTarget.withdrawn_at.is_(None), SubmissionTarget.group_id != group_id)):
        raise ValueError("Another target has this name")
    workloads = probe(group.image_id)
    row = session.get(SubmissionTarget, group_id, with_for_update=True)
    if row is None:
        row = SubmissionTarget(group_id=group_id)
        session.add(row)
    if (row.name, row.image_id, row.workloads) != (name.strip(), group.image_id, workloads):
        row.name, row.image_id, row.workloads, row.approved_at, row.withdrawn_at = name.strip(), group.image_id, workloads, None, None
        audit(session, None, "target_checked", target=group_id, origin="command_line")
    row.checked_at = session.scalar(select(func.clock_timestamp()))
    session.flush()
    return workloads


def decide_target(session, group_id, approved, *, by=None, origin="command_line"):
    """An administrator's decision about new jobs. Jobs that are already there continue."""
    row = session.get(SubmissionTarget, group_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise Refused(404, "not_found", "Target not found")
    if approved == (row.approved_at is not None and row.withdrawn_at is None):
        return False
    if approved:
        group = session.get(SupervisorGroup, group_id)
        if group.image_id != row.image_id or group.runtime != CPU_RUNTIME:
            raise Refused(409, "check_again", "The worker image of this target changed after its check. Run the check again on the machine.")
        if session.scalar(select(SubmissionTarget.group_id).where(SubmissionTarget.name == row.name, SubmissionTarget.withdrawn_at.is_(None),
                                                                  SubmissionTarget.group_id != group_id)):
            raise Refused(409, "name_taken", "Another target uses this name now")
        row.approved_at, row.withdrawn_at = session.scalar(select(func.clock_timestamp())), None
    elif row.approved_at is None:
        return False
    else:
        row.withdrawn_at = session.scalar(select(func.clock_timestamp()))
    audit(session, by, "target_approved" if approved else "target_withdrawn", target=group_id, origin=origin)
    session.flush()
    return True


def approve_target(session, group_id, name, probe=probe_image):
    """Check and approve in one step, for the command line."""
    workloads = check_target(session, group_id, name, probe)
    decide_target(session, group_id, True)
    return workloads


def withdraw_target(session, group_id):
    decide_target(session, group_id, False)


def _targets(session, group_id=None):
    query = (select(SubmissionTarget, SupervisorGroup, SchedulingPool, WorkerInventory).join(SupervisorGroup, SupervisorGroup.id == SubmissionTarget.group_id)
             .join(SchedulingPool, SchedulingPool.worker_id == SupervisorGroup.scheduler_pool_id)
             .join(WorkerInventory, WorkerInventory.worker_id == SchedulingPool.worker_id)
             .join(LocalCPUPool, LocalCPUPool.worker_id == SchedulingPool.worker_id)
             .where(SubmissionTarget.withdrawn_at.is_(None), SubmissionTarget.approved_at.is_not(None), SupervisorGroup.runtime == CPU_RUNTIME,
                    SupervisorGroup.image_id == SubmissionTarget.image_id).order_by(SubmissionTarget.name))
    return session.execute(query if group_id is None else query.where(SubmissionTarget.group_id == group_id)).all()


def _target(session, row, moment):
    target, group, pool, inventory = row
    asking = group.scheduler_poll_until is not None and group.scheduler_poll_until > moment - timedelta(seconds=10)
    # A group that is full stops asking until one of its jobs ends.
    busy = not asking and session.scalar(select(func.count()).select_from(SupervisedJob).join(Job, Job.id == SupervisedJob.job_id).where(
        SupervisedJob.group_id == group.id, Job.state == "running", Job.lease_expires_at > moment)) > 0
    return {"id": target.group_id, "name": target.name, "workloads": sorted(target.workloads), "cpu_millicores": inventory.report["cpu_millicores"],
            "ram_bytes": inventory.report["ram_bytes"], "ordering": pool.ordering, "preemption": pool.preemption_enabled and group.preemption_capable,
            # What admission needs: a scheduler that asks for work and a current report of the worker.
            "ready": ((asking or busy) and inventory.report["health"] == "healthy"
                      and inventory.reported_at > moment - timedelta(seconds=120))}


def options(session, identity):
    moment = session.scalar(select(func.clock_timestamp()))
    query = select(TenantQuota).order_by(TenantQuota.id)
    if identity.role != "administrator":
        query = query.where(TenantQuota.id.in_(identity.tenants))
    tenants = []
    for row in session.scalars(query.limit(200)):
        used = admission.usage(session, row.id)
        tenants.append({"id": row.id, "name": row.name, "max_jobs": row.max_jobs, "max_cpu_millicores": row.max_cpu_millicores, "max_ram_bytes": row.max_ram_bytes,
                        "active_jobs": used["jobs"], "active_cpu_millicores": used["cpu_millicores"], "active_ram_bytes": used["ram_bytes"],
                        "budget_microusd": row.budget_microusd, "remaining_microusd": used["remaining_authorized_microusd"],
                        "open_jobs": _open_jobs(session, row.id)})
    return {"tenants": tenants, "targets": [_target(session, row, moment) for row in _targets(session)],
            "workloads": [{"id": key, **value} for key, value in WORKLOADS.items()], "unavailable": UNAVAILABLE,
            "max_open_jobs": MAX_OPEN_JOBS, "minimum_cpu_millicores": CPU_MINIMUM, "minimum_ram_bytes": RAM_MINIMUM}


# Submission -----------------------------------------------------------------------------------------------------------

def _open_jobs(session, tenant_id):
    return session.scalar(select(func.count()).select_from(SupervisedJob).join(Job, Job.id == SupervisedJob.job_id)
                          .where(SupervisedJob.tenant_id == tenant_id, Job.state.in_(("queued", "running"))))


def _settings(workload, given):
    definition, values, problems = WORKLOADS[workload]["settings"], {}, []
    unknown = sorted(set(given) - set(definition))
    if unknown:
        raise Refused(422, "unsupported_setting", "This workload does not have the setting " + ", ".join(unknown)[:100])
    for name, field in definition.items():
        value = given.get(name, field["default"])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (field["kind"] == "integer" and type(value) is not int):
            problems.append(f"{field['label']} must be a {'whole ' if field['kind'] == 'integer' else ''}number")
        elif field["choices"] and value not in field["choices"]:
            problems.append(f"{field['label']} must be one of {', '.join(map(str, field['choices']))}")
        elif not field["choices"] and not field["minimum"] <= value <= field["maximum"]:
            problems.append(f"{field['label']} must be between {field['minimum']:g} and {field['maximum']:g}")
        values[name] = float(value) if field["kind"] == "number" and not isinstance(value, bool) and isinstance(value, (int, float)) else value
    if problems:
        raise Refused(422, "invalid_setting", ". ".join(problems))
    return values


def _manifest(request, values, fingerprint):
    """The same contracts the workers validate. Model, dataset, revisions and environment are never taken from the request."""
    every = {"every_steps": request.checkpoint_every}
    if request.workload == "cpu-mlp":
        from tensorramp_ml.spec import TrainingConfig
        config = TrainingConfig(**values).model_dump()
        return Manifest(model_reference=WORKLOADS["cpu-mlp"]["model"], model_revision="1", dataset_reference=WORKLOADS["cpu-mlp"]["dataset"],
                        dataset_fingerprint=fingerprint, training_method="full", training_config=config, seed=request.seed,
                        required_capabilities=["cpu"], expected_artifacts=["checkpoint", "result"], checkpoint_config=every,
                        environment={"device": "cpu", "deterministic": True, "threads": 1})
    from tensorramp_ml.llm_spec import FIXTURE, LLMConfig, make_llm_manifest
    config = LLMConfig(tokenizer_revision=COPIES, dataset_revision=COPIES, device="cpu", precision="fp32", max_sequence_length=128, max_new_tokens=4,
                       train_examples=4, validation_examples=2, test_examples=2, unseen_examples=2, gradient_checkpointing=False, **values)
    manifest = make_llm_manifest(config, fingerprint, model=FIXTURE, seed=request.seed, every_steps=request.checkpoint_every)
    return manifest.model_copy(update={"resources": ResourceRequirements(
        cpu_millicores=request.cpu_millicores, ram_bytes=request.ram_bytes, priority=request.priority,
        estimated_runtime_seconds=values["max_runtime_seconds"])})


def _tenant(session, identity, tenant_id):
    if identity.role != "administrator" and tenant_id not in identity.tenants:
        raise Refused(403, "tenant_not_allowed", "Your account has no access to this tenant")
    row = session.get(TenantQuota, tenant_id)
    if row is None:
        raise Refused(422, "unknown_tenant", "Unknown tenant")
    return row


def _fits(tenant, target, cpu, ram):
    """Refuse what could never start. Whether it fits now is the scheduler's decision."""
    for label, wanted, allowed in (("processor cores", cpu, min(tenant.max_cpu_millicores, target["cpu_millicores"])),
                                   ("memory", ram, min(tenant.max_ram_bytes, target["ram_bytes"]))):
        if wanted > allowed:
            raise Refused(422, "exceeds_limits", f"The request for {label} is larger than the target or the tenant's quota ever allows")


def prepare(session, identity, request):
    """Check a request completely and say what would be stored. Changes nothing."""
    tenant = _tenant(session, identity, request.tenant_id)
    found = _targets(session, request.target_id)
    if not found:
        raise Refused(422, "target_not_available", "This execution target is not approved")
    target = _target(session, found[0], session.scalar(select(func.clock_timestamp())))
    if request.workload not in target["workloads"]:
        raise Refused(422, "workload_not_supported", "The worker image of this target does not support this workload")
    values = _settings(request.workload, request.settings)
    if request.checkpoint_every > values["steps"]:
        raise Refused(422, "invalid_setting", "The checkpoint interval is longer than the run")
    if request.cpu_millicores < CPU_MINIMUM or request.ram_bytes < RAM_MINIMUM:
        raise Refused(422, "exceeds_limits", f"A job needs at least {CPU_MINIMUM / 1000:g} processor cores and {RAM_MINIMUM // GIB} GiB of memory")
    _fits(tenant, target, request.cpu_millicores, request.ram_bytes)
    try:
        manifest = _manifest(request, values, found[0][0].workloads[request.workload])
        classify(manifest, runtime_name=CPU_RUNTIME)
    except (ValueError, RuntimeError):
        raise Refused(422, "invalid_setting", "The worker would refuse this combination of settings") from None
    notes = []
    if not target["ready"]:
        notes.append("No scheduler is asking for work on this target now. The job waits until its service runs.")
    if request.priority and target["ordering"] == "fifo":
        notes.append("This target starts jobs in order of arrival. The priority is stored but has no effect.")
    if _open_jobs(session, tenant.id) >= MAX_OPEN_JOBS:
        notes.append("This tenant has reached its limit of open jobs. The submission would be refused.")
    return {"manifest": manifest, "target": target, "notes": notes,
            "checkpoints": values["steps"] // request.checkpoint_every + bool(values["steps"] % request.checkpoint_every)}


def _once(session, identity, key):
    """Serialise requests with the same key. Keys belong to one account: another account's key says nothing and finds nothing."""
    stored = f"console:{identity.account_id}:{key}"
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": stored})
    return stored, session.scalar(select(Job).where(Job.idempotency_key == stored))


def _repeated(session, job, request_hash):
    if session.get(JobSubmission, job.id).request_hash != request_hash:
        raise Refused(409, "key_reused", "This request key was already used for a different request")
    return {"job_id": job.id, "created": False}


def _create(session, identity, key, request_hash, *, manifest, tenant_id, group_id, workload, cpu_request, priority, max_attempts, retry_of=None):
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": "console-open-jobs:" + tenant_id})
    if _open_jobs(session, tenant_id) >= MAX_OPEN_JOBS:
        raise Refused(429, "too_many_open_jobs", f"This tenant already has {MAX_OPEN_JOBS} open jobs")
    data = manifest.model_dump(mode="json")
    job = Job(id=str(uuid4()), idempotency_key=key, request_hash=canonical(data), state="queued", specification=data, max_attempts=max_attempts)
    session.add(job)
    session.flush()
    session.add(ExperimentSpecification(id=str(uuid4()), job_id=job.id, manifest=data))
    session.flush()
    session.refresh(job)
    try:
        enroll(session, job.id, group_id, cpu_request=cpu_request, tenant_id=tenant_id, base_priority=priority)
    except (ValueError, RuntimeError):
        raise Refused(422, "not_admissible", "The scheduler does not accept this job") from None
    session.add(JobSubmission(job_id=job.id, account_id=identity.account_id, tenant_id=tenant_id, group_id=group_id, workload=workload,
                              request_hash=request_hash, retry_of=retry_of))
    audit(session, identity.account_id, "job_retried" if retry_of else "job_submitted", target=job.id, tenant=tenant_id)
    oplog.stage(session, "job_submitted", job_id=job.id, outcome="queued")
    session.flush()
    return {"job_id": job.id, "created": True}


def submit(session, identity, key, request):
    request_hash = canonical({"submit": request.model_dump(mode="json")})
    _tenant(session, identity, request.tenant_id)
    stored, existing = _once(session, identity, key)
    if existing is not None:
        return _repeated(session, existing, request_hash)
    ready = prepare(session, identity, request)
    # The classifier's contract has no resource section. Its request belongs to the enrollment, as with the command line.
    cpu_request = None if ready["manifest"].resources is not None else {"cpu_millicores": request.cpu_millicores, "ram_bytes": request.ram_bytes}
    return _create(session, identity, stored, request_hash, manifest=ready["manifest"], tenant_id=request.tenant_id, group_id=request.target_id,
                   workload=request.workload, cpu_request=cpu_request, priority=request.priority, max_attempts=request.max_attempts)


# Lifecycle ------------------------------------------------------------------------------------------------------------

def _owned(session, identity, job_id):
    """The locked job and its enrollment. A job of another tenant does not exist for this account."""
    job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
    item = session.get(SupervisedJob, job_id, with_for_update=True, populate_existing=True) if job is not None else None
    if job is None or (identity.role != "administrator" and (item is None or item.tenant_id not in identity.tenants)):
        raise Refused(404, "not_found", "Job not found")
    return job, item


def actions(session, identity, job_id):
    """What this account may do with the job now. The page shows exactly these; the commands check again."""
    if not allows(identity, "operator"):
        return []
    job, item = session.get(Job, job_id), session.get(SupervisedJob, job_id)
    if job is None or item is None:
        return []
    if job.state == "queued":
        return ["cancel"]
    if job.state == "running":
        return ["cancel"] if resources.requirements(job) is not None or item.cpu_request is not None else []
    if job.state in ("failed", "cancelled") and item.tenant_id is not None and session.get(JobSubmission, job_id) is not None and _targets(session, item.group_id):
        return ["retry"]
    return []


def cancel(session, identity, job_id):
    """Ends the authority of the job at once. Its capacity returns only when the container is proven to be gone."""
    job, item = _owned(session, identity, job_id)
    if item is None:
        raise Refused(409, "not_managed", "This record was never given to the scheduler, so there is nothing to cancel")
    changed = False
    if job.state == "queued":
        changed = resources.cancel_pending(session, job_id, item.launch_id)
    elif job.state == "running":
        row = resources.active_for_job(session, job_id)
        changed = row is not None and resources.cancel_running(session, job_id, row.launch_id, job.lease_token)
        if not changed:
            raise Refused(409, "not_cancellable", "This running job has no reservation through which it could be stopped safely")
    elif job.state != "cancelled":
        raise Refused(409, "already_finished", f"The job has already {job.state}")
    if changed:
        admission.event(session, job_id, "job_cancelled", tenant_id=item.tenant_id)
        audit(session, identity.account_id, "job_cancelled", target=job_id, tenant=item.tenant_id)
    session.flush()
    return {"job_id": job_id, "changed": changed, "capacity_held": resources.active_for_job(session, job_id) is not None}


def retry(session, identity, key, job_id):
    """A new job with the same specification. The old job, its attempts and its checkpoints stay as they are."""
    job, item = _owned(session, identity, job_id)
    request_hash = canonical({"retry": job_id})
    stored, existing = _once(session, identity, key)
    if existing is not None:
        return _repeated(session, existing, request_hash)
    previous = session.get(JobSubmission, job_id)
    if previous is None:
        raise Refused(409, "not_retryable", "Only jobs submitted in the console can be run again from here")
    if job.state not in ("failed", "cancelled"):
        raise Refused(409, "not_retryable", "Only a failed or cancelled job can be run again")
    found = _targets(session, previous.group_id)
    manifest = Manifest.model_validate(job.specification)
    if not found or found[0][0].workloads.get(previous.workload) != manifest.dataset_fingerprint:
        raise Refused(409, "target_not_available", "The execution target of this job is no longer approved for it")
    tenant = _tenant(session, identity, previous.tenant_id)
    wanted = ResourceRequirements.model_validate(item.cpu_request) if item.cpu_request else manifest.resources
    _fits(tenant, _target(session, found[0], session.scalar(select(func.clock_timestamp()))), wanted.cpu_millicores, wanted.ram_bytes)
    cpu_request = {"cpu_millicores": wanted.cpu_millicores, "ram_bytes": wanted.ram_bytes} if item.cpu_request else None
    return _create(session, identity, stored, request_hash, manifest=manifest, tenant_id=previous.tenant_id, group_id=previous.group_id,
                   workload=previous.workload, cpu_request=cpu_request, priority=item.base_priority, max_attempts=job.max_attempts, retry_of=job_id)

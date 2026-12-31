"""GPU admission, isolation of authority, reclamation and recovery. SIMULATED NVIDIA hosts, real TLS and PostgreSQL.

No test here touches a GPU or a CUDA image. The first group speaks the agent's protocol directly; the second runs the real
agent process against the simulated tools in gpu_support.py and trains the real generated model on the CPU.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from gpu_support import APPROVED, GIB, IMAGE, SimulatedHost, cuda_manifest, device
from remote_support import URL, Plane, lapse
from tensorramp import gpu_pools, nvidia, remote_dispatch, resources, worker_metrics
from tensorramp.admission import configure_tenant
from tensorramp.local_supervision import enroll as supervise
from tensorramp.models import (GPUObservation, GPURelease, Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult,
                               ResourceReservation, SchedulingEvent, SupervisedJob, TrackingOutbox)
from tensorramp.remote_server import TlsServer, _database_metrics
from tensorramp.worker_agent import Agent
from tensorramp.worker_client import Refused
from test_postgres_integration import client
from test_remote_agents import WORKSPACE, Site

pytestmark = pytest.mark.skipif(not URL, reason="dedicated PostgreSQL test URL not configured")
REAL_IMAGE = os.getenv("TENSORRAMP_TEST_WORKER_IMAGE_ID")


def gpu(**changes):
    return {**APPROVED, "uuid": "GPU-" + str(uuid4()), **changes}


@pytest.fixture(scope="module")
def workload():
    pytest.importorskip("torch")
    from tensorramp_ml.llm_fixture import create_fixture
    from tensorramp_ml.llm_spec import FIXTURE, LLMConfig, make_llm_manifest
    config = LLMConfig(tokenizer_revision="0" * 40, dataset_revision="0" * 40, device="cpu", precision="fp32", rank=2, alpha=4,
                       dropout=0.1, steps=4, accumulation=2, max_sequence_length=128, max_new_tokens=4, train_examples=4,
                       validation_examples=2, test_examples=2, unseen_examples=2, gradient_checkpointing=False)
    return cuda_manifest(make_llm_manifest(config, create_fixture(config)[2].fingerprint, model=FIXTURE, every_steps=1))


@pytest.fixture
def plane(client, tmp_path):
    plane = Plane(client.app.state.engine, tmp_path)
    try:
        yield plane
    finally:
        plane.close()


def step(plane, **options):
    return plane.step(enable_gpu=True, **options)


def refused(call, *arguments, **options):
    with pytest.raises(Refused) as caught:
        call(*arguments, **options)
    return caught.value.status


def stage(plane, authority):
    with Session(plane.engine) as session:
        return gpu_pools.lifecycle(session, session.get(ResourceReservation, authority["reservation_id"]))


def running(plane, client, workload, device=None, **options):
    worker = plane.join(image=IMAGE, gpus=[device or gpu()])
    job = plane.submit(client, workload, worker, resourced=True, **options)
    assert len(step(plane)) == 1
    base, authority, container = plane.begin(worker)
    evidence = {"uuid": worker.gpus[0]["uuid"], "runtime_generation": worker.host}
    end = lambda **changes: worker.client.post(base + "termination", {
        **authority, "confirmed": True, "container_id": container, "gpu": {**evidence, "clear": True}, **changes})
    return worker, job, base, authority, container, evidence, end


def test_gpu_jobs_wait_until_physical_execution_is_enabled(plane, client, workload):
    worker = plane.join(image=IMAGE, gpus=[gpu()])
    job = plane.submit(client, workload, worker, resourced=True)
    assert plane.step() == [] and plane.job(job).state == "queued"
    launch, = step(plane)
    with Session(plane.engine) as session:
        row = resources.active_for_job(session, job)
        assert (row.device_id, row.vram_bytes, row.runtime_state) == (worker.gpus[0]["uuid"], 4 * GIB, "pending")
        assert gpu_pools.lifecycle(session, row) == "reserved"
    base, authority = plane.acknowledge(worker)
    work = worker.client.post(base + "workload", authority)
    assert work["gpu"] == {"uuid": worker.gpus[0]["uuid"], "vram_bytes": 4 * GIB} and work["image_id"] == IMAGE


@pytest.mark.parametrize("change", [
    dict(status="blocked", reason="foreign_process"), dict(status="in_use"), dict(model="Tesla P100"), dict(total_bytes=GIB, free_bytes=GIB),
    dict(devices=[]), dict(devices=[], problem="observation_failed"), dict(compute_capability="8.0")])
def test_any_doubtful_observation_keeps_the_device_unused(plane, client, workload, change):
    worker = plane.join(image=IMAGE, gpus=[gpu()])
    plane.submit(client, workload, worker, resourced=True)
    plane.observe(worker, **change)
    assert step(plane) == []
    plane.observe(worker)
    assert len(step(plane)) == 1


def test_stale_observation_and_missing_memory_refuse_admission(plane, client, workload):
    worker = plane.join(image=IMAGE, gpus=[gpu()])
    large = json.loads(json.dumps(workload))
    large["resources"]["min_vram_bytes"] = 100 * GIB
    waiting = plane.submit(client, large, worker, resourced=True)
    assert step(plane) == []
    with Session(plane.engine) as session, session.begin():
        assert session.get(SupervisedJob, waiting).last_admission_reason == "incompatible_inventory"
        session.get(GPUObservation, worker.gpus[0]["uuid"]).observed_at -= timedelta(seconds=gpu_pools.FRESH_SECONDS + 1)
    plane.submit(client, workload, worker, resourced=True)
    before = worker_metrics.gpu_admissions.data["no_compatible_capacity"]
    assert step(plane) == [] and worker_metrics.gpu_admissions.data["no_compatible_capacity"] == before + 1
    plane.observe(worker)
    assert len(step(plane)) == 1


def test_reports_cannot_mix_sources_invent_or_repeat_devices(plane, client, workload):
    worker = plane.join(image=IMAGE, gpus=[gpu()])
    assert refused(plane.observe, worker, source="nvidia-smi") == 409
    one = {**worker.gpus[0], "used_bytes": 0, "free_bytes": 1, "status": "ready"}
    assert refused(plane.observe, worker, devices=[one, one]) == 409
    assert refused(plane.observe, worker, status="blocked") == 422
    assert refused(plane.observe, worker, reason="made_up") == 422
    stranger = gpu()
    plane.observe(worker, devices=[one, {**one, "uuid": stranger["uuid"]}])
    with Session(plane.engine) as session:
        assert session.get(GPUObservation, stranger["uuid"]) is None
    with pytest.raises(ValueError, match="another worker"):
        plane.join(image=IMAGE, gpus=worker.gpus)  # one physical device has one owner


def test_pool_approval_is_explicit_and_without_preemption(plane):
    agent_id, _, _ = plane.invite()
    options = dict(cpu_millicores=1000, ram_bytes=GIB, image_id=IMAGE, store=plane.store)
    same = gpu()
    for devices in ([same, same], [gpu(uuid="0")], [gpu(uuid="MIG-" + str(uuid4()))], [gpu(compute_capability="5.0")]):
        with pytest.raises(ValueError):
            remote_dispatch.enroll_pool(plane.engine, agent_id, devices=devices, **options)
    with pytest.raises(ValueError, match="preemption is disabled"):
        remote_dispatch.enroll_pool(plane.engine, agent_id, devices=[gpu()], preemption_capable=True, ordering="priority", **options)


def test_concurrent_schedulers_reserve_one_device_once(plane, client, workload):
    worker = plane.join(image=IMAGE, gpus=[gpu(), gpu()])
    jobs = [plane.submit(client, workload, worker, resourced=True) for _ in range(4)]
    # The approved CPU and memory of this pool fit one job; give it room for four, so only the GPUs limit.
    from tensorramp.models import WorkerInventory
    with Session(plane.engine) as session, session.begin():
        row = session.get(WorkerInventory, worker.worker_id, with_for_update=True)
        row.report = {**row.report, "cpu_millicores": 8000, "ram_bytes": 8 * GIB}
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda _: step(plane), range(6)))
    with Session(plane.engine) as session:
        held = list(session.scalars(select(ResourceReservation.device_id).where(
            ResourceReservation.job_id.in_(jobs), ResourceReservation.state != "released")))
    assert sorted(held) == sorted(item["uuid"] for item in worker.gpus)
    # And the database refuses a second holder even if every check above were wrong.
    with pytest.raises(DBAPIError), Session(plane.engine) as session, session.begin():
        first = session.scalar(select(ResourceReservation).where(ResourceReservation.device_id == held[0]))
        session.execute(text("INSERT INTO resource_reservations (id, job_id, worker_id, device_id, launch_id, cpu_millicores, ram_bytes,"
                             " vram_bytes, state, reserved_at) VALUES (:id, :job, :worker, :device, :id, 1, 1, 1, 'reserved', now())"),
                        {"id": str(uuid4()), "job": jobs[-1], "worker": first.worker_id, "device": held[0]})


def test_tenant_gpu_quota_and_budget(plane, client, workload):
    worker, tenant = plane.join(image=IMAGE, gpus=[gpu(), gpu()]), str(uuid4())
    from tensorramp.models import WorkerInventory
    with Session(plane.engine) as session, session.begin():
        row = session.get(WorkerInventory, worker.worker_id, with_for_update=True)
        row.report = {**row.report, "cpu_millicores": 8000, "ram_bytes": 8 * GIB}
        configure_tenant(session, tenant, max_jobs=9, max_cpu_millicores=9000, max_ram_bytes=9 * GIB, max_gpus=1,
                         max_vram_bytes=99 * GIB, budget_microusd=100)

    def submit(cost):
        job = client.post("/jobs", json=workload).json()["id"]
        with Session(plane.engine) as session, session.begin():
            supervise(session, job, worker.group_id, tenant_id=tenant, estimated_cost_microusd=cost)
        plane.jobs.append(job)
        return job

    def reason(job):
        with Session(plane.engine) as session:
            return session.get(SupervisedJob, job).last_admission_reason
    expensive = submit(101)
    assert step(plane) == [] and reason(expensive) == "estimated_budget"
    affordable = submit(60)
    assert [launch["job_id"] for launch in step(plane)] == [affordable]
    second = submit(10)
    # The recorded reason is that of the waiting job ranked first, which now meets the GPU quota before the budget.
    assert step(plane) == [] and reason(expensive) == "quota_gpus" and plane.job(second).state == "queued"


def test_lost_contact_never_frees_a_gpu(plane, client, workload):
    worker, job, base, authority, container, evidence, end = running(plane, client, workload)
    follower = plane.submit(client, workload, worker, resourced=True)
    assert stage(plane, authority) == "running"
    lapse(plane.engine, job)
    assert stage(plane, authority) == "state unknown"
    step(plane)
    assert stage(plane, authority) == "termination requested"
    step(plane, quarantine_seconds=0)
    assert stage(plane, authority) == "quarantined, state unknown"
    plane.observe(worker)  # an idle-looking GPU is not evidence about the old workload
    assert step(plane) == [] and plane.reservation(authority).state == "claimed"
    assert plane.job(follower).state == "queued"
    item, = worker.client.call("GET", "/worker/reclamations")["reclamations"]
    assert item["gpu"] == {"uuid": evidence["uuid"]} and item["container_id"] == container
    assert end() == {"reservation": "released"} and stage(plane, authority) == "released"
    assert end() == {"reservation": "released"}  # a repeated report changes nothing
    plane.observe(worker)
    assert len(step(plane)) == 1


def test_release_needs_matching_evidence(plane, client, workload):
    worker, job, base, authority, container, evidence, end = running(plane, client, workload)
    other = plane.join(image=IMAGE, gpus=[gpu()])
    clear = {**evidence, "clear": True}
    wrong = [dict(gpu=None), dict(gpu={**clear, "uuid": other.gpus[0]["uuid"]}), dict(gpu={**clear, "runtime_generation": "e" * 64}),
             dict(container_id="f" * 64), dict(container_id=None)]
    for change in wrong:
        assert refused(end, **change) == 409, change
    for change in (dict(fencing_token=authority["fencing_token"] + 1), dict(epoch=authority["epoch"] + 1), dict(attempt_id=str(uuid4()))):
        assert refused(end, **change) == 404, change
    assert refused(end, gpu={**clear, "reason": "memory"}) == refused(end, gpu={**evidence, "clear": False}) == 422
    body = {**authority, "confirmed": True, "container_id": container, "gpu": clear}
    assert refused(other.client.post, base + "termination", body) == 404
    assert stage(plane, authority) == "running" and plane.job(job).state == "running"
    with Session(plane.engine) as session:
        assert session.get(GPURelease, authority["reservation_id"]) is None
    assert end() == {"reservation": "released"}


def test_ended_workload_with_a_busy_device_stays_quarantined(plane, client, workload):
    worker, job, base, authority, container, evidence, end = running(plane, client, workload)
    unclear = {**evidence, "clear": False, "reason": "foreign_process"}
    assert end(gpu=unclear) == {"reservation": "quarantined"}
    assert stage(plane, authority) == "quarantined, workload ended" and plane.reservation(authority).state == "claimed"
    assert end(confirmed=False, gpu=None) == {"reservation": "quarantined"}
    # After a reboot the old generation no longer counts, the current one does.
    plane.observe(worker, generation="1" * 64)
    assert refused(end) == 409
    assert end(gpu={**evidence, "clear": True, "runtime_generation": "1" * 64}) == {"reservation": "released"}
    with Session(plane.engine) as session:
        proof = session.get(GPURelease, authority["reservation_id"])
        assert proof.device_confirmed_at > proof.workload_ended_at and proof.fencing_token == authority["fencing_token"]
        kinds = [(e.kind, e.details.get("reason")) for e in session.scalars(select(SchedulingEvent).where(
            SchedulingEvent.reservation_id == proof.reservation_id, SchedulingEvent.kind == "resource_quarantined"))]
    assert kinds == [("resource_quarantined", "foreign_process")]


def test_database_refuses_a_release_without_proof(plane, client, workload):
    worker, job, base, authority, container, evidence, end = running(plane, client, workload)
    for change in ("runtime_state='terminated'", "runtime_state='terminated', state='released', released_at=now()", "device_id=NULL, vram_bytes=0",
                   "state='released'"):
        with pytest.raises(DBAPIError), plane.engine.begin() as connection:
            connection.execute(text(f"UPDATE resource_reservations SET {change} WHERE id=:id"), {"id": authority["reservation_id"]})
    end()
    for change in ("UPDATE gpu_releases SET container_id=NULL", "DELETE FROM gpu_releases"):
        with pytest.raises(DBAPIError), plane.engine.begin() as connection:
            connection.execute(text(change + " WHERE reservation_id=:id"), {"id": authority["reservation_id"]})


def test_container_and_readiness_need_the_same_host_state(plane, client, workload):
    worker = plane.join(image=IMAGE, gpus=[gpu()])
    job = plane.submit(client, workload, worker, resourced=True)
    step(plane)
    base, authority = plane.acknowledge(worker)
    good = {"uuid": worker.gpus[0]["uuid"], "runtime_generation": worker.host}
    body = {**authority, "container_id": uuid4().hex * 2}
    for bad in (None, {**good, "uuid": gpu()["uuid"]}, {**good, "runtime_generation": "e" * 64}):
        assert refused(worker.client.post, base + "container", {**body, "gpu": bad}) == 409
    worker.client.post(base + "container", {**body, "gpu": good})
    plane.observe(worker, generation="2" * 64)
    ready = {**authority, "restore_step": 0, "restore_seconds": 0.0}
    for bad in (None, good, {**good, "runtime_generation": "2" * 64}):  # rebooted in between: this container cannot be running
        assert refused(worker.client.post, base + "ready", {**ready, "gpu": bad}) == 409
    # A container that was made but never reported can still be given back.
    lapse(plane.engine, job)
    step(plane)
    evidence = {"uuid": good["uuid"], "runtime_generation": "2" * 64, "clear": True}
    assert worker.client.post(base + "termination", {**body, "confirmed": True, "gpu": evidence}) == {"reservation": "released"}


def test_unreported_container_is_given_back(plane, client, workload):
    """The agent created a container, or none, and lost contact before it could say so."""
    worker = plane.join(image=IMAGE, gpus=[gpu()])
    for container in (uuid4().hex * 2, None):
        job = plane.submit(client, workload, worker, resourced=True, max_attempts=1)
        plane.report(worker)
        assert len(step(plane)) == 1
        base, authority = plane.acknowledge(worker)
        evidence = {"uuid": worker.gpus[0]["uuid"], "runtime_generation": worker.host, "clear": True}
        body = {**authority, "confirmed": True, "container_id": container}
        assert worker.client.post(base + "termination", {**body, "gpu": {**evidence, "clear": False, "reason": "memory"}}) == {"reservation": "quarantined"}
        assert worker.client.post(base + "termination", {**body, "gpu": evidence}) == {"reservation": "released"}
        assert plane.job(job).state == "failed"


def test_stale_holder_cannot_write_after_another_attempt_started(plane, client, workload):
    worker, job, base, authority, container, evidence, end = running(plane, client, workload)
    lapse(plane.engine, job)
    step(plane)
    renewal = {name: authority[name] for name in ("owner_id", "epoch", "fencing_token")}
    assert refused(worker.client.post, base + "renew", renewal) in (404, 409)
    assert refused(worker.client.call, "GET", base + "checkpoints/" + str(uuid4()), query=authority) == 404
    end()
    plane.observe(worker)
    assert len(step(plane)) == 1
    _, newer, _ = plane.begin(worker)
    assert newer["fencing_token"] > authority["fencing_token"]
    assert end() == {"reservation": "released"} and stage(plane, newer) == "running"  # the old report touches only its own reservation


def test_cpu_pools_ignore_and_refuse_gpu_claims(plane, client, workload):
    from tensorramp_ml.spec import TrainingConfig
    from tensorramp_ml.training import make_manifest
    worker = plane.join()
    plane.submit(client, make_manifest(TrainingConfig(steps=2)).model_dump(mode="json"), worker)
    step(plane)
    base, authority = plane.acknowledge(worker)
    claim = {"uuid": gpu()["uuid"], "runtime_generation": "d" * 64}
    assert refused(worker.client.post, base + "container", {**authority, "container_id": "a" * 64, "gpu": claim}) == 409
    with pytest.raises(RuntimeError, match="CUDA execution is disabled"):
        plane.submit(client, workload, worker, resourced=True)


def test_metrics_name_the_source_and_never_show_stale_values(plane, client, workload):
    # Metrics show the first 64 devices by UUID. A test database that is used again holds more, so the newest one sorts first.
    first = gpu(uuid=f"GPU-00000000-{0xffffffff - int(time.time()) >> 16:04x}-{0xffffffff - int(time.time()) & 0xffff:04x}-" + str(uuid4())[19:])
    worker, job, base, authority, container, evidence, end = running(plane, client, workload, device=first)
    plane.observe(worker, status="in_use", utilization_percent=37, used_bytes=2 * GIB)
    label = f'{{device="{evidence["uuid"]}",source="simulated"'
    lines = lambda: [line for line in _database_metrics(plane.engine) if label in line]
    prefix = worker_metrics.P
    assert f"{prefix}gpu_utilization_ratio{label}}} 0.37" in "\n".join(lines())
    assert f'{prefix}gpu_reserved_bytes{label},state="active"}} {4 * GIB}' in lines()
    end(gpu={**evidence, "clear": False, "reason": "memory"})
    assert f'{prefix}gpu_reserved_bytes{label},state="quarantined"}} {4 * GIB}' in lines()
    with Session(plane.engine) as session, session.begin():
        session.get(GPUObservation, evidence["uuid"]).observed_at -= timedelta(minutes=5)
    assert not any("utilization_ratio" in line or "memory_used" in line for line in lines())
    assert f'{prefix}gpu_status{label},status="stale"}} 1' in lines()


def test_listeners_stay_on_loopback_unless_a_private_address_is_allowed():
    for host, private in (("0.0.0.0", True), ("8.8.8.8", True), ("169.254.1.1", True), ("10.0.0.5", False)):
        with pytest.raises(ValueError, match="not approved"):
            TlsServer(None, None, host, 1, private_network=private)


def test_agent_without_gpu_support_confirms_nothing():
    from types import SimpleNamespace
    with pytest.raises(nvidia.GpuProblem, match="gpu_disabled"):
        Agent.gpu_cleared(SimpleNamespace(gpus=None), gpu()["uuid"], None, 0)


@pytest.mark.skipif(not REAL_IMAGE, reason="CPU worker image not configured")
def test_shared_removal_with_a_real_cpu_container(tmp_path):
    """Real Docker for the container's life and removal. The GPU and the process table beside it are SIMULATED."""
    from tensorramp.physical_cpu import _checked, _command
    from tensorramp.worker_runtime import remove_owned_container, reserved_container_arguments
    owner, name = str(uuid4()), gpu()["uuid"]
    host = SimulatedHost.create(tmp_path / "host", device(name))
    staging = WORKSPACE / ".local" / ("gpu-container-" + owner)
    staging.mkdir()
    try:
        container = _checked(_command(*reserved_container_arguments(owner, staging, REAL_IMAGE, 500, 256 * 1024**2)))
        with pytest.raises(RuntimeError, match="isolation"):  # it has no GPU, so it could never start as a GPU container
            from tensorramp.worker_runtime import verify_gpu_isolation
            verify_gpu_isolation(json.loads(_command("container", "inspect", container).stdout)[0], name, staging)
        _checked(_command("start", container))
        host.process(500, f"0::/system.slice/docker-{container}.scope")
        host.change(name, pids=[500])
        host.check_running(name, container)
        with pytest.raises(nvidia.GpuProblem, match="container_present"):
            host.check_cleared(name, container)
        assert remove_owned_container(_command, owner, container) == container
        with pytest.raises(nvidia.GpuProblem, match="container_present"):  # removed, but a process survived
            host.check_cleared(name, container)
        host.end(500)
        host.change(name, pids=[])
        host.check_cleared(name, container)
    finally:
        _command("rm", "--force", "tensorramp-cpu-" + owner)
        shutil.rmtree(staging)


class GpuSite(Site):
    def start_server(self, code=WORKSPACE):
        self.control = self.spawn("server", "remote_server", "--pki", self.pki, "--store", self.store, "--port", self.ports[0],
                                  "--enrollment-port", self.ports[1], "--metrics-port", self.ports[2], "--lease-seconds", 6,
                                  "--interval-seconds", 0.2, "--quarantine-seconds", self.quarantine_seconds, "--enable-physical-gpu", database=True, code=code)
        import urllib.request
        self.wait(lambda: self.alive(self.control) and self._answers(urllib.request), "server start")

    def host(self):
        approved = gpu()
        worker = self.member(IMAGE, devices=[approved], simulated=True)
        worker.uuid = approved["uuid"]
        worker.host = SimulatedHost.create(self.root / ("host-" + worker.agent_id), device(worker.uuid))
        return worker

    def start_agent(self, worker, *, pause=0):
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": os.pathsep.join(str(WORKSPACE / name) for name in ("backend", "ml", "tests"))}
        index = len(self.processes)
        with (self.root / f"{index}-gpu.out").open("x") as out, (self.root / f"{index}-gpu.err").open("x") as err:
            process = subprocess.Popen([sys.executable, str(WORKSPACE / "tests/simulated_gpu_agent.py"), str(worker.host.root),
                "--identity", str(worker.directory), "--server", self.url, "--staging", str(self.root / ("staging-" + worker.agent_id)),
                "--enable-physical-gpu", "--gpu-image-id", IMAGE, "--heartbeat-seconds", "0.2", "--checkpoint-pause-seconds", str(pause)],
                env=env, cwd=self.root, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        process.out, process.err = Path(out.name), Path(err.name)
        self.processes.append(process)
        worker.process = process
        return process

    def wait(self, condition, what, timeout=45):
        try:
            return super().wait(condition, what, timeout)
        except AssertionError as error:
            found = "\n".join(p.read_text()[-1500:] for p in sorted(self.root.glob("workload-*.err"))[:2])
            raise AssertionError(f"{error}\nSimulated workloads:\n{found}") from None

    def containers(self):
        return []  # simulated ones are files below self.root; their processes end with the agent or on removal


@pytest.fixture
def site(client):
    root = WORKSPACE / ".local" / ("gpu-agents-" + uuid4().hex)
    root.mkdir(mode=0o700)
    site = GpuSite(client.app.state.engine, root)
    try:
        yield site
    finally:
        site.close()
        for path in (root, *root.rglob("*")):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o700)
        shutil.rmtree(root)


def adapter(site, job_id):
    with Session(site.engine) as session:
        final = session.get(ManagedCheckpoint, session.get(LatestCheckpoint, job_id).checkpoint_id)
        return final.step, {item["path"]: item["sha256"] for item in final.artifact_manifest}["adapter_model.safetensors"]


def test_simulated_gpu_run_recovers_after_an_agent_crash_and_matches(site, client, workload):
    """Admission, isolation checks, training, crash, proven release, resume under a higher token, result and tracking event."""
    first, second = site.host(), site.host()
    for worker in (first, second):
        site.start_agent(worker, pause=1 if worker is first else 0)
    crashed = site.submit(client, workload, first, resourced=True)
    straight = site.submit(client, workload, second, resourced=True)
    site.wait(lambda: site.checkpoint(crashed, 1), "first checkpoint")
    held = site.running(crashed)
    assert held.device_id == first.uuid
    first.process.send_signal(signal.SIGKILL)
    first.process.wait()
    site.start_agent(first)
    site.wait(lambda: site.job(crashed).state == "succeeded" and site.job(straight).state == "succeeded", "both results", 90)
    rows = site.wait(lambda: (lambda r: r if all(x.state == "released" for x in r) else None)(site.reservations(crashed)), "release")
    assert len(rows) == 2 and rows[1].fencing_token > rows[0].fencing_token and {row.device_id for row in rows} == {first.uuid}
    assert adapter(site, crashed) == adapter(site, straight) and adapter(site, straight)[0] == 4
    with Session(site.engine) as session:
        for row in rows:
            proof = session.get(GPURelease, row.id)
            assert (proof.container_id, proof.fencing_token, proof.device_id) == (row.container_id, row.fencing_token, first.uuid)
            assert proof.device_confirmed_at is not None
        assert rows[1].reserved_at > session.get(GPURelease, rows[0].id).device_confirmed_at
        result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == crashed))
        hardware = result.result_metadata["result"]["hardware"]
        assert hardware["selected_gpu_uuid"] == first.uuid and result.result_metadata["result"]["starting_step"] >= 1
        assert session.scalar(select(TrackingOutbox).where(TrackingOutbox.result_id == result.id)) is not None
        assert session.get(GPUObservation, first.uuid).source == "simulated"
    from cuda_validation import job_evidence
    evidence = job_evidence(URL, crashed)
    assert evidence["passed"] and evidence["hardware_evidence"] is False and evidence["observation_sources"] == ["simulated"]
    assert [r["lifecycle"] for r in evidence["reservations"]] == ["released"] * 2 and evidence["result"]["tracking_queued"]
    from importlib import util
    tools = {}
    for name in ("control", "probe"):  # the measurement tools of the AWS experiment, on this simulated run
        spec = util.spec_from_file_location("aws_" + name, WORKSPACE / f"deploy/aws/{name}.py")
        tools[name] = util.module_from_spec(spec)
        spec.loader.exec_module(tools[name])
    control, probe = tools["control"], tools["probe"]
    control.database = lambda: site.engine
    times = control.timeline(crashed)
    assert len(times["attempts"]) == 2 and all(value is not None and value >= 0 for item in times["attempts"] for value in item.values())
    assert times["submission_to_result"] > times["attempts"][1]["reserved_to_ready"] > times["attempts"][1]["dispatch_to_acknowledged"]
    same = control.compare(straight, crashed)
    assert same["same_manifest"] and same["same_data_order"] and same["final_steps"] == [4, 4] and same["largest_loss_difference"] == 0
    assert not same["same_hardware"] and same["resumed_from_step"] >= 1 and len(same["attempts"]) == 2
    assert all(same["adapter_identical_by_step"].values()) and sorted(same["adapter_identical_by_step"]) == [1, 2, 3, 4]
    assert {row["id"]: row["state"] for row in control.state()["jobs"]}[crashed] == "succeeded"
    from tensorramp.worker_client import Identity
    old, identity = json.loads(json.dumps(control.authority(crashed), default=str)), Identity(first.directory)
    answer = probe.stale(identity, site.url, old)
    assert answer["passed"] and set(answer["answers"]) == {"renew", "checkpoint", "result"} and old["fencing_token"] == rows[0].fencing_token
    assert probe.network(identity, site.url, 3)["authenticated_request_open_connection"]["samples"] == 12
    metrics = site.metrics()
    assert 'readiness_seconds_count{resource="gpu"} 3' in metrics and 'initialization_seconds_count{resource="gpu"} 3' in metrics
    assert 'restore_seconds_count{resource="gpu"} 1' in metrics and 'gpu_admissions_total{outcome="admitted"} 3' in metrics


def test_simulated_foreign_process_blocks_release_and_is_left_alone(site, client, workload):
    worker = site.host()
    site.start_agent(worker)
    job = site.submit(client, workload, worker, resourced=True)
    site.wait(lambda: site.running(job), "running", 25)
    bystander = subprocess.Popen(["/bin/sleep", "600"])
    try:
        worker.host.process(bystander.pid, "0::/user.slice/session-9.scope")
        worker.host.change(worker.uuid, pids=[bystander.pid])
        site.wait(lambda: site.job(job).state == "succeeded", "result", 60)
        row = site.wait(lambda: next((r for r in site.reservations(job) if r.runtime_state == "quarantined"), None), "quarantine", 30)
        follower = site.submit(client, workload, worker, resourced=True, max_attempts=1)
        assert row.state == "claimed" and bystander.poll() is None and site.job(follower).state == "queued"
        worker.host.change(worker.uuid, pids=[])
        site.wait(lambda: site.reservations(job)[0].state == "released", "release")
        site.wait(lambda: site.job(follower).state == "succeeded", "next job", 60)
        assert bystander.poll() is None
        site.wait(lambda: site.reservations(follower)[0].state == "released", "last release")
    finally:
        bystander.kill()
        bystander.wait()

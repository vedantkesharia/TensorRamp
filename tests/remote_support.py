"""Real mutual-TLS control plane for tests: test-only authority, real sockets, dedicated test database."""
import json
import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from tensorramp import gpu_pools, pki, remote_dispatch, resources, worker_identity
from tensorramp.local_supervision import enroll as supervise
from tensorramp.models import Dispatch, GPUObservation, Job, LocalCPUPool, ResourceReservation
from tensorramp.physical_cpu import finish_termination
from tensorramp.remote_admin import write_invitation
from tensorramp.remote_server import TlsServer, create_enrollment_app, create_remote_app
from tensorramp.resource_contracts import HardwareInventory
from tensorramp.snapshot_lifecycle import register_store
from tensorramp.worker_client import Client, Identity, enroll

URL = os.environ.get("TENSORRAMP_TEST_DATABASE_URL")
MIB = 1024**2
CPU, RAM = 1000, 1024 * MIB
IMAGE = "sha256:" + "a" * 64


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def serve(app, context):
    """Run one TLS listener of this process on a free loopback port."""
    server = TlsServer(app, context, "127.0.0.1", free_port())
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "TLS server did not start"
        time.sleep(0.02)

    def stop():
        server.should_exit = True
        thread.join(timeout=15)
        assert not thread.is_alive()
    return SimpleNamespace(port=server.config.port, url=f"https://127.0.0.1:{server.config.port}", stop=stop)


class Plane:
    def __init__(self, engine, root, *, lease_seconds=30, certificate_seconds=3600, listen=True):
        self.engine, self.root = engine, root
        self.pki, self.store = root / "pki", root / "store"
        self.store.mkdir()
        register_store(engine, self.store)
        self.authority = pki.Authority.create(self.pki)
        pki.write_private(self.pki / "server.pem", self.authority.issue_server(["127.0.0.1", "localhost"], 1))
        self.lifetimes = dict(certificate_seconds=certificate_seconds, credential_seconds=3600)
        self.lease_seconds, self.workers, self.jobs, self.listeners = lease_seconds, [], [], []
        if listen:
            self.start()

    def start(self):
        self.app = create_remote_app(URL, self.store, self.authority, lease_seconds=self.lease_seconds, **self.lifetimes)
        self.server = serve(self.app,
                            pki.server_context(self.pki / "ca.pem", self.pki / "server.pem"))
        self.enrollment = serve(create_enrollment_app(URL, self.authority, **self.lifetimes),
                                pki.server_context(None, self.pki / "server.pem", client_certificates=False))
        self.listeners += [self.server, self.enrollment]

    def invite(self, ttl_seconds=600):
        with Session(self.engine) as session, session.begin():
            agent_id, token = worker_identity.invite(session, ttl_seconds)
        self.workers.append(SimpleNamespace(agent_id=agent_id, worker_id=None))
        directory = self.root / ("invitation-" + agent_id)
        write_invitation(directory, self.pki / "ca.pem", token)
        return agent_id, token, directory

    def join(self, *, image=IMAGE, pool=True, url=None, preemption=False, gpus=()):
        """Enroll over TLS exactly as a worker does. With pool, also approve capacity and report as healthy."""
        agent_id, _, invitation = self.invite()
        worker = self.workers[-1]
        worker.directory = self.root / ("identity-" + agent_id)
        enroll(worker.directory, invitation, url or self.enrollment.url)
        worker.identity = Identity(worker.directory)
        worker.generation = 0
        if pool:
            worker.worker_id, worker.group_id = remote_dispatch.enroll_pool(
                self.engine, agent_id, cpu_millicores=CPU, ram_bytes=RAM, image_id=image, store=self.store,
                preemption_capable=preemption, ordering="priority" if preemption else "fifo",
                devices=gpus, simulated=True)
            worker.gpus = gpus
        if hasattr(self, "server"):
            worker.client = Client(worker.identity, self.server.url)
            worker.client.confirm()
            if pool:
                self.report(worker)
        return worker

    def observe(self, worker, *, source="simulated", generation="d" * 64, problem=None, devices=None, **changes):
        """A SIMULATED GPU report in the form the agent sends."""
        worker.host = generation
        worker.client.call("PUT", "/worker/gpus", {
            "source": source, "runtime_generation": generation, "driver_version": "570.86.15", "cuda_version": "12.8",
            "problem": problem, "devices": devices if devices is not None else [
                {**gpu, "used_bytes": 3 * MIB, "free_bytes": gpu["total_bytes"] - 3 * MIB, "utilization_percent": 0,
                 "process_count": 0, "status": "ready", "reason": None, **changes} for gpu in worker.gpus]})

    def report(self, worker, **changes):
        worker.generation += 1
        worker.client.call("POST", "/worker/heartbeat")
        if worker.gpus:
            self.observe(worker)
            changes = {"architecture": "x86_64", **changes}
        worker.client.call("PUT", "/worker/inventory", HardwareInventory.model_validate({
            "worker_id": worker.agent_id, "execution_environment": remote_dispatch.ENVIRONMENT, "architecture": "arm64",
            "classification": "physical", "health": "healthy", "cpu_millicores": 8000, "ram_bytes": 8 * RAM,
            "generation": worker.generation, "devices": [], **changes}).model_dump(mode="json"))

    def submit(self, client, manifest, worker, *, resourced=False, max_attempts=3, priority=0, retry_seconds=0):
        response = client.post("/jobs", json=manifest)
        assert response.status_code == 201, response.text
        job_id = response.json()["id"]
        with Session(self.engine) as session, session.begin():
            session.get(Job, job_id).max_attempts = max_attempts
            supervise(session, job_id, worker.group_id, retry_base_seconds=retry_seconds, base_priority=priority,
                      cpu_request=None if resourced else {"cpu_millicores": CPU, "ram_bytes": RAM})
        self.jobs.append(job_id)
        return job_id

    def step(self, **options):
        """As the loop of the worker server: new work only for agents that this server knows as current."""
        if hasattr(self, "app"):
            options.setdefault("agents", [name for name, current in self.app.state.agents.items() if current])
        return remote_dispatch.control_step(self.engine, startup_seconds=30, only=[w.worker_id for w in self.workers], **options)

    def acknowledge(self, worker):
        """Take the one waiting dispatch. Returns its path and the full authority of the new attempt."""
        item, = [i for i in worker.client.call("GET", "/worker/dispatches")["dispatches"] if i["state"] == "pending"]
        base = f"/worker/dispatches/{item['dispatch_id']}/"
        claimed = worker.client.post(base + "claim", {"owner_id": str(uuid4())})
        body = {name: claimed[name] for name in ("owner_id", "epoch", "reservation_id", "launch_id")}
        granted = worker.client.post(base + "acknowledge", body)
        return base, {**body, "attempt_id": granted["attempt_id"], "fencing_token": granted["fencing_token"]}

    def begin(self, worker, *, step=0):
        """Acknowledge and record a container as running. The ID is invented: no container exists in these tests."""
        base, authority = self.acknowledge(worker)
        container = uuid4().hex * 2
        gpu = {"gpu": {"uuid": worker.gpus[0]["uuid"], "runtime_generation": worker.host}} if worker.gpus else {}
        worker.client.post(base + "container", {**authority, "container_id": container, **gpu})
        worker.client.post(base + "ready", {**authority, "restore_step": step, "restore_seconds": 0.0, **gpu})
        return base, authority, container

    def reservation(self, authority):
        with Session(self.engine) as session:
            return session.get(ResourceReservation, authority["reservation_id"])

    def job(self, job_id):
        with Session(self.engine) as session:
            return session.get(Job, job_id)

    def close(self):
        for worker in self.workers:
            if hasattr(worker, "client"):
                worker.client.close()  # an idle connection would delay the shutdown
        for listener in self.listeners:
            listener.stop()
        with Session(self.engine) as session, session.begin():
            for worker in self.workers:
                worker_identity.revoke(session, worker.agent_id)
        # Rows without a real container: end them so that no active reservation or lease is left in the test database.
        for job_id in self.jobs:
            with Session(self.engine) as session, session.begin():
                job = session.get(Job, job_id, with_for_update=True)
                row = resources.active_for_job(session, job_id)
                if row is not None and row.state == "reserved":
                    resources.cancel_pending(session, job_id, row.launch_id)
                elif row is not None:
                    if job.state == "running":
                        resources.cancel_running(session, job_id, row.launch_id, row.fencing_token)
                    if row.device_id is not None:  # nothing ever ran on these invented devices
                        generation = session.get(GPUObservation, row.device_id).runtime_generation
                        gpu_pools.record_release(session, session.get(LocalCPUPool, row.worker_id).agent_id, row, row.container_id,
                                                 {"uuid": row.device_id, "runtime_generation": generation, "clear": True})
                    finish_termination(session, job, row, row.fencing_token)
                if job.state == "queued":
                    job.state = "cancelled"


def lapse(engine, job_id):
    """End a lease without waiting for it."""
    from sqlalchemy import func, text
    with Session(engine) as session, session.begin():
        session.get(Job, job_id, with_for_update=True).lease_expires_at = session.scalar(
            select(func.clock_timestamp() - text("interval '1 second'")))


def dispatch_of(engine, job_id):
    with Session(engine) as session:
        return session.scalars(select(Dispatch).where(Dispatch.job_id == job_id).order_by(Dispatch.created_at.desc())).first()


def events_of(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.startswith("{")]

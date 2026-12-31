"""Remote execution with real separate processes: one control plane, two agents, real containers, real TLS.

Everything runs on one machine and shares one Docker daemon. This verifies the protocol and the failure handling; it is
not a multi-host test, and no GPU is involved.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from remote_support import URL, Plane, events_of, free_port
from tensorramp import pki, remote_dispatch, resources
from tensorramp.models import (Dispatch, ExecutionAttempt, Job, LatestCheckpoint, ManagedCheckpoint, ManagedResult,
                               PreemptionRequest, ResourceReservation, SchedulingEvent, TrackingOutbox, WorkerAgent)
from test_managed_llm_dispatch import _resource_manifest, _uninterrupted_reference
from test_postgres_integration import _linux_worker_manifest, client

LLM_IMAGE = os.getenv("TENSORRAMP_TEST_LLM_WORKER_IMAGE_ID")
CPU_IMAGE = os.getenv("TENSORRAMP_TEST_PREEMPTION_IMAGE_ID")
pytestmark = [pytest.mark.skipif(not URL, reason="dedicated PostgreSQL test URL not configured"),
              pytest.mark.skipif(not (LLM_IMAGE and CPU_IMAGE), reason="CPU worker images not configured")]
WORKSPACE = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)


class Site(Plane):
    """A Plane whose server and agents are separate operating-system processes."""

    def __init__(self, engine, root, *, lease_seconds=6, quarantine_seconds=60, code=WORKSPACE, **options):
        super().__init__(engine, root, lease_seconds=lease_seconds, listen=False)
        self.quarantine_seconds = quarantine_seconds
        self.processes, self.ports = [], (free_port(), free_port(), free_port())
        self.url = f"https://127.0.0.1:{self.ports[0]}"
        self.start_server(code)

    def spawn(self, name, module, *arguments, database=False, code=WORKSPACE):
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": os.pathsep.join((str(code / "backend"), str(code / "ml")))}
        if database:
            env["TENSORRAMP_DATABASE_URL"] = URL
        index = len(self.processes)
        with (self.root / f"{index}-{name}.out").open("x") as out, (self.root / f"{index}-{name}.err").open("x") as err:
            process = subprocess.Popen([sys.executable, "-m", "tensorramp." + module, *map(str, arguments)], env=env,
                                       cwd=self.root, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        process.out, process.err = Path(out.name), Path(err.name)
        self.processes.append(process)
        return process

    def start_server(self, code=WORKSPACE):
        self.control = self.spawn("server", "remote_server", "--pki", self.pki, "--store", self.store, "--port", self.ports[0],
                                  "--enrollment-port", self.ports[1], "--metrics-port", self.ports[2],
                                  "--lease-seconds", self.lease_seconds, "--interval-seconds", 0.2,
                                  "--quarantine-seconds", self.quarantine_seconds, database=True, code=code)
        import urllib.request
        self.wait(lambda: self.alive(self.control) and self._answers(urllib.request), "server start")

    def _answers(self, request):
        import socket
        try:
            for port in self.ports[:2]:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return request.urlopen(f"http://127.0.0.1:{self.ports[2]}/metrics", timeout=2).read().decode()
        except OSError:
            return False

    def metrics(self):
        import urllib.request
        return self._answers(urllib.request)

    def alive(self, process):
        assert process.poll() is None, process.err.read_text()[-3000:]
        return True

    def member(self, image, **options):
        """Enroll through the agent's own command, as an operator would on the worker machine."""
        agent_id, _, invitation = self.invite()
        worker = self.workers[-1]
        worker.directory, worker.image = self.root / ("identity-" + agent_id), image
        process = self.spawn("enroll", "worker_agent", "enroll", "--identity", worker.directory, "--invitation", invitation,
                             "--server", f"https://localhost:{self.ports[1]}")
        assert process.wait(timeout=20) == 0, process.err.read_text()
        worker.worker_id, worker.group_id = remote_dispatch.enroll_pool(
            self.engine, agent_id, cpu_millicores=1000, ram_bytes=1024**3, image_id=image, store=self.store, **options)
        return worker

    def start_agent(self, worker, *, pause=0, code=WORKSPACE):
        worker.process = self.spawn("agent", "worker_agent", "run", "--identity", worker.directory, "--server", self.url,
                                    "--staging", self.root / ("staging-" + worker.agent_id), "--image-id", worker.image,
                                    "--heartbeat-seconds", 0.2, "--checkpoint-pause-seconds", pause, code=code)
        return worker.process

    def wait(self, condition, what, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.05)
        logs = "\n".join(p.err.name + "\n" + p.err.read_text()[-2500:] for p in self.processes)
        raise AssertionError(f"Timed out: {what}\n{logs}")

    def attempts(self, job_id):
        with Session(self.engine) as session:
            return list(session.scalars(select(ExecutionAttempt).where(ExecutionAttempt.job_id == job_id)
                                        .order_by(ExecutionAttempt.fencing_token)))

    def reservations(self, job_id):
        with Session(self.engine) as session:
            return list(session.scalars(select(ResourceReservation).where(ResourceReservation.job_id == job_id)
                                        .order_by(ResourceReservation.reserved_at)))

    def story(self, job_id):
        """Why each attempt ended, and what the processes wrote: their files are gone after the test."""
        ends = [(a.fencing_token, a.state, a.failure_reason) for a in self.attempts(job_id)]
        return f"{ends}\n" + "\n".join(p.err.name + "\n" + p.err.read_text()[-4000:] for p in self.processes)

    def running(self, job_id):
        rows = [r for r in self.reservations(job_id) if r.runtime_state == "running"]
        return rows[0] if rows else None

    def checkpoint(self, job_id, step):
        with Session(self.engine) as session:
            return session.scalar(select(ManagedCheckpoint).where(ManagedCheckpoint.job_id == job_id,
                                                                  ManagedCheckpoint.step >= step))

    def containers(self):
        found = [line for w in self.workers for line in docker(
            "ps", "-aq", "--no-trunc", "--filter", "label=org.tensorramp.agent=" + w.agent_id).stdout.split()]
        return found

    def close(self):
        for process in reversed(self.processes):
            if process.poll() is None:
                process.send_signal(signal.SIGCONT)
                process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        leftover = self.containers()
        for container in leftover:
            docker("rm", "--force", container)
        super().close()


@pytest.fixture
def site(client):
    created = []

    def build(**options):
        # Not pytest's temporary directory: container bind mounts need a path that is new for every run.
        root = WORKSPACE / ".local" / ("remote-agents-" + uuid4().hex)
        root.mkdir(mode=0o700)
        created.append(root)
        created.append(Site(client.app.state.engine, root, **options))
        return created[-1]
    yield build
    for item in reversed(created):
        if isinstance(item, Site):
            item.close()
        else:
            shutil.rmtree(item)


def test_managed_lora_recovers_from_one_agent_on_another_and_matches_the_reference(site, client):
    from safetensors.torch import load_file
    import torch
    from tensorramp_ml.compare import assert_equal
    site = site()
    reference_root = site.root / "reference"
    reference_root.mkdir()
    manifest = _resource_manifest(LLM_IMAGE)
    first, second = site.member(LLM_IMAGE), site.member(LLM_IMAGE)
    agents = [site.start_agent(first, pause=1.9), site.start_agent(second)]
    assert len({site.control.pid, *(a.pid for a in agents)}) == 3
    assert _uninterrupted_reference(LLM_IMAGE, reference_root, manifest)["final_step"] == 3

    # With a retry delay the operator can move the job before the first worker gets it again.
    job = site.submit(client, manifest, first, resourced=True, retry_seconds=20)
    # Controlled failure: the container is killed after its checkpoint at step 2 was accepted.
    interrupted = site.wait(lambda: site.checkpoint(job, 2), "first checkpoint")
    victim = site.running(job)
    assert docker("kill", victim.container_id).returncode == 0
    site.wait(lambda: site.reservations(job)[0].state == "released", "confirmed removal")
    with Session(site.engine) as session, session.begin():
        remote_dispatch.reassign(session, job, second.group_id)
    site.wait(lambda: site.job(job).state == "succeeded", "recovery on the second agent", 90)
    site.wait(lambda: all(r.state == "released" for r in site.reservations(job)), "final reclamation")

    attempts, reservations = site.attempts(job), site.reservations(job)
    assert [(a.state, a.fencing_token) for a in attempts] == [("failed", 1), ("succeeded", 2)], site.story(job)
    assert [a.worker_id for a in attempts] == [first.worker_id, second.worker_id]
    assert [r.runtime_state for r in reservations] == ["terminated", "terminated"]
    with Session(site.engine) as session:
        final = session.get(ManagedCheckpoint, session.get(LatestCheckpoint, job).checkpoint_id)
        result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == job))
        dispatches = session.scalars(select(Dispatch).where(Dispatch.job_id == job).order_by(Dispatch.created_at)).all()
        outbox = session.scalar(select(TrackingOutbox).where(TrackingOutbox.result_id == result.id))
    assert [d.agent_id for d in dispatches] == [first.agent_id, second.agent_id]
    assert (interrupted.step, interrupted.fencing_token) == (2, 1)
    assert (final.step, final.fencing_token, final.parent_id) == (3, 2, interrupted.id)
    assert result.fencing_token == 2 and outbox.payload["execution_mode"] == "managed"
    evidence = result.result_metadata["result"]
    assert (evidence["starting_step"], evidence["final_step"]) == (2, 3)

    # The recovered run equals the uninterrupted one: adapter, optimizer, scheduler, random state and data position.
    expected = reference_root / "reference/checkpoints/step-000003"
    actual = Path(unquote(urlsplit(final.uri).path))
    assert_equal(load_file(actual / "adapter_model.safetensors"), load_file(expected / "adapter_model.safetensors"))
    states = [torch.load(path / "state.pt", map_location="cpu", weights_only=True) for path in (actual, expected)]
    for key in ("optimizer", "scheduler", "scaler", "rng", "cursor", "step"):
        assert_equal(states[0][key], states[1][key])

    assert site.containers() == [] and list((site.store / ".worker-staging").iterdir()) == []
    metrics = site.metrics()
    assert 'terminations_total{outcome="confirmed"} 2' in metrics and 'transfer_bytes_total{direction="download"}' in metrics
    private = []
    for worker in (first, second):
        private += [pki.read_private(worker.directory / "credential").decode().split(".")[1], worker.agent_id]
        assert list((site.root / ("staging-" + worker.agent_id)).iterdir()) == []  # nothing of the workload is kept
    logs = "".join(p.err.read_text() + p.out.read_text() for p in site.processes[:1] + agents)
    assert "PRIVATE KEY" not in logs and private[0] not in logs and private[2] not in logs and URL not in logs


def test_a_container_lost_after_its_last_step_does_not_end_the_job(site, client):
    """The gap between last checkpoint and result: the training program cannot start at its last step, so none may be saved alone."""
    site = site()
    worker = site.member(LLM_IMAGE)
    site.start_agent(worker, pause=1.9)
    job = site.submit(client, _resource_manifest(LLM_IMAGE), worker, resourced=True)
    staging = site.root / ("staging-" + worker.agent_id)
    # The agent pauses after each saved step, so the container is still there when the last step is on disk.
    site.wait(lambda: site.running(job) and list(staging.rglob("checkpoints/step-000003")), "last step on disk")
    assert docker("kill", site.running(job).container_id).returncode == 0
    site.wait(lambda: site.job(job).state in ("succeeded", "failed"), "end of the job", 90)
    assert site.job(job).state == "succeeded"
    assert [(a.state, a.fencing_token) for a in site.attempts(job)] == [("failed", 1), ("succeeded", 2)]
    with Session(site.engine) as session:
        steps = session.execute(select(ManagedCheckpoint.step, ManagedCheckpoint.fencing_token).where(
            ManagedCheckpoint.job_id == job).order_by(ManagedCheckpoint.step)).all()
        result = session.scalar(select(ManagedResult).where(ManagedResult.job_id == job))
        assert session.get(LatestCheckpoint, job).checkpoint_id == result.checkpoint_id
    assert [tuple(row) for row in steps] == [(2, 1), (3, 2)] and result.fencing_token == 2
    site.wait(lambda: all(r.state == "released" for r in site.reservations(job)), "final reclamation")


@pytest.fixture(scope="module")
def reviewed(tmp_path_factory):
    """The code that Codex reviewed, from before the last checkpoint was held back."""
    folder, commit = tmp_path_factory.mktemp("reviewed"), "16d9b42803ec58575dc455f15bdc8263b0b18eae"
    packed = subprocess.run(["git", "-C", str(WORKSPACE), "archive", commit, "backend", "ml"], capture_output=True)
    if packed.returncode:
        pytest.skip("The history of this repository is not here")
    subprocess.run(["tar", "-x", "-C", str(folder)], input=packed.stdout, check=True)
    return folder


def _steps(site, job):
    with Session(site.engine) as session:
        return [tuple(row) for row in session.execute(select(ManagedCheckpoint.step, ManagedCheckpoint.fencing_token).where(
            ManagedCheckpoint.job_id == job).order_by(ManagedCheckpoint.step))]


def test_updating_the_control_plane_under_an_old_agent_strands_no_job(site, client, reviewed):
    """Real old server and agent; the server is replaced while the job runs. The old agent then sends its last checkpoint alone."""
    site = site(code=reviewed)
    worker = site.member(LLM_IMAGE)
    old = site.start_agent(worker, pause=1.9, code=reviewed)
    job = site.submit(client, _resource_manifest(LLM_IMAGE), worker, resourced=True)
    site.wait(lambda: site.checkpoint(job, 2), "checkpoint of the old pair")
    site.control.terminate()
    site.control.wait(timeout=20)
    site.start_server()
    site.wait(lambda: site.attempts(job)[0].state != "running", "end of the old attempt", 60)
    assert site.job(job).state == "queued" and _steps(site, job) == [(2, 1)], site.story(job)
    # The old agent stays connected. It costs the job no further try.
    site.wait(lambda: all(r.state == "released" for r in site.reservations(job)), "reclamation by the old agent")
    time.sleep(5)
    assert site.alive(old) and len(site.reservations(job)) == len(site.attempts(job)) == 1, site.story(job)
    old.terminate()
    old.wait(timeout=20)
    site.start_agent(worker)
    site.wait(lambda: site.job(job).state in ("succeeded", "failed"), "end of the job", 90)
    assert site.job(job).state == "succeeded" and _steps(site, job) == [(2, 1), (3, 2)], site.story(job)
    site.wait(lambda: all(r.state == "released" for r in site.reservations(job)), "final reclamation")


def test_updating_the_agent_first_costs_no_attempt(site, client, reviewed):
    site = site(code=reviewed)
    worker = site.member(LLM_IMAGE)
    agent = site.start_agent(worker)
    job = site.submit(client, _resource_manifest(LLM_IMAGE), worker, resourced=True)
    time.sleep(5)
    assert site.alive(agent) and site.attempts(job) == [] and site.job(job).state == "queued", site.story(job)
    site.control.terminate()
    site.control.wait(timeout=20)
    site.start_server()
    site.wait(lambda: site.job(job).state in ("succeeded", "failed"), "end of the job", 90)
    assert site.job(job).state == "succeeded" and [a.state for a in site.attempts(job)] == ["succeeded"], site.story(job)
    site.wait(lambda: all(r.state == "released" for r in site.reservations(job)), "final reclamation")


def test_agent_crash_restart_and_control_plane_restart(site, client):
    site = site(lease_seconds=15)  # longer than a server start, also on a busy machine
    worker = site.member(CPU_IMAGE)
    agent = site.start_agent(worker, pause=1.5)
    manifest = _linux_worker_manifest(CPU_IMAGE, steps=12, checkpoint_every=4).model_dump(mode="json")
    job = site.submit(client, manifest, worker, max_attempts=4)
    # 1. The agent dies without any chance to clean up. Its successor finds and removes the old container.
    site.wait(lambda: site.checkpoint(job, 4), "first checkpoint")
    old = site.running(job).container_id
    agent.kill()
    agent.wait()
    agent = site.start_agent(worker, pause=1.5)
    site.wait(lambda: site.reservations(job)[0].state == "released", "reclamation by the restarted agent")
    assert docker("container", "inspect", old).returncode != 0
    assert site.attempts(job)[0].failure_reason in ("agent_restarted", "lease_expired")
    # 2. The control plane restarts during the second attempt, for less than a lease. The attempt continues.
    site.wait(lambda: len(site.attempts(job)) == 2 and site.running(job), "second attempt")
    site.control.kill()
    site.control.wait()
    site.start_server()
    site.wait(lambda: site.job(job).state == "succeeded", "completion after the restart", 60)
    site.wait(lambda: all(r.state == "released" for r in site.reservations(job)), "final reclamation")
    attempts = site.attempts(job)
    assert [(a.fencing_token, a.state) for a in attempts] == [(1, attempts[0].state), (2, "succeeded")]
    # What the killed agent left on its disk is gone too, or every crash would keep the files of a job for ever.
    site.wait(lambda: not [path for folder in site.root.rglob("staging*") if folder.is_dir() for path in folder.iterdir()], "an empty staging folder", 15)
    with Session(site.engine) as session:
        steps = session.scalars(select(ManagedCheckpoint).where(ManagedCheckpoint.job_id == job).order_by(ManagedCheckpoint.step)).all()
        assert [c.step for c in steps] == [4, 8, 12] and [c.fencing_token for c in steps][-1] == 2
    # 3. A normal stop during work ends the attempt, removes the container and reports both.
    another = site.submit(client, manifest, worker)
    site.wait(lambda: site.running(another), "third job")
    agent.terminate()
    assert agent.wait(timeout=20) == 0
    assert site.attempts(another)[0].failure_reason == "agent_stopping"
    assert site.reservations(another)[0].state == "released" and site.containers() == []


def test_frozen_agent_loses_authority_and_its_capacity_is_quarantined(site, client):
    site = site(lease_seconds=4, quarantine_seconds=2)
    worker = site.member(CPU_IMAGE)
    agent = site.start_agent(worker, pause=1.2)
    manifest = _linux_worker_manifest(CPU_IMAGE, steps=40, checkpoint_every=4).model_dump(mode="json")
    job, waiting = site.submit(client, manifest, worker), site.submit(client, manifest, worker)
    row = site.wait(lambda: site.running(job) or site.running(waiting), "running workload")
    running, other = (job, waiting) if row.job_id == job else (waiting, job)
    site.wait(lambda: site.checkpoint(running, 4), "checkpoint")
    # The process is alive but silent, exactly like a machine behind a broken network. Its container still runs.
    agent.send_signal(signal.SIGSTOP)
    site.wait(lambda: site.reservations(running)[0].runtime_state == "quarantined", "quarantine", 30)
    state = json.loads(docker("container", "inspect", row.container_id).stdout)[0]["State"]
    assert state["Status"] == "running"  # authority has ended, execution has not
    assert site.attempts(running)[0].state == "expired" and site.reservations(other) == []
    time.sleep(1.5)
    assert site.reservations(running)[0].state == "claimed" and site.reservations(other) == []  # nothing is reused
    # The old worker comes back with an old token: refused, it stops its own container and proves it.
    agent.send_signal(signal.SIGCONT)
    site.wait(lambda: site.reservations(running)[0].state == "released", "confirmed release", 30)
    assert docker("container", "inspect", row.container_id).returncode != 0
    site.wait(lambda: site.running(running) or site.running(other), "next launch after the release")
    # Revocation while a workload runs: no new authority, but the agent still stops its container by itself.
    from tensorramp import worker_identity
    current = (site.running(running) or site.running(other)).container_id
    with Session(site.engine) as session, session.begin():
        worker_identity.revoke(session, worker.agent_id)
    site.wait(lambda: docker("container", "inspect", current).returncode != 0, "self-stop after revocation", 30)
    active = [r for j in (job, waiting) for r in site.reservations(j) if r.state == "claimed"]
    # It cannot prove the removal any more, so the capacity stays occupied for an operator to resolve.
    assert [r.container_id for r in active] == [current]


def test_cooperative_preemption_across_the_encrypted_transport(site, client):
    site = site()
    worker = site.member(CPU_IMAGE, preemption_capable=True, ordering="priority")
    site.start_agent(worker, pause=1.5)
    long = _linux_worker_manifest(CPU_IMAGE, steps=400, checkpoint_every=4).model_dump(mode="json")
    short = _linux_worker_manifest(CPU_IMAGE, steps=4, checkpoint_every=4).model_dump(mode="json")
    victim = site.submit(client, long, worker, priority=0)
    site.wait(lambda: site.checkpoint(victim, 4), "victim checkpoint")
    urgent = site.submit(client, short, worker, priority=80)
    site.wait(lambda: site.job(urgent).state == "succeeded", "urgent job", 60)
    attempt = site.attempts(victim)[0]
    assert attempt.state == "preempted" and site.job(victim).execution_failures == 0
    with Session(site.engine) as session:
        request = session.scalar(select(PreemptionRequest).where(PreemptionRequest.victim_job_id == victim))
        assert request.state == "completed" and request.termination_confirmed_at is not None
    site.wait(lambda: site.running(victim), "victim resumes")
    with Session(site.engine) as session:
        ready = session.scalars(select(SchedulingEvent).where(SchedulingEvent.job_id == victim,
                                                              SchedulingEvent.kind == "worker_ready").order_by(SchedulingEvent.id)).all()
        assert ready[-1].details["restore_step"] >= 4 and ready[-1].details["fencing_token"] == 2
        assert resources.cancel_running(session, victim, site.running(victim).launch_id, 2)
        session.commit()
    site.wait(lambda: all(r.state == "released" for r in site.reservations(victim)), "cancelled workload is removed")
    assert site.containers() == [] and list((site.store / ".worker-staging").iterdir()) == []

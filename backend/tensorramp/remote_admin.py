"""Operator commands for remote workers. Needs the database and, for certificates, the private CA directory."""
import argparse
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from . import pki, remote_dispatch, worker_identity
from .config import Settings
from .models import LocalCPUPool, WorkerAgent, WorkerCertificate, WorkerIdentity
from .snapshot_lifecycle import register_store


def write_invitation(directory, ca_file, token):
    """Everything a new worker needs, in one private directory to be moved over a trusted channel."""
    directory = pki.private_directory(directory, create=True)
    if any(directory.iterdir()):
        raise ValueError("The invitation directory must be empty")
    pki.write_private(directory / "ca.pem", Path(ca_file).read_bytes())
    pki.write_private(directory / "invitation", token)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("init-ca", "create the private authority"), ("server-certificate", "issue server.pem"),
                       ("invite", "create a worker and its one-time invitation"),
                       ("invite-again", "revoke everything a worker has and invite it again"),
                       ("revoke", "end a worker's identity now"), ("list", "show identities without secrets"),
                       ("register-store", "name the checkpoint store of a new deployment; safe to repeat"),
                       ("add-pool", "approve capacity for a worker"), ("reassign", "move a waiting job to another group")):
        command = commands.add_parser(name, help=text)
        if name in ("init-ca", "server-certificate", "invite", "invite-again"):
            command.add_argument("--pki", type=Path, required=True)
        if name == "server-certificate":
            command.add_argument("--name", action="append", required=True, help="host name or address; repeatable")
            command.add_argument("--days", type=int, default=30)
        if name.startswith("invite"):
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--ttl-seconds", type=int, default=900)
        if name in ("invite-again", "revoke", "add-pool"):
            command.add_argument("--agent-id", required=True)
        if name == "register-store":
            command.add_argument("--store", type=Path, required=True)
        if name == "add-pool":
            command.add_argument("--cpu-millicores", type=int, required=True)
            command.add_argument("--ram-bytes", type=int, required=True)
            command.add_argument("--image-id", required=True)
            command.add_argument("--store", type=Path, required=True)
            command.add_argument("--gpus", type=Path, help="approve physical GPUs: the 'devices' list printed by `worker_agent gpus`, "
                                 "after removing every device that must not be used")
            command.add_argument("--priority", action="store_true",
                                 help="order by priority and allow cooperative preemption; the image must support it")
        if name == "reassign":
            command.add_argument("--job-id", required=True)
            command.add_argument("--group-id", required=True)
    options = parser.parse_args(argv)
    os.umask(0o077)
    if options.command == "init-ca":
        pki.Authority.create(options.pki)
        return
    if options.command == "server-certificate":
        pki.write_private(options.pki / "server.pem", pki.Authority.load(options.pki).issue_server(options.name, options.days))
        return
    engine = create_engine(Settings.from_env().database_url)
    try:
        if options.command == "register-store":
            register_store(engine, options.store.resolve())
            return
        if options.command == "add-pool":
            worker_id, group_id = remote_dispatch.enroll_pool(
                engine, options.agent_id, cpu_millicores=options.cpu_millicores, ram_bytes=options.ram_bytes,
                image_id=options.image_id, store=options.store.resolve(),
                preemption_capable=options.priority, ordering="priority" if options.priority else "fifo",
                devices=json.loads(options.gpus.read_text())["devices"] if options.gpus else ())
            print(f"worker {worker_id}\ngroup {group_id}")
            return
        with Session(engine) as session, session.begin():
            if options.command.startswith("invite"):
                if options.command == "invite":
                    agent_id, token = worker_identity.invite(session, options.ttl_seconds)
                else:
                    agent_id, token = options.agent_id, worker_identity.invite_again(session, options.agent_id, options.ttl_seconds)
                write_invitation(options.output, options.pki / "ca.pem", token)
                print(f"agent {agent_id}")
            elif options.command == "revoke":
                worker_identity.revoke(session, options.agent_id)
            elif options.command == "reassign":
                remote_dispatch.reassign(session, options.job_id, options.group_id)
            else:
                valid = select(func.count()).where(
                    WorkerCertificate.agent_id == WorkerIdentity.agent_id, WorkerCertificate.revoked_at.is_(None),
                    WorkerCertificate.generation == WorkerIdentity.generation,
                    WorkerCertificate.not_after > func.clock_timestamp()).scalar_subquery()
                for identity, agent, pool, count in session.execute(select(
                        WorkerIdentity, WorkerAgent, LocalCPUPool.worker_id, valid).join(
                        WorkerAgent, WorkerAgent.id == WorkerIdentity.agent_id).outerjoin(
                        LocalCPUPool, LocalCPUPool.agent_id == WorkerIdentity.agent_id).order_by(WorkerAgent.created_at)):
                    state = "revoked" if identity.revoked_at else "confirmed" if identity.confirmed_at else "invited"
                    print(identity.agent_id, f"generation={identity.generation}", state, f"valid_certificates={count}",
                          f"worker={pool}", f"heartbeat={agent.heartbeat_at}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())

"""Operate the local Kubernetes test deployment. Steps, sizes and removal: docs/KUBERNETES_RUNBOOK.md.

create     the cluster, from local files only
images     copy the needed images from Docker into the nodes
install    namespaces, secrets, chart, monitoring role; waits until everything is ready
worker     approve and start one agent on one node
status     pods and releases
delete     the whole cluster with its data and secrets; asks for --yes

Everything uses the project's own tools and kubeconfig in .local/k8s, never ~/.kube. Prints no secret.
"""
import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local/k8s"
PRIVATE = LOCAL / "private"
CHARTS = ROOT / "deploy/kubernetes"
CLUSTER, CONTEXT = "tensorramp-k8s", "kind-tensorramp-k8s"
NODES = {"control": CLUSTER + "-worker", "second": CLUSTER + "-worker2"}
NODE_IMAGE = "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
CONTROL, WORKERS, MONITORING = "tensorramp-control", "tensorramp-workers", "tensorramp-monitoring"
TRAINING = "tensorramp-cpu-worker:managed-llm-fixture-v3"
# Name in the pods -> how the local Docker knows it. Two images are stored there by digest only.
IMAGES = {"tensorramp-control:local": None, "tensorramp-mlflow:local": None, "tensorramp-exporter:local": None, "postgres:17": None,
          "prom/prometheus:v3.17.0": "prom/prometheus@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c",
          "grafana/grafana:13.4.1": "grafana/grafana@sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7", TRAINING: None}
ENV = {**os.environ, "KUBECONFIG": str(LOCAL / "kubeconfig")}


def run(*command, input=None, check=True, timeout=240):
    done = subprocess.run(list(map(str, command)), input=input, capture_output=True, text=not isinstance(input, bytes), env=ENV, timeout=timeout)
    if check and done.returncode:
        error = done.stderr if isinstance(done.stderr, str) else done.stderr.decode()
        raise SystemExit(f"{Path(command[0]).name} failed: {error.strip()[-1500:]}")
    return done


def kubectl(*arguments, **options):
    return run("kubectl", "--context", CONTEXT, *arguments, **options)


def helm(*arguments, **options):
    return run(LOCAL / "bin/helm", "--kube-context", CONTEXT, *arguments, **options)


def create():
    run(LOCAL / "bin/kind", "create", "cluster", "--config", CHARTS / "kind.yaml", "--image", NODE_IMAGE, "--wait", "120s")


def images(names=None):
    for name in names or IMAGES:
        source = IMAGES[name] or name
        nodes = NODES.values() if name in ("tensorramp-control:local", TRAINING) else [NODES["control"]]
        for node in nodes:
            save = subprocess.Popen(["docker", "save", "--platform", "linux/arm64", source], stdout=subprocess.PIPE)
            # An archive that was saved by digest carries no name.
            named = ["--index-name", "docker.io/" + name] if IMAGES[name] else []
            out = subprocess.run(["docker", "exec", "-i", node, "ctr", "-n", "k8s.io", "images", "import", *named, "-"],
                                 stdin=save.stdout, capture_output=True, text=True)
            if save.wait() or out.returncode:
                raise SystemExit(f"Could not load {name}: {out.stderr[-500:]}")
            if name == TRAINING:  # the node then reports the same immutable ID as Docker, which is the approved one
                reference = "docker.io/library/" + name
                ctr = ("docker", "exec", node, "ctr", "-n", "k8s.io", "images")
                if image_id() not in run(*ctr, "ls", "name==" + reference).stdout:
                    raise SystemExit("The loaded training image is not the approved one")
                run(*ctr, "tag", "--force", reference, f"{reference.rpartition(':')[0]}@{image_id()}")
        print("loaded", name, "on", len(nodes), "node(s)", flush=True)


def secret(namespace, name, **values):
    """Create once. An existing secret stays: replacing a password would lock out the database."""
    if kubectl("-n", namespace, "get", "secret", name, check=False).returncode == 0:
        return
    kubectl("create", "-f", "-", input=json.dumps({
        "apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": namespace},
        "data": {key: base64.b64encode(value if isinstance(value, bytes) else value.encode()).decode() for key, value in values.items()}}))


def private(name, make):
    path = PRIVATE / name
    if not path.exists():
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(make())
    return path.read_text()


def ready(namespace, *names, timeout=180):
    for name in names:
        kubectl("-n", namespace, "rollout", "status", name, f"--timeout={timeout}s", timeout=timeout + 10)


def install():
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml"), str(ROOT / "scripts")]
    import monitoring_role
    from tensorramp import pki
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    kubectl("apply", "-f", CHARTS / "namespaces.yaml")
    password = private("database-password", lambda: secrets.token_hex(24))
    secret(CONTROL, "tensorramp-database", password=password, url=f"postgresql+psycopg://tensorramp:{password}@postgres:5432/tensorramp")
    secret(CONTROL, "tensorramp-database-roles", **{f"{purpose}-url": private(f"{purpose}-url", lambda: f"postgresql+psycopg://tensorramp_{purpose}:{secrets.token_hex(24)}@postgres:5432/tensorramp")
                                                    for purpose in ("scheduler", "tracking", "console_read", "console_auth", "console_changes")})
    if not (PRIVATE / "pki/ca.key").exists():
        pki.Authority.create(PRIVATE / "pki")
        pki.write_private(PRIVATE / "pki/server.pem", pki.Authority.load(PRIVATE / "pki").issue_server([f"worker-server.{CONTROL}.svc"], 7))
    secret(CONTROL, "tensorramp-ca-key", **{"ca.key": (PRIVATE / "pki/ca.key").read_bytes()})
    secret(CONTROL, "tensorramp-worker-server", **{n: (PRIVATE / "pki" / n).read_bytes() for n in ("ca.pem", "server.pem")})
    secret(MONITORING, "tensorramp-grafana", **{"admin-password": private("grafana-password", lambda: secrets.token_hex(16))})
    upgrade()
    ready(CONTROL, "statefulset/postgres", "deployment/worker-server")
    if not (PRIVATE / "tensorramp_monitor-url").exists():
        def psql(container, database, text, **variables):
            options = [item for name, value in variables.items() for item in ("-v", f"{name}={value}")]
            return kubectl("-n", CONTROL, "exec", "-i", "postgres-0", "--", "psql", "-qAt", "-v", "ON_ERROR_STOP=1", *options,
                           "-U", "tensorramp", "-d", database, input=text).stdout.strip()
        monitoring_role.psql = psql
        monitoring_role.create(f"postgres.{CONTROL}", "tensorramp", "tensorramp_monitor", PRIVATE)
    secret(MONITORING, "tensorramp-monitoring-url", url=(PRIVATE / "tensorramp_monitor-url").read_text())
    ready(CONTROL, "deployment/api", "deployment/mlflow")
    ready(MONITORING, "deployment/exporter", "deployment/prometheus", "deployment/grafana")


def upgrade(*options):
    """Install or upgrade the chart. Helm's record of the release sits in the control namespace."""
    slices = json.loads(kubectl("get", "endpoints", "kubernetes", "-o", "json").stdout)["subsets"][0]
    helm("upgrade", "--install", "tensorramp", CHARTS / "tensorramp", "-n", CONTROL, "-f", CHARTS / "values-local.yaml",
         "--set", f"workers.apiServer.port={slices['ports'][0]['port']}",
         "--set", "workers.apiServer.cidrs={" + ",".join(a["ip"] + "/32" for a in slices["addresses"]) + "}", *options)


def image_id():
    """The approved identity of the training image: what the nodes report once it runs."""
    return run("docker", "image", "inspect", TRAINING, "--format", "{{.Id}}").stdout.strip()


def server(*arguments, **options):
    return kubectl("-n", CONTROL, "exec", "deploy/worker-server", "-c", "worker-server", "--", *arguments, **options)


def administer(*arguments):
    """An operator's command next to the server, with the owner's account. The address travels over standard input, never in an argument."""
    url = f"postgresql+psycopg://tensorramp:{private('database-password', lambda: secrets.token_hex(24))}@postgres:5432/tensorramp\n"
    return kubectl("-n", CONTROL, "exec", "-i", "deploy/worker-server", "-c", "worker-server", "--", "sh", "-c",
                   'read -r TENSORRAMP_DATABASE_URL && export TENSORRAMP_DATABASE_URL && exec python -m tensorramp.remote_admin "$@"', "sh", *arguments, input=url)


def worker(name, node, *options):
    """Invite, hand the invitation over as a secret, approve capacity, start the agent, then destroy the invitation."""
    folder = "/tmp/invite-" + secrets.token_hex(4)
    agent = administer("invite", "--pki", "/keys/pki", "--output", folder).stdout.split()[1]
    files = json.loads(server("python", "-c", "import sys,json,pathlib;p=pathlib.Path(sys.argv[1]);print(json.dumps({f.name:f.read_text() for f in p.iterdir()}));"
                              "[f.unlink() for f in p.iterdir()];p.rmdir()", folder).stdout)
    secret(WORKERS, "invitation-" + name, **files)
    pool = administer("add-pool", "--agent-id", agent, "--cpu-millicores", 1000, "--ram-bytes", 1024**3,
                  "--image-id", image_id(), "--store", "/data/store", "--priority").stdout.split()
    start_worker(name, node, *options)
    ready(WORKERS, "statefulset/agent-" + name, timeout=60)
    kubectl("-n", WORKERS, "delete", "secret", "invitation-" + name)
    return {"name": name, "node": node, "agent_id": agent, "worker_id": pool[1], "group_id": pool[3]}


def start_worker(name, node, *options):
    helm("upgrade", "--install", name, CHARTS / "tensorramp-worker", "-n", WORKERS, "--set", f"node={node},invitationSecret=invitation-{name}",
         "--set", f"training.imageId={image_id()}", "--set", "imagePullPolicy=Never", "--set", "capacity.cpuMillicores=1000",
         "--set", f"capacity.ramBytes={1024**3}", *options)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("create", "images", "install", "worker", "status", "delete"))
    parser.add_argument("--name", default="one")
    parser.add_argument("--node", default="control", choices=NODES)
    parser.add_argument("--yes", action="store_true")
    o = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,20}", o.name):
        parser.error("a worker name is a short lower-case word")
    os.umask(0o077)
    began = time.monotonic()
    if o.command == "delete":
        if not o.yes:
            parser.error("this deletes the cluster and all its data; repeat with --yes")
        run(LOCAL / "bin/kind", "delete", "cluster", "--name", CLUSTER)
        shutil.rmtree(PRIVATE, ignore_errors=True)  # passwords and authority of exactly this cluster
    elif o.command == "worker":
        print(json.dumps(worker(o.name, NODES[o.node])))
    elif o.command == "status":
        print(kubectl("get", "pods", "-A", "-o", "wide").stdout, helm("list", "-A").stdout, sep="\n")
    else:
        {"create": create, "images": images, "install": install}[o.command]()
    print(f"{o.command}: {time.monotonic() - began:.1f} s")


if __name__ == "__main__":
    main()

"""Operate the local Kubernetes test deployment. Steps, sizes and removal: docs/KUBERNETES_RUNBOOK.md.

create     the cluster, from local files only
images     copy the needed images from Docker into the nodes
install    namespaces, secrets, chart, monitoring role; waits until everything is ready
worker     approve and start one agent on one node
administrator  the first console account; its password goes to a private file
restore    a backup of the cluster (--name) into the newly installed, empty release
status     pods and releases
delete     the whole cluster with its data and secrets; asks for --yes

Everything uses the project's own tools and kubeconfig in .local/k8s, never ~/.kube. Prints no secret.
"""
import argparse
import base64
import contextlib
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
CHARTS = Path(os.environ.get("TENSORRAMP_CHARTS", ROOT / "deploy/kubernetes"))  # older charts: only for the drill `upgrade`
# On the control machine of a k3s cluster (docs/AWS_KUBERNETES_PLAN.md) everything but creating the cluster and its images is the same.
K3S = os.environ.get("TENSORRAMP_CLUSTER") == "k3s"
CLUSTER, CONTEXT = "tensorramp-k8s", "default" if K3S else "kind-tensorramp-k8s"
NODES = {"control": "tensorramp-control", "second": "tensorramp-second"} if K3S else {"control": CLUSTER + "-worker", "second": CLUSTER + "-worker2"}
NODE_IMAGE = "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
CONSOLE = "console.internal"
CONTROL, WORKERS, MONITORING = "tensorramp-control", "tensorramp-workers", "tensorramp-monitoring"
TRAINING = "tensorramp-cpu-worker:" + ("lora-py312" if K3S else "managed-llm-fixture-v3")
# Name in the pods -> how the local Docker knows it. Two images are stored there by digest only.
IMAGES = {"tensorramp-control:local": None, "tensorramp-mlflow:local": None, "tensorramp-exporter:local": None, "tensorramp-frontend:local": None, "postgres:17": None,
          "prom/prometheus:v3.17.0": "prom/prometheus@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c",
          "grafana/grafana:13.4.1": "grafana/grafana@sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7", TRAINING: None}
ENV = {**os.environ, "KUBECONFIG": os.environ["KUBECONFIG"] if K3S else str(LOCAL / "kubeconfig")}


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


@contextlib.contextmanager
def forward(namespace, target, port, own=""):
    """`kubectl port-forward` to one port, on a loopback port of this machine: a free one, or `own`."""
    process = subprocess.Popen(["kubectl", "--context", CONTEXT, "-n", namespace, "port-forward", "--address", "127.0.0.1", target, f"{own}:{port}"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=ENV)
    try:
        line = process.stdout.readline()
        found = re.search(r"127\.0\.0\.1:(\d+)", line)
        if not found:
            raise SystemExit(f"No connection to {target}: {line.strip()}")
        yield int(found.group(1))
    finally:
        process.terminate()
        process.wait(timeout=10)


def create():
    run(LOCAL / "bin/kind", "create", "cluster", "--config", CHARTS / "kind.yaml", "--image", NODE_IMAGE, "--wait", "120s")


BOTH = ("tensorramp-control:local", TRAINING)  # what an agent and its training pods need


def pull():
    """The two images that are used as their makers published them, by digest."""
    for name in filter(None, IMAGES.values()):
        run("docker", "pull", "-q", name)


def pack(output):
    """k3s: the images of the other node as one archive, with the approved ID of the training image."""
    folder = Path(output).with_suffix(".parts")
    folder.mkdir()
    for name, file in zip(BOTH, ("control.tar", "training.tar")):
        run("docker", "save", "-o", folder / file, name)
    (folder / "training").write_text(f"{TRAINING} {image_id()}\n")
    run("tar", "-C", folder, "-cf", output, "control.tar", "training.tar", "training")
    shutil.rmtree(folder)


def uninstall():
    """Every release, then the namespaces with volumes and secrets. Returns when nothing is left."""
    for release in json.loads(helm("list", "-A", "-o", "json").stdout):
        helm("uninstall", release["name"], "-n", release["namespace"], "--wait", "--timeout", "120s")
    kubectl("delete", "namespace", CONTROL, WORKERS, MONITORING, "--ignore-not-found", "--timeout=180s", timeout=200)
    # The chart keeps these on purpose when it is uninstalled: as long as the worker namespace exists, it must not be without its rules.
    for kind in ("validatingadmissionpolicybinding", "validatingadmissionpolicy"):
        kubectl("delete", kind, "tensorramp-agent-pods", "tensorramp-agent-own-pods", "--ignore-not-found")
    for _ in range(60):
        left = kubectl("get", "pv", "-o", "name").stdout + kubectl("get", "validatingadmissionpolicy,validatingadmissionpolicybinding", "-l", "app.kubernetes.io/managed-by=Helm", "-o", "name").stdout
        if not left:
            return
        time.sleep(1)
    raise SystemExit("Still there: " + left)


def images(names=None):
    for name in names or IMAGES:
        source = IMAGES[name] or name
        nodes = NODES.values() if name in BOTH and not K3S else [NODES["control"]]
        for node in nodes:
            containerd = ("k3s", "ctr", "-n", "k8s.io", "images") if K3S else ("docker", "exec", "-i", node, "ctr", "-n", "k8s.io", "images")
            save = subprocess.Popen(["docker", "save", "--platform", "linux/amd64" if K3S else "linux/arm64", source], stdout=subprocess.PIPE)
            # An archive that was saved by digest carries no name.
            named = ["--index-name", "docker.io/" + name] if IMAGES[name] else []
            out = subprocess.run([*containerd, "import", *named, "-"],
                                 stdin=save.stdout, capture_output=True, text=True)
            if save.wait() or out.returncode:
                raise SystemExit(f"Could not load {name}: {out.stderr[-500:]}")
            if name == TRAINING:  # the node then reports the same immutable ID as Docker, which is the approved one
                reference = "docker.io/library/" + name
                if image_id() not in run(*containerd, "ls", "name==" + reference).stdout:
                    raise SystemExit("The loaded training image is not the approved one")
                run(*containerd, "tag", "--force", reference, f"{reference.rpartition(':')[0]}@{image_id()}")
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
    from tensorramp import console_tls, pki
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
    console_tls.ensure(PRIVATE / "console", CONSOLE)
    secret(CONTROL, "tensorramp-console-tls", **{"server.pem": (PRIVATE / "console/server.pem").read_bytes()})
    secret(MONITORING, "tensorramp-grafana", **{"admin-password": private("grafana-password", lambda: secrets.token_hex(16))})
    # Outside the volume of the backups, and in the private folder: without it no backup of this cluster can be proven after a loss.
    secret(CONTROL, "tensorramp-mlflow", password=private("mlflow-password", lambda: secrets.token_urlsafe(32)))
    secret(CONTROL, "tensorramp-backup-key", key=private("backup-key", lambda: secrets.token_hex(32)))
    upgrade()
    ready(CONTROL, "statefulset/postgres", "deployment/worker-server")
    # Asked of the database, not of the private folder: after a loss of its volume the account must be made again.
    if kubectl("-n", CONTROL, "exec", "postgres-0", "--", "psql", "-qAt", "-U", "tensorramp", "-d", "tensorramp", "-c",
               "SELECT 1 FROM pg_roles WHERE rolname = 'tensorramp_monitor'").stdout.strip() != "1":
        (PRIVATE / "tensorramp_monitor-url").unlink(missing_ok=True)
        kubectl("-n", MONITORING, "delete", "secret", "tensorramp-monitoring-url", "--ignore-not-found")

        def psql(container, database, text, **variables):
            options = [item for name, value in variables.items() for item in ("-v", f"{name}={value}")]
            return kubectl("-n", CONTROL, "exec", "-i", "postgres-0", "--", "psql", "-qAt", "-v", "ON_ERROR_STOP=1", *options,
                           "-U", "tensorramp", "-d", database, input=text).stdout.strip()
        monitoring_role.psql = psql
        monitoring_role.create(f"postgres.{CONTROL}", "tensorramp", "tensorramp_monitor", PRIVATE)
    secret(MONITORING, "tensorramp-monitoring-url", url=(PRIVATE / "tensorramp_monitor-url").read_text())
    ready(CONTROL, "deployment/api", "deployment/mlflow", "deployment/console")
    ready(MONITORING, "deployment/exporter", "deployment/prometheus", "deployment/grafana", "deployment/alerts")


def upgrade(*options):
    """Install or upgrade the chart. Helm's record of the release sits in the control namespace."""
    slices = json.loads(kubectl("get", "endpoints", "kubernetes", "-o", "json").stdout)["subsets"][0]
    helm("upgrade", "--install", "tensorramp", CHARTS / "tensorramp", "-n", CONTROL, "-f", CHARTS / "values-local.yaml",
         "--set", f"workers.apiServer.port={slices['ports'][0]['port']}",
         "--set", "workers.apiServer.cidrs={" + ",".join(a["ip"] + "/32" for a in slices["addresses"]) + "}",
         "--set", f"workers.trainingImages={{docker.io/library/{TRAINING}}}", *options)


def image_id():
    """The approved identity of the training image: what the nodes report once it runs."""
    return run("docker", "image", "inspect", TRAINING, "--format", "{{.Id}}").stdout.strip()


def server(*arguments, **options):
    return kubectl("-n", CONTROL, "exec", "deploy/worker-server", "-c", "worker-server", "--", *arguments, **options)


def administer(*arguments, module="remote_admin", lines=""):
    """An operator's command next to the server, with the owner's account. The address travels over standard input, never in an argument."""
    url = f"postgresql+psycopg://tensorramp:{private('database-password', lambda: secrets.token_hex(24))}@postgres:5432/tensorramp\n"
    return kubectl("-n", CONTROL, "exec", "-i", "deploy/worker-server", "-c", "worker-server", "--", "sh", "-c",
                   'read -r TENSORRAMP_DATABASE_URL && export TENSORRAMP_DATABASE_URL && exec python -m "tensorramp.$0" "$@"', module, *arguments, input=url + lines)


def administrator():
    administer("create-administrator", "--username", "administrator", "--password-stdin", module="console_admin",
               lines=private("console-password", lambda: secrets.token_urlsafe(24)) + "\n")


def offer(group, name):
    """Try the training image and list the group for approval in the console. That needs Docker with this image, so it runs here, not in a pod."""
    password = private("database-password", lambda: secrets.token_hex(24))
    with forward(CONTROL, "pod/postgres-0", 5432) as port:
        environment = {**os.environ, "PYTHONPATH": f"{ROOT}/backend:{ROOT}/ml", "TENSORRAMP_DATABASE_URL": f"postgresql+psycopg://tensorramp:{password}@127.0.0.1:{port}/tensorramp"}
        for shown in (name, f"{name} ({group[:4]})"):  # after a restore the old worker's entry still has the name
            done = subprocess.run([sys.executable, "-m", "tensorramp.console_admin", "check-target", "--group-id", group, "--name", shown], env=environment, capture_output=True, text=True, timeout=180)
            if "Another target has this name" not in done.stderr:
                break
    if done.returncode:
        raise SystemExit("The target could not be offered: " + done.stderr.strip()[-300:])


SERVICES = (CONTROL, ("api", "worker-server", "mlflow", "console")), (MONITORING, ("exporter",))


def scale(replicas):
    for namespace, names in SERVICES:
        kubectl("-n", namespace, "scale", f"--replicas={replicas}", *("deployment/" + name for name in names))
        if replicas:
            ready(namespace, *("deployment/" + name for name in names))
        else:
            kubectl("-n", namespace, "wait", "--for=delete", "pod", "-l", f"app.kubernetes.io/component in ({','.join(names)})", "--timeout=90s")


def backup(name):
    """One backup now, by the same job that runs every night."""
    kubectl("-n", CONTROL, "create", "job", name, "--from=cronjob/backup")
    return finished(name)


def finished(name):
    for _ in range(600):
        status = json.loads(kubectl("-n", CONTROL, "get", "job", name, "-o", "json").stdout).get("status", {})
        if status.get("succeeded") or any(c["type"] == "Failed" and c["status"] == "True" for c in status.get("conditions", [])):
            break
        time.sleep(0.5)
    logs = kubectl("-n", CONTROL, "logs", "job/" + name, check=False)  # none if its pod was removed
    text = logs.stdout.strip() or "its pod is gone"
    if not status.get("succeeded"):
        raise SystemExit(f"The job {name} failed: {text[-500:]}")
    return text


def restore(name, unproven=False):
    """The nightly job's own pod, with the restore script, the backups read-only and the checkpoints writable.

    The services start again only after a complete restore, or when nothing was touched because the platform holds data."""
    if not re.fullmatch(r"\d{8}T\d{6}Z", name):
        raise SystemExit("Name one backup, for example 20261229T023000Z")
    job = json.loads(kubectl("-n", CONTROL, "create", "job", "restore-" + name.lower(), "--from=cronjob/backup", "--dry-run=client", "-o", "json").stdout)
    job["spec"]["backoffLimit"] = 0
    container, = job["spec"]["template"]["spec"]["containers"]
    container["command"] = ["sh", "/config/restore.sh", name, *(["unproven"] if unproven else [])]
    for mount in container["volumeMounts"]:
        if mount["name"] in ("checkpoints", "backups"):
            mount["readOnly"] = mount["name"] == "backups"
    job["spec"]["template"]["spec"].pop("affinity", None)  # the worker server, whose node it follows, is stopped
    kubectl("-n", CONTROL, "delete", "job", "restore-" + name.lower(), "--ignore-not-found", "--wait")  # of an earlier attempt
    scale(0)
    try:
        kubectl("create", "-f", "-", input=json.dumps(job))
        said = finished("restore-" + name.lower())
    except BaseException as error:
        if "NOTHING CHANGED" in str(error):
            scale(1)
        else:
            print("The restore is not complete. API, worker server, publisher, console and exporter stay stopped. Repeat the same command.", file=sys.stderr)
        raise
    scale(1)
    return said



def worker(name, node, *options):
    """Invite, hand the invitation over as a secret, approve capacity, start the agent, then destroy the invitation."""
    kubectl("-n", WORKERS, "delete", "secret", "invitation-" + name, "--ignore-not-found")  # of an attempt that failed half-way
    folder = "/tmp/invite-" + secrets.token_hex(4)
    agent = administer("invite", "--pki", "/keys/pki", "--output", folder).stdout.split()[1]
    files = json.loads(server("python", "-c", "import sys,json,pathlib;p=pathlib.Path(sys.argv[1]);print(json.dumps({f.name:f.read_text() for f in p.iterdir()}));"
                              "[f.unlink() for f in p.iterdir()];p.rmdir()", folder).stdout)
    secret(WORKERS, "invitation-" + name, **files)
    pool = administer("add-pool", "--agent-id", agent, "--cpu-millicores", 1000, "--ram-bytes", 1024**3,
                  "--image-id", image_id(), "--store", "/data/store", "--priority").stdout.split()
    offer(pool[3], "Node " + name)
    start_worker(name, node, *options)
    ready(WORKERS, "statefulset/agent-" + name, timeout=60)
    kubectl("-n", WORKERS, "delete", "secret", "invitation-" + name)
    return {"name": name, "node": node, "agent_id": agent, "worker_id": pool[1], "group_id": pool[3]}


def start_worker(name, node, *options):
    helm("upgrade", "--install", name, CHARTS / "tensorramp-worker", "-n", WORKERS, "--set", f"node={node},invitationSecret=invitation-{name}",
         "--set", f"training.imageId={image_id()},training.imageReference=docker.io/library/{TRAINING}", "--set", "imagePullPolicy=Never", "--set", "capacity.cpuMillicores=1000",
         "--set", f"capacity.ramBytes={1024**3}", *options)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("create", "images", "install", "administrator", "worker", "restore", "status", "pull", "pack", "uninstall", "delete"))
    parser.add_argument("--name", default="one")
    parser.add_argument("--node", default="control", choices=NODES)
    parser.add_argument("--output", help="pack: the archive to write")
    parser.add_argument("--accept-unproven", action="store_true", help="restore: a backup from before backups were signed; only if you know where it was")
    parser.add_argument("--yes", action="store_true")
    o = parser.parse_args(argv)
    if o.command != "restore" and not re.fullmatch(r"[a-z][a-z0-9-]{0,20}", o.name):
        parser.error("a worker name is a short lower-case word")
    os.umask(0o077)
    began = time.monotonic()
    if K3S and o.command in ("create", "delete"):
        parser.error("deploy/aws/kubernetes.sh does this for k3s")
    if o.command == "pack":
        pack(o.output)
    elif o.command == "delete":
        if not o.yes:
            parser.error("this deletes the cluster and all its data; repeat with --yes")
        run(LOCAL / "bin/kind", "delete", "cluster", "--name", CLUSTER)
        shutil.rmtree(PRIVATE, ignore_errors=True)  # passwords and authority of exactly this cluster
    elif o.command == "worker":
        print(json.dumps(worker(o.name, NODES[o.node])))
    elif o.command == "restore":
        print(restore(o.name, o.accept_unproven))
    elif o.command == "status":
        print(kubectl("get", "pods", "-A", "-o", "wide").stdout, helm("list", "-A").stdout, sep="\n")
    else:
        {"create": create, "images": images, "pull": pull, "uninstall": uninstall, "install": install, "administrator": administrator}[o.command]()
    print(f"{o.command}: {time.monotonic() - began:.1f} s")


if __name__ == "__main__":
    main()

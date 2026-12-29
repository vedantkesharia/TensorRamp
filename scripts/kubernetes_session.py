"""Runs the stages of the two-machine Kubernetes session in order, from the operator's machine. It creates and deletes nothing in AWS.

    python scripts/kubernetes_session.py                all stages; a failed stage stops the run
    python scripts/kubernetes_session.py --from NAME    go on after a repair

Before: preflight, create control and worker with --kubernetes --approved. Afterwards: teardown and audit, always. Plan: docs/AWS_KUBERNETES_PLAN.md
"""
import argparse
import json
import sys
import time

import aws_gpu_experiment as tool
from distributed_session import both, call, last

RECORD = tool.FOLDER / "kubernetes-session.json"
# `reset` and `partition` stand for `lost-node` of the local cluster. A real browser needs the Mac: that is the local drill `console`.
DRILLS = ("bounds", "recovery", "restarts", "preemption", "client", "partition", "reset", "alerts", "timings", "disaster", "reinstall", "outside")


class Session:
    def __init__(self):
        self.address = tool.load()["instances"]["control"]["address"]
        self.known = json.loads(RECORD.read_text()) if RECORD.exists() else {}

    def on(self, role, *arguments, **options):
        return call(role, "kubernetes.sh", *arguments, **options)

    def local(self, *arguments, **options):
        return self.on("control", "run", "scripts/kubernetes_local.py", *arguments, **options)

    def push(self):
        assert both(lambda: tool.push("control"), lambda: tool.push("worker")) == (0, 0)

    def prepare(self):
        def machine(role):
            call(role, "platform-rehearsal.sh", "prepare")
            return self.on(role, "fetch", role).splitlines()[0]
        return dict(zip(("control", "worker"), both(lambda: machine("control"), lambda: machine("worker"))))

    def build(self):
        self.on("control", "build", timeout=1500)

    def cluster(self):
        self.on("control", "server")
        certificate = self.on("worker", "key")
        sealed = self.on("control", "token", text=certificate)
        assert sealed.startswith("-----BEGIN CMS-----")
        self.on("worker", "join", self.address, text=sealed)
        return last(self.on("control", "nodes"))

    def images(self):
        self.local("images")
        digest = self.on("control", "offer").splitlines()[-1]
        return {"training_image": self.on("worker", "images", self.address, digest).splitlines()[-1]}

    def install(self):
        self.local("install")
        self.local("administrator")
        return [last("\n".join(line for line in self.local("worker", "--name", name, "--node", node).splitlines() if line.startswith("{")))
                for name, node in (("one", "control"), ("two", "second"))]

    def drill(self, name):
        run = lambda: self.on("control", "run", "scripts/kubernetes_drills.py", name, timeout=900)
        if name != "reset":
            return run().splitlines()[-1]
        out, _ = both(run, lambda: self.on("worker", "reset", timeout=180))
        self.on("worker", "back", timeout=200)
        return out.splitlines()[-1]

    def collect(self):
        tool.pull("control", self.on("control", "collect").splitlines()[-1], tool.FOLDER / "kubernetes-control.tar.xz")

    def remove(self):
        self.local("uninstall")
        return dict(zip(("control", "worker"), both(lambda: self.on("control", "remove").splitlines()[-1], lambda: self.on("worker", "remove").splitlines()[-1])))


ORDER = ("push", "prepare", "build", "cluster", "images", "install", *DRILLS, "collect", "remove")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="first", choices=ORDER, default=ORDER[0])
    first = parser.parse_args(argv).first
    session = Session()
    for name in ORDER[ORDER.index(first):]:
        began = time.time()
        found = session.drill(name) if name in DRILLS else getattr(session, name)()
        session.known[name] = {"found": found, "stage_seconds": round(time.time() - began, 1)}
        RECORD.write_text(json.dumps(session.known, indent=1))
        print(name, json.dumps(session.known[name]), flush=True)
    print("All stages passed. Now: teardown, then audit")


if __name__ == "__main__":
    sys.exit(main())

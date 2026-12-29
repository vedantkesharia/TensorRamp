"""Runs the stages of the two-machine session in order, from the operator's machine. It creates and deletes nothing in AWS.

    python scripts/distributed_session.py            all stages; a failed stage stops the run
    python scripts/distributed_session.py --from NAME    go on after a repair

Before: preflight, create control and worker with --distributed --approved. Afterwards: teardown and audit, always. Plan: docs/AWS_DISTRIBUTED_PLAN.md
"""
import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import aws_gpu_experiment as tool

SCRIPTS = "/opt/tensorramp/src/deploy/aws"
FAULTS = ("agent", "container", "short", "long")
RECORD = tool.FOLDER / "distributed-session.json"


def call(role, script, *arguments, text=None, timeout=600):
    """A stage on one machine. `text` becomes its standard input; it is never a secret in plain form, because AWS keeps commands for 30 days."""
    assert all(re.fullmatch(r"[A-Za-z0-9._:/-]+", str(part)) for part in arguments), "unexpected argument"
    command = " ".join(("bash", f"{SCRIPTS}/{script}", *map(str, arguments)))
    code, out, error = tool.run(role, command + (f" <<'TEXT'\n{text.strip()}\nTEXT" if text else ""), timeout=timeout)
    if code:
        raise SystemExit(f"{role} {' '.join(map(str, arguments))} failed ({code}):\n{out[-1500:]}\n{error[-1500:]}")
    return out.strip()


def last(text):
    return json.loads(text.splitlines()[-1])


def both(first, second):
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.submit(first), pool.submit(second)
        return one.result(), two.result()


class Session:
    def __init__(self):
        self.address = tool.load()["instances"]["control"]["address"]
        self.known = json.loads(RECORD.read_text()) if RECORD.exists() else {}

    def on(self, role, *arguments, **options):
        return call(role, "distributed.sh", *arguments, **options)

    def push(self):
        assert both(lambda: tool.push("control"), lambda: tool.push("worker")) == (0, 0)

    def install(self):
        def machine(role, last_stage):
            call(role, "platform-rehearsal.sh", "prepare", timeout=600)
            return call(role, "platform-rehearsal.sh", last_stage, timeout=1200).splitlines()[-12:]
        return dict(zip(("control", "worker"), both(lambda: machine("control", "install"), lambda: machine("worker", "tools"))))

    def open(self):
        return last(self.on("control", "stage", "open", self.address))

    def enroll(self):
        certificate = self.on("worker", "key")
        sealed = self.on("control", "invitation", text=certificate)
        assert sealed.startswith("-----BEGIN CMS-----")
        self.on("worker", "enroll", self.address, text=sealed)
        self.on("control", "stage", "close")
        return {"enrolled": True, "invitation_worked_once": True}

    def image(self):
        digest = self.on("control", "offer", "image").splitlines()[-1]
        image = self.on("worker", "image", self.address, digest).splitlines()[-1]
        if image != self.on("control", "image-id"):
            raise SystemExit("The image has another ID on the worker machine")
        self.on("worker", "agent", self.address, image)
        return {"image": image}

    def approve(self):
        return last(self.on("control", "stage", "approve"))

    def console(self):
        return last(self.on("worker", "console", self.address))

    def network(self):
        return last(self.on("worker", "network", self.address))

    def baseline(self):
        return last(self.on("control", "stage", "baseline"))

    def fault(self, name):
        seen, done = both(lambda: last(self.on("control", "stage", "fault", name, timeout=700)), lambda: self.on("worker", "fault", name, self.address, timeout=300))
        return {**seen, "on_the_worker": done.splitlines()[-1:]}

    def stale(self):
        return last(self.on("worker", "stale", self.address, text=json.dumps(self.known["long"]["authority_of_ended_attempt"])))

    def seen(self):
        return last(self.on("control", "stage", "seen"))

    def restore(self):
        digest = self.on("control", "offer", "backup").splitlines()[-1]
        return last(self.on("worker", "restore", self.address, digest, timeout=900))

    def collect(self):
        for role in ("control", "worker"):
            path = call(role, "platform-rehearsal.sh", "collect").splitlines()[-1]
            tool.pull(role, path, tool.FOLDER / f"distributed-{role}.tar.xz")


ORDER = ("push", "install", "open", "enroll", "image", "approve", "console", "network", "baseline", *FAULTS, "stale", "seen", "restore", "collect")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="first", choices=ORDER, default=ORDER[0])
    first = parser.parse_args(argv).first
    session = Session()
    for name in ORDER[ORDER.index(first):]:
        began = time.time()
        found = session.fault(name) if name in FAULTS else getattr(session, name)()
        session.known[name] = {**(found or {}), "stage_seconds": round(time.time() - began, 1)}
        RECORD.write_text(json.dumps(session.known, indent=1))
        print(name, json.dumps(session.known[name]), flush=True)
    print("All stages passed. Now: teardown, then audit")


if __name__ == "__main__":
    sys.exit(main())

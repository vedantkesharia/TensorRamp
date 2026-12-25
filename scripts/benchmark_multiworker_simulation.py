"""Seeded multi-worker policy simulation; no database, GPU, or external services."""
import argparse
from collections import defaultdict
from datetime import timedelta
import json
from pathlib import Path
import platform
import time

from benchmark_scheduler_policies import (
    AGING, EPOCH, STARVATION, TENANTS, WINDOW, amount, compatible, distribution,
    jain, totals, trace,
)
from tensorramp.scheduling_policy import QueueEntry, device_order, dominant_score, order_key, protected


WORKERS = [
    dict(id="a", cpu=8000, ram=32, devices=[
        dict(id="a0", allocatable_vram_bytes=40, precisions=["fp16", "bf16"]),
        dict(id="a1", allocatable_vram_bytes=12, precisions=["fp16"])]),
    dict(id="b", cpu=4000, ram=16, devices=[
        dict(id="b0", allocatable_vram_bytes=24, precisions=["fp16", "bf16"])]),
    dict(id="c", cpu=4000, ram=16, devices=[
        dict(id="c0", allocatable_vram_bytes=16, precisions=["fp16"])]),
]
CAPACITY = (16000, 64, 4, 92)
POLICIES = (("fifo", "first_fit"), ("fifo", "best_fit"), ("fifo", "compatibility"),
            ("priority", "first_fit"), ("fair_share", "compatibility"))
SEEDS = (11, 42, 101)
SCENARIOS = ("low", "high_bursty")
OUTAGE = ("a", 80, 90)


def simulate(jobs, ordering, placement):
    pending, waiting, running = list(jobs), [], {}
    first, completed, eligible, waited = {}, {}, {}, defaultdict(int)
    failures, outages, attempts, timing = set(), 0, [], []
    tenant_time = {tenant: [0, 0, 0, 0] for tenant in TENANTS}
    contested = {tenant: [0, 0, 0, 0] for tenant in TENANTS}
    worker_time = {worker["id"]: [0, 0, 0, 0] for worker in WORKERS}
    stranded = idle = 0
    tick = 0
    while pending or waiting or running:
        for device_id, (job, worker, record) in list(running.items()):
            outage = worker["id"] == OUTAGE[0] and tick == OUTAGE[1]
            if record["end"] != tick and not outage:
                continue
            del running[device_id]
            record["end"] = tick
            if outage:
                record["outcome"] = "worker_outage"
                outages += 1
                waiting.append(job)
                eligible[job["id"]] = tick
            elif job["fail"] and job["id"] not in failures:
                failures.add(job["id"])
                record["outcome"] = "injected_failure"
                waiting.append(job)
                eligible[job["id"]] = tick
            else:
                record["outcome"] = "completed"
                completed[job["id"]] = tick
        while pending and pending[0]["arrival"] == tick:
            job = pending.pop(0)
            waiting.append(job)
            eligible[job["id"]] = tick
        available = [worker for worker in WORKERS if not (
            worker["id"] == OUTAGE[0] and OUTAGE[1] <= tick < OUTAGE[2])]
        while waiting:
            start = time.perf_counter_ns()
            active = [entry[0] for entry in running.values()]
            recent = {tenant: [0, 0, 0, 0] for tenant in TENANTS}
            if ordering == "fair_share":
                for record in attempts:
                    elapsed = max(0, min(record["end"], tick) - max(record["start"], tick-WINDOW))
                    elapsed += int(record["end"] > tick)
                    for index, value in enumerate(record["resources"]):
                        recent[record["tenant"]][index] += elapsed * value
            scores = {tenant: dominant_score(values, CAPACITY, TENANTS[tenant][0])
                      for tenant, values in recent.items()}
            candidates = []
            for job in waiting:
                owned = [other for other in active if other["tenant"] == job["tenant"]]
                quota = TENANTS[job["tenant"]][1]
                if len(owned)+1 > quota[0] or any(
                        a+b > cap for a, b, cap in zip(totals(owned), amount(job), quota[1:])):
                    continue
                static = [(worker, device) for worker in available for device in worker["devices"]
                          if job["cpu"] <= worker["cpu"] and job["ram"] <= worker["ram"]
                          and compatible(job, device)]
                if not static:
                    continue
                fits = []
                for worker, device in static:
                    used = totals([entry[0] for entry in running.values() if entry[1]["id"] == worker["id"]])
                    if (device["id"] not in running and used[0]+job["cpu"] <= worker["cpu"]
                            and used[1]+job["ram"] <= worker["ram"]):
                        fits.append((worker, device))
                entry = QueueEntry(str(job["id"]).zfill(6), job["tenant"],
                    EPOCH+timedelta(seconds=job["arrival"]), job["priority"],
                    (waited[job["id"]]+tick-eligible[job["id"]])*1_000_000,
                    EPOCH+timedelta(seconds=job["deadline"]))
                candidates.append((order_key(entry, ordering, AGING, STARVATION, scores), entry, job, fits))
            selected = None
            for _, entry, job, fits in sorted(candidates, key=lambda row: row[0]):
                if fits:
                    def key(pair):
                        worker, device = pair
                        demand = sum(compatible(other, device) for _, _, other, _ in candidates
                                     if other["id"] != job["id"]) if placement == "compatibility" else 0
                        rank = device_order(device, job["vram"], placement, demand)
                        return (worker["id"], *rank) if placement == "first_fit" else (*rank[:-1], worker["id"], rank[-1])
                    selected = job, min(fits, key=key)
                    break
                if protected(entry, ordering, STARVATION):
                    break
            timing.append((time.perf_counter_ns()-start)/1000)
            if selected is None:
                break
            job, (worker, device) = selected
            jid = job["id"]
            first.setdefault(jid, tick)
            waited[jid] += tick-eligible[jid]
            end = tick + (max(1, job["duration"]//2) if job["fail"] and jid not in failures else job["duration"])
            record = dict(job_id=jid, tenant=job["tenant"], worker=worker["id"], device=device["id"],
                          start=tick, end=end, resources=amount(job))
            attempts.append(record)
            running[device["id"]] = job, worker, record
            waiting.remove(job)
        all_waiting = {job["tenant"] for job in waiting} == set(TENANTS)
        for worker in WORKERS:
            entries = [entry for entry in running.values() if entry[1]["id"] == worker["id"]]
            used = totals([entry[0] for entry in entries])
            if used[0] > worker["cpu"] or used[1] > worker["ram"]:
                raise AssertionError("Worker overcommit")
            for job, _, record in entries:
                device = next(device for device in worker["devices"] if device["id"] == record["device"])
                if not compatible(job, device):
                    raise AssertionError("Incompatible device")
                stranded += device["allocatable_vram_bytes"]-job["vram"]
                for i, value in enumerate(amount(job)):
                    worker_time[worker["id"]][i] += value
                    tenant_time[job["tenant"]][i] += value
                    if all_waiting:
                        contested[job["tenant"]][i] += value
            if waiting and worker in available:
                idle += sum(device["allocatable_vram_bytes"] for device in worker["devices"]
                            if device["id"] not in running and not any(
                                compatible(job, device) and job["cpu"] <= worker["cpu"]
                                and job["ram"] <= worker["ram"] for job in waiting))
        for tenant, (_, quota) in TENANTS.items():
            owned = [entry[0] for entry in running.values() if entry[0]["tenant"] == tenant]
            if len(owned) > quota[0] or any(a > cap for a, cap in zip(totals(owned), quota[1:])):
                raise AssertionError("Tenant overcommit")
        tick += 1
        if tick > 10000:
            raise RuntimeError("Simulation progress bound exceeded")
    shares = {tenant: dominant_score(values, CAPACITY, 1) for tenant, values in contested.items()}
    denominator = sum(shares.values())
    deviation = {tenant: shares[tenant]/denominator - TENANTS[tenant][0]/6 if denominator else None
                 for tenant in TENANTS}
    return dict(ordering=ordering, placement=placement, completed=len(completed),
        queue_wait_seconds=distribution([first[j["id"]]-j["arrival"] for j in jobs]),
        deadline_attainment=sum(completed[j["id"]] <= j["deadline"] for j in jobs)/len(jobs),
        stranded_vram_gib_hours=stranded/3600, incompatible_idle_vram_gib_hours=idle/3600,
        tenant_resource_seconds=tenant_time, worker_resource_seconds=worker_time,
        contested_entitlement_deviation=deviation,
        weighted_dominant_time_jain=jain([dominant_score(tenant_time[t], CAPACITY, TENANTS[t][0]) for t in TENANTS]),
        decision_microseconds=distribution(timing), outage_requeues=outages,
        injected_failures=len(failures), reservation_leaks=len(running), overcommit_violations=0,
        attempts=attempts, outcomes=[dict(id=j["id"], first=first[j["id"]],
            completion=completed[j["id"]], total_wait=waited[j["id"]]) for j in jobs])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    runs = []
    for scenario in SCENARIOS:
        for seed in SEEDS:
            jobs = trace(seed, scenario)
            runs.append(dict(scenario=scenario, seed=seed, jobs=jobs,
                             policies=[simulate(jobs, *policy) for policy in POLICIES]))
    result = dict(classification="standalone simulation", workers=WORKERS, nominal_capacity=CAPACITY,
                  outage=OUTAGE, seeds=SEEDS, scenarios=SCENARIOS, policies=POLICIES,
                  host=dict(python=platform.python_version(), machine=platform.machine(), os=platform.system()),
                  runs=runs)
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2)
    print(f"{len(runs)} matched traces, {len(runs)*len(POLICIES)} policy runs saved to {args.output}")

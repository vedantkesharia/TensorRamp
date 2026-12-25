"""Predeclared multi-seed simulation matrix; no GPU or database calls."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import platform
import random
import statistics
import time

from tensorramp.scheduling_policy import QueueEntry, order_key, protected, dominant_score, device_order

SEEDS = (11, 23, 42, 57, 101)
SCENARIOS = {"low": (600, False, .05), "moderate": (230, False, .15), "high_bursty": (60, True, .25)}
POLICIES = (("fifo", "first_fit"), ("fifo", "best_fit"), ("priority", "first_fit"),
            ("aging", "first_fit"), ("fair_share", "first_fit"), ("fair_share", "compatibility"))
DEVICES = [dict(id=i, allocatable_vram_bytes=v, precisions=p) for i,v,p in (
    (0,40,["fp16","bf16"]),(1,12,["fp16"]),(2,24,["fp16","bf16"]),(3,16,["fp16"]))]
# In simulation RAM/VRAM units are GiB; CPU millicores and GPU count remain exact.
CAPACITY = (12000, 64, 4, 92)
TENANTS = {"a": (1, (2,4000,16,2,48)), "b": (2, (3,8000,32,3,64)), "c": (3, (4,12000,48,4,80))}
AGING, STARVATION, WINDOW = 5, 45, 120
EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


def trace(seed, scenario, count=80):
    rng = random.Random(seed)
    horizon, burst, failure_rate = SCENARIOS[scenario]
    jobs = []
    for i in range(count):
        arrival = rng.randrange(horizon)
        if burst:
            arrival = min(horizon - 1, (arrival // 20) * 20 + rng.randrange(4))
        duration = rng.randrange(3, 11) if rng.random() < .6 else rng.randrange(15, 36)
        priority = rng.choices([0, 20, 60, 100], [4, 3, 2, 1])[0]
        jobs.append(dict(id=i, tenant=rng.choice(list(TENANTS)), arrival=arrival, duration=duration,
            vram=rng.choice([4,8,12,16,24,40]), cpu=rng.choice([1000,2000,4000]), ram=rng.choice([4,8,16]),
            precision=rng.choice(["fp16","bf16"]), priority=priority, fail=rng.random()<failure_rate,
            deadline=arrival+duration+(15 if priority>=60 else 45)))
    return sorted(jobs, key=lambda j: (j["arrival"],j["id"]))


def percentile(values, percent):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered)*percent/100)-1)] if ordered else None


def distribution(values):
    return dict(mean=statistics.mean(values) if values else None, p50=percentile(values,50),
                p95=percentile(values,95), p99=percentile(values,99), maximum=max(values,default=None))


def amount(job):
    return (job["cpu"], job["ram"], 1, job["vram"])


def compatible(job, device):
    return job["vram"] <= device["allocatable_vram_bytes"] and job["precision"] in device["precisions"]


def totals(jobs):
    return tuple(sum(quantity) for quantity in zip(*(amount(job) for job in jobs))) if jobs else (0,0,0,0)


def jain(values):
    return sum(values)**2/(len(values)*sum(v*v for v in values)) if any(values) else None


def simulate_policy(jobs, ordering, placement):
    pending, waiting, running = list(jobs), [], {}
    first, completion, eligible, wait_sum, failures = {}, {}, {}, defaultdict(int), set()
    attempts, timing = [], []
    tenant_time = {tenant: [0,0,0,0] for tenant in TENANTS}
    all_backlogged = {tenant: [0,0,0,0] for tenant in TENANTS}
    stranded = incompatible_idle = violations = 0
    tick = 0
    while pending or waiting or running:
        for device_id,(job,record) in list(running.items()):
            if record["end"] == tick:
                del running[device_id]
                if job["fail"] and job["id"] not in failures:
                    failures.add(job["id"])
                    waiting.append(job)
                    eligible[job["id"]] = tick
                else:
                    completion[job["id"]] = tick
        while pending and pending[0]["arrival"] == tick:
            job = pending.pop(0)
            waiting.append(job)
            eligible[job["id"]] = tick
        while waiting:
            started = time.perf_counter_ns()
            active = [pair[0] for pair in running.values()]
            usage = totals(active)
            scores = {}
            if ordering == "fair_share":
                recent = {tenant: [0,0,0,0] for tenant in TENANTS}
                for record in attempts:
                    elapsed = max(0, min(record["end"],tick)-max(record["start"],tick-WINDOW)) + int(record["end"] > tick)
                    for i,value in enumerate(record["resources"]):
                        recent[record["tenant"]][i] += elapsed*value
                scores = {tenant: dominant_score(values,CAPACITY,TENANTS[tenant][0]) for tenant,values in recent.items()}
            candidates = []
            for job in waiting:
                tenant_active = [other for other in active if other["tenant"] == job["tenant"]]
                quota = TENANTS[job["tenant"]][1]
                if len(tenant_active)+1 > quota[0] or any(a+b>limit for a,b,limit in zip(totals(tenant_active),amount(job),quota[1:])):
                    continue
                entry = QueueEntry(str(job["id"]).zfill(6),job["tenant"],EPOCH+timedelta(seconds=job["arrival"]),
                    job["priority"], (wait_sum[job["id"]]+tick-eligible[job["id"]])*1_000_000,EPOCH+timedelta(seconds=job["deadline"]))
                fits = [device for device in DEVICES if device["id"] not in running and compatible(job,device)] if all(a+b<=limit for a,b,limit in zip(usage,amount(job),CAPACITY)) else []
                candidates.append((order_key(entry,ordering,AGING,STARVATION,scores),entry,job,fits))
            selected = None
            for _,entry,job,fits in sorted(candidates,key=lambda item:item[0]):
                if fits:
                    def key(device):
                        demand = sum(compatible(other,device) for _,_,other,_ in candidates if other["id"] != job["id"]) if placement == "compatibility" else 0
                        return device_order(device, job["vram"], placement, demand)
                    selected = job,min(fits,key=key)
                    break
                if protected(entry,ordering,STARVATION):
                    break
            timing.append((time.perf_counter_ns()-started)/1000)
            if selected is None:
                break
            job,device = selected
            if device["id"] in running or not compatible(job,device):
                violations += 1
                raise AssertionError("Simulated double allocation")
            jid = job["id"]
            first.setdefault(jid,tick)
            wait_sum[jid] += tick-eligible[jid]
            end = tick+(max(1,job["duration"]//2) if job["fail"] and jid not in failures else job["duration"])
            record = dict(job_id=jid,tenant=job["tenant"],device=device["id"],start=tick,end=end,resources=amount(job))
            running[device["id"]] = job,record
            attempts.append(record)
            waiting.remove(job)
        active = [pair[0] for pair in running.values()]
        if any(a>b for a,b in zip(totals(active),CAPACITY)):
            raise AssertionError("Shared resource overcommit")
        for tenant,(_,quota) in TENANTS.items():
            owned=[job for job in active if job["tenant"]==tenant]
            if len(owned)>quota[0] or any(a>b for a,b in zip(totals(owned),quota[1:])):
                raise AssertionError("Tenant overcommit")
        all_waiting = {job["tenant"] for job in waiting} == set(TENANTS)
        for device_id,(job,_) in running.items():
            stranded += DEVICES[device_id]["allocatable_vram_bytes"]-job["vram"]
            for i,value in enumerate(amount(job)):
                tenant_time[job["tenant"]][i] += value
                if all_waiting:
                    all_backlogged[job["tenant"]][i] += value
        if waiting:
            incompatible_idle += sum(d["allocatable_vram_bytes"] for d in DEVICES if d["id"] not in running and not any(compatible(j,d) for j in waiting))
        tick += 1
        if tick > 10000:
            raise RuntimeError("Simulation progress bound exceeded")
    waits = {j["id"]:first[j["id"]]-j["arrival"] for j in jobs}
    by_priority = {p:sum(completion[j["id"]]<=j["deadline"] for j in jobs if j["priority"]==p)/sum(j["priority"]==p for j in jobs) for p in sorted({j["priority"] for j in jobs})}
    dominant = {tenant:dominant_score(values,CAPACITY,1) for tenant,values in tenant_time.items()}
    contested = {tenant:dominant_score(values,CAPACITY,1) for tenant,values in all_backlogged.items()}
    denominator=sum(contested.values())
    entitlement = {tenant: (contested[tenant]/denominator - TENANTS[tenant][0]/sum(v[0] for v in TENANTS.values())) if denominator else None for tenant in TENANTS}
    return dict(ordering=ordering,placement=placement,completed=len(completion),makespan_seconds=max(completion.values()),
        throughput_per_hour=len(completion)*3600/max(completion.values()), queue_wait_seconds=distribution(list(waits.values())),
        total_queue_wait_seconds=distribution(list(wait_sum.values())),deadline_attainment=sum(completion[j["id"]]<=j["deadline"] for j in jobs)/len(jobs),deadline_by_priority=by_priority,
        tenant_resource_seconds=tenant_time, all_backlogged_entitlement_deviation=entitlement,
        weighted_dominant_time_jain=jain([dominant[t]/TENANTS[t][0] for t in TENANTS]),
        starvation_jobs=sum(wait>=STARVATION for wait in wait_sum.values()), starvation_excess_seconds=sum(max(0,wait-STARVATION) for wait in wait_sum.values()),
        stranded_vram_gib_hours=stranded/3600,incompatible_idle_vram_gib_hours=incompatible_idle/3600,
        reservation_leaks=len(running),overcommit_violations=violations,injected_failures=len(failures),
        decision_microseconds=distribution(timing),decision_count=len(timing),attempts=attempts,
        outcomes=[dict(id=j["id"],first=first[j["id"]],completion=completion[j["id"]],total_wait=wait_sum[j["id"]]) for j in jobs])


def run_matrix():
    runs=[]
    for scenario in SCENARIOS:
        for seed in SEEDS:
            jobs=trace(seed,scenario)
            runs.append(dict(scenario=scenario,seed=seed,jobs=jobs,offered_gpu_load=sum(j["duration"] for j in jobs)/(4*SCENARIOS[scenario][0]),
                policies=[simulate_policy(jobs,*policy) for policy in POLICIES]))
    return dict(classification="simulation", seeds=SEEDS,scenarios=SCENARIOS,policies=POLICIES,devices=DEVICES,
        capacity=CAPACITY,tenants=TENANTS,aging_seconds=AGING,starvation_seconds=STARVATION,window_seconds=WINDOW,
        host=dict(python=platform.python_version(),machine=platform.machine(),os=platform.system()),runs=runs)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    result=run_matrix()
    with args.output.open("x") as stream:
        json.dump(result,stream,indent=2)
    for ordering,placement in POLICIES:
        rows=[p for run in result["runs"] for p in run["policies"] if (p["ordering"],p["placement"])==(ordering,placement)]
        print(ordering,placement,"runs",len(rows),"mean wait",round(statistics.mean(p["queue_wait_seconds"]["mean"] for p in rows),3),
            "deadline",round(statistics.mean(p["deadline_attainment"] for p in rows),4),"leaks",sum(p["reservation_leaks"] for p in rows))

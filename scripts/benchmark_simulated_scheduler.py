"""Seeded exclusive GPU placement simulation. No actual device access."""
import argparse
import json
import random
import statistics
import time
from pathlib import Path

def workload(seed, count):
    randomizer = random.Random(seed)
    jobs = []
    for index in range(count):
        arrival = randomizer.randrange(60)
        duration = randomizer.randrange(3, 15)
        jobs.append(dict(id=index, arrival=arrival, duration=duration,
                         vram=randomizer.choice([4, 8, 12, 16, 24, 40]),
                         cpu=randomizer.choice([1000, 2000, 4000]),
                         ram=randomizer.choice([4, 8, 16]),
                         precision=randomizer.choice(["fp16", "bf16"]),
                         priority=randomizer.randrange(4), fail=randomizer.random()<0.15,
                         deadline=arrival+duration+30))
    return sorted(jobs,key=lambda j:(j["arrival"],j["id"]))


def simulate(jobs, policy):
    devices = [
        dict(id=0,vram=40,cpu=8000,ram=32,precision=["fp16","bf16"]),
        dict(id=1,vram=12,cpu=2000,ram=8,precision=["fp16"]),
        dict(id=2,vram=24,cpu=4000,ram=16,precision=["fp16","bf16"]),
        dict(id=3,vram=16,cpu=4000,ram=16,precision=["fp16"]),
    ]
    running, waiting, first, completed, failed = {}, [], {}, {}, set()
    rejected, decisions, checks = [], [], 0
    occupied_seconds=reserved_gib_seconds=stranded_gib_seconds=fragmented_gib_seconds=0
    overcommit=0
    def compatible(job, device):
        return (job["vram"]<=device["vram"] and job["cpu"]<=device["cpu"]
                and job["ram"]<=device["ram"] and job["precision"] in device["precision"])
    pending=list(jobs)
    tick=0
    while pending or waiting or running:
        for gpu,(job,end) in list(running.items()):
            if end == tick:
                del running[gpu]
                if job["fail"] and job["id"] not in failed:
                    failed.add(job["id"])
                    waiting.append(job)
                else:
                    completed[job["id"]]=tick
        while pending and pending[0]["arrival"]==tick:
            job=pending.pop(0)
            if any(compatible(job,d) for d in devices):
                waiting.append(job)
            else:
                rejected.append(job["id"])
        waiting.sort(key=lambda j:(j["arrival"],j["id"]))
        for job in waiting[:]:
            start=time.perf_counter_ns()
            candidates=[d for d in devices if d["id"] not in running and compatible(job,d)]
            if policy=="best_fit":
                candidates.sort(key=lambda d:(d["vram"]-job["vram"],d["id"]))
            decisions.append(time.perf_counter_ns()-start)
            checks+=1
            if not candidates: continue
            device=candidates[0]
            if device["id"] in running or not compatible(job,device):
                overcommit+=1
                raise RuntimeError("Invalid simulated placement")
            first.setdefault(job["id"],tick)
            end=tick+(max(1,job["duration"]//2) if job["fail"] and job["id"] not in failed else job["duration"])
            running[device["id"]]=(job,end)
            waiting.remove(job)
        for gpu,(job,_) in running.items():
            occupied_seconds+=1
            reserved_gib_seconds+=job["vram"]
            stranded_gib_seconds+=devices[gpu]["vram"]-job["vram"]
        idle=[d for d in devices if d["id"] not in running]
        # Idle bytes that cannot fit any queued request at this tick.
        if waiting:
            fragmented_gib_seconds+=sum(d["vram"] for d in idle if not any(compatible(j,d) for j in waiting))
        tick+=1
        if tick>10000: raise RuntimeError("Simulation did not terminate")
    by_id={j["id"]:j for j in jobs}
    waits=[first[j]-by_id[j]["arrival"] for j in first]
    # Jain index of per-priority admitted fractions, among nonempty groups.
    rates=[sum(j["id"] in first for j in jobs if j["priority"]==p)/sum(j["priority"]==p for j in jobs)
           for p in sorted({j["priority"] for j in jobs})]
    return dict(policy=policy, jobs=len(jobs), admitted=len(first), completed=len(completed),
        rejected=len(rejected), admission_rate=len(first)/len(jobs), placement_rate=len(completed)/len(jobs),
        queue_wait_mean_seconds=statistics.mean(waits), queue_wait_max_seconds=max(waits),
        simulated_elapsed_seconds=tick-1, completed_per_simulated_hour=len(completed)*3600/max(1,tick-1),
        exclusive_device_hours=occupied_seconds/3600, reserved_vram_gib_hours=reserved_gib_seconds/3600,
        stranded_vram_gib_hours=stranded_gib_seconds/3600,
        incompatible_idle_vram_gib_hours=fragmented_gib_seconds/3600,
        jain_priority_admission_index=sum(rates)**2/(len(rates)*sum(r*r for r in rates)),
        deadline_attainment=sum(end<=by_id[j]["deadline"] for j,end in completed.items())/len(jobs),
        placement_checks=checks, mean_decision_microseconds=statistics.mean(decisions)/1000,
        injected_failures=len(failed), reservation_leaks=len(running), overcommit_violations=overcommit,
        devices=devices)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--seed",type=int,default=42)
    parser.add_argument("--count",type=int,default=80)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    jobs=workload(args.seed,args.count)
    results={"classification":"simulation", "seed":args.seed,"workloads":jobs,
             "results":[simulate(jobs,p) for p in ("first_fit","best_fit")]}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open("x") as stream: json.dump(results,stream,indent=2)
    print(json.dumps(results["results"],indent=2))

"""Bounded paired workload preemption simulation. No runtime or GPU calls."""
import argparse
import json
import math
import random
import statistics
from pathlib import Path

SEEDS = (11, 23, 42, 57, 101)
POLICIES = ("nonpreemptive", "restart_zero", "cooperative")
COUNT = 30
START = .8
STOP = .2
CHECKPOINT = .25
RESTORE = .05


def generate(seed):
    rng = random.Random(seed)
    for index in range(COUNT):
        low = rng.choice([32,48,64,96])
        high = rng.choice([4,8,12])
        every = rng.choice([4,8])
        step = rng.choice([.05,.1,.2,.3])
        # Arrival immediately after a completed optimizer update, deliberately
        # varying where it falls in the periodic-checkpoint interval.
        arrival_step = rng.randrange(max(1,low//5),max(2,4*low//5))
        yield dict(id=index,low_steps=low,high_steps=high,checkpoint_every=every,step_seconds=step,arrival_step=arrival_step)


def duration(steps, every, step):
    return steps*step + math.ceil(steps/every)*CHECKPOINT


def evaluate(trace,policy):
    low,high,every,step,arrival_step=(trace[k] for k in ("low_steps","high_steps","checkpoint_every","step_seconds","arrival_step"))
    arrival=START+arrival_step*step+(arrival_step//every)*CHECKPOINT
    baseline_low=START+duration(low,every,step)+STOP
    urgent_duration=START+duration(high,every,step)+STOP
    deadline=arrival+urgent_duration+3
    preserved=recomputed=interruptions=resumptions=0
    if policy=="nonpreemptive":
        urgent_start=baseline_low
        urgent_end=urgent_start+urgent_duration
        low_end=baseline_low
    elif policy=="restart_zero":
        urgent_start=arrival+STOP
        urgent_end=urgent_start+urgent_duration
        low_end=urgent_end+START+duration(low,every,step)+STOP
        recomputed=arrival_step
        interruptions=1
    else:
        boundary=min(low,math.ceil(arrival_step/every)*every)
        boundary_time=START+boundary*step+math.ceil(boundary/every)*CHECKPOINT
        wait=max(0,boundary_time-arrival)
        # Conservative decision rejects trivial or near-final remaining work.
        if low-boundary<=every or (low-arrival_step)*step<=wait+2:
            urgent_start=baseline_low
            urgent_end=urgent_start+urgent_duration
            low_end=baseline_low
        else:
            urgent_start=boundary_time+STOP
            urgent_end=urgent_start+urgent_duration
            low_end=urgent_end+START+RESTORE+duration(low-boundary,every,step)+STOP
            preserved=boundary
            interruptions=resumptions=1
    makespan=max(low_end,urgent_end)
    return dict(policy=policy, urgent_wait=urgent_start-arrival, urgent_completion=urgent_end-arrival,
        deadline_met=urgent_end<=deadline,low_completion=low_end,makespan=makespan,
        occupied_resource_seconds=makespan,preserved_updates=preserved,recomputed_updates=recomputed,
        interruptions=interruptions,resumptions=resumptions)


def summarize(values):
    ordered=sorted(values)
    return dict(mean=statistics.mean(values),p50=ordered[math.ceil(len(values)*.5)-1],p95=ordered[math.ceil(len(values)*.95)-1],maximum=ordered[-1])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    traces=[dict(seed=seed,trace=trace,results=[evaluate(trace,p) for p in POLICIES]) for seed in SEEDS for trace in generate(seed)]
    results={}
    for policy in POLICIES:
        rows=[row for trace in traces for row in trace["results"] if row["policy"]==policy]
        results[policy]={key:summarize([row[key] for row in rows]) for key in ("urgent_wait","urgent_completion","low_completion","makespan","occupied_resource_seconds","preserved_updates","recomputed_updates")}
        results[policy].update(deadline_attainment=sum(r["deadline_met"] for r in rows)/len(rows),interruptions=sum(r["interruptions"] for r in rows),resumptions=sum(r["resumptions"] for r in rows))
    with args.output.open("x") as stream:
        json.dump(dict(classification="simulated_single_cpu_slot",seeds=SEEDS,count_per_seed=COUNT,
            assumed_seconds=dict(start=START,stop=STOP,checkpoint=CHECKPOINT,restore=RESTORE),traces=traces,summary=results),stream,indent=2)
    print(json.dumps(results,indent=2))


if __name__=="__main__":
    main()

import { RotateCcw } from "lucide-react";
import { Status } from "@/components/ui/status";
import { duration } from "@/lib/format";
import { ticks, type Lane } from "@/lib/timeline";

const percent = (value: number, length: number) => `${(100 * value) / length}%`;

/** One lane per attempt on a common time axis: preparing (hatched), training (solid), checkpoints (diamonds). */
export function AttemptLanes({ lanes, length, label, animate }: { lanes: readonly Lane[]; length: number; label: string; animate?: boolean }) {
  return (
    <figure aria-label={label}>
      <div className="overflow-x-auto" tabIndex={0} role="group" aria-label={`${label}, scrollable`}>
        <div className="pr-5 sm:min-w-[34rem]">
          {lanes.map((lane, index) => {
            const end = lane.end ?? length;
            const begun = lane.ready ?? end;
            const color = index === 0 ? "text-ink" : "text-brand-mark";
            return (
              <div key={lane.key} className="grid items-center gap-x-3 gap-y-2 sm:grid-cols-[8.5rem_1fr] py-2">
                <div className="flex items-baseline gap-3 text-[0.8125rem] leading-snug sm:block"><p className="font-medium">{lane.label}</p><Status value={lane.outcome} className="text-xs text-soft" /></div>
                <div className="relative h-11">
                  <div className={animate ? "draw absolute inset-0" : "absolute inset-0"} style={{ "--delay": `${index * 700}ms` } as React.CSSProperties}>
                    <div className={`hatch absolute top-3.5 h-4 ${color} opacity-60`} style={{ left: percent(lane.start, length), width: percent(begun - lane.start, length) }} title={`Preparing: ${duration(begun - lane.start)}`} />
                    <div className={`absolute top-3.5 h-4 rounded-r-[3px] bg-current ${color}`} style={{ left: percent(begun, length), width: percent(Math.max(end - begun, length / 400), length) }} title={`Training: ${duration(end - begun)}`} />
                    {lane.checkpoints.map((item, place) => (
                      <span key={item.step} className="absolute top-3.5 h-4" style={{ left: percent(item.at, length) }} title={`Checkpoint at step ${item.step}, ${duration(item.at)}`}>
                        <span className="absolute left-0 top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rotate-45 border-2 border-surface bg-ink" />
                        {(lane.checkpoints.length <= 6 || place === lane.checkpoints.length - 1) && <span className="numeric absolute -top-4 left-0 -translate-x-1/2 text-[0.6875rem] text-soft">{item.step}</span>}
                      </span>
                    ))}
                  </div>
                  {lane.restored !== null && (
                    <span className="absolute top-8 flex items-center gap-1 whitespace-nowrap text-[0.6875rem] text-soft" style={{ left: percent(lane.start, length) }}><RotateCcw className="size-3" aria-hidden="true" />continues from step {lane.restored}</span>
                  )}
                </div>
              </div>
            );
          })}
          <div className="grid gap-x-3 sm:grid-cols-[8.5rem_1fr]"><span className="hidden sm:block" />
            <div className="relative h-6 border-t border-line-strong">
              {ticks(length).map((tick) => <span key={tick} className="numeric absolute top-1 -translate-x-1/2 max-sm:first:translate-x-0 max-sm:first:before:left-0 whitespace-nowrap text-[0.6875rem] text-faint before:absolute before:-top-1 before:left-1/2 before:h-1 before:w-px before:bg-line-strong" style={{ left: percent(tick, length) }}>{duration(tick)}</span>)}
            </div>
          </div>
        </div>
      </div>
      <figcaption className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-faint">
        <span className="flex items-center gap-1.5"><span className="hatch h-2.5 w-4 text-ink opacity-60" />Claimed, preparing</span>
        <span className="flex items-center gap-1.5"><span className="h-2.5 w-4 rounded-[2px] bg-ink" />Training</span>
        {lanes.some((lane) => lane.checkpoints.length) && <span className="flex items-center gap-1.5"><span className="ml-1 size-2 rotate-45 bg-ink" />Accepted checkpoint, with its step</span>}
      </figcaption>
    </figure>
  );
}

export interface StepRun { key: string; label: string; outcome: string; from: number; to: number; checkpoints: number[]; note?: string }

/** For runs that recorded steps but no clock times: which steps each run executed. */
export function StepLanes({ runs, label }: { runs: readonly StepRun[]; label: string }) {
  const length = Math.max(1, ...runs.map((run) => run.to));
  return (
    <figure aria-label={label}>
      <div className="overflow-x-auto" tabIndex={0} role="group" aria-label={`${label}, scrollable`}>
        <div className="pr-5 sm:min-w-[30rem]">
          {runs.map((run) => (
            <div key={run.key} className="grid items-center gap-x-3 gap-y-2 sm:grid-cols-[8.5rem_1fr] py-1.5">
              <div className="flex items-baseline gap-3 text-[0.8125rem] leading-snug sm:block"><p className="font-medium">{run.label}</p><Status value={run.outcome} className="text-xs text-soft" /></div>
              <div className="relative h-9">
                <div className="absolute inset-x-0 top-[1.375rem] h-px bg-line" />
                <div className={`absolute top-4 h-3 rounded-[2px] bg-current ${run.from > 0 ? "text-brand-mark" : "text-ink"}`} style={{ left: percent(run.from, length), width: percent(run.to - run.from, length) }} title={`Steps ${run.from} to ${run.to}`} />
                {run.checkpoints.map((step) => <span key={step} className="absolute top-4 h-3" style={{ left: percent(step, length) }} title={`Checkpoint at step ${step}`}>
                  <span className="absolute left-0 top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rotate-45 border-2 border-surface bg-ink" /><span className="numeric absolute -top-4 left-0 -translate-x-1/2 text-[0.6875rem] text-soft">{step}</span></span>)}
              </div>
            </div>
          ))}
          <div className="grid gap-x-3 sm:grid-cols-[8.5rem_1fr]"><span className="hidden sm:block" />
            <div className="relative h-6 border-t border-line-strong">
              {ticks(length).filter(Number.isInteger).map((tick) => <span key={tick} className="numeric absolute top-1 -translate-x-1/2 max-sm:first:translate-x-0 text-[0.6875rem] text-faint" style={{ left: percent(tick, length) }}>{tick}</span>)}
            </div>
          </div>
        </div>
      </div>
      <figcaption className="mt-1 text-xs text-faint">Optimizer steps executed by each run. Diamonds are saved checkpoints. The start times of these runs were not recorded, so there is no time axis.</figcaption>
    </figure>
  );
}

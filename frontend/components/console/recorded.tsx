import type { Schemas } from "@/lib/api";
import type { Lane } from "@/lib/timeline";

/** Lanes of a recorded drill. Checkpoint times were not recorded, so the steps are named and not placed on the time axis. */
export function recordedLanes(timeline: Schemas["RecordedTimeline"]): { lanes: Lane[]; length: number } {
  const lanes = timeline.attempts.map((item): Lane => ({
    key: String(item.fencing_token), label: `Attempt ${item.fencing_token}, ${item.place}`, outcome: item.outcome === "succeeded" ? "succeeded" : "interrupted",
    start: item.start_seconds, ready: item.ready_seconds ?? null, end: item.end_seconds, restored: item.restored_step ?? null, checkpoints: [],
  }));
  return { lanes, length: Math.max(...lanes.map((lane) => lane.end ?? 0), ...timeline.events.map((event) => event.seconds)) };
}

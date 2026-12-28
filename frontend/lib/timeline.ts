import type { components } from "./api-types";

type Schemas = components["schemas"];
export interface Lane {
  key: string; label: string; outcome: string; start: number; ready: number | null; end: number | null; restored: number | null;
  checkpoints: { at: number; step: number }[]; steps?: string;
}
export interface Lanes { lanes: Lane[]; length: number; missing: number; origin: string | null }

/** Attempts as lanes in seconds since the first recorded claim. An attempt without a recorded start is counted as missing, never guessed. */
export function attemptLanes(attempts: readonly Schemas["Attempt"][], checkpoints: readonly Schemas["Checkpoint"][]): Lanes {
  const known = attempts.filter((attempt) => attempt.claimed_at);
  const origin = known.map((attempt) => attempt.claimed_at!).sort()[0] ?? null;
  if (!origin) return { lanes: [], length: 0, missing: attempts.length, origin };
  const zero = Date.parse(origin);
  const at = (time: string | null | undefined) => (time ? (Date.parse(time) - zero) / 1000 : null);
  const lanes = known.map((attempt): Lane => {
    const saved = checkpoints.filter((item) => item.attempt_id === attempt.id).map((item) => ({ at: at(item.created_at)!, step: item.step })).sort((a, b) => a.at - b.at);
    return { key: attempt.id, label: `Attempt ${attempt.fencing_token ?? "?"}`, outcome: attempt.state, start: at(attempt.claimed_at)!, ready: at(attempt.ready_at), end: at(attempt.ended_at), restored: attempt.restore_step || null, checkpoints: saved };
  }).sort((a, b) => a.start - b.start);
  const length = Math.max(0.001, ...lanes.flatMap((lane) => [lane.end ?? lane.start, lane.ready ?? 0, ...lane.checkpoints.map((item) => item.at)]));
  return { lanes, length, missing: attempts.length - known.length, origin };
}

/** Round tick positions: 1, 2 or 5 times a power of ten. */
export function ticks(length: number, wanted = 6): number[] {
  const rough = length / wanted, power = 10 ** Math.floor(Math.log10(rough));
  const size = [1, 2, 5, 10].map((factor) => factor * power).find((value) => value >= rough)!;
  return Array.from({ length: Math.floor(length / size + 1e-9) + 1 }, (_, index) => Number((index * size).toPrecision(12)));
}

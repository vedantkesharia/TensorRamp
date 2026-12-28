import type { components } from "./api-types";

export type Run = components["schemas"]["RunMetrics"];

/** The first import format has no stage. A run that starts above zero is a continuation in every format. */
export function stage(run: Pick<Run, "stage" | "starting_step" | "status">): "smoke" | "uninterrupted" | "interrupted" | "resumed" {
  if (run.stage) return run.stage;
  if ((run.starting_step ?? 0) > 0) return "resumed";
  return run.status === "interrupted" ? "interrupted" : "uninterrupted";
}

export const pick = (runs: readonly Run[], name: ReturnType<typeof stage>) => runs.find((run) => stage(run) === name) ?? null;

/** Loss of several runs on one step axis. A resumed run carries the history of its checkpoint; only its own steps are shown. */
export function losses(runs: readonly { key: string; run: Run | null }[]): Record<string, number | null>[] {
  const rows = new Map<number, Record<string, number | null>>();
  for (const { key, run } of runs) for (const point of run?.history ?? []) {
    if (point.step === undefined || point.loss === undefined || point.step <= (run?.starting_step ?? 0)) continue;
    const row = rows.get(point.step) ?? { step: point.step };
    row[key] = point.loss;
    rows.set(point.step, row);
  }
  return [...rows.values()].sort((a, b) => a.step! - b.step!);
}

/** Paths of the configuration values that differ, for example "training_config.precision". */
export function differences(a: unknown, b: unknown, path = ""): { path: string; a: string; b: string }[] {
  if (a && b && typeof a === "object" && typeof b === "object" && !Array.isArray(a) && !Array.isArray(b)) {
    const left = a as Record<string, unknown>, right = b as Record<string, unknown>;
    return [...new Set([...Object.keys(left), ...Object.keys(right)])].sort().flatMap((key) => differences(left[key], right[key], path ? `${path}.${key}` : key));
  }
  const text = (value: unknown) => (value === undefined ? "–" : typeof value === "string" ? value : JSON.stringify(value));
  return text(a) === text(b) ? [] : [{ path, a: text(a), b: text(b) }];
}

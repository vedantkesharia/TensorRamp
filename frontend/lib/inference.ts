import { median } from "./format.ts";
import type { components } from "./api-types";

export type Cell = components["schemas"]["Cell"];
export interface Spread { median: number; low: number; high: number; repeats: number }

/** Median and range over the completed repeats. Null when any repeat has no value, for example a p99 from too few requests. */
export function spread(cells: readonly Cell[], metric: string, where: Partial<Pick<Cell, "server" | "target" | "concurrency">>): Spread | null {
  const chosen = cells.filter((cell) => cell.state === "complete" && Object.entries(where).every(([key, value]) => cell[key as keyof Cell] === value));
  const values = chosen.map((cell) => cell.metrics[metric]).filter((value): value is number => typeof value === "number");
  if (values.length === 0 || values.length < chosen.length) return null;
  return { median: median(values)!, low: Math.min(...values), high: Math.max(...values), repeats: values.length };
}

export const levels = (cells: readonly Cell[]) => [...new Set(cells.map((cell) => cell.concurrency))].sort((a, b) => a - b);

/** "+4.2%" or "3.1×", whichever people read more easily. */
export function relation(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "–";
  if (ratio >= 1.5 || ratio <= 0.67) return `${ratio.toFixed(2)}×`;
  const percent = (ratio - 1) * 100;
  return `${percent < 0 ? "−" : "+"}${Math.abs(percent).toFixed(1)}%`;
}

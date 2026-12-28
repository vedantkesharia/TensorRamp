import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface Series { key: string; name: string; color: string; dash?: string; width?: number }

export function Legend({ series, shape = "line", className }: { series: readonly Series[]; shape?: "line" | "box"; className?: string }) {
  if (series.length < 2) return null;
  return (
    <ul className={cn("flex flex-wrap gap-x-4 gap-y-1 text-xs text-soft", className)}>
      {series.map((item) => (
        <li key={item.key} className="flex items-center gap-1.5">
          {shape === "box" ? <span className="size-2.5 rounded-[2px]" style={{ background: item.color }} /> : (
            <svg width="18" height="6" aria-hidden="true"><line x1="0" x2="18" y1="3" y2="3" stroke={item.color} strokeWidth={item.width ?? 2} strokeDasharray={item.dash} /></svg>
          )}
          {item.name}
        </li>
      ))}
    </ul>
  );
}

/** Tooltip box shared by all charts. */
export function Hover({ title, rows }: { title: ReactNode; rows: { name: string; value: ReactNode; color?: string }[] }) {
  return (
    <div className="rounded-md border border-line-strong bg-surface px-2.5 py-2 text-xs shadow-sm">
      <p className="mb-1 font-medium">{title}</p>
      <table><tbody>{rows.map((row) => (
        <tr key={row.name}>
          <td className="pr-3 text-soft">{row.color && <span className="mr-1.5 inline-block size-2 rounded-[2px]" style={{ background: row.color }} />}{row.name}</td>
          <td className="numeric text-right font-medium">{row.value}</td>
        </tr>
      ))}</tbody></table>
    </div>
  );
}
export const axis = { tick: { fill: "var(--faint)", fontSize: 11, fontFamily: "var(--font-sans)" }, axisLine: { stroke: "var(--line-strong)" }, tickLine: false } as const;

import type { ReactNode } from "react";
import { count } from "@/lib/format";

/** Labelled counts with a proportional bar. One measure, one colour. */
export function Bars({ rows, label, format = count }: { rows: readonly { key: string; name: ReactNode; value: number; note?: ReactNode }[]; label: string; format?: (value: number) => string }) {
  const top = Math.max(1e-9, ...rows.map((row) => row.value));
  return (
    <ul aria-label={label} className="space-y-1.5 text-[0.8125rem]">
      {rows.map((row) => (
        <li key={row.key} className="grid grid-cols-[minmax(0,11rem)_1fr_auto] items-center gap-3">
          <span className="truncate">{row.name}</span>
          <span className="h-2 rounded-[2px] bg-sunken"><span className="block h-full rounded-[2px] bg-soft" style={{ width: `${Math.max(0.6, (100 * row.value) / top)}%` }} /></span>
          <span className="numeric text-right font-medium">{format(row.value)}{row.note && <span className="ml-1.5 font-normal text-faint">{row.note}</span>}</span>
        </li>
      ))}
    </ul>
  );
}

/** Used against total. */
export function Meter({ used, total, label }: { used: number; total: number | null | undefined; label: string }) {
  const share = total ? Math.min(1, used / total) : 0;
  return (
    <span role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={total ?? 0} aria-valuenow={used} className="block h-1.5 w-full min-w-16 overflow-hidden rounded-[2px] bg-sunken">
      <span className="block h-full bg-soft" style={{ width: `${share * 100}%` }} />
    </span>
  );
}

/** Several systems on one 0 to 100% scale per row. */
export function DotRows({ rows, series, label }: { rows: readonly { name: string; values: Record<string, number | null> }[]; series: readonly { key: string; name: string; color: string; hollow?: boolean }[]; label: string }) {
  return (
    <figure aria-label={label} className="text-[0.8125rem]">
      <ul className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-soft">
        {series.map((item) => <li key={item.key} className="flex items-center gap-1.5"><span className="size-2.5 rounded-full border-2" style={{ borderColor: item.color, background: item.hollow ? "transparent" : item.color }} />{item.name}</li>)}
      </ul>
      {rows.map((row) => (
        <div key={row.name} className="grid grid-cols-[8.5rem_1fr] items-center gap-4 py-1.5 pr-3">
          <span className="text-soft">{row.name}</span>
          <span className="relative h-4">
            <span className="absolute inset-x-0 top-1/2 h-px bg-line-strong" />
            {series.map((item, index) => {
              const value = row.values[item.key];
              if (value === null || value === undefined) return null;
              return <span key={item.key} tabIndex={0} role="img" aria-label={`${row.name}, ${item.name}: ${(value * 100).toFixed(1)}%`} title={`${item.name}: ${(value * 100).toFixed(1)}%`}
                className="absolute size-3 -translate-x-1/2 rounded-full border-2" style={{ left: `${value * 100}%`, top: `${1 + index * 2.5}px`, borderColor: item.color, background: item.hollow ? "var(--surface)" : item.color }} />;
            })}
          </span>
        </div>
      ))}
      <div className="grid grid-cols-[8.5rem_1fr] gap-4 pr-3"><span /><div className="numeric flex justify-between text-[0.6875rem] text-faint"><span>0%</span><span>50%</span><span>100%</span></div></div>
    </figure>
  );
}

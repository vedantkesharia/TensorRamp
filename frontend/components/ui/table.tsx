import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface Column<T> { head: ReactNode; cell: (row: T) => ReactNode; numeric?: boolean; className?: string }

/** Scrolls sideways inside its own box on narrow screens. The first column names the row. */
export function Table<T>({ caption, columns, rows, rowKey, empty, compact }: {
  caption: string; columns: Column<T>[]; rows: readonly T[]; rowKey: (row: T) => string | number; empty?: ReactNode; compact?: boolean;
}) {
  if (rows.length === 0 && empty) return <>{empty}</>;
  return (
    <div className="relative overflow-x-auto" tabIndex={0} role="region" aria-label={caption}>
      <table className="w-full border-collapse text-[0.8125rem]">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-line">
            {columns.map((column, index) => (
              <th key={index} scope="col" className={cn("whitespace-nowrap px-3 py-2 text-left text-xs font-medium text-faint first:pl-4 last:pr-4", column.numeric && "text-right", column.className)}>{column.head}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)} className="border-b border-line last:border-0 hover:bg-sunken/50">
              {columns.map((column, index) => {
                const Cell = index === 0 ? "th" : "td";
                return (
                  <Cell key={index} {...(index === 0 ? { scope: "row" as const } : {})} className={cn("px-3 text-left align-middle font-normal first:pl-4 last:pr-4", compact ? "py-1.5" : "py-2.5", column.numeric && "numeric whitespace-nowrap text-right", column.className)}>{column.cell(row)}</Cell>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

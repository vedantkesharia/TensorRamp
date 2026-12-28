"use client";
import { ChevronDown, ChevronLeft, ChevronRight } from "lucide-react";
import { useId } from "react";
import { cn } from "@/lib/cn";
import { count } from "@/lib/format";
import { Button } from "./button";

export type Option = readonly [value: string, label: string];

export function Select({ label, value, options, onChange, hideLabel }: { label: string; value: string; options: readonly Option[]; onChange: (value: string) => void; hideLabel?: boolean }) {
  const id = useId();
  return (
    <div className="flex items-center gap-1.5">
      <label htmlFor={id} className={hideLabel ? "sr-only" : "text-xs text-faint"}>{label}</label>
      <span className="relative">
        <select id={id} value={value} onChange={(event) => onChange(event.target.value)} className="h-8 max-w-60 appearance-none truncate rounded-md border border-line-strong bg-surface pl-2.5 pr-7 text-[0.8125rem] hover:border-ink">
          {options.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select>
        <ChevronDown className="pointer-events-none absolute right-2 top-1/2 size-3.5 -translate-y-1/2 text-faint" aria-hidden="true" />
      </span>
    </div>
  );
}

/** A small set of views of the same data. */
export function Choice({ label, value, options, onChange }: { label: string; value: string; options: readonly Option[]; onChange: (value: string) => void }) {
  return (
    <div role="group" aria-label={label} className="flex w-fit max-w-full overflow-x-auto rounded-md border border-line-strong bg-surface p-0.5">
      {options.map(([key, name]) => (
        <button key={key} type="button" aria-pressed={key === value} onClick={() => onChange(key)}
          className={cn("h-7 whitespace-nowrap rounded-sm px-2.5 text-[0.8125rem] transition-colors", key === value ? "bg-ink font-medium text-on-ink" : "text-soft hover:text-ink")}>{name}</button>
      ))}
    </div>
  );
}

export function Pager({ shown, total, minimum, start, hasNext, onBack, onNext }: {
  shown: number; total: number; minimum: boolean; start: number; hasNext: boolean; onBack: () => void; onNext: () => void;
}) {
  return (
    <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-2 text-[0.8125rem] text-faint">
      <span className="numeric" aria-live="polite">{shown ? `${count(start + 1)}–${count(start + shown)} of ${minimum ? "more than " : ""}${count(total)}` : "No rows"}</span>
      <span className="flex gap-1.5">
        <Button onClick={onBack} disabled={start === 0} aria-label="Previous page"><ChevronLeft /></Button>
        <Button onClick={onNext} disabled={!hasNext} aria-label="Next page"><ChevronRight /></Button>
      </span>
    </div>
  );
}

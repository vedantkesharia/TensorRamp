"use client";
import { RefreshCw, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { useNow, type Loaded } from "@/lib/api";
import { ago, utc } from "@/lib/format";

/** Title of a page with the time of its data. If refreshing fails, it says that the numbers below are old. */
export function PageHead({ title, children, source, asOf }: { title: ReactNode; children?: ReactNode; source?: Loaded<unknown>; asOf?: string | null }) {
  const now = useNow();
  return (
    <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-2 pb-1">
      <div className="min-w-0"><h1 className="heading text-[1.5rem] leading-tight">{title}</h1>{children && <div className="mt-1 max-w-[76ch] text-soft">{children}</div>}</div>
      {source && (
        <div className="flex items-center gap-2 text-xs text-faint">
          {source.problem && source.data ? <span role="status" className="flex items-center gap-1.5 text-warn"><TriangleAlert className="size-3.5" aria-hidden="true" />Refresh failed. Data from {ago(source.receivedAt ? new Date(source.receivedAt).toISOString() : null, now)}.</span>
            : asOf && <time dateTime={asOf} title={utc(asOf)} className="numeric">As of {utc(asOf).slice(11)}</time>}
          <Button variant="quiet" size="icon" onClick={source.refresh} aria-label="Refresh"><RefreshCw /></Button>
        </div>
      )}
    </header>
  );
}

import { CircleSlash2, Unplug } from "lucide-react";
import type { ReactNode } from "react";
import type { Problem } from "@/lib/api";
import { Button } from "./button";

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex items-start gap-3 px-4 py-5 text-[0.8125rem]">
      <CircleSlash2 className="mt-0.5 size-4 shrink-0 text-faint" aria-hidden="true" />
      <div><p className="font-medium">{title}</p>{children && <div className="mt-0.5 max-w-[68ch] text-faint">{children}</div>}</div>
    </div>
  );
}

const help: Record<string, string> = {
  console_api_unavailable: "Start it with: sh scripts/tensorramp.sh start",
  database_unavailable: "Check that the PostgreSQL container is running. No data was changed.",
  not_found: "The record does not exist in this registry.",
};

export function Failure({ problem, retry }: { problem: Problem; retry?: () => void }) {
  return (
    <div role="alert" className="flex items-start gap-3 px-4 py-5 text-[0.8125rem]">
      <Unplug className="mt-0.5 size-4 shrink-0 text-bad" aria-hidden="true" />
      <div>
        <p className="font-medium">{problem.message}</p>
        {help[problem.code] && <p className="mt-0.5 text-faint">{help[problem.code]}</p>}
        {retry && <Button className="mt-3" onClick={retry}>Try again</Button>}
      </div>
    </div>
  );
}

export function Loading({ rows = 4, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div role="status" className="space-y-2.5 px-4 py-4">
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, index) => <div key={index} className="h-4 animate-pulse rounded-sm bg-sunken" style={{ width: `${92 - ((index * 17) % 38)}%` }} />)}
    </div>
  );
}

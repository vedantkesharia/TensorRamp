"use client";
import { Table } from "@/components/ui/table";
import { Status } from "@/components/ui/status";
import type { Schemas } from "@/lib/api";
import { JobId, When } from "./tables";

/** One line per recovered job. */
export function AttemptsSummary({ rows, empty }: { rows: readonly Schemas["Recovery"][]; empty: React.ReactNode }) {
  return <Table caption="Recovered jobs" compact rows={rows} rowKey={(row) => row.job.id} empty={empty} columns={[
    { head: "Job", cell: (row) => <JobId value={row.job.id} /> },
    { head: "Attempts", cell: (row) => <span className="flex flex-wrap gap-x-3">{row.attempts.slice(0, 4).map((item) => <Status key={item.id} value={item.state} />)}{row.attempts.length > 4 && <span className="text-faint">and {row.attempts.length - 4} more</span>}</span> },
    { head: "Updates kept", numeric: true, cell: (row) => row.kept_updates ?? "–" },
    { head: "Created", cell: (row) => <When value={row.job.created_at} /> },
  ]} />;
}

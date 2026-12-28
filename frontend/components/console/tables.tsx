"use client";
import Link from "next/link";
import { Meter } from "@/components/charts/bars";
import { Status } from "@/components/ui/status";
import { Table, type Column } from "@/components/ui/table";
import { useNow, type Schemas } from "@/lib/api";
import { ago, between, bytes, cores, duration, short, utc, words } from "@/lib/format";

/** Tables used on more than one page. */

export const Id = ({ value, href }: { value: string; href?: string }) =>
  href ? <Link href={href} title={value} className="font-mono text-xs text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink">{short(value)}</Link> : <span title={value} className="font-mono text-xs">{short(value)}</span>;
export const JobId = ({ value }: { value: string }) => <Id value={value} href={`/console/jobs/${value}`} />;

export function When({ value }: { value: string | null | undefined }) {
  const now = useNow(30_000);
  return value ? <time dateTime={value} title={utc(value)} className="whitespace-nowrap text-soft">{ago(value, now)}</time> : <span className="text-faint">–</span>;
}
const Reason = ({ value }: { value: string | null | undefined }) => <span className="text-soft">{value ? words(value) : "–"}</span>;
export const methods: Record<string, string> = { full: "Full training", lora: "LoRA", qlora: "QLoRA" };
export const modelName = (model: string | null | undefined) => model?.split("/").at(-1) ?? "–";

export function JobsTable({ rows, empty, compact }: { rows: readonly Schemas["JobSummary"][]; empty: React.ReactNode; compact?: boolean }) {
  const columns: Column<Schemas["JobSummary"]>[] = [
    { head: "Job", cell: (row) => <JobId value={row.id} /> },
    { head: "Status", cell: (row) => <Status value={row.status} /> },
    { head: "Model", cell: (row) => <span className="block max-w-64 truncate" title={row.model ?? undefined}>{modelName(row.model)}</span> },
    { head: "Method", cell: (row) => <span className="whitespace-nowrap text-soft">{row.method ? methods[row.method] ?? row.method : "–"}{row.device ? ` on ${row.device === "cuda" ? "GPU" : row.device.toUpperCase()}` : ""}</span> },
    { head: "Checkpointed steps", numeric: true, cell: (row) => row.origin === "managed" && row.steps_planned ? (
      <span className="inline-flex w-36 items-center gap-2"><Meter used={row.steps_checkpointed ?? 0} total={row.steps_planned} label={`Checkpointed steps of job ${short(row.id)}`} />{row.steps_checkpointed ?? 0}/{row.steps_planned}</span>) : <span className="text-faint">{row.steps_planned ? `${row.steps_planned} planned` : "–"}</span> },
    ...(compact ? [] : [{ head: "Attempts", numeric: true, cell: (row: Schemas["JobSummary"]) => (row.origin === "managed" ? `${row.attempts}${row.preemptions ? `, ${row.preemptions} preempted` : ""}` : "–") }]),
    { head: "Created", cell: (row) => <When value={row.created_at} /> },
  ];
  return <Table caption="Training jobs" columns={columns} rows={rows} rowKey={(row) => row.id} empty={empty} compact={compact} />;
}

export function AttemptsTable({ rows, empty }: { rows: readonly Schemas["Attempt"][]; empty: React.ReactNode }) {
  return <Table caption="Attempts" rows={rows} rowKey={(row) => row.id} empty={empty} columns={[
    { head: "Fencing token", cell: (row) => <span className="numeric font-mono">{row.fencing_token ?? "–"}</span> },
    { head: "Outcome", cell: (row) => <Status value={row.state} /> },
    { head: "Reason", cell: (row) => <Reason value={row.failure_reason} /> },
    { head: "Worker", cell: (row) => row.worker_id ? <span className="whitespace-nowrap"><Id value={row.worker_id} />{row.simulated !== null && <span className="ml-1.5 text-faint">{row.simulated ? "simulated" : "real process"}</span>}</span> : "–" },
    { head: "Claimed", cell: (row) => <When value={row.claimed_at} /> },
    { head: "Preparing", numeric: true, cell: (row) => duration(between(row.claimed_at, row.ready_at)) },
    { head: "Training", numeric: true, cell: (row) => duration(between(row.ready_at, row.ended_at)) },
    { head: "Restored step", numeric: true, cell: (row) => row.restore_step || "–" },
    { head: "Restore", numeric: true, cell: (row) => (row.restore_step ? duration(row.restore_seconds) : "–") },
    { head: "Last checkpoint", numeric: true, cell: (row) => row.last_checkpoint_step ?? "–" },
  ]} />;
}

export function CheckpointsTable({ rows, empty, showJob }: { rows: readonly Schemas["Checkpoint"][]; empty: React.ReactNode; showJob?: boolean }) {
  return <Table caption="Checkpoints" compact rows={rows} rowKey={(row) => row.id} empty={empty} columns={[
    { head: "Checkpoint", cell: (row) => <Id value={row.id} /> },
    ...(showJob ? [{ head: "Job", cell: (row: Schemas["Checkpoint"]) => <JobId value={row.job_id} /> }] : []),
    { head: "Step", numeric: true, cell: (row) => <>{row.step}{row.is_latest && <span className="ml-1.5 text-faint">latest</span>}</> },
    { head: "Follows step", numeric: true, cell: (row) => row.parent_step ?? "start" },
    { head: "Fencing token", numeric: true, cell: (row) => row.fencing_token },
    { head: "Files", numeric: true, cell: (row) => row.files },
    { head: "Size", numeric: true, cell: (row) => bytes(row.bytes) },
    { head: "Metadata hash", cell: (row) => <Id value={row.metadata_sha256} /> },
    { head: "Accepted", cell: (row) => <When value={row.created_at} /> },
  ]} />;
}

export function ReservationsTable({ rows, empty, showJob }: { rows: readonly Schemas["Reservation"][]; empty: React.ReactNode; showJob?: boolean }) {
  return <Table caption="Reservations" compact rows={rows} rowKey={(row) => row.id} empty={empty} columns={[
    { head: "Reservation", cell: (row) => <Id value={row.id} /> },
    ...(showJob ? [{ head: "Job", cell: (row: Schemas["Reservation"]) => <JobId value={row.job_id} /> }] : []),
    { head: "Occupancy", cell: (row) => <Status value={row.occupancy} /> },
    { head: "Hardware", cell: (row) => <Status value={row.classification} /> },
    { head: "Worker", cell: (row) => <Id value={row.worker_id} /> },
    { head: "CPU cores", numeric: true, cell: (row) => cores(row.cpu_millicores) },
    { head: "Memory", numeric: true, cell: (row) => bytes(row.ram_bytes) },
    { head: "GPU", cell: (row) => row.gpu ? <span className="whitespace-nowrap font-mono text-xs">{row.gpu}{row.classification === "simulated" && <span className="ml-1.5 font-sans text-faint">simulated</span>}</span> : <span className="text-faint">none</span> },
    { head: "Reserved", cell: (row) => <When value={row.reserved_at} /> },
    { head: "Held for", numeric: true, cell: (row) => duration(between(row.reserved_at, row.released_at)) },
    { head: "Release reason", cell: (row) => <Reason value={row.release_reason} /> },
  ]} />;
}

export function DispatchesTable({ rows, empty, showJob }: { rows: readonly Schemas["Dispatch"][]; empty: React.ReactNode; showJob?: boolean }) {
  return <Table caption="Dispatches" compact rows={rows} rowKey={(row) => row.id} empty={empty} columns={[
    { head: "Dispatch", cell: (row) => <Id value={row.id} /> },
    ...(showJob ? [{ head: "Job", cell: (row: Schemas["Dispatch"]) => <JobId value={row.job_id} /> }] : []),
    { head: "State", cell: (row) => <Status value={row.state} /> },
    { head: "Delivery", cell: (row) => (row.remote ? "Remote worker" : "Local process") },
    { head: "Worker", cell: (row) => <Id value={row.worker_id} /> },
    { head: "Fencing token", numeric: true, cell: (row) => row.fencing_token ?? "–" },
    { head: "Worker epoch", numeric: true, cell: (row) => row.epoch },
    { head: "Created", cell: (row) => <When value={row.created_at} /> },
    { head: "Acknowledged after", numeric: true, cell: (row) => duration(between(row.created_at, row.acknowledged_at)) },
  ]} />;
}

export function PreemptionsTable({ rows, empty }: { rows: readonly Schemas["Preemption"][]; empty: React.ReactNode }) {
  return <Table caption="Preemptions" compact rows={rows} rowKey={(row) => row.id} empty={empty} columns={[
    { head: "Paused job", cell: (row) => <JobId value={row.victim_job_id} /> },
    { head: "Made room for", cell: (row) => row.requester_job_id ? <JobId value={row.requester_job_id} /> : <span className="text-faint">Job of another tenant</span> },
    { head: "State", cell: (row) => <Status value={row.state} /> },
    { head: "Reason", cell: (row) => <Reason value={row.reason} /> },
    { head: "Checkpoint step", numeric: true, cell: (row) => row.checkpoint_step ?? "–" },
    { head: "To checkpoint", numeric: true, cell: (row) => duration(between(row.requested_at, row.checkpoint_accepted_at)) },
    { head: "To confirmed end", numeric: true, cell: (row) => duration(between(row.requested_at, row.termination_confirmed_at)) },
    { head: "To completed", numeric: true, cell: (row) => duration(between(row.requested_at, row.completed_at)) },
    { head: "Requested", cell: (row) => <When value={row.requested_at} /> },
  ]} />;
}

function details(event: Schemas["Event"]): string {
  // Long identifiers and the event's own time are left out: the job column and the attempt table already carry them.
  return Object.entries(event.details).filter(([key, value]) => value !== null && typeof value !== "object" && !key.endsWith("_id") && !key.endsWith("_at")).slice(0, 5)
    .map(([key, value]) => key.endsWith("_bytes") && typeof value === "number" ? `${words(key.slice(0, -6))} ${bytes(value)}` : `${words(key).toLowerCase()}: ${typeof value === "number" && !Number.isInteger(value) ? value.toFixed(3) : typeof value === "string" ? value.replaceAll("_", " ") : String(value)}`).join("; ");
}

export function EventsTable({ rows, empty, showJob }: { rows: readonly Schemas["Event"][]; empty: React.ReactNode; showJob?: boolean }) {
  return <Table caption="Scheduler events" compact rows={rows} rowKey={(row) => row.id} empty={empty} columns={[
    { head: "Event", cell: (row) => <span className="whitespace-nowrap font-medium">{words(row.kind)}</span> },
    ...(showJob ? [{ head: "Job", cell: (row: Schemas["Event"]) => <JobId value={row.job_id} /> }] : []),
    { head: "Details", cell: (row) => <span className="block max-w-xl truncate text-faint" title={details(row)}>{details(row) || "–"}</span> },
    { head: "Time (UTC)", cell: (row) => <time dateTime={row.occurred_at} className="numeric whitespace-nowrap font-mono text-xs text-soft">{new Date(row.occurred_at).toISOString().slice(0, 23).replace("T", " ")}</time> },
  ]} />;
}

export const total = (counts: readonly Schemas["Count"][], ...keys: string[]) => counts.filter((item) => keys.length === 0 || keys.includes(item.key)).reduce((sum, item) => sum + item.count, 0);

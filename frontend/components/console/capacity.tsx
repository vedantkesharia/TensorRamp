"use client";
import { Meter } from "@/components/charts/bars";
import { Empty } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import type { Schemas } from "@/lib/api";
import { bytes, cores, count } from "@/lib/format";

/** Capacity that can be used now. `brief` fits half a page and leaves out stale records; quarantined capacity is shown as soon as there is some. Physical and simulated hardware are separate rows and are never added together. */
export function CapacityTable({ capacity, brief }: { capacity: Schemas["Capacity"]; brief?: boolean }) {
  const rows = (["physical", "simulated"] as const).map((kind) => {
    const usable = capacity.inventory.find((row) => row.classification === kind && row.usable);
    const recorded = capacity.inventory.filter((row) => row.classification === kind).reduce((sum, row) => sum + row.workers, 0);
    const held = capacity.occupancy.filter((row) => row.classification === kind && row.occupancy !== "stale");
    const sum = (key: "cpu_millicores" | "ram_bytes" | "gpus") => held.reduce((all, row) => all + row[key], 0);
    return { kind, usable, recorded, cpu: sum("cpu_millicores"), ram: sum("ram_bytes"), gpus: sum("gpus"), stale: capacity.occupancy.filter((row) => row.classification === kind && row.occupancy === "stale").reduce((all, row) => all + row.reservations, 0), quarantined: held.filter((row) => row.occupancy === "quarantined").reduce((all, row) => all + row.reservations, 0) };
  });
  type Row = (typeof rows)[number];
  if (rows.every((row) => row.recorded === 0)) return <Empty title="No worker has registered">Capacity appears here when a worker sends its first heartbeat. Imported experiments do not add capacity.</Empty>;
  const used = (value: number, all: number | undefined, format: (value: number) => string, label: string) => (
    <span className="inline-block w-24 align-middle"><span className="mb-1 block">{all ? `${format(value)} of ${format(all)}` : "none usable"}</span><Meter used={value} total={all} label={label} /></span>
  );
  return <Table caption="Usable capacity" rows={rows} rowKey={(row) => row.kind} columns={[
    { head: "Hardware", cell: (row) => <Status value={row.kind} /> },
    { head: "Usable workers", numeric: true, cell: (row) => <>{count(row.usable?.workers ?? 0)}<span className="text-faint"> of {count(row.recorded)} known</span></> },
    { head: brief ? "CPU cores" : "CPU cores reserved", numeric: true, cell: (row) => used(row.cpu, row.usable?.cpu_millicores, cores, `${row.kind} CPU reserved`) },
    { head: brief ? "Memory" : "Memory reserved", numeric: true, cell: (row) => used(row.ram, row.usable?.ram_bytes, bytes, `${row.kind} memory reserved`) },
    { head: brief ? "GPUs" : "GPUs reserved", numeric: true, cell: (row) => used(row.gpus, row.usable?.gpus, count, `${row.kind} GPUs reserved`) },
    ...(brief && rows.every((row) => row.quarantined === 0) ? [] : [{ head: "Quarantined", numeric: true, cell: (row: Row) => count(row.quarantined) }]),
    ...(brief ? [] : [{ head: "Stale records", numeric: true, cell: (row: Row) => <span className={row.stale ? "" : "text-faint"}>{count(row.stale)}</span> }]),
  ]} />;
}

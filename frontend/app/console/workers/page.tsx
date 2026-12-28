"use client";
import { CapacityTable } from "@/components/console/capacity";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { Id, ReservationsTable, When } from "@/components/console/tables";
import { Topology } from "@/components/console/topology";
import { Meter } from "@/components/charts/bars";
import { Choice, Pager, Select } from "@/components/ui/controls";
import { Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, usePages, type Schemas } from "@/lib/api";
import { bytes, cores, count, words } from "@/lib/format";

/** A report older than two minutes describes the past, not what the GPU does now. */
const isCurrent = (observed: string | null | undefined) => Boolean(observed) && Date.now() - Date.parse(observed!) < 120_000;
const authority: Record<string, string> = { valid: "Valid credential", expired: "Credential expired", revoked: "Credential revoked", local: "Local process" };

function Workers() {
  const [query, change] = useQuery();
  const heartbeat = query.get("heartbeat") ?? "", hardware = query.get("hardware") ?? "";
  const workers = usePages<Schemas["Worker"]>("workers", { heartbeat, classification: hardware }, 25, 10_000);
  return (
    <Panel title="Workers" note="A worker is usable only while it is healthy and its last report is at most two minutes old." flush actions={<>
      <Select label="Heartbeat" value={heartbeat} onChange={(value) => change({ heartbeat: value })} options={[["", "All"], ["fresh", "Current"], ["late", "Late"], ["historical", "Historical"]]} />
      <Select label="Hardware" value={hardware} onChange={(value) => change({ hardware: value })} options={[["", "All"], ["physical", "Physical"], ["simulated", "Simulated"]]} /></>}>
      {workers.data ? <Table caption="Workers" compact rows={workers.data.items} rowKey={(row) => row.id} empty={<Empty title={heartbeat || hardware ? "No worker matches these filters" : "No worker has registered"}>{!(heartbeat || hardware) && "Workers are enrolled from the command line. The browser cannot enroll one."}</Empty>} columns={[
        { head: "Worker", cell: (row) => <Id value={row.id} /> },
        { head: "Hardware", cell: (row) => <Status value={row.classification} /> },
        { head: "Heartbeat", cell: (row) => <span className="flex items-center gap-2 whitespace-nowrap"><Status value={row.heartbeat} /><When value={row.heartbeat_at} /></span> },
        { head: "Last health report", cell: (row) => <Status value={row.health} /> },
        { head: "Runtime", cell: (row) => <span className="whitespace-nowrap text-soft">{[row.environment?.replaceAll("_", " "), row.architecture].filter(Boolean).join(", ") || "–"}</span> },
        { head: "Execution authority", cell: (row) => <span className="whitespace-nowrap text-soft">{authority[row.authority]}</span> },
        { head: "CPU cores", numeric: true, cell: (row) => <span className="inline-block w-20">{cores(row.reserved_cpu_millicores)} of {cores(row.cpu_millicores)}<Meter used={row.reserved_cpu_millicores} total={row.cpu_millicores} label="CPU reserved" /></span> },
        { head: "Memory", numeric: true, cell: (row) => <span className="inline-block w-28">{bytes(row.reserved_ram_bytes)} of {bytes(row.ram_bytes)}<Meter used={row.reserved_ram_bytes} total={row.ram_bytes} label="Memory reserved" /></span> },
        { head: "GPUs", numeric: true, cell: (row) => row.gpus ? `${row.reserved_gpus} of ${row.gpus}` : <span className="text-faint">none</span> },
        { head: "Quarantined", numeric: true, cell: (row) => count(row.quarantined) },
      ]} /> : workers.problem ? <Failure problem={workers.problem} retry={workers.refresh} /> : <Loading />}
      {workers.pager && workers.pager.total > 0 && <Pager {...workers.pager} />}
    </Panel>
  );
}

function Reservations() {
  const [query, change] = useQuery();
  const active = query.get("active") ?? "";
  const rows = usePages<Schemas["Reservation"]>("reservations", { active }, 25, 10_000);
  return (
    <Panel title="Reservations" note="A stale record belongs to a worker that stopped reporting long ago. It is kept as history and is not capacity in use." flush
      actions={<Select label="Show" value={active} onChange={(value) => change({ active: value })} options={[["", "All"], ["true", "Not released"], ["false", "Released"]]} />}>
      {rows.data ? <ReservationsTable rows={rows.data.items} showJob empty={<Empty title="No reservation" />} /> : rows.problem ? <Failure problem={rows.problem} retry={rows.refresh} /> : <Loading />}
      {rows.pager && rows.pager.total > 0 && <Pager {...rows.pager} />}
    </Panel>
  );
}

function Tenants() {
  const rows = usePages<Schemas["Tenant"]>("tenants", {}, 25, 30_000);
  const use = (used: number, limit: number, format: (value: number) => string, label: string) => <span className="inline-block w-28">{format(used)} of {format(limit)}<Meter used={used} total={limit} label={label} /></span>;
  return (
    <Panel title="Tenant quotas" note="Limits apply to admitted jobs. A stale record still counts against its tenant until someone reconciles it." flush>
      {rows.data ? <Table caption="Tenant quotas" compact rows={rows.data.items} rowKey={(row) => row.id} empty={<Empty title="No tenant is configured" />} columns={[
        { head: "Tenant", cell: (row) => <>{row.name && <span className="font-medium">{row.name} </span>}<Id value={row.id} /></> }, { head: "Weight", numeric: true, cell: (row) => row.weight },
        { head: "Jobs", numeric: true, cell: (row) => use(row.active_jobs, row.max_jobs, count, "Jobs") },
        { head: "CPU cores", numeric: true, cell: (row) => use(row.active_cpu_millicores, row.max_cpu_millicores, cores, "CPU") },
        { head: "Memory", numeric: true, cell: (row) => use(row.active_ram_bytes, row.max_ram_bytes, bytes, "Memory") },
        { head: "GPUs", numeric: true, cell: (row) => use(row.active_gpus, row.max_gpus, count, "GPUs") },
        { head: "Estimated budget", numeric: true, cell: (row) => use(row.committed_microusd / 1e6, row.budget_microusd / 1e6, (value) => `$${value.toFixed(2)}`, "Budget") },
      ]} /> : rows.problem ? <Failure problem={rows.problem} retry={rows.refresh} /> : <Loading />}
      {rows.pager && rows.pager.total > 0 && <Pager {...rows.pager} />}
    </Panel>
  );
}

export default function WorkersPage() {
  const [query, change] = useQuery();
  const capacity = useApi<Schemas["Capacity"]>(address("capacity"), 10_000);
  const recent = useApi<{ items: Schemas["Worker"][] }>(address("workers", { heartbeat: "fresh", limit: 24 }), 10_000);
  const view = ["reservations", "tenants"].includes(query.get("view") ?? "") ? query.get("view")! : "workers";
  return (
    <>
      <PageHead title="Workers and resources" source={capacity} asOf={capacity.data?.as_of}>{capacity.data?.gpu_execution_note}</PageHead>
      <Panel title="Usable capacity" note="Current workers only. Physical and simulated hardware are never added together." flush>
        {capacity.data ? <CapacityTable capacity={capacity.data} /> : capacity.problem ? <Failure problem={capacity.problem} retry={capacity.refresh} /> : <Loading rows={3} />}
      </Panel>
      {recent.data && recent.data.items.length > 0 && <Panel title="Connected workers" note="Each block is one worker. Filled parts are reserved."><Topology workers={recent.data.items} /></Panel>}
      {capacity.data && capacity.data.approved_gpus.length > 0 && (
        <Panel title="Approved GPUs" note="Admission matches the exact GPU identity. Labels are shortened hashes, not device identifiers." flush>
          <div className="max-h-72 overflow-y-auto"><Table caption="Approved GPUs" compact rows={capacity.data.approved_gpus} rowKey={(row) => row.label} columns={[
            { head: "GPU", cell: (row) => <span className="font-mono text-xs">{row.label}</span> }, { head: "Hardware", cell: (row) => <Status value={row.classification} /> },
            { head: "Last reported state", cell: (row) => (!row.status ? "–" : isCurrent(row.observed_at) ? <Status value={row.status} /> : <Status value="historical" label={`${words(row.status)} at last report`} />) }, { head: "Observed", cell: (row) => <When value={row.observed_at} /> },
          ]} /></div>
        </Panel>
      )}
      <Choice label="View" value={view} onChange={(value) => change({ view: value === "workers" ? null : value })} options={[["workers", "Workers"], ["reservations", "Reservations"], ["tenants", "Tenant quotas"]]} />
      {view === "workers" ? <Workers /> : view === "reservations" ? <Reservations /> : <Tenants />}
    </>
  );
}

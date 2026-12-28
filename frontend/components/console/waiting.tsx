import { Meter } from "@/components/charts/bars";
import { Panel } from "@/components/ui/panel";
import { Table } from "@/components/ui/table";
import type { Schemas } from "@/lib/api";
import { bytes, cores, count, utc } from "@/lib/format";

const resources = { jobs: ["Jobs at once", count], cpu_millicores: ["CPU cores", cores], ram_bytes: ["Memory", bytes] } as const;

/** Why a queued job does not run yet, next to the two limits it has to fit into. */
export function WaitingPanel({ waiting }: { waiting: Schemas["Waiting"] }) {
  const use = (used: number | null, limit: number | null, format: (value: number) => string, label: string) => limit === null || used === null ? <span className="text-faint">no limit</span>
    : <span className="inline-block w-32"><span className="mb-1 block">{format(used)} of {format(limit)}</span><Meter used={used} total={limit} label={label} /></span>;
  return (
    <Panel title={`Waiting: ${waiting.title}`} note={<>{waiting.detail}{waiting.until && ` Next attempt after ${utc(waiting.until)}.`}</>} flush>
      {waiting.fit.length > 0 && <Table caption="Request, quota and capacity" compact rows={waiting.fit} rowKey={(row) => row.resource} columns={[
        { head: "Resource", cell: (row) => resources[row.resource][0] }, { head: "This job asks for", numeric: true, cell: (row) => resources[row.resource][1](row.requested) },
        { head: "Tenant quota in use", numeric: true, cell: (row) => use(row.quota_used, row.quota, resources[row.resource][1], `Quota: ${resources[row.resource][0]}`) },
        { head: "Worker capacity reserved", numeric: true, cell: (row) => use(row.capacity_reserved, row.capacity, resources[row.resource][1], `Capacity: ${resources[row.resource][0]}`) },
      ]} />}
    </Panel>
  );
}

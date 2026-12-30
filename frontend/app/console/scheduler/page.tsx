"use client";
import { Bars } from "@/components/charts/bars";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { DispatchesTable, EventsTable, Id, PreemptionsTable, total, When } from "@/components/console/tables";
import { Choice, Pager, Select } from "@/components/ui/controls";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, usePages, type Schemas } from "@/lib/api";
import { count, duration, words } from "@/lib/format";

const phases: Record<string, string> = { checkpoint: "Request to checkpoint", termination: "Checkpoint to confirmed end", reclamation: "Confirmed end to capacity free" };
const views = [["events", "Events"], ["dispatches", "Dispatches"], ["preemptions", "Preemptions"], ["pools", "Pools"]] as const;

function List({ view, kinds }: { view: string; kinds: readonly string[] }) {
  const [query, change] = useQuery();
  const kind = view === "events" && kinds.includes(query.get("kind") ?? "") ? query.get("kind")! : "";
  const rows = usePages<never>(view === "events" ? "scheduler/events" : `scheduler/${view}`, { kind }, 25, 10_000);
  const items = rows.data?.items ?? [];
  const body = {
    events: () => <EventsTable rows={items} showJob empty={<Empty title="No scheduler events">Events appear when a managed job is enrolled.</Empty>} />,
    dispatches: () => <DispatchesTable rows={items} showJob empty={<Empty title="No dispatches" />} />,
    preemptions: () => <PreemptionsTable rows={items} empty={<Empty title="No preemptions" />} />,
    pools: () => <Table<Schemas["Pool"]> caption="Scheduling pools" compact rows={items} rowKey={(row) => row.id} empty={<Empty title="No scheduling pool is configured" />} columns={[
      { head: "Pool", cell: (row) => <Id value={row.id} /> }, { head: "Order", cell: (row) => words(row.ordering) }, { head: "Placement", cell: (row) => words(row.placement) },
      { head: "Hardware", cell: (row) => <Status value={row.classification} /> }, { head: "Members", numeric: true, cell: (row) => row.members }, { head: "Preemption", cell: (row) => (row.preemption_enabled ? "On" : "Off") },
      { head: "Aging", numeric: true, cell: (row) => duration(row.aging_seconds) }, { head: "Starvation limit", numeric: true, cell: (row) => duration(row.starvation_seconds) }, { head: "Policy version", numeric: true, cell: (row) => row.policy_version },
      { head: "Last heartbeat", cell: (row) => <When value={row.heartbeat_at} /> },
    ]} />,
  }[view]!;
  return (
    <Panel title={views.find(([key]) => key === view)![1]} flush actions={view === "events" && kinds.length > 0 && <Select label="Kind" value={kind} onChange={(value) => change({ kind: value })} options={[["", "All"], ...kinds.map((key) => [key, words(key)] as const)]} />}>
      {rows.data ? body() : rows.problem ? <Failure problem={rows.problem} retry={rows.refresh} /> : <Loading />}
      {rows.pager && rows.pager.total > 0 && <Pager {...rows.pager} />}
    </Panel>
  );
}

export default function SchedulerPage() {
  const [query, change] = useQuery();
  const summary = useApi<Schemas["SchedulerSummary"]>(address("scheduler"), 10_000);
  const data = summary.data;
  const view = views.some(([key]) => key === query.get("view")) ? query.get("view")! : "events";
  const idle = data && data.events.length === 0;
  return (
    <>
      <PageHead title="Scheduler" source={summary} asOf={data?.as_of}>{idle ? "The scheduler has no history in this environment. Nothing was submitted for managed execution." : "Which jobs were admitted, which had to wait and why. PostgreSQL holds the deciding state."}</PageHead>
      {!data ? <Panel flush>{summary.problem ? <Failure problem={summary.problem} retry={summary.refresh} /> : <Loading rows={6} />}</Panel> : (
        <>
          <Panel><Facts className="pt-3" items={[
            { label: "Ready in queue", value: count(total(data.queue, "ready")) }, { label: "Oldest ready job", value: duration(data.oldest_ready_seconds) },
            { label: "Schedulers polling now", value: count(data.polling_groups), note: data.polling_groups ? undefined : "no scheduler process is active" },
            { label: "Average time to first admission", value: duration(data.first_admission_average_seconds), note: `${count(data.first_admission_samples)} admitted jobs, all history` },
            { label: "Dispatches", value: count(total(data.dispatches)), note: data.dispatches.map((row) => `${count(row.count)} ${row.key}`).join(", ") || undefined },
            { label: "Preemptions", value: count(total(data.preemptions)), note: data.preemptions.map((row) => `${count(row.count)} ${row.key.replaceAll("_", " ")}`).join(", ") || undefined },
          ]} /></Panel>
          {!idle && (
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <Panel title="Why jobs had to wait" note="Refused admissions in the whole history, by reason. One job can be counted several times.">{data.rejections.length ? <Bars label="Refused admissions" rows={data.rejections.map((row) => ({ key: row.key, name: words(row.key), value: row.count }))} /> : <Empty title="No admission was refused" />}</Panel>
              <Panel title="Phases of a preemption" note="Averages of completed preemptions with all three times recorded">{data.preemption_phases.some((row) => row.samples) ? <Bars label="Preemption phases" format={duration} rows={data.preemption_phases.map((row) => ({ key: row.phase, name: phases[row.phase] ?? words(row.phase), value: row.average_seconds ?? 0, note: `${count(row.samples)} samples` }))} /> : <Empty title="No completed preemption" />}
                {data.policies.length > 0 && <><h3 className="mb-2 mt-5 text-[0.8125rem] font-semibold">Pools by ordering policy</h3><Bars label="Pools by policy" rows={data.policies.map((row) => ({ key: row.key, name: words(row.key), value: row.count }))} /></>}</Panel>
            </div>
          )}
          <Choice label="History" value={view} onChange={(value) => change({ view: value === "events" ? null : value, kind: null })} options={views} />
          <List key={view} view={view} kinds={data.events.map((row) => row.key)} />
        </>
      )}
    </>
  );
}

"use client";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { External, ServiceList } from "@/components/console/services";
import { Id, When } from "@/components/console/tables";
import { Pager, Select } from "@/components/ui/controls";
import { Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, usePages, type Schemas } from "@/lib/api";
import { count, duration, words } from "@/lib/format";

const compose = "sh scripts/tensorramp.sh start";

export default function ObservabilityPage() {
  const [query, change] = useQuery();
  const services = useApi<Schemas["Services"]>(address("services"), 10_000);
  const tracking = useApi<Schemas["OutboxSummary"]>(address("tracking"), 15_000);
  const state = query.get("state") ?? "";
  const events = usePages<Schemas["OutboxRow"]>("tracking/events", { state }, 10, 15_000);
  const data = services.data;
  const stopped = data?.services.filter((item) => item.status === "down") ?? [];
  const waiting = tracking.data?.groups.filter((row) => row.state !== "delivered") ?? [];
  return (
    <>
      <PageHead title="Observability" source={services} asOf={data?.checked_at}>State of the monitoring services on this machine. Detailed metrics are in Grafana, which asks for its own login.</PageHead>
      {!data ? <Panel flush>{services.problem ? <Failure problem={services.problem} retry={services.refresh} /> : <Loading rows={6} />}</Panel> : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          <Panel title="Services" flush><ServiceList services={data.services} />
            {stopped.length > 0 && <div className="border-t border-line px-4 py-3 text-[0.8125rem]">{stopped.some((item) => item.name !== "MLflow") && <><p className="font-medium">To start the monitoring services</p><p className="mt-0.5 break-words font-mono text-xs">{compose}</p></>}
              {stopped.some((item) => item.name === "MLflow") && <p className="text-faint">How to start MLflow for a delivery is described in <span className="font-mono text-xs">docs/MLFLOW_TRACKING.md</span>.</p>}</div>}</Panel>
          <div className="space-y-4">
            <Panel title="Alerts" flush>{!data.alerts_available ? <Empty title="Alert state is unknown">Prometheus is not reachable, so no rule is being evaluated. This does not mean that everything is healthy.</Empty>
              : data.alerts.length === 0 ? <Empty title="No alert is pending or firing">Prometheus evaluates {data.alert_rules} rules.</Empty>
                : <Table caption="Alerts" compact rows={data.alerts} rowKey={(row) => `${row.name}-${row.active_at}-${row.summary}`} columns={[{ head: "Alert", cell: (row) => <span className="font-medium">{row.name}</span> }, { head: "State", cell: (row) => <Status value={row.state} /> }, { head: "Severity", cell: (row) => (row.severity ? words(row.severity) : "–") }, { head: "Summary", className: "min-w-64", cell: (row) => row.summary ?? "–" }, { head: "Since", cell: (row) => <When value={row.active_at} /> }]} />}</Panel>
            <Panel title="Grafana dashboards">{data.dashboards.length ? <ul className="space-y-1.5 text-[0.8125rem]">{data.dashboards.map((item) => <li key={item.url}><External href={item.url}>{item.title}</External></li>)}</ul> : <p className="text-[0.8125rem] text-faint">Grafana is not running, so there is nothing to open.</p>}</Panel>
          </div>
        </div>
      )}
      <Panel title="Delivery to MLflow" note="Results are stored in PostgreSQL first. An outbox delivers them to MLflow, so a stopped tracking server loses nothing." flush>
        {tracking.data ? <Table caption="Outbox by kind" compact rows={tracking.data.groups} rowKey={(row) => `${row.kind}-${row.state}`} empty={<Empty title="Nothing was registered for delivery" />} columns={[{ head: "Result kind", cell: (row) => words(row.kind) }, { head: "State", cell: (row) => <Status value={row.state} /> }, { head: "Events", numeric: true, cell: (row) => count(row.count) }, { head: "Oldest waiting", numeric: true, cell: (row) => (row.state === "delivered" ? "–" : duration(row.oldest_seconds)) }]} />
          : tracking.problem ? <Failure problem={tracking.problem} retry={tracking.refresh} /> : <Loading />}
        {tracking.data && tracking.data.groups.length > 0 && <p className="border-t border-line px-4 py-2.5 text-[0.8125rem] text-soft">{waiting.length ? `${count(waiting.reduce((sum, row) => sum + row.count, 0))} events are not delivered yet.` : "Nothing is waiting."}</p>}
      </Panel>
      <Panel title="Delivery events" flush actions={<Select label="State" value={state} onChange={(value) => change({ state: value })} options={[["", "All"], ...["pending", "leased", "delivered", "dead"].map((key) => [key, words(key)] as const)]} />}>
        {events.data ? <Table caption="Delivery events" compact rows={events.data.items} rowKey={(row) => row.id} empty={<Empty title="No event in this state" />} columns={[
          { head: "Event", cell: (row) => <Id value={row.id} /> }, { head: "Result", cell: (row) => <span className="whitespace-nowrap">{words(row.result_kind)} <span className="ml-1 text-faint"><Id value={row.result_id} /></span></span> }, { head: "State", cell: (row) => <Status value={row.state} /> }, { head: "Tries", numeric: true, cell: (row) => row.attempts },
          { head: "MLflow run", cell: (row) => (row.has_remote_run ? "Created" : "None") }, { head: "Last error", cell: (row) => row.last_error ?? "–" }, { head: "Delivered", cell: (row) => <When value={row.delivered_at} /> }]} /> : events.problem ? <Failure problem={events.problem} retry={events.refresh} /> : <Loading />}
        {events.pager && events.pager.total > 0 && <Pager {...events.pager} />}
      </Panel>
    </>
  );
}

"use client";
import Link from "next/link";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Bars } from "@/components/charts/bars";
import { axis, Hover, Legend } from "@/components/charts/frame";
import { PageHead } from "@/components/console/page-head";
import { AttemptsSummary } from "@/components/console/recovery-list";
import { CapacityTable } from "@/components/console/capacity";
import { ReadinessList } from "@/components/console/readiness";
import { may, useSession } from "@/components/console/session";
import { ServiceList } from "@/components/console/services";
import { EventsTable, JobsTable, methods, modelName, total, When } from "@/components/console/tables";
import { Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Scope, Status } from "@/components/ui/status";
import { address, useApi, type Schemas } from "@/lib/api";
import { cn } from "@/lib/cn";
import { count } from "@/lib/format";

const outcomes = [["succeeded", "Succeeded", "var(--s1)"], ["preempted", "Preempted", "var(--s3)"], ["expired", "Lease expired", "var(--s2)"], ["other", "Failed or cancelled", "var(--s4)"]] as const;

function Activity({ days, period, latest }: { days: Schemas["ActivityDay"][]; period: number; latest: string | null | undefined }) {
  if (days.length === 0) return <Empty title={`No attempt ended in the last ${period} days`}>{latest ? <>The last one ended <When value={latest} />.</> : "No managed attempt has run in this environment. Imported experiments are not counted as activity."}</Empty>;
  const data = days.map(({ day, outcomes: found }) => {
    const { succeeded = 0, preempted = 0, expired = 0, ...rest } = found;
    return { day: day.slice(5), succeeded, preempted, expired, other: Object.values(rest).reduce((sum, value) => sum + value, 0) };
  });
  const series = outcomes.map(([key, name, color]) => ({ key, name, color }));
  return (
    <figure aria-label="Ended attempts per day">
      <Legend series={series} shape="box" className="mb-2" />
      <ResponsiveContainer width="100%" height={190} initialDimension={{ width: 500, height: 190 }}>
        <BarChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: 0 }} accessibilityLayer>
          <CartesianGrid vertical={false} stroke="var(--line)" /><XAxis dataKey="day" {...axis} /><YAxis width={40} {...axis} axisLine={false} allowDecimals={false} tickFormatter={count} />
          <Tooltip isAnimationActive={false} cursor={{ fill: "var(--sunken)", opacity: 0.6 }} content={({ active, payload, label }) => (active && payload?.length ? <Hover title={label} rows={payload.map((row) => ({ name: String(row.name), value: count(Number(row.value)), color: row.color }))} /> : null)} />
          {series.map((item) => <Bar key={item.key} dataKey={item.key} name={item.name} stackId="all" fill={item.color} stroke="var(--surface)" strokeWidth={1} maxBarSize={40} isAnimationActive={false} />)}
        </BarChart>
      </ResponsiveContainer>
    </figure>
  );
}

function Figure({ label, value, note, href, tone }: { label: string; value: string; note: string; href: string; tone?: "warn" | "muted" }) {
  return (
    <Link href={href} className="group bg-surface px-4 py-3 transition-colors hover:bg-sunken/50">
      <span className="block text-xs text-faint">{label}</span>
      <span className={cn("numeric heading mt-0.5 block text-[1.25rem] leading-tight", tone === "warn" && "text-warn", tone === "muted" && "text-soft")}>{value}</span>
      <span className="mt-0.5 block text-xs text-faint">{note}</span>
    </Link>
  );
}

export default function OverviewPage() {
  const overview = useApi<Schemas["Overview"]>(address("overview"), 10_000);
  const services = useApi<Schemas["Services"]>(address("services"), 10_000);
  const data = overview.data, administrator = may(useSession().account, "administrator");
  if (!data) return <><PageHead title="Overview" />{overview.problem ? <Panel flush><Failure problem={overview.problem} retry={overview.refresh} /></Panel> : <Panel flush><Loading rows={8} /></Panel>}</>;
  const usable = data.capacity.inventory.filter((row) => row.usable);
  const machines = (kind: string) => usable.filter((row) => row.classification === kind).reduce((sum, row) => sum + row.workers, 0);
  const active = data.capacity.occupancy.filter((row) => row.occupancy !== "stale");
  const stale = data.capacity.occupancy.filter((row) => row.occupancy === "stale").reduce((sum, row) => sum + row.reservations, 0);
  const waiting = data.outbox.filter((row) => row.state !== "delivered");
  const firing = services.data?.alerts.filter((alert) => alert.state === "firing").length ?? 0;
  const managed = total(data.jobs) - total(data.jobs, "imported", "not_scheduled");
  const running = total(data.jobs, "running");
  return (
    <>
      <PageHead title="Overview" source={overview} asOf={data.as_of}>
        {managed === 0 ? `No managed workload in this environment. The registry holds ${count(total(data.jobs, "imported"))} imported experiments.` : running === 0 ? "Nothing is running now." : `${count(running)} running now.`}
      </PageHead>
      {administrator && <ReadinessList />}
      <section aria-label="Current state" className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line md:grid-cols-3 xl:grid-cols-6">
        <Figure label="Running jobs" value={count(running)} note={`${count(managed)} managed in total`} href="/console/jobs?origin=managed" />
        <Figure label="Ready in queue" value={count(total(data.queue, "ready"))} note={data.queue.length > 1 ? `${count(total(data.queue))} waiting in total` : "eligible for dispatch"} href="/console/scheduler" />
        <Figure label="Usable workers" value={count(machines("physical"))} note={`${count(machines("simulated"))} simulated`} href="/console/workers" />
        <Figure label="Active reservations" value={count(active.reduce((sum, row) => sum + row.reservations, 0))} note={stale ? `${count(stale)} stale, not in use` : `${count(active.reduce((sum, row) => sum + (row.classification === "physical" ? row.gpus : 0), 0))} physical GPUs`} href="/console/workers?view=reservations" />
        <Figure label="Physical GPU execution" value={data.capacity.gpu_execution === "available" ? "Available" : "Not available"} note={data.capacity.gpu_execution === "available" ? "GPU worker connected" : "never run by TensorRamp"} href="/console/workers" tone="muted" />
        <Figure label="Alerts" value={services.data ? (services.data.alerts_available ? count(firing) : "Unknown") : "–"} note={services.data?.alerts_available ? `${services.data.alert_rules} rules evaluated` : "Prometheus not reachable"} href="/console/observability" tone={firing || (services.data && !services.data.alerts_available) ? "warn" : undefined} />
      </section>
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-4">
          <Panel title="Ended attempts" note="Managed attempts per day, UTC" flush={data.activity.length === 0}><Activity days={data.activity} period={data.activity_days} latest={data.latest_attempt_ended_at} /></Panel>
          <Panel title="Capacity" note={data.capacity.gpu_execution_note} flush><CapacityTable capacity={data.capacity} brief /></Panel>
          <Panel title="Recent recoveries" note="Managed jobs that needed more than one attempt" actions={<Link className="text-[0.8125rem] underline decoration-line-strong underline-offset-2" href="/console/recovery">Recovery history</Link>} flush>
          <AttemptsSummary rows={data.recent_recoveries.slice(0, 5)} empty={<Empty title="No managed recovery in this environment">Verified recoveries from earlier experiments are on the recovery page.</Empty>} />
        </Panel>
        </div>
        <div className="min-w-0 space-y-4">
          <Panel title="Jobs by state">
          {data.jobs.length ? <Bars label="Jobs by state" rows={data.jobs.map((row) => ({ key: row.key, name: <Status value={row.key} />, value: row.count }))} /> : <Empty title="No jobs registered" />}
        </Panel>
          <Panel title="Services" flush>{services.data ? <ServiceList services={services.data.services} /> : services.problem ? <Failure problem={services.problem} /> : <Loading />}
          <p className="border-t border-line px-4 py-2.5 text-[0.8125rem] text-soft">{waiting.length ? `${count(waiting.reduce((sum, row) => sum + row.count, 0))} results wait for delivery to MLflow.` : `All ${count(data.outbox.reduce((sum, row) => sum + row.count, 0))} registered results are delivered to MLflow.`}</p>
        </Panel>
          <Panel title="Recent experiments" note="Manual runs, registered after they ended" actions={<Link className="text-[0.8125rem] underline decoration-line-strong underline-offset-2" href="/console/experiments">Compare experiments</Link>} flush>
          {data.recent_experiments.length ? <ul className="divide-y divide-line">{data.recent_experiments.slice(0, 5).map((row) => (
            <li key={row.job_id}><Link href={`/console/experiments?a=${row.job_id}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 text-[0.8125rem] hover:bg-sunken/50">
              <span className="font-medium">{row.method ? methods[row.method] ?? row.method : "Training"}, {modelName(row.model)}</span><span className="text-faint">{row.runs} runs, {row.steps ?? "–"} steps</span><span className="ml-auto flex items-center gap-3"><Scope value={row.scope} /><When value={row.registered_at} /></span>
            </Link></li>))}</ul> : <Empty title="No experiment registered" />}
        </Panel>
        </div>
      </div>
      {data.recent_events.length > 0 && <Panel title="Recent scheduler events" flush><EventsTable rows={data.recent_events} showJob empty={null} /></Panel>}
      {managed > 0 && <Panel title="Recent jobs" flush><JobsTable rows={data.recent_jobs} compact empty={<Empty title="No jobs" />} /></Panel>}
    </>
  );
}

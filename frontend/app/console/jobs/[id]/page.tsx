"use client";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Lines } from "@/components/charts/lines";
import { AttemptLanes, StepLanes } from "@/components/charts/lanes";
import { WaitingPanel } from "@/components/console/waiting";
import { JobActions } from "@/components/console/job-actions";
import { PageHead } from "@/components/console/page-head";
import { AttemptsTable, CheckpointsTable, DispatchesTable, EventsTable, methods, modelName, PreemptionsTable, ReservationsTable, When } from "@/components/console/tables";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, type Schemas } from "@/lib/api";
import { stage } from "@/lib/experiments";
import { bytes, count, decimal, duration, short, utc, words } from "@/lib/format";
import { attemptLanes } from "@/lib/timeline";

function values(source: Record<string, unknown>, path = ""): [string, string][] {
  return Object.entries(source).flatMap(([key, value]): [string, string][] => {
    const name = path ? `${path}.${key}` : key;
    return value && typeof value === "object" && !Array.isArray(value) ? values(value as Record<string, unknown>, name) : [[name, Array.isArray(value) ? value.join(", ") : String(value)]];
  });
}

function Configuration({ source }: { source: Record<string, unknown> }) {
  return (
    <dl className="grid gap-x-8 text-[0.8125rem] md:grid-cols-2">
      {values(source).map(([key, value]) => (
        <div key={key} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)] gap-3 border-b border-line py-1.5"><dt className="break-words text-faint">{key}</dt><dd className="break-all font-mono text-xs leading-5">{value}</dd></div>
      ))}
    </dl>
  );
}

const measured = (value: number | undefined) => (value !== undefined && Number.isInteger(value) ? count(value) : decimal(value, 4));

export default function JobPage() {
  const { id } = useParams<{ id: string }>();
  const [active, setActive] = useState(true);
  const detail = useApi<Schemas["JobDetail"]>(address(`jobs/${encodeURIComponent(id)}`), active ? 2_000 : 10_000);
  const data = detail.data;
  const moving = !data || ["queued", "running", "lease_expired"].includes(data.job.status) || data.reservations.some((row) => row.state !== "released" && row.occupancy !== "stale") || data.managed_result?.tracking?.state === "pending";
  if (moving !== active) setActive(moving);  // finished jobs are read less often
  const back = <Link href="/console/jobs" className="inline-flex items-center gap-1.5 text-[0.8125rem] text-soft hover:text-ink"><ArrowLeft className="size-3.5" aria-hidden="true" />Training jobs</Link>;
  if (!data) return <>{back}<PageHead title={`Job ${short(id)}`} /><Panel flush>{detail.problem ? <Failure problem={detail.problem} retry={detail.problem.code === "not_found" ? undefined : detail.refresh} /> : <Loading rows={8} />}</Panel></>;
  const { job } = data;
  const managed = job.origin === "managed";
  const timeline = attemptLanes(data.attempts, data.checkpoints);
  const first = data.events[0];
  const result = data.managed_result, planned = job.steps_planned ?? 0, saved = job.steps_checkpointed ?? 0;
  const splits = result ? Object.keys(result.evaluation) : [];
  const history = result?.history.filter((point) => point.step !== undefined && point.loss !== undefined) ?? [];
  return (
    <>
      {back}
      <PageHead title={<>{job.method ? methods[job.method] ?? job.method : "Job"}, {modelName(job.model)}</>} source={detail} asOf={data.as_of}><span className="break-all font-mono text-xs">{job.id}</span></PageHead>
      <JobActions detail={data} refresh={detail.refresh} />
      <Panel>
        <div className="mb-4 flex flex-wrap items-baseline gap-x-4 gap-y-1 pt-2"><Status value={job.status} className="heading text-[1.0625rem]" /><p className="text-soft">{data.explanation}</p></div>
        {managed && planned > 0 && job.status !== "cancelled" && (
          <div className="mb-5 max-w-xl">
            <div className="mb-1 flex justify-between text-xs text-soft"><span id="saved">Saved progress</span><span className="numeric">{saved} of {planned} steps</span></div>
            <div role="progressbar" aria-labelledby="saved" aria-valuemin={0} aria-valuemax={planned} aria-valuenow={Math.min(saved, planned)} className="h-2 overflow-hidden rounded-sm bg-sunken"><div className="h-full bg-brand-mark transition-[width]" style={{ width: `${Math.min(100, saved / planned * 100)}%` }} /></div>
            {job.status === "running" && <p className="mt-1 text-xs text-faint">Moves when a checkpoint is accepted. Steps in between are not reported.</p>}
          </div>
        )}
        <Facts items={[
          { label: "Created", value: utc(job.created_at) }, { label: "Dataset", value: modelName(job.dataset) }, { label: "Device", value: job.device ?? "–" }, { label: "Planned steps", value: job.steps_planned ?? "–" },
          ...(managed ? [
            { label: "Checkpointed step", value: job.steps_checkpointed ?? "none" }, { label: "Fencing token", value: data.fencing_token, note: "Writes with a lower token are refused" },
            { label: "Lease", value: data.lease_expires_at ? utc(data.lease_expires_at) : "none", note: data.lease_expires_at ? "ends unless a heartbeat renews it" : undefined },
            { label: "Attempts", value: `${job.attempts}`, note: `${job.failures} of ${job.max_attempts} allowed failures; ${job.preemptions} preemptions` },
            { label: "Priority", value: job.priority ?? "–" }, { label: "Tenant", value: job.tenant_name ?? (job.tenant_id ? <span className="font-mono text-xs">{short(job.tenant_id)}</span> : "none") },
            ...(data.submission ? [{ label: "Submitted by", value: data.submission.submitted_by, note: `for ${data.submission.target}` }] : []),
            ...(data.last_admission_reason ? [{ label: "Last admission answer", value: words(data.last_admission_reason) }] : []), ...(data.deadline_at ? [{ label: "Deadline", value: utc(data.deadline_at) }] : []),
          ] : []),
        ]} />
      </Panel>
      {data.waiting && <WaitingPanel waiting={data.waiting} />}
      {managed && (
        <>
          {result && (
            <Panel title="Result" note={`Written by the attempt with fencing token ${result.fencing_token} at step ${result.checkpoint_step ?? "–"}. ${result.tracking ? result.tracking.state === "delivered" ? `In MLflow since ${utc(result.tracking.delivered_at!)}.` : `Delivery to MLflow: ${result.tracking.state}.` : ""}`}>
              <div className="grid gap-x-8 gap-y-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
                {history.length > 1 ? <Lines fitted label="Training loss by step" unit="Training loss. The axis does not start at zero" data={history as Record<string, number>[]} series={[{ key: "loss", name: "Training loss", color: "var(--s1)" }]} format={(value) => decimal(value, 3)}
                  marks={data.checkpoints.filter((item) => item.step < planned).length <= 8 ? data.checkpoints.filter((item) => item.step < planned).map((item) => ({ x: item.step, label: `saved ${item.step}` })) : []} />
                  : <Facts items={values(result.metrics).slice(0, 12).map(([key, value]) => ({ label: key, value: Number.isFinite(Number(value)) && !Number.isInteger(Number(value)) ? decimal(Number(value), 4) : value }))} />}
                <div className="space-y-5">
                  <div><h3 className="mb-1 text-xs font-medium text-soft">Files of the final checkpoint</h3>
                    <ul className="text-[0.8125rem]">{result.files.map((file) => <li key={file.name} className="flex flex-wrap justify-between gap-x-3 border-b border-line py-1.5"><span className="min-w-0 break-all">{file.name}</span><span className="numeric text-faint">{bytes(file.bytes)}, <span className="font-mono text-xs" title={file.sha256}>{file.sha256.slice(0, 12)}</span></span></li>)}</ul>
                    <p className="mt-2 text-xs text-faint">Name, size and SHA-256. The files stay in the private store.</p></div>
                </div>
              </div>
              {splits.length > 0 && (
                <div className="mt-6 border-t border-line pt-3">
                  <h3 className="text-xs font-medium text-soft">Evaluation on held-out data, before and after training</h3>
                  <div className="-mx-4"><Table caption="Evaluation" compact rows={[...new Set(splits.flatMap((split) => Object.keys(result.evaluation[split]!)))]} rowKey={(row) => row} columns={[
                    { head: "Measure", cell: (row) => words(row) },
                    ...splits.map((split) => ({ head: words(split), numeric: true, cell: (row: string) => { const before = result.baseline[split]?.[row]; return <>{before !== undefined && <span className="text-faint">{measured(before)} → </span>}{measured(result.evaluation[split]![row])}</>; } })),
                  ]} /></div>
                </div>
              )}
            </Panel>
          )}
          <Panel title="Execution" note={timeline.origin ? `Seconds since the first claim at ${utc(timeline.origin)}` : undefined}>
            {timeline.lanes.length ? <AttemptLanes lanes={timeline.lanes} length={timeline.length} label="Attempts over time" /> : <Empty title="No attempt has started">{first ? `Last event: ${words(data.events.at(-1)!.kind).toLowerCase()}.` : "The job waits in the queue."}</Empty>}
            {timeline.lanes.length > 0 && timeline.missing > 0 && <p className="mt-2 text-xs text-faint">{timeline.missing} attempts have no recorded start time and are only in the table.</p>}
          </Panel>
          <Panel title="Attempts" flush><AttemptsTable rows={data.attempts} empty={<Empty title="No attempts" />} /></Panel>
          <Panel title="Checkpoints" note="Accepted by the control plane after their hashes were verified. Files stay in the private store and are not served here." flush><CheckpointsTable rows={data.checkpoints} empty={<Empty title="No checkpoint accepted" />} /></Panel>
          <Panel title="Reservations" flush><ReservationsTable rows={data.reservations} empty={<Empty title="No reservation">This job was not admitted through a resource pool.</Empty>} /></Panel>
          {data.dispatches.length > 0 && <Panel title="Dispatches" flush><DispatchesTable rows={data.dispatches} empty={null} /></Panel>}
          {data.preemptions.length > 0 && <Panel title="Preemptions" flush><PreemptionsTable rows={data.preemptions} empty={null} /></Panel>}
          {data.decisions.length > 0 && <Panel title="Changes by people" note="Recorded in the audit trail."><ul className="text-[0.8125rem]">{data.decisions.map((row, index) => <li key={index} className="flex flex-wrap gap-x-3 border-b border-line py-1.5 last:border-0"><span className="numeric text-faint">{utc(row.occurred_at)}</span><span>{words(row.action)}{row.username && ` by ${row.username}`}</span></li>)}</ul></Panel>}
          <Panel title="Lifecycle events" note={data.truncated.length ? `Only the newest rows are shown for: ${data.truncated.join(", ")}` : undefined} flush><EventsTable rows={data.events} empty={<Empty title="No scheduler events" />} /></Panel>
        </>
      )}
      {data.imported_runs.length > 0 && (
        <Panel title="Recorded runs" note="Read from the validated result files. TensorRamp did not schedule these runs." actions={<Link className="text-[0.8125rem] underline decoration-line-strong underline-offset-2" href={`/console/experiments?a=${job.id}`}>Open analysis</Link>}>
          <StepLanes label="Steps executed by each run" runs={data.imported_runs.map((run) => ({ key: run.id, label: words(stage(run)), outcome: run.status ?? "unknown", from: run.starting_step ?? 0, to: run.final_step ?? 0, checkpoints: run.checkpoint_steps }))} />
          <Facts className="mt-5" items={data.imported_runs.map((run) => ({ label: words(stage(run)), value: `${duration(run.duration_seconds)}`, note: [run.hardware, run.input_tokens_per_second ? `${count(run.input_tokens_per_second)} input tokens/s` : null, run.restore_seconds ? `restore ${duration(run.restore_seconds)}` : null].filter(Boolean).join(", ") }))} />
        </Panel>
      )}
      <Panel title="Configuration" note="The stored job specification. Private paths are removed."><Configuration source={data.configuration} /></Panel>
      <p className="text-xs text-faint">Registered <When value={job.created_at} />. Stored state: {job.stored_state}.</p>
    </>
  );
}

"use client";
import { useState } from "react";
import { Bars } from "@/components/charts/bars";
import { AttemptLanes, StepLanes } from "@/components/charts/lanes";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { recordedLanes } from "@/components/console/recorded";
import { CheckpointsTable, JobId, methods, modelName } from "@/components/console/tables";
import { Choice, Pager, Select } from "@/components/ui/controls";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Scope, Status } from "@/components/ui/status";
import { address, useApi, usePages, type Schemas } from "@/lib/api";
import { pick } from "@/lib/experiments";
import { count, decimal, duration, words } from "@/lib/format";
import { attemptLanes } from "@/lib/timeline";

const views = [["evidence", "Verified experiments"], ["managed", "Managed recoveries"], ["checkpoints", "All checkpoints"]] as const;

function Drill() {
  const evidence = useApi<Schemas["EvidenceCatalogue"]>(address("evidence"));
  if (!evidence.data) return <Panel flush>{evidence.problem ? <Failure problem={evidence.problem} retry={evidence.refresh} /> : <Loading />}</Panel>;
  const record = evidence.data.records.find((item) => item.timeline);
  if (!record?.timeline) return null;
  const { lanes, length } = recordedLanes(record.timeline);
  return (
    <Panel title={record.timeline.title} note={record.summary} actions={<Scope value={record.scope} />}>
      <AttemptLanes lanes={lanes} length={length} label={record.timeline.title} />
      <Facts className="mt-5" items={record.facts.map((fact) => ({ label: fact.label, value: fact.value, note: fact.note }))} />
      <p className="mt-4 text-xs text-faint">{record.limitations.join(". ")}. Recorded on {record.date}; source: {record.source}.</p>
    </Panel>
  );
}

function Imported() {
  const list = useApi<{ items: Schemas["Experiment"][] }>(address("experiments", { limit: 50 }));
  const [chosen, choose] = useState("");
  const items = list.data?.items ?? [];
  const id = chosen || items.at(-1)?.job_id || "";
  const detail = useApi<Schemas["ExperimentDetail"]>(id ? address(`experiments/${id}`) : null);
  if (!list.data) return <Panel flush>{list.problem ? <Failure problem={list.problem} retry={list.refresh} /> : <Loading />}</Panel>;
  if (!items.length) return null;
  const runs = detail.data?.runs ?? [];
  const [whole, stopped, resumed] = (["uninterrupted", "interrupted", "resumed"] as const).map((name) => pick(runs, name));
  const kept = resumed?.starting_step ?? null;
  const repeated = stopped?.final_step !== null && stopped?.final_step !== undefined && kept !== null ? stopped.final_step - kept : null;
  const loss = (run: Schemas["RunMetrics"] | null | undefined) => run?.evaluation.validation?.loss;
  return (
    <Panel title="Interrupted and resumed experiment" note="The same training was run once without interruption, and once stopped and continued from its checkpoint." actions={<>
      <Select label="Experiment" value={id} onChange={choose} options={items.map((row) => [row.job_id, `${methods[row.method ?? ""] ?? "Training"}, ${modelName(row.model)}, ${row.registered_at.slice(0, 10)}`] as const)} />
      {detail.data && <Scope value={detail.data.experiment.scope} />}</>}>
      {!detail.data ? detail.problem ? <Failure problem={detail.problem} retry={detail.refresh} /> : <Loading /> : resumed ? (
        <>
          <StepLanes label="Steps of the uninterrupted, interrupted and resumed run" runs={([["Uninterrupted", whole], ["Interrupted", stopped], ["Resumed", resumed]] as const).flatMap(([label, run]) => run ? [{ key: run.id, label, outcome: run.status ?? "unknown", from: run.starting_step ?? 0, to: run.final_step ?? 0, checkpoints: run.checkpoint_steps }] : [])} />
          <Facts className="mt-5" items={[
            { label: "Updates kept", value: kept ?? "–", note: "finished before the interruption" },
            { label: "Updates repeated", value: repeated ?? "not recorded", note: repeated === 0 ? "the checkpoint was at the point of interruption" : undefined },
            { label: "Checkpoint restore", value: duration(resumed.restore_seconds), note: resumed.restore_verified.length ? `verified: ${resumed.restore_verified.join(", ")}` : undefined },
            { label: "Slowest checkpoint save", value: runs.some((run) => run.checkpoint_seconds.length) ? duration(Math.max(...runs.flatMap((run) => run.checkpoint_seconds.map((item) => item.seconds ?? 0)))) : "not recorded" },
            ...(detail.data.adapter_max_absolute_difference !== null && detail.data.adapter_max_absolute_difference !== undefined ? [{ label: "Largest adapter difference", value: detail.data.adapter_max_absolute_difference.toExponential(1), note: "resumed against uninterrupted" }] : []),
            ...(loss(whole) !== undefined && loss(resumed) !== undefined ? [{ label: "Validation loss", value: `${decimal(loss(resumed), 4)} and ${decimal(loss(whole), 4)}`, note: "resumed and uninterrupted" }] : []),
          ]} />
        </>
      ) : <Empty title="This experiment has no resumed run" />}
    </Panel>
  );
}

function Managed() {
  const [query, change] = useQuery();
  const physical = query.get("hardware") === "physical";
  const rows = usePages<Schemas["Recovery"]>("recoveries", { physical_only: physical || null }, 5, 15_000);
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2"><p className="max-w-[80ch] text-soft">Jobs with more than one attempt. Each new attempt has a higher fencing token, so a late write of an earlier attempt is refused.</p>
        <Select label="Workers" value={physical ? "physical" : ""} onChange={(value) => change({ hardware: value })} options={[["", "All"], ["physical", "Real processes only"]]} /></div>
      {!rows.data ? <Panel flush>{rows.problem ? <Failure problem={rows.problem} retry={rows.refresh} /> : <Loading rows={8} />}</Panel>
        : rows.data.items.length === 0 ? <Panel flush><Empty title="No managed job needed a second attempt">Recoveries appear here when a managed job loses its worker or is preempted.</Empty></Panel>
          : rows.data.items.map((row) => {
            const { lanes, length, missing } = attemptLanes(row.attempts, row.checkpoints);
            return (
              <Panel key={row.job.id} title={<>Job <JobId value={row.job.id} /></>} note={`${modelName(row.job.model)}, ${row.attempts.length} attempts, ${row.kept_updates === null || row.kept_updates === undefined ? "no restore recorded" : `${row.kept_updates} updates kept by restores`}`} actions={<Status value={row.job.status} className="text-[0.8125rem]" />}>
                {lanes.length ? <AttemptLanes lanes={lanes} length={length} label={`Attempts of job ${row.job.id.slice(0, 8)}`} /> : <p className="text-[0.8125rem] text-faint">The start of these attempts was not recorded, so no timeline is drawn. Outcomes: {row.attempts.map((item) => words(item.state).toLowerCase()).join(", ")}.</p>}
                {lanes.length > 0 && missing > 0 && <p className="mt-2 text-xs text-faint">{missing} more attempts have no recorded start time.</p>}
              </Panel>
            );
          })}
      {rows.pager && rows.pager.total > 0 && <Panel flush><Pager {...rows.pager} /></Panel>}
    </>
  );
}

function Checkpoints() {
  const rows = usePages<Schemas["Checkpoint"]>("checkpoints", {}, 25, 15_000);
  return <Panel title="Accepted checkpoints" note="Metadata of managed jobs. Checkpoint files are never served by this console." flush>
    {rows.data ? <CheckpointsTable rows={rows.data.items} showJob empty={<Empty title="No managed checkpoint">Checkpoints of imported experiments are shown with the experiment.</Empty>} /> : rows.problem ? <Failure problem={rows.problem} retry={rows.refresh} /> : <Loading />}
    {rows.pager && rows.pager.total > 0 && <Pager {...rows.pager} />}
  </Panel>;
}

const waits: Record<string, string> = { lease_expired: "After a lost worker", preemption: "After a preemption", failure: "After a failure" };

export default function RecoveryPage() {
  const [query, change] = useQuery();
  const summary = useApi<Schemas["RecoverySummary"]>(address("recovery"), 15_000);
  const view = views.some(([key]) => key === query.get("view")) ? query.get("view")! : "evidence";
  const data = summary.data, managed = data && data.attempts.length > 0;
  return (
    <>
      <PageHead title="Checkpoints and recovery" source={summary} asOf={data?.as_of}>What happened to interrupted training, how much progress was kept and how long it took to continue.</PageHead>
      {summary.problem && !data && <Panel flush><Failure problem={summary.problem} retry={summary.refresh} /></Panel>}
      {managed && (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.1fr_1fr]">
          <Panel title="Managed history"><Facts items={[
            { label: "Accepted checkpoints", value: count(data.checkpoints) }, { label: "Restores", value: count(data.restores) },
            { label: "Average restore", value: duration(data.restore_average_seconds), note: "small CPU workloads" }, { label: "Updates kept", value: count(data.kept_updates), note: "not repeated because of a checkpoint" },
            ...data.next_claim.map((row) => ({ label: waits[row.phase] ?? words(row.phase), value: duration(row.average_seconds), note: `average to the next attempt, ${count(row.samples)} samples` })),
          ]} /></Panel>
          <Panel title="Attempts by recorded state" note="“Not closed” has no recorded end: the attempt runs now, or its test stopped without ending it."><Bars label="Attempts" rows={data.attempts.map((row) => ({ key: row.key, name: row.key === "running" ? <Status value="stale" label="Not closed" /> : <Status value={row.key} />, value: row.count }))} /></Panel>
        </div>
      )}
      <Choice label="View" value={view} onChange={(value) => change({ view: value === "evidence" ? null : value, hardware: null })} options={views} />
      {view === "evidence" ? <><Drill /><Imported /></> : view === "managed" ? <Managed /> : <Checkpoints />}
    </>
  );
}

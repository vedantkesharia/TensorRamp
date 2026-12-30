"use client";
import { useState } from "react";
import { DotRows } from "@/components/charts/bars";
import { Lines } from "@/components/charts/lines";
import { StepLanes } from "@/components/charts/lanes";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { Id, JobId, methods, modelName, When } from "@/components/console/tables";
import { Choice, Select } from "@/components/ui/controls";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Scope } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, type Schemas } from "@/lib/api";
import { differences, losses, pick, type Run } from "@/lib/experiments";
import { bytes, count, decimal, duration, short, words } from "@/lib/format";

type Detail = Schemas["ExperimentDetail"];
const quality = [["normalized_exact_match", "Exact match"], ["field_accuracy", "Field accuracy"], ["schema_compliance_rate", "Schema compliance"], ["valid_json_rate", "Valid JSON"], ["missing_field_rate", "Missing fields"], ["accuracy", "Accuracy"]] as const;
const colours = ["var(--s1)", "var(--s2)"] as const;
const name = (detail: Detail) => methods[detail.experiment.method ?? ""] ?? "Training";
const tick = (value: number) => value.toFixed(2);

function Loss({ details, names }: { details: Detail[]; names: string[] }) {
  const [view, setView] = useState("methods");
  const two = details.length === 2;
  const mode = two ? view : "runs";
  const chosen = mode === "methods"
    ? details.map((detail, index) => ({ key: `run${index}`, run: pick(detail.runs, "uninterrupted"), name: `${names[index]}, uninterrupted`, color: colours[index]!, dash: undefined as string | undefined }))
    : details.slice(mode === "runs1" ? 1 : 0, mode === "runs1" ? 2 : 1).flatMap((detail) => ([["uninterrupted", "Uninterrupted", "var(--s4)", undefined], ["interrupted", "Interrupted", "var(--s1)", undefined], ["resumed", "Resumed from checkpoint", "var(--s2)", "5 4"]] as const).map(([key, label, color, dash]) => ({ key, run: pick(detail.runs, key), name: label, color, dash: dash as string | undefined })));
  const shown = chosen.filter((item) => item.run && item.run.history.length);
  const step = mode === "methods" ? null : shown.find((item) => item.key === "resumed")?.run?.starting_step;
  const difference = mode === "methods" ? null : details[mode === "runs1" ? 1 : 0]?.loss_absolute_differences;
  return (
    <Panel title="Training loss" note={mode === "methods" ? "Each point is the loss of one optimizer step on its own batch, not a validation loss." : difference?.length ? `Largest difference between resumed and uninterrupted: ${Math.max(...difference).toExponential(1)}. The lines lie on top of each other.` : "A resumed run is drawn only for the steps it executed itself."}
      actions={two && <Choice label="Loss view" value={view} onChange={setView} options={[["methods", `${names[0]} and ${names[1]}`], ["runs0", `${names[0]} recovery`], ["runs1", `${names[1]} recovery`]]} />}>
      {shown.length ? <Lines label="Training loss per optimizer step" unit="Loss" format={tick} data={losses(shown)} marks={step ? [{ x: step, label: "Checkpoint" }] : []}
        series={shown.map(({ key, name: label, color, dash }) => ({ key, name: label, color, dash, width: key === "uninterrupted" ? 5 : 2 }))} /> : <Empty title="No loss history was recorded" />}
    </Panel>
  );
}

function Quality({ details, names }: { details: Detail[]; names: string[] }) {
  const runs = details.map((detail) => pick(detail.runs, "uninterrupted"));
  const splits = [...new Set(runs.flatMap((run) => Object.keys(run?.evaluation ?? {})))].sort((a, b) => ["test", "unseen", "validation"].indexOf(a) - ["test", "unseen", "validation"].indexOf(b));
  const [picked, setPicked] = useState("");
  const split = splits.includes(picked) ? picked : splits[0];
  if (!split) return null;
  // Each method was measured against its own base: LoRA in FP16, QLoRA with the 4-bit model. They are never exchanged.
  const bases = details.map((detail) => detail.runs.find((run) => run.baseline[split])?.baseline[split]);
  const value = (source: Record<string, number> | undefined, key: string) => source?.[key] ?? null;
  const rows = quality.map(([key, label]) => ({ name: label, values: Object.fromEntries(runs.flatMap((run, index) => [[`base${index}`, value(bases[index], key)], [`run${index}`, value(run?.evaluation[split], key)]])) as Record<string, number | null> })).filter((row) => Object.values(row.values).some((item) => item !== null));
  const examples = runs.find((run) => run?.evaluation[split])?.evaluation[split]?.examples;
  const accuracy = rows.find((row) => row.name === "Field accuracy")?.values;
  const changes = names.flatMap((label, index) => {
    const before = accuracy?.[`base${index}`], after = accuracy?.[`run${index}`];
    return typeof before === "number" && typeof after === "number" ? [`${label} ${after > before ? "raised" : after < before ? "lowered" : "did not change"} field accuracy from ${decimal(before * 100, 1)}% to ${decimal(after * 100, 1)}%.`] : [];
  });
  const columns = names.flatMap((label, index) => [...(bases[index] ? [{ key: `base${index}`, name: `${label} base`, color: colours[index]!, hollow: true }] : []), { key: `run${index}`, name: details[index]!.experiment.method === "full" ? "Trained model" : `${label} tuned`, color: colours[index]!, hollow: false }]);
  return (
    <Panel title="Held-out quality" note={`${changes.join(" ")} Only ${examples ?? "a few"} examples in this split: one example moves a rate by ${examples ? decimal(100 / examples, 1) : "several"} points. This split is too small to rank them.`}
      actions={splits.length > 1 && <Choice label="Split" value={split} onChange={setPicked} options={splits.map((key) => [key, words(key)] as const)} />}>
      <DotRows label={`Quality on the ${split} split`} rows={rows} series={columns} />
      <div className="-mx-4 mt-3 border-t border-line"><Table caption={`Quality values, ${split} split`} compact rows={rows} rowKey={(row) => row.name} columns={[
        { head: "Metric", cell: (row) => row.name }, ...columns.map((column) => ({ head: column.name, numeric: true, cell: (row: (typeof rows)[number]) => { const found = row.values[column.key]; return typeof found === "number" ? `${decimal(found * 100, 1)}%` : "–"; } })),
      ]} /></div>
    </Panel>
  );
}

const last = (run: Run | null) => run?.history.at(-1)?.loss;
const average = (run: Run | null) => (run?.checkpoint_seconds.length ? run.checkpoint_seconds.reduce((sum, item) => sum + (item.seconds ?? 0), 0) / run.checkpoint_seconds.length : null);

function Performance({ details, names }: { details: Detail[]; names: string[] }) {
  const runs = details.map((detail) => ({ whole: pick(detail.runs, "uninterrupted"), resumed: pick(detail.runs, "resumed") }));
  type Pair = (typeof runs)[number];
  const lines: { name: string; note?: string; value: (pair: Pair) => number | null | undefined; format: (value: number) => string }[] = [
    { name: "Training speed", note: "input tokens per second", value: (pair) => pair.whole?.input_tokens_per_second, format: count },
    { name: "Training time", note: "optimizer steps only", value: (pair) => pair.whole?.training_seconds, format: duration },
    { name: "Run time", note: "with loading, checkpoints and evaluation", value: (pair) => pair.whole?.duration_seconds, format: duration },
    { name: "Peak allocated GPU memory", value: (pair) => pair.whole?.peak_allocated_bytes, format: bytes },
    { name: "Peak reserved GPU memory", note: "held by the PyTorch allocator", value: (pair) => pair.whole?.peak_reserved_bytes, format: bytes },
    { name: "GPU memory of the device", value: (pair) => pair.whole?.gpu_total_bytes, format: bytes },
    { name: "Trainable parameters", value: (pair) => pair.whole?.trainable_parameters, format: count },
    { name: "Checkpoint save", note: "average", value: (pair) => average(pair.whole), format: duration },
    { name: "Checkpoint restore", value: (pair) => pair.resumed?.restore_seconds, format: duration },
    { name: "Last training loss", note: "one batch", value: (pair) => last(pair.whole), format: (value) => decimal(value, 4) },
  ];
  const rows = lines.filter((line) => runs.some((pair) => typeof line.value(pair) === "number"));
  return (
    <Panel title="Infrastructure performance" note="From the uninterrupted runs. Speed and memory say nothing about the quality of the model." flush>
      <Table caption="Training performance" compact rows={rows} rowKey={(row) => row.name} columns={[
        { head: "Measure", cell: (row) => <span className="block min-w-36">{row.name}{row.note && <span className="block text-xs text-faint">{row.note}</span>}</span> },
        ...names.map((label, index) => ({ head: label, numeric: true, cell: (row: (typeof rows)[number]) => { const value = row.value(runs[index]!); return typeof value === "number" ? row.format(value) : <span className="text-faint">not recorded</span>; } })),
        ...(names.length === 2 ? [{ head: `${names[1]} against ${names[0]}`, numeric: true, cell: (row: (typeof rows)[number]) => { const a = row.value(runs[0]!), b = row.value(runs[1]!); return typeof a === "number" && typeof b === "number" && a !== 0 ? `${decimal(b / a, 2)}×` : "–"; } }] : []),
      ]} />
    </Panel>
  );
}

export default function ExperimentsPage() {
  const [query, change] = useQuery();
  const list = useApi<{ items: Schemas["Experiment"][] }>(address("experiments", { limit: 100 }));
  const pairs = useApi<Schemas["ExperimentPair"][]>(address("experiment-pairs"));
  const items = list.data?.items ?? [];
  const pair = pairs.data?.[0];
  const waiting = !list.data || (!pairs.data && !pairs.problem);
  const a = waiting ? "" : query.get("a") ?? pair?.lora_job_id ?? items[0]?.job_id ?? "";
  const b = waiting ? "" : query.get("b") ?? (query.get("a") ? "" : pair?.qlora_job_id ?? "");
  const first = useApi<Detail>(a ? address(`experiments/${encodeURIComponent(a)}`) : null);
  const second = useApi<Detail>(b && b !== a ? address(`experiments/${encodeURIComponent(b)}`) : null);
  const title = (row: Schemas["Experiment"]) => `${methods[row.method ?? ""] ?? "Training"}, ${modelName(row.model)}, ${short(row.job_id)}`;
  const problem = list.problem ?? first.problem ?? second.problem;
  const details = first.data ? [first.data, ...(b && second.data ? [second.data] : [])] : [];
  const same = details.length === 2 && name(details[0]!) === name(details[1]!);
  const names = details.map((detail) => (same ? `${name(detail)} ${short(detail.experiment.job_id)}` : name(detail)));
  const changed = details.length === 2 ? differences(details[0]!.configuration, details[1]!.configuration) : [];
  const basic = details.length === 2 && (["model", "dataset", "scope", "hardware", "steps"] as const).filter((key) => details[0]!.experiment[key] !== details[1]!.experiment[key]);
  const known = pairs.data?.find((row) => [row.lora_job_id, row.qlora_job_id].every((id) => id === a || id === b));
  const limits = [...new Set([...details.flatMap((detail) => detail.limitations), ...(known?.limitations ?? [])])];
  const ready = details.length > 0 && (!b || details.length === 2);
  return (
    <>
      <PageHead title="Training experiments">Results of runs that were started by hand and registered after their files were validated. Nothing here is a live measurement.</PageHead>
      {items.length === 0 && list.data ? <Panel flush><Empty title="No experiment is registered">Import a validated comparison from the command line to analyse it here.</Empty></Panel> : (
        <Panel flush>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
            <Select label="Experiment" value={a} onChange={(value) => change({ a: value, b: b === value ? null : b })} options={items.map((row) => [row.job_id, title(row)] as const)} />
            <Select label="Compare with" value={b} onChange={(value) => change({ a, b: value || null })} options={[["", "Nothing"], ...items.filter((row) => row.job_id !== a).map((row) => [row.job_id, title(row)] as const)]} />
            {details[0] && <span className="ml-auto"><Scope value={details[0].experiment.scope} /></span>}
          </div>
          {ready && basic && basic.length > 0 && <p role="note" className="border-t border-line px-4 py-2.5 text-[0.8125rem] text-warn">These experiments differ in {basic.join(", ")}. Their numbers are not directly comparable.</p>}
        </Panel>
      )}
      {!ready ? items.length === 0 && list.data ? null : <Panel flush>{problem ? <Failure problem={problem} retry={() => { list.refresh(); first.refresh(); second.refresh(); }} /> : <Loading rows={8} />}</Panel> : (
        <>
          <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-2"><Loss details={details} names={names} /><Performance details={details} names={names} /></div>
          <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-2">
            <Quality details={details} names={names} />
            <div className="min-w-0 space-y-4">
              {details.map((detail, index) => (
                <Panel key={detail.experiment.job_id} title={`${names[index]} runs`}>
                  <StepLanes label={`Runs of ${names[index]}`} runs={detail.runs.map((run) => ({ key: run.id, label: words(run.stage ?? ((run.starting_step ?? 0) > 0 ? "resumed" : run.status === "interrupted" ? "interrupted" : "uninterrupted")), outcome: run.status ?? "unknown", from: run.starting_step ?? 0, to: run.final_step ?? 0, checkpoints: run.checkpoint_steps }))} />
                </Panel>
              ))}
            </div>
          </div>
          {details.length === 2 && <Panel title="Configuration differences" note={`Everything else in the two specifications is equal.${known ? " The registry validated these two as a pair." : ""}`} flush>
            <Table caption="Configuration differences" compact rows={changed} rowKey={(row) => row.path} empty={<Empty title="The specifications are identical" />} columns={[{ head: "Setting", cell: (row) => <span className="font-mono text-xs">{row.path}</span> }, { head: names[0], cell: (row) => <span className="break-all font-mono text-xs">{row.a}</span> }, { head: names[1], cell: (row) => <span className="break-all font-mono text-xs">{row.b}</span> }]} /></Panel>}
          <Panel title="Provenance and limits">
            <div className="space-y-4">{details.map((detail, index) => {
              const run = pick(detail.runs, "uninterrupted") ?? detail.runs[0];
              return <Facts key={detail.experiment.job_id} items={[{ label: `${names[index]} registry record`, value: <JobId value={detail.experiment.job_id} />, note: <When value={detail.experiment.registered_at} /> }, { label: "Hardware", value: detail.experiment.hardware ?? "–", note: run?.gpus_assigned ? `${run.gpus_used ?? "?"} of ${run.gpus_assigned} assigned GPUs used` : undefined },
                { label: "Software", value: run ? `PyTorch ${run.runtime.torch ?? "–"}` : "–", note: run?.runtime.transformers ? `Transformers ${run.runtime.transformers}, PEFT ${run.runtime.peft ?? "–"}` : undefined }, { label: "Result hash", value: run ? <Id value={run.result_sha256} /> : "–" }]} />;
            })}</div>
            {limits.length > 0 && <ul className="mt-4 list-disc space-y-0.5 pl-4 text-[0.8125rem] text-soft">{limits.map((item) => <li key={item}>{item.charAt(0).toUpperCase() + item.slice(1)}</li>)}</ul>}
          </Panel>
        </>
      )}
    </>
  );
}

"use client";
import { useState } from "react";
import { Grouped } from "@/components/charts/grouped";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { JobId, modelName } from "@/components/console/tables";
import { Choice, Select } from "@/components/ui/controls";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Scope, Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, type Schemas } from "@/lib/api";
import { count, decimal, duration, short, utc, words } from "@/lib/format";
import { levels, relation, spread, type Cell, type Spread } from "@/lib/inference";

type Benchmark = Schemas["Benchmark"];
type Ratio = { ratio: number | null; ranges_overlap?: boolean };

const measures = {
  throughput: ["Throughput", [["output_tokens_per_second", "Output tokens per second"], ["input_tokens_per_second", "Input tokens per second"], ["requests_per_second", "Requests per second"], ["goodput_requests_per_second", "Goodput: requests per second within the targets"]]],
  latency: ["Latency", [["latency_ms_p50", "Full answer p50, ms"], ["latency_ms_p95", "Full answer p95, ms"], ["latency_ms_p99", "Full answer p99, ms"], ["slo_attainment", "Share of requests within all targets"]]],
  first: ["Time to first token", [["ttft_ms_p50", "Time to first token p50, ms"], ["ttft_ms_p95", "Time to first token p95, ms"], ["ttft_ms_p99", "Time to first token p99, ms"]]],
  token: ["Time per output token", [["tpot_ms_p50", "Time per output token p50, ms"], ["tpot_ms_p95", "Time per output token p95, ms"], ["tpot_ms_p99", "Time per output token p99, ms"]]],
  gpu: ["GPU", [["gpu_utilization_mean_percent", "Mean GPU utilization, %"], ["gpu_memory_peak_mib", "Peak GPU memory of the device, MiB"], ["server_kv_cache_usage_max", "Highest KV cache use, share"], ["server_running_max", "Most requests running at once"]]],
} as const;

const show = (metric: string) => (value: number) =>
  metric === "slo_attainment" || metric === "server_kv_cache_usage_max" ? `${decimal(value * 100, metric === "slo_attainment" ? 0 : 1)}%` : value >= 100 ? count(value) : decimal(value, value >= 10 ? 1 : 2);
const target = (metric: string, slo: Benchmark["slo"]) => {
  const key = metric.replace(/_p\d+$/, "");
  return metric === "slo_attainment" ? { value: 0.95, label: "95% needed" } : slo[key] !== undefined ? { value: slo[key], label: `Target ${slo[key]} ms` } : undefined;
};

const comparisons = {
  adapter: { label: "Base and adapter", a: { server: "lora", target: "base" }, b: { server: "lora", target: "adapter" }, names: ["Base model", "LoRA adapter"], colors: ["var(--s1)", "var(--s2)"], note: "Both were served by the same vLLM server with LoRA enabled." },
  overhead: { label: "LoRA support on and off", a: { server: "base", target: "base" }, b: { server: "lora", target: "base" }, names: ["Base-only server", "LoRA-enabled server"], colors: ["var(--s4)", "var(--s1)"], note: "Requests to the base model, sent to a server without and with LoRA support. The base-only server ran once per level, so it has no repeat range." },
} as const;

const percentile = (value: Spread | null) => (value ? count(value.median) : <span className="text-faint" title="Too few requests">–</span>);

function Analysis({ benchmark, cells, comparison }: { benchmark: Benchmark; cells: Cell[]; comparison: Schemas["Comparison"] | null }) {
  const [query, change] = useQuery();
  const group = (query.get("measure") ?? "throughput") in measures ? (query.get("measure") as keyof typeof measures | null) ?? "throughput" : "throughput";
  const key = query.get("compare") === "overhead" && cells.some((cell) => cell.server === "base") ? "overhead" : "adapter";
  const chosen = comparisons[key], all = levels(cells);
  const series = [{ key: "a", name: chosen.names[0], color: chosen.colors[0] }, { key: "b", name: chosen.names[1], color: chosen.colors[1] }];
  const ratios = (key === "adapter" ? comparison?.adapter_relative_to_base : comparison?.base_requests_with_lora_enabled_relative_to_without) as Record<string, Record<string, Ratio>> | undefined;
  const [level, setLevel] = useState(0);
  const concurrency = all.includes(level) ? level : all.at(-1)!;
  const table = ([["output_tokens_per_second", "Output tokens/s"], ["requests_per_second", "Requests/s"], ["goodput_requests_per_second", "Goodput, requests/s"], ["ttft_ms_p50", "First token p50, ms"], ["ttft_ms_p95", "First token p95, ms"], ["tpot_ms_p50", "Per output token p50, ms"], ["tpot_ms_p95", "Per output token p95, ms"], ["latency_ms_p50", "Full answer p50, ms"], ["latency_ms_p95", "Full answer p95, ms"]] as const)
    .map(([metric, label]) => ({ metric, label, a: spread(cells, metric, { ...chosen.a, concurrency }), b: spread(cells, metric, { ...chosen.b, concurrency }), ratio: ratios?.[String(concurrency)]?.[metric] }));
  const text = (value: Spread | null, metric: string) => (value ? show(metric)(value.median) : "–");
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <Choice label="Comparison" value={key} onChange={(value) => change({ compare: value === "adapter" ? null : value })} options={Object.entries(comparisons).filter(([name]) => name === "adapter" || cells.some((cell) => cell.server === "base")).map(([name, item]) => [name, item.label] as const)} />
        <Choice label="Measure" value={group} onChange={(value) => change({ measure: value === "throughput" ? null : value })} options={Object.entries(measures).map(([name, [label]]) => [name, label] as const)} />
      </div>
      <Panel title={measures[group][0]} note={`${chosen.note} Bars are medians, thin lines the lowest and highest repeat.`}>
        <div className="grid gap-x-10 gap-y-6 pt-2 lg:grid-cols-2">
          {measures[group][1].map(([metric, label]) => (
            <Grouped key={metric} label={`${label}, by concurrency`} unit={label} series={series} format={show(metric)} limit={target(metric, benchmark.slo)}
              groups={all.map((value) => ({ group: `${value} at once`, values: { a: spread(cells, metric, { ...chosen.a, concurrency: value }), b: spread(cells, metric, { ...chosen.b, concurrency: value }) } }))} />
          ))}
        </div>
      </Panel>
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <Panel title="Side by side" flush actions={<Choice label="Concurrency" value={String(concurrency)} onChange={(value) => setLevel(Number(value))} options={all.map((value) => [String(value), `${value} at once`] as const)} />}>
          <Table caption={`Comparison at concurrency ${concurrency}`} compact rows={table} rowKey={(row) => row.metric} columns={[
            { head: "Measure", cell: (row) => row.label }, { head: chosen.names[0], numeric: true, cell: (row) => text(row.a, row.metric) }, { head: chosen.names[1], numeric: true, cell: (row) => text(row.b, row.metric) },
            { head: "Second against first", numeric: true, cell: (row) => <>{relation(row.ratio?.ratio)}{row.ratio?.ranges_overlap && <span className="ml-1.5 text-faint" title="The repeat ranges overlap">within spread</span>}</> },
          ]} />
        </Panel>
        <Panel title="Service targets" note="Fixed before the measured requests were sent. A level holds when every repeat had no failure and at least 95% of its requests met all three targets.">
          <Facts items={[{ label: "First token", value: `${benchmark.slo.ttft_ms} ms` }, { label: "Per output token", value: `${benchmark.slo.tpot_ms} ms` }, { label: "Full answer", value: `${benchmark.slo.latency_ms} ms` }]} />
          <div className="-mx-4 mt-3 border-t border-line"><Table caption="Target attainment" compact rows={(["base", "adapter"] as const).flatMap((mode) => all.map((value) => ({ mode, value, cells: cells.filter((cell) => cell.server === "lora" && cell.target === mode && cell.concurrency === value) })))} rowKey={(row) => `${row.mode}-${row.value}`} columns={[
            { head: "Requests to", cell: (row) => (row.mode === "base" ? "Base model" : "LoRA adapter") }, { head: "Concurrency", numeric: true, cell: (row) => row.value },
            { head: "Lowest attainment", numeric: true, cell: (row) => { const found = spread(row.cells, "slo_attainment", {}); return found ? `${decimal(found.low * 100, 1)}%` : "–"; } },
            { head: "Holds", cell: (row) => { const holds = row.cells.length > 0 && row.cells.every((cell) => cell.state === "complete" && (cell.metrics.slo_attainment ?? 0) >= (comparison?.slo_attainment_threshold ?? 0.95) && cell.succeeded === cell.offered); return <Status value={holds ? "succeeded" : "failed"} label={holds ? "Yes" : "No"} />; } },
          ]} /></div>
        </Panel>
      </div>
    </>
  );
}

const startup = [["seconds_to_ready", "Start until ready", "s", 1], ["model_loading_seconds", "Model loading", "s", 2], ["model_loading_gib", "Model memory", "GiB", 2], ["kv_cache_gib", "KV cache", "GiB", 2], ["kv_cache_tokens", "KV cache tokens", "", 0], ["ready_used_mib", "Device memory when ready", "MiB", 0]] as const;

export default function InferencePage() {
  const [query, change] = useQuery();
  const list = useApi<Schemas["BenchmarkSummary"][]>(address("inference/benchmarks", { limit: 50 }));
  const id = query.get("id") ?? list.data?.find((row) => row.completeness === "complete")?.id ?? list.data?.[0]?.id ?? null;
  const path = id && `inference/benchmarks/${encodeURIComponent(id)}`;
  const detail = useApi<Benchmark>(path && address(path)), cells = useApi<Cell[]>(path && address(`${path}/cells`)), comparison = useApi<Schemas["Comparison"]>(path && address(`${path}/comparison`));
  const problem = list.problem ?? detail.problem ?? cells.problem;
  const data = detail.data;
  const main = cells.data?.filter((cell) => cell.server === "lora") ?? [], reference = cells.data?.filter((cell) => cell.server === "base") ?? [];
  const sum = (rows: Cell[], key: "offered" | "succeeded") => rows.reduce((total, cell) => total + cell[key], 0);
  const serving = (data?.serving ?? {}) as Record<string, Record<string, number | undefined>>;
  const versions = (data?.runtime.versions ?? {}) as Record<string, string>;
  const workload = (data?.workload ?? {}) as Record<string, unknown>;
  const prompt = workload.prompt_tokens as number[] | undefined;
  return (
    <>
      <PageHead title="Inference analytics">Measured cost of serving our LoRA adapter with vLLM, read from the benchmark registry. The run was started by hand and is not a running service.</PageHead>
      {list.data?.length === 0 ? <Panel flush><Empty title="No benchmark is registered">Register validated benchmark evidence from the command line to analyse it here.</Empty></Panel>
        : !data || !cells.data ? <Panel flush>{problem ? <Failure problem={problem} retry={() => { list.refresh(); detail.refresh(); cells.refresh(); }} /> : <Loading rows={8} />}</Panel> : (
          <>
            <Panel title={`${modelName(data.model_reference)} with ${data.adapter_name}`} actions={<>
              {(list.data?.length ?? 0) > 1 && <Select label="Benchmark" value={id!} onChange={(value) => change({ id: value })} options={list.data!.map((row) => [row.id, `${row.session_started_at.slice(0, 16).replace("T", " ")}, ${short(row.id)}`] as const)} />}
              <Status value={data.completeness} className="text-[0.8125rem]" /><Scope value={data.evidence_class} /></>}>
              <Facts items={[
                { label: "GPU", value: data.gpu ?? "–", note: `1 used, ${data.gpus_assigned} assigned to the session` }, { label: "Server", value: `vLLM ${versions.vllm ?? "–"}`, note: `PyTorch ${versions.torch ?? "–"}` },
                { label: "Session", value: utc(data.session_started_at) }, { label: "Main matrix", value: `${main.filter((cell) => cell.state === "complete").length} of ${main.length} cells`, note: `${count(sum(main, "succeeded"))} of ${count(sum(main, "offered"))} measured requests succeeded` },
                { label: "Base-only reference", value: `${reference.filter((cell) => cell.state === "complete").length} of ${reference.length} cells`, note: `${count(sum(reference, "succeeded"))} requests succeeded` },
                { label: "Request shape", value: prompt ? `${prompt[0]}–${prompt[1]} tokens in, ${String(workload.output_tokens)} out` : "–", note: "closed loop, synthetic prompts" },
                { label: "Adapter from", value: data.training_job_id ? <JobId value={data.training_job_id} /> : "–", note: "registered LoRA experiment" },
              ]} />
            </Panel>
            <Analysis benchmark={data} cells={cells.data} comparison={comparison.data} />
            {serving.lora && serving.base && <Panel title="Server start" note={comparison.data?.notes.startup ?? "One start per server."} flush>
              <Table caption="Server start and memory" compact rows={startup.filter(([key]) => serving.lora![key] !== undefined)} rowKey={([key]) => key} columns={[{ head: "Measure", cell: ([, label]) => label },
                ...(["base", "lora"] as const).map((server) => ({ head: server === "base" ? "Base-only server" : "LoRA-enabled server", numeric: true, cell: ([key, , unit, digits]: (typeof startup)[number]) => `${decimal(serving[server]![key], digits)} ${unit}` })),
                { head: "Difference", numeric: true, cell: ([key, , unit, digits]) => { const change = (serving.lora![key] ?? NaN) - (serving.base![key] ?? NaN); return `${change < 0 ? "−" : "+"}${decimal(Math.abs(change), digits)} ${unit}`; } }]} /></Panel>}
            <Panel title="All measured cells" note="One row per repeat, as stored in the registry" flush>
              <Table caption="Benchmark cells" compact rows={cells.data} rowKey={(row) => row.name} columns={[
                { head: "Cell", cell: (row) => <span className="whitespace-nowrap font-mono text-xs">{row.name}</span> }, { head: "Server", cell: (row) => <span className="whitespace-nowrap">{row.server === "lora" ? "LoRA-enabled" : "Base-only"}</span> }, { head: "Requests to", cell: (row) => <span className="whitespace-nowrap">{row.target === "base" ? "Base model" : "Adapter"}</span> },
                { head: "Concurrency", numeric: true, cell: (row) => row.concurrency }, { head: "Repeat", numeric: true, cell: (row) => row.repeat }, { head: "Succeeded", numeric: true, cell: (row) => `${row.succeeded}/${row.offered}` },
                { head: "Output tokens/s", numeric: true, cell: (row) => decimal(row.metrics.output_tokens_per_second, 1) }, { head: "First token p50 / p95 / p99, ms", numeric: true, cell: (row) => <Percentiles cell={row} metric="ttft_ms" /> }, { head: "Full answer p50 / p95 / p99, ms", numeric: true, cell: (row) => <Percentiles cell={row} metric="latency_ms" /> },
                { head: "Within targets", numeric: true, cell: (row) => (row.metrics.slo_attainment === null || row.metrics.slo_attainment === undefined ? "–" : `${decimal(row.metrics.slo_attainment * 100, 1)}%`) }, { head: "Measured", numeric: true, cell: (row) => duration(row.metrics.measured_seconds) },
              ]} />
            </Panel>
            <Panel title="How to read these numbers">
              <ul className="list-disc space-y-1 pl-4 text-[0.8125rem] text-soft"><li>Neither serving mode established the maximum capacity of the GPU. The highest tested level was {levels(cells.data).at(-1)} requests at once.</li>
                {["load", "repeats", "utilization", "memory"].flatMap((key) => (comparison.data?.notes[key] ? [<li key={key}>{comparison.data.notes[key].replace("`ranges_overlap` true means", "“Within spread” means")}</li>] : []))}
                {data.warnings.map((item) => <li key={item}>Recorded warning: {words(item.replace(":", ": "))}</li>)}</ul>
            </Panel>
          </>
        )}
    </>
  );
}

function Percentiles({ cell, metric }: { cell: Cell; metric: string }) {
  return <>{["p50", "p95", "p99"].map((name, index) => <span key={name}>{index > 0 && <span className="text-faint"> / </span>}{percentile(spread([cell], `${metric}_${name}`, {}))}</span>)}</>;
}

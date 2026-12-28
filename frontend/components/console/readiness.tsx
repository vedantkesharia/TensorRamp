"use client";
import { Check, CircleDashed, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { Panel } from "@/components/ui/panel";
import { Failure, Loading } from "@/components/ui/states";
import { address, useApi, type Schemas } from "@/lib/api";
import { cn } from "@/lib/cn";

const marks = { done: [Check, "text-good", "Done"], needed: [CircleDashed, "text-faint", "Not done"], attention: [TriangleAlert, "text-warn", "Needs attention"] } as const;

function Step({ step }: { step: Schemas["Step"] }) {
  const [Icon, tone, word] = marks[step.state];
  return (
    <li className="grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-2.5 border-t border-line px-4 py-2.5 text-[0.8125rem]">
      <Icon className={cn("mt-0.5 size-4", tone)} strokeWidth={2.25} aria-hidden="true" />
      <div className="min-w-0">
        <p className="font-medium"><span className="sr-only">{word}: </span>{step.title}{!step.required && step.state !== "done" && <span className="ml-2 font-normal text-faint">not required to run jobs</span>}</p>
        <p className="mt-0.5 max-w-[78ch] text-soft">{step.detail}</p>
        {step.command && <code tabIndex={0} aria-label="Command" className="mt-1.5 block w-fit max-w-full select-all overflow-x-auto whitespace-pre rounded-md bg-sunken px-2.5 py-1.5 font-mono text-xs">{step.command}</code>}
        {step.href && step.state !== "done" && <Link href={step.href} className="mt-1 inline-block underline decoration-line-strong underline-offset-2">Open the page for it</Link>}
      </div>
    </li>
  );
}

/** Every line is read from the running system. Once all is done, one line is enough. */
export function ReadinessList() {
  const found = useApi<Schemas["Readiness"]>(address("readiness"), 10_000);
  const data = found.data;
  if (!data) return <Panel title="Readiness" flush>{found.problem ? <Failure problem={found.problem} retry={found.refresh} /> : <Loading rows={3} />}</Panel>;
  const open = data.steps.filter((step) => step.state !== "done"), done = data.steps.filter((step) => step.state === "done");
  const title = data.accepts_jobs ? "Ready to run jobs" : data.missing === 1 ? "One step is missing before jobs can run" : `${data.missing} steps are missing before jobs can run`;
  return (
    <Panel title={title} flush note={open.length ? undefined : "Database, roles, tenants, worker, scheduler, MLflow and monitoring were checked just now."}>
      {open.length > 0 && <ol>{open.map((step) => <Step key={step.key} step={step} />)}</ol>}
      {done.length > 0 && (
        <details className="group border-t border-line text-[0.8125rem]"><summary className="cursor-pointer px-4 py-2.5 text-soft hover:text-ink">{done.length} of {data.steps.length} checks passed</summary><ol>{done.map((step) => <Step key={step.key} step={step} />)}</ol></details>
      )}
    </Panel>
  );
}

"use client";
import { ArrowLeft, Check } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { PageHead } from "@/components/console/page-head";
import { may, useSession } from "@/components/console/session";
import { Button } from "@/components/ui/button";
import { Field, Notice, TextField } from "@/components/ui/form";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { address, change, useApi, useChange, type Schemas } from "@/lib/api";
import { cn } from "@/lib/cn";
import { bytes, decimal, short } from "@/lib/format";
import { ceiling, check, defaults, request, start, targetsFor, type Draft, type Errors, type Options } from "@/lib/submission";

const steps = ["Workload", "Training", "Resources", "Review"] as const;
const cores = (value: number) => `${decimal(value / 1000, value % 1000 ? 2 : 0)} ${value === 1000 ? "core" : "cores"}`;
const dollars = (value: number) => `$${(value / 1e6).toFixed(2)}`;

function Steps({ at, go }: { at: number; go: (step: number) => void }) {
  return (
    <ol aria-label="Steps" className="flex flex-wrap gap-x-6 gap-y-1 text-[0.8125rem]">
      {steps.map((name, index) => (
        <li key={name} aria-current={index === at ? "step" : undefined}>
          <button type="button" disabled={index >= at} onClick={() => go(index)} className={cn("flex items-center gap-2 py-1", index === at ? "font-semibold" : index < at ? "text-soft hover:text-ink" : "text-faint")}>
            <span className={cn("numeric flex size-5 items-center justify-center rounded-full border text-xs", index === at ? "border-ink bg-ink text-on-ink" : "border-line-strong")}>{index < at ? <Check className="size-3" aria-label="done" /> : index + 1}</span>{name}
          </button>
        </li>
      ))}
    </ol>
  );
}

function Wizard({ options }: { options: Options }) {
  const router = useRouter();
  const [draft, setDraft] = useState<Draft>(() => start(options));
  const [step, setStep] = useState(0);
  const [shown, setShown] = useState(false);  // errors appear after the first attempt to continue
  const [preview, setPreview] = useState<Schemas["Preview"] | null>(null);
  const { busy, problem, run, clear } = useChange();
  const key = useRef("");  // belongs to exactly this content, so a repeated request finds the same job
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);
  useEffect(() => { if (moved.current) heading.current?.focus(); moved.current = true; }, [step]);

  const edit = (values: Partial<Draft>) => { setDraft((old) => ({ ...old, ...values })); clear(); };
  const workload = options.workloads.find((item) => item.id === draft.workload)!;
  const targets = targetsFor(options, draft.workload), target = targets.find((item) => item.id === draft.target), tenant = options.tenants.find((item) => item.id === draft.tenant);
  const errors = check(options, draft), most = ceiling(options, draft);
  const fields: string[][] = [["workload"], [...Object.keys(workload.settings), "seed", "every", "attempts"], ["tenant", "target", "cores", "memory", "priority"], []];
  const wrong = fields[step]!.filter((name) => errors[name]);
  const visible: Errors = shown ? errors : {};
  const text = (name: keyof Omit<Draft, "settings">) => ({ value: draft[name], error: visible[name], onChange: (event: { target: { value: string } }) => edit({ [name]: event.target.value }) });

  const go = (next: number) => { clear(); setShown(false); setStep(next); };
  const forward = async () => {
    if (wrong.length) { setShown(true); requestAnimationFrame(() => document.querySelector<HTMLElement>("[aria-invalid=true]")?.focus()); return; }
    if (step < 2) return go(step + 1);
    const found = await run(() => change<Schemas["Preview"]>("jobs/preview", request(draft)));
    if (found) { key.current = crypto.randomUUID(); setPreview(found); setShown(false); setStep(3); }
  };
  const submit = async () => {
    const made = await run(() => change<Schemas["Submitted"]>("jobs", request(draft), key.current));
    if (made) router.push(`/console/jobs/${made.job_id}`);
  };

  return (
    <>
      <Steps at={step} go={go} />
      <form noValidate onSubmit={(event) => { event.preventDefault(); if (!busy) void (step === 3 ? submit() : forward()); }}>
        <section className="max-w-3xl rounded-lg border border-line bg-surface p-5">
          <h2 ref={heading} tabIndex={-1} className="heading text-[1.0625rem] outline-none">{["What should run?", "How should it train?", "Where, and with how much?", "Check and submit"][step]}</h2>
          {step === 0 && (
            <>
              <fieldset className="mt-4 space-y-2.5"><legend className="sr-only">Workload</legend>
                {options.workloads.map((item) => (
                  <label key={item.id} className="flex cursor-pointer gap-3 rounded-md border border-line-strong p-3.5 hover:border-ink has-checked:border-ink has-checked:bg-sunken/60">
                    <input type="radio" name="workload" className="mt-1 accent-current" checked={draft.workload === item.id} onChange={() => edit({ workload: item.id, settings: defaults(item), every: String(Math.max(1, Math.round(item.settings.steps!.default / 3))), target: targetsFor(options, item.id)[0]?.id ?? "" })} />
                    <span><span className="font-semibold">{item.title}</span><span className="mt-0.5 block text-[0.8125rem] text-soft">{item.summary}</span>
                      <span className="mt-1.5 block text-xs text-faint">{item.method === "lora" ? "LoRA" : "Full training"}, {item.precision}, {item.device.toUpperCase()}. Model {item.model}, data {item.dataset}.</span></span>
                  </label>
                ))}
              </fieldset>
              <h3 className="mt-6 text-[0.8125rem] font-semibold">Not available</h3>
              <dl className="mt-1.5 text-[0.8125rem]">{options.unavailable.map((item) => <div key={item.title} className="grid gap-x-6 border-t border-line py-2 sm:grid-cols-[12rem_1fr]"><dt className="text-soft">{item.title}</dt><dd className="text-faint">{item.reason}</dd></div>)}</dl>
            </>
          )}
          {step === 1 && (
            <div className="mt-4 grid gap-x-6 gap-y-4 sm:grid-cols-2">
              {Object.entries(workload.settings).map(([name, setting]) => {
                const props = { value: draft.settings[name]!, onChange: (event: { target: { value: string } }) => edit({ settings: { ...draft.settings, [name]: event.target.value } }) };
                return setting.choices
                  ? <Field key={name} label={setting.label} help={setting.help}>{(field) => <select {...field} {...props}>{setting.choices!.map((value) => <option key={value} value={value}>{value}</option>)}</select>}</Field>
                  : <TextField key={name} label={setting.label} inputMode="decimal" error={visible[name]} help={setting.help ?? `${setting.minimum} to ${setting.maximum}`} {...props} />;
              })}
              <TextField label="Save a checkpoint every" inputMode="numeric" help="Steps. The final step is always saved." {...text("every")} />
              <TextField label="Random seed" inputMode="numeric" help="The same seed repeats the same run." {...text("seed")} />
              <TextField label="Attempts before it fails" inputMode="numeric" help="1 to 5. After a failure the next attempt continues from the last accepted checkpoint." {...text("attempts")} />
              <p className="self-end text-xs text-faint">Precision is {workload.precision}. {workload.runtime_limit}</p>
            </div>
          )}
          {step === 2 && (
            <div className="mt-4 grid gap-x-6 gap-y-4 sm:grid-cols-2">
              <Field label="Tenant" error={visible.tenant} help={tenant && `${tenant.active_jobs} of ${tenant.max_jobs} jobs running. Budget left ${dollars(tenant.remaining_microusd)}.`}>{(field) => <select {...field} value={draft.tenant} onChange={(event) => edit({ tenant: event.target.value })}>{options.tenants.map((item) => <option key={item.id} value={item.id}>{item.name ?? short(item.id)}</option>)}</select>}</Field>
              <Field label="Runs on" error={visible.target} help={target && `${cores(target.cpu_millicores)}, ${bytes(target.ram_bytes)}. ${target.ready ? "Accepts jobs now." : "Not running now. Jobs will wait."}`}>{(field) => <select {...field} value={draft.target} onChange={(event) => edit({ target: event.target.value })}>{targets.length === 0 && <option value="">None available</option>}{targets.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select>}</Field>
              <TextField label="CPU cores" inputMode="decimal" help={`At most ${cores(most.cpu)} here`} {...text("cores")} />
              <TextField label="Memory in GiB" inputMode="decimal" help={`At most ${bytes(most.ram)} here`} {...text("memory")} />
              <TextField label="Priority" inputMode="numeric" help={target?.ordering === "priority" ? `0 to 100. Higher runs first${target.preemption ? " and may pause a lower one at a checkpoint" : ""}.` : "0 to 100. This target runs jobs in order of arrival, so priority has no effect."} {...text("priority")} />
              <p className="self-end text-xs text-faint">No GPU. Local CPU time is not charged against the budget.</p>
            </div>
          )}
          {step === 3 && preview && (
            <>
              <Facts className="mt-4" items={[
                { label: "Workload", value: workload.title }, { label: "Runs on", value: preview.target.name, note: preview.target.ready ? "accepts jobs now" : "not running, the job will wait" }, { label: "Tenant", value: tenant?.name ?? short(draft.tenant) },
                { label: "CPU", value: cores(Math.round(Number(draft.cores) * 1000)) }, { label: "Memory", value: `${draft.memory} GiB` }, { label: "Priority", value: draft.priority }, { label: "Checkpoints", value: preview.checkpoints, note: `every ${draft.every} steps` },
                { label: "Attempts", value: draft.attempts }, { label: "Seed", value: draft.seed }, ...Object.entries(workload.settings).map(([name, setting]) => ({ label: setting.label, value: draft.settings[name]! })),
              ]} />
              {preview.notes.length > 0 && <ul className="mt-5 list-disc space-y-1 pl-4 text-[0.8125rem] text-soft">{preview.notes.map((note) => <li key={note}>{note}</li>)}</ul>}
              <details className="mt-5 text-[0.8125rem]"><summary className="cursor-pointer text-soft hover:text-ink">Complete specification</summary><pre tabIndex={0} aria-label="Complete specification" className="mt-2 max-h-80 overflow-auto rounded-md bg-sunken p-3 font-mono text-xs leading-5">{JSON.stringify(preview.manifest, null, 2)}</pre></details>
            </>
          )}
          {shown && wrong.length > 0 && <Notice className="mt-4" problem={{ code: "invalid", message: wrong.length === 1 ? "One field needs a change" : `${wrong.length} fields need a change` }} />}
          <Notice problem={problem} className="mt-4" />
          <div className="mt-5 flex flex-wrap gap-2 border-t border-line pt-4">
            {step > 0 && <Button size="md" disabled={busy} onClick={() => go(step - 1)}>Back</Button>}
            <Button type="submit" size="md" variant="solid" disabled={busy}>{step === 3 ? (busy ? "Submitting…" : "Submit job") : step === 2 ? (busy ? "Checking…" : "Review") : "Continue"}</Button>
          </div>
        </section>
      </form>
    </>
  );
}

export default function NewJobPage() {
  const operator = may(useSession().account, "operator");
  const options = useApi<Options>(operator ? address("submission") : null);
  const data = options.data;
  return (
    <>
      <Link href="/console/jobs" className="inline-flex items-center gap-1.5 text-[0.8125rem] text-soft hover:text-ink"><ArrowLeft className="size-3.5" aria-hidden="true" />Training jobs</Link>
      <PageHead title="New job">The scheduler decides when it starts. Submitting it reserves nothing yet.</PageHead>
      {!operator ? <Panel flush><Empty title="Your role cannot submit jobs">An administrator can give your account the role operator.</Empty></Panel>
        : !data ? <Panel flush>{options.problem ? <Failure problem={options.problem} retry={options.refresh} /> : <Loading rows={6} />}</Panel>
          : !data.tenants.length ? <Panel flush><Empty title="No tenant to submit for">Your account has no tenant, or no tenant has a quota yet. An administrator can grant one.</Empty></Panel>
            : !data.targets.length ? <Panel flush><Empty title="No place to run jobs is approved">An administrator sees what is missing on the overview page.</Empty></Panel>
              : <Wizard options={data} />}
    </>
  );
}

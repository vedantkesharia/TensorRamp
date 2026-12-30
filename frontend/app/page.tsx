import { ArrowRight, ArrowUpRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { AttemptLanes } from "@/components/charts/lanes";
import { recordedLanes } from "@/components/console/recorded";
import { Architecture } from "@/components/landing/architecture";
import { Logo } from "@/components/logo";
import { ThemeToggle } from "@/components/theme-toggle";
import { buttonStyle } from "@/components/ui/button";
import { Scope } from "@/components/ui/status";
import { cn } from "@/lib/cn";
import { evidence, fact, type EvidenceRecord } from "@/lib/evidence";
import { guides, repository } from "@/lib/site";

const wide = "mx-auto w-full max-w-[76rem] px-5 sm:px-8";
const lead = "max-w-[58ch] text-[1.0625rem] leading-relaxed text-soft";
const title = "display text-[clamp(1.75rem,3.4vw,2.5rem)]";

const Section = ({ id, children, className }: { id: string; children: ReactNode; className?: string }) => (
  <section id={id} aria-labelledby={`${id}-title`} className={cn("border-t border-line py-16 sm:py-24", className)}><div className={wide}>{children}</div></section>
);

/** Two measured values on one scale. */
function Pair({ caption, rows, note }: { caption: string; rows: { name: string; color: string; found: { value: string; number?: number | null } }[]; note?: string }) {
  const top = Math.max(...rows.map((row) => row.found.number ?? 0));
  return (
    <figure aria-label={caption}>
      <figcaption className="mb-2 text-sm font-medium">{caption}{note && <span className="ml-2 font-normal text-faint">{note}</span>}</figcaption>
      {rows.map((row) => (
        <div key={row.name} className="grid grid-cols-[4.75rem_1fr] items-center gap-3 py-1 text-sm">
          <span className="text-soft">{row.name}</span>
          <span className="flex items-center gap-2.5"><span className="h-5 rounded-r-[3px]" style={{ width: `${(70 * (row.found.number ?? 0)) / top}%`, background: row.color }} /><span className="numeric whitespace-nowrap font-medium">{row.found.value}</span></span>
        </div>
      ))}
    </figure>
  );
}

function Source({ record, children }: { record: EvidenceRecord; children?: ReactNode }) {
  return <p className="mt-5 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[0.8125rem] text-faint"><Scope value={record.scope} /><span>{children ?? record.limitations.join(". ")}.</span></p>;
}

const policies = [
  ["Fair share", "Tenants receive capacity by weight. Quotas limit jobs, CPU, memory, GPUs and estimated budget."],
  ["Priority with aging", "Important jobs go first. Waiting jobs gain priority, and one that has waited past a limit moves to the front."],
  ["Admission", "A job starts only when a worker with current health reports has room for all of its resources."],
  ["Preemption", "A running job is asked to stop at a checkpoint. Its capacity moves only after its process has provably ended."],
] as const;

const stack = [["Control plane", "Python, FastAPI, SQLAlchemy, PostgreSQL 17"], ["Training", "PyTorch, Transformers, PEFT, bitsandbytes"], ["Inference", "vLLM, with our own load client"], ["Workers", "Docker, Kubernetes, Helm, mutual TLS"], ["Tracking", "MLflow, Prometheus, Grafana"], ["Console", "Next.js, React, TypeScript, Tailwind CSS"]] as const;

export default function LandingPage() {
  const find = evidence();
  const recovery = find("kubernetes-recovery"), lost = find("kubernetes-lost-node"), preemption = find("kubernetes-preemption"), vllm = find("vllm-lora"), tuning = find("lora-qlora"), aws = find("aws-installation"), distributed = find("aws-distributed"), resumed = find("cuda-resume"), simulated = find("gpu-scheduling"), timings = find("kubernetes-timings");
  const timeline = recordedLanes(recovery.timeline!);
  const steps = [
    ["The lease runs out", fact(lost, "Authority ended"), "The control plane stops trusting the worker. A new attempt gets a higher fencing token, and every late message with the old one is refused."],
    ["Its capacity is quarantined", fact(lost, "Capacity quarantined"), "A silent machine may still be computing. Its resources are not given to another job on the strength of a guess."],
    ["The node returns and proves the end", fact(lost, "Node back to released"), "Only evidence that the old container has ended frees the capacity again."],
  ] as const;
  return (
    <div className="text-[0.9375rem]">
      <header className="sticky top-0 z-30 border-b border-line bg-page/95">
        <div className={cn(wide, "flex h-15 items-center gap-6")}>
          <Link href="/" aria-label="TensorRamp home"><Logo className="text-[1.1875rem]" /></Link>
          <nav aria-label="Page" className="hidden gap-5 text-sm text-soft md:flex">{[["#architecture", "Architecture"], ["#recovery", "Recovery"], ["#scheduling", "Scheduling"], ["#benchmarks", "Benchmarks"], ["#evidence", "Evidence"]].map(([href, name]) => <a key={href} href={href} className="hover:text-ink">{name}</a>)}</nav>
          <div className="ml-auto flex items-center gap-1.5"><ThemeToggle />
            <a href={repository} target="_blank" rel="noreferrer" className={cn(buttonStyle({ variant: "quiet" }), "hidden sm:inline-flex")}>GitHub<ArrowUpRight aria-hidden="true" /></a>
            <Link href="/console" className={buttonStyle({ variant: "solid" })}>Open console</Link></div>
        </div>
      </header>
      <main id="main">
        <section className={cn(wide, "pb-14 pt-14 sm:pt-20")}>
          <h1 className="display max-w-[15ch] text-[clamp(2.5rem,7.2vw,5.25rem)]">Lose the worker. Keep the training.</h1>
          <div className="mt-7 flex flex-wrap items-end justify-between gap-x-12 gap-y-7">
            <p className="max-w-[54ch] text-[1.125rem] leading-relaxed text-soft">TensorRamp is a distributed ML infrastructure platform for reliable model training, GPU-aware scheduling, checkpoint recovery, inference benchmarking and experiment management.</p>
            <div className="flex flex-wrap gap-2.5"><Link href="/console" className={buttonStyle({ variant: "solid", size: "lg" })}>Open console<ArrowRight aria-hidden="true" /></Link><a href="#recovery" className={buttonStyle({ size: "lg" })}>See how recovery works</a></div>
          </div>
          <div className="mt-14 rounded-lg border border-line-strong bg-surface p-5 sm:p-7">
            <div className="mb-5 flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2"><h2 className="heading text-[1.0625rem]">{recovery.timeline!.title}</h2><Scope value={recovery.scope} /></div>
            <AttemptLanes lanes={timeline.lanes} length={timeline.length} label={recovery.timeline!.title} animate />
            <dl className="mt-6 grid gap-x-8 gap-y-4 border-t border-line pt-5 sm:grid-cols-3">
              {[["From lost pod to finished job", fact(recovery, "Pod deleted to result").value], ["Loss difference to an uninterrupted run", fact(recovery, "Largest loss difference").value], ["Trained adapter, compared file by file", fact(recovery, "Adapter").value]].map(([name, value]) => <div key={name}><dt className="text-[0.8125rem] text-faint">{name}</dt><dd className="numeric heading mt-0.5 text-[1.375rem]">{value}</dd></div>)}
            </dl>
            <p className="mt-4 text-[0.8125rem] text-faint">A recorded drill of {recovery.date}, not a live view. {recovery.limitations.join(". ")}.</p>
          </div>
        </section>

        <Section id="architecture">
          <div className="mb-10 grid gap-x-12 gap-y-4 lg:grid-cols-2"><h2 id="architecture-title" className={title}>One database decides. Workers only ask.</h2><p className={lead}>Every job, lease and reservation is a row in PostgreSQL. Workers hold no database access: they authenticate with their own certificate, receive only the attempts assigned to them, and may write only while their lease and fencing token are current.</p></div>
          <Architecture />
          <p className="mt-8 max-w-[72ch] text-soft">In a local cluster the median time from reservation to dispatch was <strong className="font-semibold text-ink">{fact(timings, "Reserved to dispatched").value}</strong>, and a new pod was training after <strong className="font-semibold text-ink">{fact(timings, "Pod created to training ready").value}</strong>.</p>
          <Source record={timings}>Eight short jobs on one Mac. {timings.limitations.join(". ")}</Source>
        </Section>

        <Section id="recovery">
          <div className="grid gap-x-16 gap-y-10 lg:grid-cols-[1fr_1.25fr]">
            <div><h2 id="recovery-title" className={title}>What happens when a node goes silent</h2>
              <p className={cn(lead, "mt-5")}>A checkpoint holds the model, optimizer, scheduler, random state and data position. It counts only after the control plane has checked the hash of every file. A new attempt restores the newest accepted one.</p>
              <Source record={lost}>One frozen node container. The drill used a 10 s lease and an 8 s quarantine limit; the defaults are 30 s and 120 s</Source></div>
            <ol className="border-l border-line-strong">
              {steps.map(([name, found, text], index) => (
                <li key={name} className="relative grid gap-x-6 gap-y-1 pb-9 pl-7 last:pb-0 sm:grid-cols-[1fr_auto]">
                  <span className="absolute -left-[5px] top-2 size-[9px] rotate-45 bg-brand-mark" aria-hidden="true" />
                  <h3 className="heading text-[1.1875rem]">{name}</h3><p className="numeric text-soft">{index < 2 ? "after " : "in "}<strong className="font-semibold text-ink">{found.value}</strong></p><p className="max-w-[52ch] text-soft sm:col-span-2">{text}</p>
                </li>))}
            </ol>
          </div>
        </Section>

        <Section id="scheduling">
          <h2 id="scheduling-title" className={cn(title, "max-w-[22ch]")}>Capacity is given once, and taken back with proof</h2>
          <dl className="mt-10 grid gap-x-12 md:grid-cols-2">{policies.map(([name, text]) => <div key={name} className="border-t border-line py-5"><dt className="heading text-[1.0625rem]">{name}</dt><dd className="mt-1 max-w-[52ch] text-soft">{text}</dd></div>)}</dl>
          <p className="mt-4 max-w-[72ch] text-soft">In the local cluster, a running job stopped at its next checkpoint and had provably ended <strong className="font-semibold text-ink">{fact(preemption, "Request to confirmed end").value}</strong> after the request. It later resumed from step {fact(preemption, "Resumed from step").value}.</p>
          <Source record={preemption} />
          <Source record={simulated}>GPUs are matched by exact identity and used by one job at a time. This was tested with stand-ins only; a run on a physical GPU is still open</Source>
        </Section>

        <Section id="benchmarks">
          <div className="grid gap-x-12 gap-y-4 lg:grid-cols-2"><h2 id="benchmarks-title" className={title}>What fine-tuning costs, and what serving it costs</h2><p className={lead}>Both results come from one real Tesla T4. The runs were started by hand in a notebook. TensorRamp checked the result files and registered them.</p></div>
          <div className="mt-12 grid gap-x-16 gap-y-14 lg:grid-cols-2">
            <article><h3 className="heading mb-1 text-[1.1875rem]">Training with LoRA and QLoRA</h3><p className="mb-6 text-soft">On a model this small, the 4-bit base model trained more slowly and saved no memory.</p>
              <div className="space-y-6"><Pair caption="Training speed" note="higher is better" rows={[{ name: "LoRA", color: "var(--s1)", found: fact(tuning, "Training speed, LoRA") }, { name: "QLoRA", color: "var(--s2)", found: fact(tuning, "Training speed, QLoRA") }]} />
                <Pair caption="Peak GPU memory" note="lower is better" rows={[{ name: "LoRA", color: "var(--s1)", found: fact(tuning, "Peak allocated memory, LoRA") }, { name: "QLoRA", color: "var(--s2)", found: fact(tuning, "Peak allocated memory, QLoRA") }]} /></div>
              <Source record={tuning}>Qwen2.5-0.5B, eight optimizer steps, one seed. Accuracy rose on some held-out splits and fell on others; the splits are too small to compare quality</Source></article>
            <article><h3 className="heading mb-1 text-[1.1875rem]">Serving the adapter with vLLM</h3><p className="mb-6 text-soft">16 requests at once, sent to the base model and to the adapter on the same server.</p>
              <div className="space-y-6"><Pair caption="Output speed" note="higher is better" rows={[{ name: "Base", color: "var(--s1)", found: fact(vllm, "Output at concurrency 16, base") }, { name: "Adapter", color: "var(--s2)", found: fact(vllm, "Output at concurrency 16, adapter") }]} />
                <Pair caption="Answer time, 95th percentile" note="lower is better" rows={[{ name: "Base", color: "var(--s1)", found: fact(vllm, "Latency p95 at concurrency 16, base") }, { name: "Adapter", color: "var(--s2)", found: fact(vllm, "Latency p95 at concurrency 16, adapter") }]} /></div>
              <Source record={vllm}>One model, one adapter, one session. Neither mode was tested up to the maximum capacity of the GPU</Source></article>
          </div>
          <Link href="/console/inference" className={cn(buttonStyle({ size: "md" }), "mt-10")}>Explore all measurements<ArrowRight aria-hidden="true" /></Link>
        </Section>

        <Section id="registry">
          <div className="grid gap-x-16 gap-y-8 lg:grid-cols-2">
            <div><h2 id="registry-title" className={title}>Results keep their history</h2><p className={cn(lead, "mt-5")}>A result is stored with its configuration, checkpoint lineage and hashes, and is never overwritten. An outbox delivers it to MLflow, so an outage of the tracking server loses nothing.</p></div>
            <div><h3 className="heading text-[1.1875rem]">Missing is not zero</h3><p className="mt-2 max-w-[56ch] text-soft">Prometheus reads metrics through a database role that can only read. Six Grafana dashboards cover scheduling, recovery, workers, tracking, experiments and access. If a source stops answering, its value disappears and an alert says so.</p>
              <h3 className="heading mt-7 text-[1.1875rem]">Manual and managed runs stay apart</h3><p className="mt-2 max-w-[56ch] text-soft">An imported notebook run is never shown as something the scheduler did, and a simulated GPU is never counted as a real one.</p></div>
          </div>
        </Section>

        <Section id="evidence">
          <h2 id="evidence-title" className={title}>What has been shown, and where</h2>
          <div className="mt-8 divide-y divide-line border-y border-line">
            {[recovery, lost, find("kubernetes-operation"), tuning, vllm, resumed, distributed, find("aws-kubernetes"), aws, simulated].map((record) => (
              <div key={record.id} className="grid gap-x-8 gap-y-1.5 py-4 md:grid-cols-[13rem_1fr_13rem]"><h3 className="font-semibold">{record.title}</h3><p className="max-w-[68ch] text-soft">{record.summary}</p><p className="md:text-right"><Scope value={record.scope} /></p></div>))}
          </div>
          <div className="mt-5 grid gap-x-8 gap-y-1.5 md:grid-cols-[13rem_1fr]"><h3 className="font-semibold">Not shown yet</h3><p className="max-w-[72ch] text-soft">One job trained across several machines, GPU jobs under TensorRamp’s own scheduler, GPUs in Kubernetes, and load beyond these small tests.</p></div>
        </Section>

        <Section id="stack">
          <div className="grid gap-x-16 gap-y-12 lg:grid-cols-2">
            <div><h2 id="stack-title" className="heading text-[1.375rem]">Built with</h2><dl className="mt-4">{stack.map(([name, text]) => <div key={name} className="grid grid-cols-[8rem_1fr] gap-4 border-t border-line py-2.5"><dt className="text-faint">{name}</dt><dd>{text}</dd></div>)}</dl></div>
            <div><h2 className="heading text-[1.375rem]">Read the details</h2><ul className="mt-4">{guides.slice(0, 6).map(([name, path, text]) => <li key={path} className="border-t border-line"><a href={`${repository}/blob/main/${path}`} target="_blank" rel="noreferrer" className="group flex items-baseline justify-between gap-4 py-2.5"><span><span className="font-medium group-hover:underline">{name}</span><span className="ml-2.5 text-faint">{text}</span></span><ArrowUpRight className="size-4 shrink-0 self-center text-faint" aria-label="on GitHub" /></a></li>)}</ul></div>
          </div>
        </Section>
      </main>
      <footer className="border-t border-line py-8"><div className={cn(wide, "flex flex-wrap items-center justify-between gap-4 text-[0.8125rem] text-faint")}><Logo className="text-ink" /><span>Runs on your own machine.</span><span className="flex gap-4"><a href={repository} target="_blank" rel="noreferrer" className="hover:text-ink">GitHub</a><Link href="/console" className="hover:text-ink">Console</Link></span></div></footer>
    </div>
  );
}

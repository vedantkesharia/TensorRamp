"use client";
import { Plus, Search } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { may, useSession } from "@/components/console/session";
import { JobsTable } from "@/components/console/tables";
import { Button, buttonStyle } from "@/components/ui/button";
import { Pager, Select } from "@/components/ui/controls";
import { Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { usePages, type Schemas } from "@/lib/api";
import { words } from "@/lib/format";

const states = ["queued", "running", "lease_expired", "stale", "succeeded", "failed", "cancelled", "imported", "not_scheduled"];
const origins = [["", "All"], ["managed", "Managed by TensorRamp"], ["imported", "Imported results"], ["unscheduled", "Never scheduled"]] as const;
const kinds = [["", "All"], ["full", "Full training"], ["lora", "LoRA"], ["qlora", "QLoRA"]] as const;

export default function JobsPage() {
  const [query, change] = useQuery();
  const operator = may(useSession().account, "operator");
  const known = (key: string, values: readonly string[]) => { const value = query.get(key) ?? ""; return values.includes(value) ? value : ""; };
  const status = known("status", states), origin = known("origin", origins.map(([key]) => key)), method = known("method", kinds.map(([key]) => key));
  const search = (query.get("q") ?? "").slice(0, 100), oldest = query.get("order") === "oldest";
  const [text, setText] = useState(search);
  useEffect(() => {
    const timer = setTimeout(() => { if (text.trim() !== search) change({ q: text.trim() || null }); }, 300);
    return () => clearTimeout(timer);
  }, [text]); // eslint-disable-line react-hooks/exhaustive-deps -- only typing starts a search
  const jobs = usePages<Schemas["JobSummary"]>("jobs", { status, origin, method, q: search, order: oldest ? "oldest" : null }, 25, 10_000);
  const filtered = Boolean(status || origin || method || search);
  const clear = () => { setText(""); change({ status: null, origin: null, method: null, q: null }); };
  return (
    <>
      <PageHead title="Training jobs" source={jobs} asOf={jobs.data?.as_of}>Managed jobs run under TensorRamp’s scheduler. Imported results come from runs started by hand and have no attempts, workers or live state.</PageHead>
      {operator && <Link href="/console/jobs/new" className={buttonStyle({ variant: "solid", size: "md" })}><Plus aria-hidden="true" />New job</Link>}
      <Panel flush>
        <div role="search" className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-4 py-3">
          <label className="relative"><span className="sr-only">Search by job ID, model or dataset</span>
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-faint" aria-hidden="true" />
            <input type="search" value={text} maxLength={100} onChange={(event) => setText(event.target.value)} placeholder="Job ID, model or dataset" className="h-8 w-64 max-w-full rounded-md border border-line-strong bg-surface pl-8 pr-2 text-[0.8125rem] placeholder:text-faint hover:border-ink" />
          </label>
          <Select label="Status" value={status} onChange={(value) => change({ status: value })} options={[["", "All"], ...states.map((key) => [key, words(key)] as const)]} />
          <Select label="Origin" value={origin} onChange={(value) => change({ origin: value })} options={origins} />
          <Select label="Method" value={method} onChange={(value) => change({ method: value })} options={kinds} />
          <Select label="Order" value={oldest ? "oldest" : ""} onChange={(value) => change({ order: value })} options={[["", "Newest first"], ["oldest", "Oldest first"]]} />
          {filtered && <Button variant="quiet" onClick={clear}>Clear filters</Button>}
        </div>
        {jobs.data ? <JobsTable rows={jobs.data.items} empty={filtered ? <Empty title="No job matches these filters"><Button className="mt-2" onClick={clear}>Clear filters</Button></Empty> : <Empty title="No jobs in this registry">{operator ? "Submit the first one with “New job”." : "Your role can look at jobs. An operator can submit them."}</Empty>} />
          : jobs.problem ? <Failure problem={jobs.problem} retry={jobs.refresh} /> : <Loading rows={8} />}
        {jobs.pager && <Pager {...jobs.pager} />}
      </Panel>
    </>
  );
}

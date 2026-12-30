"use client";
import { PageHead } from "@/components/console/page-head";
import { External } from "@/components/console/services";
import { useSystem } from "@/components/console/shell";
import { Facts, Panel } from "@/components/ui/panel";
import { Failure, Loading } from "@/components/ui/states";
import { Scope } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, useApi, type Schemas } from "@/lib/api";
import { count, words } from "@/lib/format";
import { guides, repository } from "@/lib/site";

const boundaries = [
  ["Access", "Every route needs a session. Reading uses read-only database sessions that show an account only its own tenants."],
  ["This machine only", "Both servers listen on 127.0.0.1 and accept no other address. Serving other machines needs TLS and a review first."],
  ["Nothing private", "Credentials, storage paths, device identifiers, checkpoint files and raw logs are not part of any response."],
  ["Changes", "A change needs the right role, a confirmation token and the console’s own address as origin. It is recorded in the audit trail and goes through the same scheduler as every other job."],
] as const;

export default function SystemPage() {
  const system = useSystem();
  const evidence = useApi<Schemas["EvidenceCatalogue"]>(address("evidence"));
  const data = system.data;
  return (
    <>
      <PageHead title="System and documentation" source={system} asOf={data?.as_of}>{data?.environment_note}</PageHead>
      {!data ? <Panel flush>{system.problem ? <Failure problem={system.problem} retry={system.refresh} /> : <Loading />}</Panel> : (
        <Panel title="Registry"><Facts items={[{ label: "Database session", value: data.read_only ? "Read-only" : "Writable", note: "reported by PostgreSQL" }, { label: "Schema revision", value: data.schema_revision ?? "–" }, { label: "Console API version", value: data.api_version }, ...Object.entries(data.registry).map(([key, value]) => ({ label: words(key), value: count(value) }))]} /></Panel>
      )}
      <Panel title="Verified results" note="What was tested, on what, and what the test does not show" flush>
        {evidence.data ? <Table caption="Verified results" rows={evidence.data.records} rowKey={(row) => row.id} columns={[
          { head: "Result", className: "min-w-64 align-top", cell: (row) => <><span className="font-medium">{row.title}</span><span className="mt-0.5 block text-faint">{row.summary}</span></> },
          { head: "Tested on", className: "align-top", cell: (row) => <><Scope value={row.scope} /><span className="numeric mt-1 block text-xs text-faint">{row.date}</span></> },
          { head: "Limits", className: "min-w-56 align-top", cell: (row) => <ul className="space-y-0.5 text-soft">{row.limitations.map((item) => <li key={item}>{item}</li>)}</ul> },
          { head: "Source", className: "align-top", cell: (row) => <span className="whitespace-nowrap font-mono text-xs">{row.source}</span> },
        ]} /> : evidence.problem ? <Failure problem={evidence.problem} retry={evidence.refresh} /> : <Loading />}
      </Panel>
      {evidence.data && <Panel title="What the labels mean"><dl className="space-y-2.5 text-[0.8125rem]">{Object.entries(evidence.data.scopes).map(([key, text]) => <div key={key} className="grid gap-x-4 gap-y-1 sm:grid-cols-[11.5rem_1fr]"><dt><Scope value={key} /></dt><dd className="text-soft">{text}</dd></div>)}</dl></Panel>}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Panel title="Access"><dl className="space-y-2.5 text-[0.8125rem]">{boundaries.map(([title, text]) => <div key={title}><dt className="font-medium">{title}</dt><dd className="text-soft">{text}</dd></div>)}</dl></Panel>
        <Panel title="Documentation" actions={<span className="text-[0.8125rem]"><External href={repository}>GitHub</External></span>}><dl className="space-y-2.5 text-[0.8125rem]">{guides.map(([title, path, text]) => <div key={path} className="grid gap-x-4 sm:grid-cols-[9rem_1fr]"><dt className="font-medium">{title}</dt><dd className="text-soft">{text}<span className="block font-mono text-xs text-faint">{path}</span></dd></div>)}</dl></Panel>
      </div>
    </>
  );
}

"use client";
import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { may, useSession } from "@/components/console/session";
import { Id, When } from "@/components/console/tables";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Choice, Pager } from "@/components/ui/controls";
import { Field, Notice, TextField } from "@/components/ui/form";
import { Facts, Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { address, change, useApi, useChange, usePages, type Schemas } from "@/lib/api";
import { bytes, cores, count, short, words } from "@/lib/format";
import { draftOf, limits, newTenant, type TenantDraft } from "@/lib/management";

type Tenant = Schemas["Tenant"];
type Target = Schemas["ManagedTarget"];
const views = [["tenants", "Tenants and quotas"], ["targets", "Execution targets"], ["agents", "Remote workers"]] as const;
const focusError = () => requestAnimationFrame(() => document.querySelector<HTMLElement>("[aria-invalid=true]")?.focus());

function TenantForm({ tenant, onDone, onCancel }: { tenant: Tenant | null; onDone: (notes: string[]) => void; onCancel: () => void }) {
  const [draft, setDraft] = useState<TenantDraft>(() => tenant ? draftOf(tenant) : newTenant), [shown, setShown] = useState(false);
  const { busy, problem, run } = useChange();
  const { errors, limits: wanted } = limits(draft);
  const field = (name: keyof TenantDraft) => ({ value: draft[name], error: shown ? errors[name] : undefined, onChange: (event: { target: { value: string } }) => setDraft((old) => ({ ...old, [name]: event.target.value })) });
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (Object.keys(errors).length) { setShown(true); focusError(); return; }
    const body = { name: draft.name.trim(), limits: wanted };
    const done = await run(() => change<Schemas["TenantChanged"]>(tenant ? `tenants/${tenant.id}` : "tenants", tenant ? { ...body, expected_version: tenant.version } : body));
    if (done) onDone(done.notes);
  };
  return (
    <Panel title={tenant ? `Change ${tenant.name ?? short(tenant.id)}` : "New tenant"} note="A quota is a limit. It does not add capacity, and it stops no job that already runs.">
      <form noValidate onSubmit={(event) => void save(event)} className="max-w-3xl pt-1">
        <TextField className="max-w-sm" label="Name" autoComplete="off" maxLength={64} {...field("name")} />
        <div className="mt-4 grid gap-x-6 gap-y-4 sm:grid-cols-3">
          <TextField label="Jobs at the same time" inputMode="numeric" {...field("jobs")} /><TextField label="CPU cores" inputMode="decimal" {...field("cores")} /><TextField label="Memory in GiB" inputMode="decimal" {...field("memory")} />
          <TextField label="Budget in US dollars" inputMode="decimal" help="Counts estimated costs of managed jobs. Local CPU time is free." {...field("budget")} />
          <TextField label="Weight" inputMode="numeric" help="Share under fair-share ordering, 1 to 100" {...field("weight")} />
        </div>
        <details className="mt-4 text-[0.8125rem]"><summary className="cursor-pointer text-soft hover:text-ink">GPU limits</summary>
          <p className="mt-2 max-w-[68ch] text-faint">These numbers take effect only with a verified and approved GPU worker. There is none here, and a quota does not approve one.</p>
          <div className="mt-3 grid gap-x-6 gap-y-4 sm:grid-cols-3"><TextField label="GPUs" inputMode="numeric" {...field("gpus")} /><TextField label="GPU memory in GiB" inputMode="decimal" {...field("vram")} /></div>
        </details>
        <Notice problem={problem} className="mt-4" />
        <div className="mt-5 flex gap-2"><Button type="submit" size="md" variant="solid" disabled={busy}>{tenant ? "Save" : "Create tenant"}</Button><Button size="md" onClick={onCancel} disabled={busy}>Close</Button></div>
      </form>
    </Panel>
  );
}

/** Three numbers that are easily confused, side by side. */
function Relation({ tenants, complete }: { tenants: readonly Tenant[]; complete: boolean }) {
  const capacity = useApi<Schemas["Capacity"]>(address("capacity"), 10_000).data;
  if (!capacity || tenants.length === 0) return null;
  const machine = capacity.inventory.find((row) => row.classification === "physical" && row.usable), held = capacity.occupancy.filter((row) => row.classification === "physical" && row.occupancy !== "stale");
  const rows = ([["CPU cores", "cpu_millicores", "max_cpu_millicores", cores], ["Memory", "ram_bytes", "max_ram_bytes", bytes], ["GPUs", "gpus", "max_gpus", count]] as const).map(([name, key, limit, format]) => (
    { name, quota: complete ? format(tenants.reduce((sum, row) => sum + row[limit], 0)) : "more than one page", held: format(held.reduce((sum, row) => sum + row[key], 0)), real: format(machine?.[key] ?? 0) }));
  return (
    <Panel title="Quota, reservations and capacity" note="Quotas may add up to more than the machines have. A job starts only if it fits into its tenant's quota and into the free capacity of its target." flush>
      <Table caption="Quota, reservations and capacity" compact rows={rows} rowKey={(row) => row.name} columns={[{ head: "Resource", cell: (row) => row.name }, { head: "Quotas of all tenants", numeric: true, cell: (row) => row.quota },
        { head: "Reserved now", numeric: true, cell: (row) => row.held }, { head: "Capacity of usable workers", numeric: true, cell: (row) => row.real }]} />
    </Panel>
  );
}

function Tenants() {
  const tenants = usePages<Tenant>("tenants", {}, 100, 10_000);
  const accounts = usePages<Schemas["Account"]>("accounts", {}, 100);
  const [editing, setEditing] = useState<Tenant | "new" | null>(null), [notes, setNotes] = useState<string[]>([]);
  const members = (id: string) => (accounts.data?.items ?? []).filter((row) => row.role !== "administrator" && row.tenants.includes(id)).map((row) => row.username);
  return (
    <>
      {editing && <TenantForm key={editing === "new" ? "new" : editing.id} tenant={editing === "new" ? null : editing} onCancel={() => setEditing(null)} onDone={(found) => { setNotes(["Saved.", ...found]); setEditing(null); tenants.refresh(); }} />}
      <div role="status">{notes.length > 0 && <p className="text-[0.8125rem] text-soft">{notes.join(" ")}</p>}</div>
      <Panel title="Tenants" note="Memberships are part of an account, under Accounts and audit. Administrators belong to every tenant." flush actions={<Button onClick={() => { setNotes([]); setEditing("new"); }}><Plus aria-hidden="true" />New tenant</Button>}>
        {tenants.data ? <Table caption="Tenants" rows={tenants.data.items} rowKey={(row) => row.id} empty={<Empty title="No tenant yet">Jobs belong to a tenant. Create one with the limits its members may use together.</Empty>} columns={[
          { head: "Name", cell: (row) => <><span className="font-medium">{row.name ?? "No name"}</span> <Id value={row.id} /></> }, { head: "Jobs", numeric: true, cell: (row) => `${row.active_jobs} of ${row.max_jobs}` },
          { head: "CPU cores", numeric: true, cell: (row) => `${cores(row.active_cpu_millicores)} of ${cores(row.max_cpu_millicores)}` }, { head: "Memory", numeric: true, cell: (row) => `${bytes(row.active_ram_bytes)} of ${bytes(row.max_ram_bytes)}` },
          { head: "GPUs", numeric: true, cell: (row) => `${row.active_gpus} of ${row.max_gpus}` }, { head: "Budget", numeric: true, cell: (row) => `$${(row.budget_microusd / 1e6).toFixed(2)}` }, { head: "Weight", numeric: true, cell: (row) => row.weight },
          { head: "Members", cell: (row) => { const found = members(row.id); return found.length ? <span title={found.join(", ")}>{found.slice(0, 2).join(", ")}{found.length > 2 && ` and ${found.length - 2} more`}</span> : <span className="text-faint">None</span>; } },
          { head: <span className="sr-only">Actions</span>, cell: (row) => <Button variant="quiet" aria-label={`Change ${row.name ?? row.id}`} onClick={() => { setNotes([]); setEditing(row); }}>Change</Button> },
        ]} /> : tenants.problem ? <Failure problem={tenants.problem} retry={tenants.refresh} /> : <Loading />}
        {tenants.pager && tenants.pager.total > 0 && <Pager {...tenants.pager} />}
      </Panel>
      <Relation tenants={tenants.data?.items ?? []} complete={!tenants.data?.next_cursor && tenants.start === 0} />
    </>
  );
}

const orderings = [["fifo", "In order of arrival"], ["priority", "Priority"], ["aging", "Priority that grows while waiting"], ["fair_share", "Fair share between tenants"]] as const;
const placements = [["first_fit", "First worker that fits"], ["best_fit", "Worker with the least room left"], ["compatibility", "Most specialised worker first"]] as const;

function PolicyForm({ target, onDone, onCancel }: { target: Target; onDone: () => void; onCancel: () => void }) {
  const [policy, setPolicy] = useState({ ordering: target.ordering!, placement: target.placement!, aging: String(target.aging_seconds), starvation: String(target.starvation_seconds), window: String(target.window_seconds), preemption: target.preemption_enabled! });
  const [shown, setShown] = useState(false);
  const { busy, problem, run } = useChange();
  const wrong = (text: string) => (/^\d{1,5}$/.test(text) && Number(text) >= 1 && Number(text) <= 86400 ? undefined : "Whole seconds, 1 to 86400");
  const time = (name: "aging" | "starvation" | "window") => ({ value: policy[name], error: shown ? wrong(policy[name]) : undefined, inputMode: "numeric" as const, onChange: (event: { target: { value: string } }) => setPolicy((old) => ({ ...old, [name]: event.target.value })) });
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if ([policy.aging, policy.starvation, policy.window].some(wrong)) { setShown(true); focusError(); return; }
    if (await run(() => change(`scheduler/pools/${target.pool_id}`, { expected_version: target.policy_version, ordering: policy.ordering, placement: policy.placement, aging_seconds: Number(policy.aging), starvation_seconds: Number(policy.starvation), window_seconds: Number(policy.window), preemption_enabled: policy.preemption }))) onDone();
  };
  return (
    <Panel title={`Scheduling of ${target.name}`} note="Counts from the next decision on. Running jobs are not touched, unless preemption lets a more important job ask for their place.">
      <form noValidate onSubmit={(event) => void save(event)} className="max-w-3xl pt-1">
        <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
          <Field label="Order">{(field) => <select {...field} value={policy.ordering} onChange={(event) => setPolicy((old) => ({ ...old, ordering: event.target.value }))}>{orderings.map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select>}</Field>
          <Field label="Placement" help="Matters only with several workers">{(field) => <select {...field} value={policy.placement} onChange={(event) => setPolicy((old) => ({ ...old, placement: event.target.value }))}>{placements.map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select>}</Field>
          <TextField label="Aging step in seconds" help="Waiting this long raises the priority by one" {...time("aging")} /><TextField label="Starvation limit in seconds" help="After this time a job goes first" {...time("starvation")} />
          <TextField label="Fair-share window in seconds" help="How far back use counts" {...time("window")} />
          <label className="flex items-start gap-2 self-end pb-1 text-[0.8125rem]"><input type="checkbox" className="mt-0.5" checked={policy.preemption} onChange={(event) => setPolicy((old) => ({ ...old, preemption: event.target.checked }))} /><span><span className="font-medium">Allow preemption</span><span className="block text-xs text-faint">A lower priority job pauses at its next checkpoint</span></span></label>
        </div>
        <Notice problem={problem} className="mt-4" />
        <div className="mt-5 flex gap-2"><Button type="submit" size="md" variant="solid" disabled={busy}>Save</Button><Button size="md" onClick={onCancel} disabled={busy}>Close</Button></div>
      </form>
    </Panel>
  );
}

const states = { awaiting_approval: ["pending", "Waits for approval"], approved: ["valid", "Approved"], withdrawn: ["revoked", "Withdrawn"] } as const;

function TargetPanel({ target, onAsk, onPolicy }: { target: Target; onAsk: () => void; onPolicy: () => void }) {
  const [icon, label] = states[target.state];
  return (
    <Panel title={target.name} note={target.workloads.length ? `Checked for: ${target.workloads.map(words).join(", ")}` : "No workload passed the check"} actions={<>
      {target.pool_id && <Button aria-label={`Change scheduling of ${target.name}`} onClick={onPolicy}>Scheduling</Button>}
      <Button variant={target.state === "approved" ? "outline" : "solid"} disabled={target.state !== "approved" && target.image_changed} aria-label={`${target.state === "approved" ? "Withdraw" : "Approve"} ${target.name}`} onClick={onAsk}>{target.state === "approved" ? "Withdraw" : "Approve"}</Button></>}>
      <Facts items={[
        { label: "State", value: <Status value={icon} label={label} /> }, { label: "Service", value: <Status value={target.service === "running" ? "up" : "down"} />, note: target.polling ? "asks for work" : "does not ask for work" },
        { label: "Jobs", value: `${target.running} running`, note: `${target.queued} queued, at most ${target.concurrency} at once` },
        { label: "Reserved CPU", value: `${cores(target.reserved_cpu_millicores)} of ${cores(target.cpu_millicores)}`, note: target.detected_cpu_millicores ? `${cores(target.detected_cpu_millicores)} in Docker` : undefined },
        { label: "Reserved memory", value: `${bytes(target.reserved_ram_bytes)} of ${bytes(target.ram_bytes)}`, note: target.detected_ram_bytes ? `${bytes(target.detected_ram_bytes)} in Docker` : undefined },
        { label: "Order", value: target.ordering ? words(target.ordering) : "–", note: target.preemption_enabled ? "with preemption" : "no preemption" }, { label: "Last report", value: <When value={target.reported_at} /> },
        { label: "Image", value: <span className="font-mono text-xs" title={target.image}>{short(target.image.replace("sha256:", ""))}</span>, note: <>checked <When value={target.checked_at} /></> },
      ]} />
      {target.image_changed && <p className="mt-3 text-[0.8125rem] text-warn">The image changed after the check. Run the worker command again before approving it.</p>}
      {target.quarantined > 0 && <p className="mt-3 text-[0.8125rem] text-warn">{target.quarantined} reservations are quarantined: the end of their containers is not proven, so their capacity stays blocked.</p>}
    </Panel>
  );
}

function Managed({ view }: { view: "targets" | "agents" }) {
  const found = useApi<Schemas["Management"]>(address("management"), 10_000);
  const [asking, setAsking] = useState<{ target: Target } | { agent: Schemas["Agent"] } | null>(null), [policy, setPolicy] = useState<Target | null>(null);
  const { busy, problem, run, clear } = useChange();
  if (!found.data) return <Panel flush>{found.problem ? <Failure problem={found.problem} retry={found.refresh} /> : <Loading rows={6} />}</Panel>;
  const target = asking && "target" in asking ? asking.target : null, agent = asking && "agent" in asking ? asking.agent : null, withdraw = target?.state === "approved";
  const confirm = async () => {
    if (await run(() => target ? change(`targets/${target.id}`, { approved: !withdraw }) : change(`agents/${agent!.id}/revoke`))) { setAsking(null); found.refresh(); }
  };
  return (
    <>
      {view === "targets" ? <>
        {policy && <PolicyForm key={policy.id} target={policy} onCancel={() => setPolicy(null)} onDone={() => { setPolicy(null); found.refresh(); }} />}
        {found.data.targets.map((row) => <TargetPanel key={row.id} target={row} onPolicy={() => setPolicy(row)} onAsk={() => { clear(); setAsking({ target: row }); }} />)}
        {found.data.targets.length === 0 && <Panel flush><Empty title="No execution target yet">Offer processor cores and memory of this machine first: <code className="font-mono text-xs">sh scripts/tensorramp.sh worker --name &quot;Local CPU&quot; --cpu 2 --memory-gib 2</code>. The target then appears here and waits for approval.</Empty></Panel>}
      </> : (
        <Panel title="Remote workers" note="They connect with a certificate and their own credential, never with a console password. Inviting one needs the certificate files and stays on the command line: docs/REMOTE_WORKERS.md." flush>
          <Table caption="Remote workers" rows={found.data.agents} rowKey={(row) => row.id} empty={<Empty title="No remote worker was invited" />} columns={[
            { head: "Worker", cell: (row) => <Id value={row.id} /> }, { head: "State", cell: (row) => <Status value={row.state === "active" ? "valid" : row.state === "revoked" ? "revoked" : "pending"} label={words(row.state)} /> },
            { head: "Last heartbeat", cell: (row) => <When value={row.heartbeat_at} /> }, { head: "Certificates", numeric: true, cell: (row) => row.certificates }, { head: "Revoked", cell: (row) => row.revoked_at ? <When value={row.revoked_at} /> : "–" },
            { head: <span className="sr-only">Actions</span>, cell: (row) => row.state === "revoked" ? null : <Button variant="quiet" aria-label={`Revoke ${short(row.id)}`} onClick={() => { clear(); setAsking({ agent: row }); }}>Revoke</Button> },
          ]} />
        </Panel>
      )}
      <Confirm open={asking !== null} onClose={() => setAsking(null)} danger={withdraw || agent !== null} busy={busy} problem={problem} onConfirm={() => void confirm()}
        title={target ? `${withdraw ? "Withdraw" : "Approve"} ${target.name}?` : `Revoke worker ${agent ? short(agent.id) : ""}?`} action={agent ? "Revoke worker" : withdraw ? "Withdraw target" : "Approve target"}>
        <p>{agent ? "Its credentials stop working at once and cannot be restored. Its jobs are taken over by another worker from their last checkpoint." : withdraw ? "It takes no new job. Jobs that already run or wait there continue. You can approve it again."
          : target && `Members of every tenant may then run jobs in this worker image, with at most ${cores(target.cpu_millicores)} cores and ${bytes(target.ram_bytes)} of this machine. It has no GPU.`}</p>
      </Confirm>
    </>
  );
}

export default function ManagementPage() {
  const [query, change] = useQuery();
  const view = views.find(([key]) => key === query.get("view"))?.[0] ?? "tenants";
  if (!may(useSession().account, "administrator")) return <><PageHead title="Tenants and targets" /><Panel flush><Empty title="Only administrators can open this page">Your quotas are under Workers and resources.</Empty></Panel></>;
  return (
    <>
      <PageHead title="Tenants and targets">Who may use how much, and where jobs may run. Every change is recorded in the audit trail.</PageHead>
      <Choice label="View" value={view} onChange={(value) => change({ view: value === "tenants" ? null : value })} options={views} />
      {view === "tenants" ? <Tenants /> : <Managed view={view} />}
    </>
  );
}

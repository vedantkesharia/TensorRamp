"use client";
import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { PageHead } from "@/components/console/page-head";
import { useQuery } from "@/components/console/query";
import { may, useSession } from "@/components/console/session";
import { When } from "@/components/console/tables";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Choice, Pager, Select } from "@/components/ui/controls";
import { Field, Notice, TextField } from "@/components/ui/form";
import { Panel } from "@/components/ui/panel";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { Status } from "@/components/ui/status";
import { Table } from "@/components/ui/table";
import { change, useChange, usePages, type Schemas } from "@/lib/api";
import { short, words } from "@/lib/format";

type Account = Schemas["Account"];
const roles = [["viewer", "Viewer: looks at jobs"], ["operator", "Operator: also submits, cancels, retries"], ["administrator", "Administrator: all tenants and accounts"]] as const;

/** Shown once. It is not stored anywhere, neither here nor in the database. */
function Issued({ issued, onClose }: { issued: Schemas["IssuedPassword"]; onClose: () => void }) {
  return (
    <div role="status" className="rounded-lg border border-line-strong bg-surface p-4 text-[0.8125rem]">
      <p className="font-semibold">Temporary password for {issued.username}</p>
      <code className="mt-2 block w-fit select-all break-all rounded-md bg-sunken px-3 py-2 font-mono text-sm">{issued.temporary_password}</code>
      <p className="mt-2 max-w-[68ch] text-soft">It is shown only now. Pass it on in person. The first login asks for a new one.</p>
      <Button className="mt-3" onClick={onClose}>Done</Button>
    </div>
  );
}

function Editor({ account, tenants, more, onDone, onCancel }: { account: Account | null; tenants: readonly Schemas["Tenant"][]; more: boolean; onDone: (issued: Schemas["IssuedPassword"] | null) => void; onCancel: () => void }) {
  const [name, setName] = useState(""), [role, setRole] = useState<Account["role"]>(account?.role ?? "viewer"), [granted, setGranted] = useState<string[]>(account?.tenants ?? []), [other, setOther] = useState("");
  const names = new Map(tenants.map((item) => [item.id, item.name]));
  const choices = [...new Set([...granted, ...tenants.map((item) => item.id)])];
  const { busy, problem, run } = useChange();
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (account) { if (await run(() => change(`accounts/${account.id}`, { role, tenants: granted, expected_tenants: account.tenants }))) onDone(null); }
    else { const issued = await run(() => change<Schemas["IssuedPassword"]>("accounts", { username: name, role, tenants: granted })); if (issued) onDone(issued); }
  };
  return (
    <Panel title={account ? `Change ${account.username}` : "New account"} note={account ? "The change counts from the next request on. Nobody has to sign in again." : undefined}>
      <form onSubmit={(event) => void save(event)} className="max-w-md space-y-4 pt-1">
        {!account && <TextField label="Name" help="3 to 64 characters: small letters, digits, dot, dash, underscore" autoComplete="off" autoCapitalize="none" required minLength={3} maxLength={64} value={name} onChange={(event) => setName(event.target.value)} />}
        <Field label="Role">{(field) => <select {...field} value={role} onChange={(event) => setRole(event.target.value as Account["role"])}>{roles.map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select>}</Field>
        {role !== "administrator" && (
          <fieldset><legend className="mb-1 text-[0.8125rem] font-medium">Tenants</legend>
            {choices.length ? <div className="max-h-44 space-y-1 overflow-y-auto rounded-md border border-line-strong p-2.5">{choices.map((id) => <label key={id} className="flex items-center gap-2 text-[0.8125rem]"><input type="checkbox" checked={granted.includes(id)} onChange={(event) => setGranted((old) => event.target.checked ? [...old, id] : old.filter((known) => known !== id))} />{names.get(id) ?? <span className="font-mono text-xs">{id}</span>}</label>)}</div>
              : <p className="text-[0.8125rem] text-faint">No tenant has a quota yet.</p>}
            {more && <div className="mt-2 flex items-end gap-2"><TextField className="flex-1" label="Another tenant by ID" autoComplete="off" value={other} onChange={(event) => setOther(event.target.value.trim())} /><Button size="md" disabled={!/^[0-9a-f-]{36}$/.test(other)} onClick={() => { setGranted((old) => [...new Set([other, ...old])]); setOther(""); }}>Add</Button></div>}
          </fieldset>
        )}
        <Notice problem={problem} />
        <div className="flex gap-2"><Button type="submit" size="md" variant="solid" disabled={busy}>{account ? "Save" : "Create account"}</Button><Button size="md" onClick={onCancel} disabled={busy}>Close</Button></div>
      </form>
    </Panel>
  );
}

function Accounts() {
  const me = useSession().account.id;
  const accounts = usePages<Account>("accounts", {}, 25);
  const tenants = usePages<Schemas["Tenant"]>("tenants", {}, 100);
  const [editing, setEditing] = useState<Account | "new" | null>(null), [issued, setIssued] = useState<Schemas["IssuedPassword"] | null>(null);
  const [asking, setAsking] = useState<{ account: Account; what: "disable" | "enable" | "reset" } | null>(null);
  const called = (id: string) => tenants.data?.items.find((item) => item.id === id)?.name ?? short(id);
  const { busy, problem, run, clear } = useChange();
  const ask = (account: Account, what: "disable" | "enable" | "reset") => { clear(); setAsking({ account, what }); };
  const confirm = async () => {
    if (!asking) return;
    const { account, what } = asking;
    if (what === "reset") { const made = await run(() => change<Schemas["IssuedPassword"]>(`accounts/${account.id}/reset-password`)); if (!made) return; setIssued(made); }
    else if (!await run(() => change(`accounts/${account.id}`, { disabled: what === "disable" }))) return;
    setAsking(null); accounts.refresh();
  };
  return (
    <>
      {issued && <Issued issued={issued} onClose={() => setIssued(null)} />}
      {editing && <Editor key={editing === "new" ? "new" : editing.id} account={editing === "new" ? null : editing} tenants={tenants.data?.items ?? []} more={Boolean(tenants.data?.next_cursor)} onCancel={() => setEditing(null)} onDone={(made) => { setIssued(made); setEditing(null); accounts.refresh(); }} />}
      <Panel title="Accounts" flush actions={<Button onClick={() => setEditing("new")}><Plus aria-hidden="true" />New account</Button>}>
        {accounts.data ? <Table caption="Accounts" rows={accounts.data.items} rowKey={(row) => row.id} empty={<Empty title="No accounts" />} columns={[
          { head: "Name", cell: (row) => <span className="font-medium">{row.username}{row.id === me && <span className="font-normal text-faint"> (you)</span>}</span> }, { head: "Role", cell: (row) => words(row.role) },
          { head: "Tenants", cell: (row) => row.role === "administrator" ? "All" : row.tenants.length ? <span>{row.tenants.slice(0, 3).map(called).join(", ")}{row.tenants.length > 3 && ` and ${row.tenants.length - 3} more`}</span> : "None" },
          { head: "State", cell: (row) => row.disabled ? <Status value="blocked" label="Disabled" /> : row.must_change_password ? <Status value="pending" label="Temporary password" /> : <Status value="valid" label="Active" /> },
          { head: "Sessions", numeric: true, cell: (row) => row.sessions }, { head: "Last active", cell: (row) => <When value={row.last_active_at} /> },
          { head: <span className="sr-only">Actions</span>, cell: (row) => row.id === me ? null : <span className="flex gap-1"><Button variant="quiet" aria-label={`Change ${row.username}`} onClick={() => setEditing(row)}>Change</Button><Button variant="quiet" aria-label={`Reset password of ${row.username}`} onClick={() => ask(row, "reset")}>Reset password</Button><Button variant="quiet" aria-label={`${row.disabled ? "Enable" : "Disable"} ${row.username}`} onClick={() => ask(row, row.disabled ? "enable" : "disable")}>{row.disabled ? "Enable" : "Disable"}</Button></span> },
        ]} /> : accounts.problem ? <Failure problem={accounts.problem} retry={accounts.refresh} /> : <Loading />}
        {accounts.pager && <Pager {...accounts.pager} />}
      </Panel>
      <Confirm open={asking !== null} onClose={() => setAsking(null)} danger={asking?.what === "disable"} busy={busy} problem={problem} onConfirm={() => void confirm()}
        title={asking ? { disable: `Disable ${asking.account.username}?`, enable: `Enable ${asking.account.username}?`, reset: `Reset the password of ${asking.account.username}?` }[asking.what] : ""} action={asking ? { disable: "Disable account", enable: "Enable account", reset: "Reset password" }[asking.what] : ""}>
        <p>{asking && { disable: "All sessions end at once and signing in is refused. Jobs of this account continue. You can enable it again.", enable: "The account can sign in again with its old password.", reset: "The old password stops working and all sessions end. You get a temporary password to pass on." }[asking.what]}</p>
      </Confirm>
    </>
  );
}

function Audit() {
  const [query, change] = useQuery();
  const outcome = ["done", "refused"].includes(query.get("outcome") ?? "") ? query.get("outcome")! : "";
  const events = usePages<Schemas["AuditEvent"]>("audit", { outcome }, 50, 10_000);
  return (
    <Panel title="Audit trail" note="Logins, changes and refused attempts. The database does not allow changing or deleting these rows. Names that do not exist are never recorded." flush actions={<Select label="Outcome" value={outcome} onChange={(value) => change({ outcome: value })} options={[["", "All"], ["done", "Done"], ["refused", "Refused"]]} />}>
      {events.data ? <Table caption="Audit trail" compact rows={events.data.items} rowKey={(row) => String(row.id)} empty={<Empty title="Nothing recorded" />} columns={[
        { head: "Time", cell: (row) => <When value={row.occurred_at} /> }, { head: "Who", cell: (row) => row.username ?? (row.origin === "command_line" ? "Command line" : "Unknown") }, { head: "Action", cell: (row) => words(row.action.replaceAll("-", "_").replaceAll("/", " ")) },
        { head: "Outcome", cell: (row) => <Status value={row.outcome === "done" ? "valid" : "blocked"} label={row.outcome === "done" ? "Done" : "Refused"} /> }, { head: "Reason", cell: (row) => row.reason ? words(row.reason) : "–" },
        { head: "Target", cell: (row) => row.target_name ?? (row.target_id ? <span className="font-mono text-xs" title={row.target_id}>{short(row.target_id)}</span> : "–") }, { head: "Tenant", cell: (row) => row.tenant_name ? row.tenant_name : row.tenant_id ? <span className="font-mono text-xs">{short(row.tenant_id)}</span> : "–" },
      ]} /> : events.problem ? <Failure problem={events.problem} retry={events.refresh} /> : <Loading />}
      {events.pager && <Pager {...events.pager} />}
    </Panel>
  );
}

export default function AdministrationPage() {
  const [query, change] = useQuery();
  const audit = query.get("view") === "audit";
  if (!may(useSession().account, "administrator")) return <><PageHead title="Accounts and audit" /><Panel flush><Empty title="Only administrators can open this page">Your own account is under your name at the top.</Empty></Panel></>;
  return (
    <>
      <PageHead title="Accounts and audit">Accounts exist only in this registry. They are separate from the credentials of remote workers.</PageHead>
      <Choice label="View" value={audit ? "audit" : "accounts"} onChange={(value) => change({ view: value === "audit" ? "audit" : null, outcome: null })} options={[["accounts", "Accounts"], ["audit", "Audit trail"]]} />
      {audit ? <Audit /> : <Accounts />}
    </>
  );
}

"use client";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { PageHead } from "@/components/console/page-head";
import { useSession } from "@/components/console/session";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Notice, TextField } from "@/components/ui/form";
import { Facts, Panel } from "@/components/ui/panel";
import { change, useChange, type Schemas } from "@/lib/api";
import { short, words } from "@/lib/format";

export default function AccountPage() {
  const { account, idleMinutes, update } = useSession();
  const router = useRouter();
  const [current, setCurrent] = useState(""), [next, setNext] = useState(""), [again, setAgain] = useState("");
  const [done, setDone] = useState(false), [ending, setEnding] = useState(false);
  const password = useChange(), sessions = useChange();
  const differs = again !== "" && again !== next;
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (next !== again) return;
    const state = await password.run(() => change<Schemas["SessionState"]>("session/password", { current, new: next }));
    if (!state) return;
    const first = account.must_change_password;
    setCurrent(""); setNext(""); setAgain(""); setDone(true); update(state);
    if (first) router.replace("/console");
  };
  const leave = async () => { if (await sessions.run(() => change("session/logout", { everywhere: true }))) router.replace("/login"); };
  return (
    <>
      <PageHead title="Your account">{account.must_change_password ? "Your password was set by somebody else. Choose your own to continue." : null}</PageHead>
      {!account.must_change_password && (
        <Panel title="Access"><Facts items={[{ label: "Name", value: account.username }, { label: "Role", value: words(account.role) },
          { label: "Tenants", value: account.role === "administrator" ? "All" : account.tenants.length ? <span className="font-mono text-xs">{account.tenants.map(short).join(", ")}</span> : "None" },
          { label: "Session", value: `Ends after ${idleMinutes} idle minutes`, note: "and after 12 hours in any case" }]} /></Panel>
      )}
      <Panel title="Change password" note="12 to 128 characters. All other sessions of this account end.">
        <form onSubmit={(event) => void save(event)} className="max-w-sm space-y-4 pt-1">
          <input type="text" name="username" autoComplete="username" value={account.username} readOnly hidden />
          <TextField label="Current password" type="password" autoComplete="current-password" required maxLength={128} value={current} onChange={(event) => { setCurrent(event.target.value); setDone(false); }} />
          <TextField label="New password" type="password" autoComplete="new-password" required minLength={12} maxLength={128} value={next} onChange={(event) => setNext(event.target.value)} />
          <TextField label="Repeat the new password" type="password" autoComplete="new-password" required maxLength={128} value={again} onChange={(event) => setAgain(event.target.value)} error={differs ? "The two passwords differ" : null} />
          <Notice problem={password.problem} />
          <p role="status" className="text-[0.8125rem] text-good">{done && "Password changed"}</p>
          <Button type="submit" size="md" variant="solid" disabled={password.busy || differs}>{password.busy ? "Changing…" : "Change password"}</Button>
        </form>
      </Panel>
      {!account.must_change_password && <Panel title="Sessions" note="Use this if you forgot to sign out on another browser."><Button size="md" onClick={() => { sessions.clear(); setEnding(true); }}>Sign out everywhere</Button></Panel>}
      <Confirm open={ending} onClose={() => setEnding(false)} title="Sign out everywhere?" action="Sign out everywhere" busy={sessions.busy} problem={sessions.problem} onConfirm={() => void leave()}><p>Every browser signed in with this account has to sign in again, including this one. Running jobs continue.</p></Confirm>
    </>
  );
}

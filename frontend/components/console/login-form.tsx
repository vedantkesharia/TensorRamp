"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Notice, TextField } from "@/components/ui/form";
import { address, change, read, useChange, type Schemas } from "@/lib/api";
import { returnPath } from "@/lib/gateway";

export function LoginForm() {
  const router = useRouter(), query = useSearchParams();
  const next = returnPath(query.get("next"));
  const [state, setState] = useState<Schemas["SessionState"] | null>(null);
  const [offline, setOffline] = useState(false);
  const [name, setName] = useState(""), [password, setPassword] = useState("");
  const { busy, problem, run } = useChange();
  useEffect(() => {
    read<Schemas["SessionState"]>(address("session")).then((found) => { if (found.account) router.replace(next); else setState(found); }, () => setOffline(true));
  }, [router, next]);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const found = await run(() => change<Schemas["SessionState"]>("session/login", { username: name, password }));
    setPassword("");
    if (found?.account) router.replace(found.account.must_change_password ? "/console/account" : next);
  };
  return (
    <>
      <h1 className="display text-[2rem]">Sign in</h1>
      <p className="mt-2 text-soft">{query.get("reason") === "ended" ? "Your session has ended. Sign in to continue where you were." : "Operations console of this machine."}</p>
      {state?.environment === "test-fixtures" && <p className="mt-4 border-l-2 border-warn pl-3 text-[0.8125rem] text-soft"><strong className="font-semibold text-ink">Test data.</strong> {state.environment_note}</p>}
      {state?.setup_required && (
        <div className="mt-6 rounded-lg border border-line-strong bg-surface p-4 text-[0.8125rem]">
          <p className="font-semibold">There is no account yet</p>
          <p className="mt-1 text-soft">Create the first administrator in a terminal, in the project directory:</p>
          <code className="mt-2 block break-all rounded-md bg-sunken p-2.5 font-mono text-xs leading-5">sh scripts/console_admin.sh create-administrator --username NAME</code>
        </div>
      )}
      {offline && <p role="alert" className="mt-6 text-[0.8125rem] font-medium text-bad">The console API does not answer. Start it, then reload this page.</p>}
      <form onSubmit={(event) => void submit(event)} className="mt-7 space-y-4">
        <TextField label="Name" name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} required maxLength={64} value={name} onChange={(event) => setName(event.target.value)} />
        <TextField label="Password" name="password" type="password" autoComplete="current-password" required maxLength={128} value={password} onChange={(event) => setPassword(event.target.value)} />
        <Notice problem={problem} />
        <Button type="submit" variant="solid" size="lg" className="w-full" disabled={busy || offline}>{busy ? "Checking…" : "Sign in"}</Button>
      </form>
      <p className="mt-6 text-xs text-faint">Forgotten password: an administrator can reset it, or you can on the machine itself with <span className="font-mono">console_admin.sh reset-password</span>.</p>
    </>
  );
}

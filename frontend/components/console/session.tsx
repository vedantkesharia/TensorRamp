"use client";
import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { address, read, setSession, type Problem, type Schemas } from "@/lib/api";

export type Account = Schemas["SessionAccount"];
interface Known { account: Account; environment: string; note: string; idleMinutes: number; update: (state: Schemas["SessionState"]) => void }
const SessionContext = createContext<Known | null>(null);
export const useSession = () => useContext(SessionContext)!;

const ranks = ["viewer", "operator", "administrator"];
/** Decides what is shown. Whether it is allowed is decided by the API, for every request. */
export const may = (account: Account, role: "operator" | "administrator") => ranks.indexOf(account.role) >= ranks.indexOf(role);

/** To the login, once: a second refusal may arrive when the login page is already open, and that page is not the way back. */
const leave = (router: ReturnType<typeof useRouter>, reason = "") => {
  if (location.pathname !== "/login") router.replace(`/login?${reason}next=${encodeURIComponent(location.pathname + location.search)}`);
};

/** Shows the console only to somebody who is signed in, and leaves it when the session ends. */
export function SessionGate({ children, waiting, failed }: { children: ReactNode; waiting: ReactNode; failed: (problem: Problem, retry: () => void) => ReactNode }) {
  const router = useRouter();
  const [state, setState] = useState<Schemas["SessionState"] | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const ended = useCallback(() => leave(router, "reason=ended&"), [router]);
  const accept = useCallback((found: Schemas["SessionState"]) => { setSession(found.csrf_token ?? "", ended); setState(found); }, [ended]);
  const load = useCallback(async () => {
    setProblem(null);
    try {
      const found = await read<Schemas["SessionState"]>(address("session"));
      if (found.account) accept(found); else leave(router);
    } catch (error) { setProblem(error as Problem); }
  }, [accept, router]);
  useEffect(() => { void load(); }, [load]);
  if (problem) return failed(problem, () => void load());
  if (!state?.account) return waiting;
  return <SessionContext.Provider value={{ account: state.account, environment: state.environment, note: state.environment_note, idleMinutes: state.idle_minutes, update: accept }}>{children}</SessionContext.Provider>;
}

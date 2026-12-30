"use client";
import * as Dialog from "@radix-ui/react-dialog";
import { Activity, BarChart3, BookOpen, CircleUser, FlaskConical, Gauge, Layers, ListTree, LogOut, Menu, RotateCcw, Server, SlidersHorizontal, UsersRound, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { Logo } from "@/components/logo";
import { ThemeToggle } from "@/components/theme-toggle";
import { Button } from "@/components/ui/button";
import { Failure, Loading } from "@/components/ui/states";
import { Tip } from "@/components/ui/tooltip";
import { may, SessionGate, useSession } from "./session";
import { address, change, useApi, useChange, useNow, type Loaded, type Schemas } from "@/lib/api";
import { cn } from "@/lib/cn";
import { ago } from "@/lib/format";

const areas = [
  ["Operations", [["/console", "Overview", Gauge], ["/console/jobs", "Training jobs", ListTree], ["/console/workers", "Workers and resources", Server], ["/console/scheduler", "Scheduler", Layers], ["/console/recovery", "Checkpoints and recovery", RotateCcw]]],
  ["Analysis", [["/console/experiments", "Experiments", FlaskConical], ["/console/inference", "Inference", BarChart3]]],
  ["Platform", [["/console/observability", "Observability", Activity], ["/console/system", "System and documentation", BookOpen]]],
] as const;
const administration = ["Administration", [["/console/management", "Tenants and targets", SlidersHorizontal], ["/console/administration", "Accounts and audit", UsersRound]]] as const;

const SystemContext = createContext<Loaded<Schemas["System"]> | null>(null);
export const useSystem = () => useContext(SystemContext)!;

function Navigation({ onNavigate }: { onNavigate?: () => void }) {
  const path = usePathname();
  const { account } = useSession();
  return (
    <nav aria-label="Console" className="space-y-5 px-2.5 py-3">
      {[...areas, ...(may(account, "administrator") ? [administration] : [])].map(([name, links]) => (
        <div key={name}>
          <p className="px-2 pb-1 text-xs text-faint">{name}</p>
          <ul>{links.map(([href, title, Icon]) => {
            const current = href === "/console" ? path === href : path.startsWith(href);
            return (
              <li key={href}>
                <Link href={href} onClick={onNavigate} aria-current={current ? "page" : undefined}
                  className={cn("relative flex h-8 items-center gap-2.5 rounded-md px-2 text-[0.8125rem] transition-colors", current ? "bg-sunken font-semibold before:absolute before:-left-2.5 before:h-4 before:w-[3px] before:bg-brand-mark" : "text-soft hover:bg-sunken/70 hover:text-ink")}>
                  <Icon className="size-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />{title}
                </Link>
              </li>
            );
          })}</ul>
        </div>
      ))}
    </nav>
  );
}

const abilities = { viewer: "You can look at everything in your tenants.", operator: "You can submit, cancel and retry jobs in your tenants.", administrator: "You can change jobs, tenants, targets and accounts." };

function AccountControls() {
  const { account } = useSession();
  const router = useRouter();
  const { busy, run } = useChange();
  const leave = async () => { if (await run(() => change("session/logout"))) router.replace("/login"); };
  return (
    <span className="flex items-center gap-1">
      <Link href="/console/account" aria-label={`Your account, ${account.username}`} className="flex h-9 items-center gap-2 rounded-md px-2 hover:bg-sunken">
        <CircleUser className="size-4 text-faint" strokeWidth={1.75} aria-hidden="true" /><span className="hidden max-w-36 truncate font-medium md:inline">{account.username}</span>
      </Link>
      <Button variant="quiet" size="icon" aria-label="Sign out" disabled={busy} onClick={() => void leave()}><LogOut /></Button>
    </span>
  );
}

/** Says whether the registry answers now, and otherwise how old the page is. */
function Connection() {
  const system = useSystem();
  const now = useNow();
  if (system.loading) return <span className="text-faint">Connecting</span>;
  const lost = system.problem !== null;
  return (
    <Tip text={lost ? `${system.problem!.message}. Pages keep the last data they received.` : "The console API answers and reads PostgreSQL. Pages of operational data refresh every 10 seconds while visible."}>
      <button type="button" className="flex items-center gap-2" aria-label={lost ? "Registry not reachable" : "Registry connected"}>
        <span className={cn("size-2 shrink-0", lost ? "rotate-45 bg-bad" : "rounded-full bg-good")} aria-hidden="true" />
        <span className={lost ? "font-medium text-bad" : "text-soft max-sm:sr-only"}>{lost ? "Not connected" : "Connected"}</span>
        <span className="numeric hidden text-faint sm:inline">{system.receivedAt ? `read ${ago(new Date(system.receivedAt).toISOString(), now)}` : "no data yet"}</span>
      </button>
    </Tip>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const page = (content: ReactNode) => <main id="main" className="mx-auto max-w-xl px-5 py-16"><h1 className="heading text-[1.25rem]">TensorRamp console</h1>{content}</main>;
  return <SessionGate waiting={page(<Loading label="Checking your session" />)} failed={(problem, retry) => page(<Failure problem={problem} retry={retry} />)}><Frame>{children}</Frame></SessionGate>;
}

function Frame({ children }: { children: ReactNode }) {
  const { account } = useSession();
  const router = useRouter(), path = usePathname();
  const locked = account.must_change_password && path !== "/console/account";
  useEffect(() => { if (locked) router.replace("/console/account"); }, [locked, router]);
  const system = useApi<Schemas["System"]>(account.must_change_password ? null : address("system"), 10_000);
  const [open, setOpen] = useState(false);
  const fixtures = system.data?.environment === "test-fixtures";
  return (
    <SystemContext.Provider value={system}>
      <div className="lg:grid lg:grid-cols-[14.75rem_minmax(0,1fr)]">
        <aside className="sticky top-0 hidden h-dvh flex-col overflow-y-auto border-r border-line lg:flex">
          <Link href="/" className="flex h-13 shrink-0 items-center px-4.5" aria-label="TensorRamp home"><Logo /></Link>
          <Navigation />
          <p className="mt-auto px-4.5 py-4 text-xs leading-relaxed text-faint"><span className="font-medium text-soft">Role: {account.role}.</span> {abilities[account.role]}</p>
        </aside>
        <div className="min-w-0">
          <header className="sticky top-0 z-30 flex h-13 items-center gap-3 border-b border-line bg-page/95 px-4 text-[0.8125rem] sm:px-6">
            <Dialog.Root open={open} onOpenChange={setOpen}>
              <Dialog.Trigger asChild><Button variant="quiet" size="icon" className="-ml-2 lg:hidden" aria-label="Open navigation"><Menu /></Button></Dialog.Trigger>
              <Dialog.Portal>
                <Dialog.Overlay className="fade fixed inset-0 z-40 bg-black/45" />
                <Dialog.Content aria-describedby={undefined} className="fade fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] overflow-y-auto border-r border-line bg-page">
                  <div className="flex h-13 items-center justify-between pl-4.5 pr-2"><Dialog.Title><Logo /></Dialog.Title><Dialog.Close asChild><Button variant="quiet" size="icon" aria-label="Close navigation"><X /></Button></Dialog.Close></div>
                  <Navigation onNavigate={() => setOpen(false)} />
                </Dialog.Content>
              </Dialog.Portal>
            </Dialog.Root>
            <span className="flex min-w-0 items-center gap-2"><span className="hidden text-faint sm:inline">Environment</span><span className={cn("truncate font-medium", fixtures && "text-warn")}>{system.data ? (({ "test-fixtures": "Test fixtures", acceptance: "Acceptance test", demo: "Demonstration", restored: "Restored copy" } as Record<string, string>)[system.data.environment] ?? "Local development") : "Unknown"}</span></span>
            <span className="ml-auto" />{!account.must_change_password && <Connection />}<ThemeToggle /><AccountControls />
          </header>
          {fixtures && <aside aria-label="Environment"><p role="note" className="border-b border-line-strong bg-sunken px-4 py-2 text-[0.8125rem] sm:px-6"><strong className="font-semibold">Test data.</strong> {system.data!.environment_note}</p></aside>}
          <main id="main" className="mx-auto max-w-[92rem] space-y-4 px-4 pb-16 pt-5 sm:px-6">{locked ? null : children}</main>
        </div>
      </div>
    </SystemContext.Provider>
  );
}

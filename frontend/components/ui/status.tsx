import { Archive, Ban, Check, CircleDashed, CircleDot, Clock3, FlaskConical, Pause, RotateCcw, ShieldAlert, TriangleAlert, X, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/cn";
import { words } from "@/lib/format";

type Tone = "good" | "warn" | "bad" | "info" | "plain";
const tones: Record<Tone, string> = { good: "text-good", warn: "text-warn", bad: "text-bad", info: "text-info", plain: "text-faint" };

/** Every state has an icon and a word. Colour only repeats what they say. */
const states: Record<string, [Tone, LucideIcon, string?]> = {
  queued: ["plain", Clock3], running: ["info", CircleDot], succeeded: ["good", Check], completed: ["good", Check], failed: ["bad", X], cancelled: ["plain", Ban],
  imported: ["plain", Archive, "Imported result"], not_scheduled: ["plain", CircleDashed, "Not scheduled"], stale: ["warn", TriangleAlert, "Stale record"],
  lease_expired: ["warn", TriangleAlert, "Lease expired"], expired: ["warn", RotateCcw], preempted: ["info", Pause], interrupted: ["warn", RotateCcw], resumed: ["good", RotateCcw],
  released: ["plain", Check], live: ["good", CircleDot], starting: ["info", Clock3], overdue: ["warn", TriangleAlert], orphaned: ["warn", TriangleAlert],
  reclaiming: ["warn", Clock3], quarantined: ["bad", ShieldAlert], healthy: ["good", Check], unhealthy: ["bad", X], unreported: ["plain", CircleDashed, "No report"],
  fresh: ["good", CircleDot, "Current"], late: ["warn", Clock3], historical: ["plain", Archive],
  delivered: ["good", Check], pending: ["plain", Clock3], leased: ["info", Clock3], dead: ["bad", X], acknowledged: ["good", Check], claimed: ["info", Clock3], abandoned: ["warn", X],
  up: ["good", Check, "Running"], down: ["plain", CircleDashed, "Stopped"], valid: ["good", Check], revoked: ["bad", Ban], local: ["plain", CircleDashed, "Local"],
  requested: ["info", Clock3], stopping: ["info", Clock3], termination_confirmed: ["info", Check], firing: ["bad", TriangleAlert],
  ready: ["good", Check], in_use: ["info", CircleDot], blocked: ["bad", Ban], missing: ["bad", X], physical: ["plain", Check], simulated: ["warn", FlaskConical],
  complete: ["good", Check], partial: ["warn", CircleDashed],
};

export function Status({ value, label, className }: { value: string; label?: string; className?: string }) {
  const [tone, Icon, name] = states[value] ?? ["plain", CircleDashed];
  return (
    <span className={cn("inline-flex items-center gap-1.5 whitespace-nowrap align-middle", className)}>
      <Icon className={cn("size-3.5 shrink-0", tones[tone])} aria-hidden="true" strokeWidth={2.25} />{label ?? name ?? words(value)}
    </span>
  );
}

export const scopes: Record<string, string> = {
  manual_gpu: "Real GPU, run by hand", local_cpu: "Local CPU", kubernetes_cpu: "Kubernetes, CPU only", simulated_gpu: "Simulated GPU", aws_rehearsal: "AWS rehearsal, no GPU",
};

/** Says where a result comes from. Used wherever a number could be mistaken for something else. */
export function Scope({ value, className }: { value: string; className?: string }) {
  return <span className={cn("inline-block whitespace-nowrap rounded-sm border border-line-strong px-1.5 py-px text-xs text-soft", value === "simulated_gpu" && "border-dashed", className)}>{scopes[value] ?? words(value)}</span>;
}

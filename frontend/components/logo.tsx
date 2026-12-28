import { cn } from "@/lib/cn";

/** A ramp that breaks and continues higher: a run that lost its worker and resumed from a checkpoint. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" strokeWidth="3.6" className={cn("size-5", className)} aria-hidden="true">
      <path d="M1.5 21 11 13.4" stroke="currentColor" />
      <path d="M13 9.6 22.5 2.4" stroke="var(--brand-mark)" />
    </svg>
  );
}

export function Logo({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2 text-[1.0625rem] tracking-[-0.02em]", className)}>
      <Mark />
      <span className="[font-stretch:112%]"><span className="font-[430]">Tensor</span><span className="font-[720]">Ramp</span></span>
    </span>
  );
}

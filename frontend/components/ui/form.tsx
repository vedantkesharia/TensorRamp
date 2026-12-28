"use client";
import { TriangleAlert } from "lucide-react";
import { useId, type ComponentProps, type ReactNode } from "react";
import type { Problem } from "@/lib/api";
import { cn } from "@/lib/cn";

const box = "h-9 w-full rounded-md border border-line-strong bg-surface px-2.5 text-sm hover:border-ink aria-invalid:border-bad disabled:opacity-60";

/** Label, control, explanation and error, connected for screen readers. */
export function Field({ label, help, error, children, className }: { label: string; help?: ReactNode; error?: string | null; className?: string; children: (props: { id: string; "aria-describedby": string | undefined; "aria-invalid": boolean | undefined; className: string }) => ReactNode }) {
  const id = useId();
  const described = [help ? `${id}-help` : "", error ? `${id}-error` : ""].filter(Boolean).join(" ") || undefined;
  return (
    <div className={cn("min-w-0", className)}>
      <label htmlFor={id} className="mb-1 block text-[0.8125rem] font-medium">{label}</label>
      {children({ id, "aria-describedby": described, "aria-invalid": error ? true : undefined, className: box })}
      {help && <p id={`${id}-help`} className="mt-1 text-xs text-faint">{help}</p>}
      {error && <p id={`${id}-error`} className="mt-1 text-xs font-medium text-bad">{error}</p>}
    </div>
  );
}

export function TextField({ label, help, error, className, ...props }: { label: string; help?: ReactNode; error?: string | null; className?: string } & Omit<ComponentProps<"input">, "className">) {
  return <Field label={label} help={help} error={error} className={className}>{(field) => <input {...props} {...field} />}</Field>;
}

export function Notice({ problem, className }: { problem: Problem | null; className?: string }) {
  return (
    <div role="alert" className={className}>
      {problem && <p className="flex items-start gap-2 text-[0.8125rem] font-medium text-bad"><TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />{problem.message}</p>}
    </div>
  );
}

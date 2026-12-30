import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export function Panel({ title, note, actions, children, className, flush }: {
  title?: ReactNode; note?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; flush?: boolean;
}) {
  return (
    <section className={cn("min-w-0 rounded-lg border border-line bg-surface", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 px-4 pb-2.5 pt-3.5">
          <div className="min-w-0">
            <h2 className="heading text-[0.9375rem]">{title}</h2>
            {note && <p className="mt-0.5 max-w-[78ch] text-[0.8125rem] text-faint">{note}</p>}
          </div>
          {actions && <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={flush ? "" : "px-4 pb-4 pt-1"}>{children}</div>
    </section>
  );
}

/** Label and value pairs in a compact grid. */
export function Facts({ items, className }: { items: { label: ReactNode; value: ReactNode; note?: ReactNode }[]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[repeat(auto-fill,minmax(min(100%,9rem),1fr))] gap-x-6 gap-y-3.5", className)}>
      {items.map((item, index) => (
        <div key={index} className="min-w-0">
          <dt className="text-xs text-faint">{item.label}</dt>
          <dd className="numeric mt-0.5 break-words font-medium">{item.value}{item.note && <span className="block text-xs font-normal text-faint">{item.note}</span>}</dd>
        </div>
      ))}
    </dl>
  );
}

import { ArrowUpRight } from "lucide-react";
import { Status } from "@/components/ui/status";
import type { Schemas } from "@/lib/api";

/** Links to another local service open in a new tab, where that service asks for its own login. */
export const External = ({ href, children }: { href: string; children: React.ReactNode }) => (
  <a href={href} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 underline decoration-line-strong underline-offset-2 hover:decoration-ink">{children}<ArrowUpRight className="size-3.5" aria-label="opens in a new tab" /></a>
);

export function ServiceList({ services }: { services: readonly Schemas["Service"][] }) {
  return (
    <ul className="divide-y divide-line text-[0.8125rem]">
      {services.map((service) => (
        <li key={service.name} className="grid grid-cols-[8.5rem_minmax(0,1fr)] items-start gap-x-3 px-4 py-2.5">
          <span className="font-medium">{service.url ? <External href={service.url}>{service.name}</External> : service.name}<Status value={service.status} className="mt-0.5 flex text-xs font-normal text-soft" /></span>
          <span className="text-faint">{service.detail}</span>
        </li>
      ))}
    </ul>
  );
}

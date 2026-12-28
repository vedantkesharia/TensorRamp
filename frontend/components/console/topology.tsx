import { Status } from "@/components/ui/status";
import type { Schemas } from "@/lib/api";
import { cores, short } from "@/lib/format";

/** Connected workers with one cell per CPU core and GPU. Simulated hardware has a dashed outline. */
export function Topology({ workers }: { workers: readonly Schemas["Worker"][] }) {
  return (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-3">
      {workers.map((worker) => {
        const all = Math.ceil((worker.cpu_millicores ?? 0) / 1000), shown = Math.min(all, 32), used = worker.reserved_cpu_millicores / 1000;
        return (
          <li key={worker.id} className={`rounded-md border p-3 text-[0.8125rem] ${worker.classification === "simulated" ? "border-dashed border-line-strong" : "border-line-strong"}`}>
            <p className="flex items-center justify-between"><span className="font-mono text-xs" title={worker.id}>{short(worker.id)}</span><Status value={worker.classification} className="text-xs text-soft" /></p>
            <p className="mt-2 text-xs text-faint">CPU cores, {cores(worker.reserved_cpu_millicores)} of {cores(worker.cpu_millicores)} reserved</p>
            <span className="mt-1 flex flex-wrap gap-0.5" aria-hidden="true">{Array.from({ length: shown }, (_, index) => <span key={index} className={`h-3 w-2 rounded-[1px] ${index < used * (shown / all) ? "bg-ink" : "bg-sunken"}`} />)}</span>
            {worker.gpus > 0 && <><p className="mt-2 text-xs text-faint">GPUs, {worker.reserved_gpus} of {worker.gpus} reserved</p>
              <span className="mt-1 flex gap-1" aria-hidden="true">{Array.from({ length: Math.min(worker.gpus, 16) }, (_, index) => <span key={index} className={`h-4 w-7 rounded-[2px] border border-line-strong ${index < worker.reserved_gpus ? "bg-brand-mark" : ""}`} />)}</span></>}
            {worker.quarantined > 0 && <p className="mt-2 text-xs"><Status value="quarantined" label={`${worker.quarantined} quarantined`} /></p>}
          </li>
        );
      })}
    </ul>
  );
}

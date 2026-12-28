/** Who talks to whom. Solid: control. Dashed: data and measurements. The worker side never holds database access. */
const box = "fill-surface stroke-line-strong";
function Box({ x, y, w, h, title, lines, strong }: { x: number; y: number; w: number; h: number; title: string; lines: string[]; strong?: boolean }) {
  return (
    <g>
      <rect x={x} y={y} width={w} height={h} rx="5" className={strong ? "fill-ink" : box} strokeWidth="1" />
      <text x={x + 14} y={y + 25} className={`text-[15px] font-semibold ${strong ? "fill-on-ink" : "fill-ink"}`}>{title}</text>
      {lines.map((line, index) => <text key={line} x={x + 14} y={y + 46 + index * 18} className={`text-[13px] ${strong ? "fill-on-ink opacity-80" : "fill-soft"}`}>{line}</text>)}
    </g>
  );
}
const Arrow = ({ d, label, x, y, dashed, both, anchor }: { d: string; label?: string; x?: number; y?: number; dashed?: boolean; both?: boolean; anchor?: "middle" }) => (
  <g><path d={d} className="fill-none stroke-soft" strokeWidth="1.25" strokeDasharray={dashed ? "4 4" : undefined} markerEnd="url(#head)" markerStart={both ? "url(#head)" : undefined} />
    {label && <text x={x} y={y} textAnchor={anchor} className="fill-faint text-[12.5px]">{label}</text>}</g>
);

export function Architecture() {
  return (
    <figure>
      <div className="overflow-x-auto" tabIndex={0} role="group" aria-label="Architecture diagram, scrollable">
        <svg viewBox="0 0 1120 452" className="w-full min-w-[60rem]" role="img" aria-labelledby="arch-title arch-text">
          <title id="arch-title">TensorRamp architecture</title>
          <desc id="arch-text">A job request goes to the job API and is stored in PostgreSQL. The scheduler and the dispatcher read and change that state. Remote workers reach the control plane only through a gateway with mutual TLS. Each worker runs training in a separate container and sends checkpoints back through the gateway. Accepted results go to MLflow through an outbox, metrics to Prometheus and Grafana, and the console reads PostgreSQL.</desc>
          <defs><marker id="head" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0.5 0.8 7 4 0.5 7.2" className="fill-none stroke-soft" strokeWidth="1.25" /></marker></defs>
          <rect x="196" y="8" width="520" height="436" rx="8" className="fill-sunken" /><text x="212" y="32" className="fill-soft text-[13px] font-medium">Control plane</text>
          <rect x="860" y="8" width="252" height="436" rx="8" className="fill-sunken" /><text x="876" y="32" className="fill-soft text-[13px] font-medium">Worker nodes</text>
          <Box x={2} y={64} w={140} h={70} title="Job request" lines={["model, data, steps"]} />
          <Box x={216} y={52} w={212} h={94} title="Job API" lines={["checks the request,", "stores each job once"]} />
          <Box x={216} y={184} w={212} h={112} title="PostgreSQL" lines={["jobs, leases, tokens,", "reservations, results:", "the only authority"]} strong />
          <Box x={216} y={334} w={212} h={94} title="Checkpoint store" lines={["hash-checked files,", "written once"]} />
          <Box x={484} y={52} w={212} h={94} title="Scheduler" lines={["quotas, fair share, aging,", "capacity, preemption"]} />
          <Box x={484} y={184} w={212} h={112} title="Worker gateway" lines={["mutual TLS 1.3,", "checks the token of", "every message"]} />
          <Box x={484} y={334} w={212} h={94} title="Outbox" lines={["delivers each result,", "also after an outage"]} />
          <Box x={880} y={52} w={212} h={94} title="Worker agent" lines={["heartbeats, starts and", "stops containers"]} />
          <Box x={880} y={184} w={212} h={112} title="Training container" lines={["no database access,", "fixed CPU and memory", "limits, one GPU at most"]} />
          <Box x={880} y={334} w={212} h={94} title="Another node" lines={["continues from the last", "accepted checkpoint"]} />
          <Arrow d="M142 99 H214" />
          <Arrow d="M322 146 V182" />
          <Arrow d="M484 99 H456 V214 H430" both />
          <Arrow d="M482 252 H430" both />
          <Arrow d="M698 226 H780 V99 H878" both label="leases, dispatch" x={788} y={90} anchor="middle" />
          <Arrow d="M986 146 V182" both />
          <Arrow d="M986 296 V332" dashed />
          <Arrow d="M590 296 V316 H410 V332" dashed label="checkpoints" x={500} y={312} anchor="middle" />
          <Arrow d="M880 262 H698" dashed label="checkpoints, results" x={788} y={280} anchor="middle" />
          <Arrow d="M698 381 H756" dashed label="MLflow" x={764} y={386} />
        </svg>
      </div>
      <figcaption className="mt-3 text-[0.8125rem] text-faint">Solid lines carry control, dashed lines carry files and results. Prometheus and Grafana only read. Jobs from the console enter the same queue as all others.</figcaption>
    </figure>
  );
}

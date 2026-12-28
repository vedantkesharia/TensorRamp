import type { components } from "./api-types";

type Schemas = components["schemas"];
export type Options = Schemas["SubmissionOptions"];
export const GIB = 1024 ** 3;

/** What is typed, as text. It becomes a request only when every field is valid. */
export interface Draft {
  workload: string; tenant: string; target: string; settings: Record<string, string>;
  seed: string; every: string; cores: string; memory: string; priority: string; attempts: string;
}
export type Errors = Record<string, string>;

const whole = /^\d{1,10}$/;

function between(text: string, low: number, high: number, integer = true): string | null {
  const value = Number(text);
  if (text.trim() === "" || !Number.isFinite(value) || (integer && !whole.test(text.trim()))) return integer ? "Enter a whole number" : "Enter a number";
  return value < low || value > high ? `Between ${low} and ${high}` : null;
}

export function defaults(workload: Options["workloads"][number]): Record<string, string> {
  return Object.fromEntries(Object.entries(workload.settings).map(([key, setting]) => [key, String(setting.default)]));
}

export function start(options: Options): Draft {
  const workload = options.workloads[0]!;
  return { workload: workload.id, tenant: options.tenants[0]?.id ?? "", target: targetsFor(options, workload.id)[0]?.id ?? "", settings: defaults(workload),
    seed: "42", every: String(Math.max(1, Math.round(workload.settings.steps!.default / 3))), cores: "1", memory: "1", priority: "0", attempts: "3" };
}

export const targetsFor = (options: Options, workload: string) => options.targets.filter((target) => target.workloads.includes(workload));

/** The most one job can ask for: the smaller of what the target has and what the tenant may use. */
export function ceiling(options: Options, draft: Draft) {
  const target = options.targets.find((item) => item.id === draft.target), tenant = options.tenants.find((item) => item.id === draft.tenant);
  return { cpu: Math.min(target?.cpu_millicores ?? 0, tenant?.max_cpu_millicores ?? 0), ram: Math.min(target?.ram_bytes ?? 0, tenant?.max_ram_bytes ?? 0) };
}

/** The same limits the API applies. It checks everything again; this only answers sooner. */
export function check(options: Options, draft: Draft): Errors {
  const errors: Errors = {}, set = (key: string, message: string | null) => { if (message) errors[key] = message; };
  const workload = options.workloads.find((item) => item.id === draft.workload);
  if (!workload) return { workload: "Choose a workload" };
  for (const [key, setting] of Object.entries(workload.settings))
    set(key, setting.choices ? (setting.choices.includes(Number(draft.settings[key])) ? null : "Choose one of the values") : between(draft.settings[key] ?? "", setting.minimum!, setting.maximum!, setting.kind === "integer"));
  set("seed", between(draft.seed, 0, 2 ** 32 - 1));
  set("every", between(draft.every, 1, errors.steps ? 2000 : Number(draft.settings.steps)));
  set("priority", between(draft.priority, 0, 100));
  set("attempts", between(draft.attempts, 1, 5));
  if (!options.tenants.some((item) => item.id === draft.tenant)) errors.tenant = "Choose a tenant";
  if (!targetsFor(options, draft.workload).some((item) => item.id === draft.target)) errors.target = "Choose where it should run";
  const most = ceiling(options, draft);
  set("cores", between(draft.cores, options.minimum_cpu_millicores / 1000, most.cpu / 1000, false));
  set("memory", between(draft.memory, options.minimum_ram_bytes / GIB, most.ram / GIB, false));
  return errors;
}

export function request(draft: Draft): Schemas["JobRequest"] {
  return {
    workload: draft.workload as Schemas["JobRequest"]["workload"], tenant_id: draft.tenant, target_id: draft.target, seed: Number(draft.seed), checkpoint_every: Number(draft.every),
    settings: Object.fromEntries(Object.entries(draft.settings).map(([key, value]) => [key, Number(value)])), cpu_millicores: Math.round(Number(draft.cores) * 1000),
    ram_bytes: Math.round(Number(draft.memory) * GIB), priority: Number(draft.priority), max_attempts: Number(draft.attempts),
  };
}

import type { components } from "./api-types";

type Schemas = components["schemas"];
type Limits = Schemas["TenantLimits"];
const GIB = 1024 ** 3;

/** What is typed for one tenant, in units people use. It becomes a request only when every field is valid. */
export interface TenantDraft { name: string; jobs: string; cores: string; memory: string; gpus: string; vram: string; budget: string; weight: string }
export const newTenant: TenantDraft = { name: "", jobs: "2", cores: "2", memory: "4", gpus: "0", vram: "0", budget: "0", weight: "1" };

export function draftOf(tenant: Schemas["Tenant"]): TenantDraft {
  const text = (value: number) => String(Number(value.toFixed(6)));
  return { name: tenant.name ?? "", jobs: String(tenant.max_jobs), cores: text(tenant.max_cpu_millicores / 1000), memory: text(tenant.max_ram_bytes / GIB), gpus: String(tenant.max_gpus),
    vram: text(tenant.max_vram_bytes / GIB), budget: text(tenant.budget_microusd / 1e6), weight: String(tenant.weight) };
}

// field of the form, field of the request, factor, smallest, largest, whole numbers only
const fields = [
  ["jobs", "max_jobs", 1, 1, 1000, true], ["cores", "max_cpu_millicores", 1000, 0, 10_000, false], ["memory", "max_ram_bytes", GIB, 0, 1_048_576, false], ["gpus", "max_gpus", 1, 0, 1000, true],
  ["vram", "max_vram_bytes", GIB, 0, 1_048_576, false], ["budget", "budget_microusd", 1e6, 0, 1_000_000, false], ["weight", "weight", 1, 1, 100, true],
] as const;

/** The same limits the API applies. It checks everything again; this only answers sooner. */
export function limits(draft: TenantDraft): { errors: Partial<Record<keyof TenantDraft, string>>; limits: Limits } {
  const errors: Partial<Record<keyof TenantDraft, string>> = {}, found: Record<string, number> = {};
  if (!draft.name.trim()) errors.name = "Enter a name";
  for (const [field, key, factor, low, high, whole] of fields) {
    const text = draft[field].trim(), value = Number(text);
    if (!/^\d+(\.\d+)?$/.test(text) || (whole && !Number.isInteger(value))) errors[field] = whole ? "Enter a whole number" : "Enter a number";
    else if (value < low || value > high) errors[field] = `Between ${low} and ${high}`;
    else found[key] = Math.round(value * factor);
  }
  return { errors, limits: found as unknown as Limits };
}

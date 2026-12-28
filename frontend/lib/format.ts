const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export const count = (value: number) => number.format(value);

export function decimal(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "–";
  return value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function bytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let size = value, unit = 0;
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
  return `${size.toLocaleString("en-US", { maximumFractionDigits: unit === 0 || size >= 100 ? 0 : size >= 10 ? 1 : 2 })} ${units[unit]}`;
}

export const cores = (millicores: number | null | undefined) =>
  millicores === null || millicores === undefined ? "–" : (millicores / 1000).toLocaleString("en-US", { maximumFractionDigits: 2 });

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "–";
  if (seconds < 0) return `−${duration(-seconds)}`;
  if (seconds === 0) return "0 s";
  if (seconds < 1) return `${(seconds * 1000).toLocaleString("en-US", { maximumFractionDigits: seconds < 0.01 ? 1 : 0 })} ms`;
  if (seconds < 60) return `${seconds.toLocaleString("en-US", { maximumFractionDigits: seconds < 10 ? 2 : 1 })} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`;
  return `${Math.floor(seconds / 86400)} d ${Math.floor((seconds % 86400) / 3600)} h`;
}

export function between(from: string | null | undefined, to: string | null | undefined): number | null {
  return from && to ? (Date.parse(to) - Date.parse(from)) / 1000 : null;
}

export function ago(time: string | null | undefined, now: number): string {
  if (!time) return "never";
  const seconds = Math.max(0, (now - Date.parse(time)) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

/** 2026-12-27 23:45:31 UTC */
export const utc = (time: string | null | undefined) => (time ? `${new Date(time).toISOString().slice(0, 19).replace("T", " ")} UTC` : "–");
export const day = (time: string) => new Date(time).toISOString().slice(0, 10);
export const short = (id: string) => id.slice(0, 8);

/** "resource_admitted" becomes "Resource admitted". */
export function words(key: string): string {
  const text = key.replaceAll("_", " ");
  return (text.charAt(0).toUpperCase() + text.slice(1)).replace(/\b(cpu|ram|gpu|vram|slo|fifo)(s?)\b/gi, (_, name: string, plural: string) => name.toUpperCase() + plural);
}

export function median(values: readonly number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b), middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle]! : (sorted[middle - 1]! + sorted[middle]!) / 2;
}

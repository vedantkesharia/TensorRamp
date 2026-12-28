/** Rules of the only connection between browser and backend. Pure functions, so that they can be tested without a server. */

/** The first part of every path the console reads. Everything else, such as the old job API, is unreachable from here. */
const SECTIONS = new Set([
  "system", "services", "evidence", "overview", "jobs", "workers", "capacity", "reservations", "tenants", "scheduler", "checkpoints", "recovery",
  "recoveries", "experiments", "experiment-pairs", "inference", "tracking", "session", "submission", "accounts", "audit", "readiness", "management",
  "targets", "agents",
]);

export function upstreamPath(segments: readonly string[]): string | null {
  const [version, section] = segments;
  if (version !== "v1" || !section || !SECTIONS.has(section) || segments.length > 5) return null;
  return segments.every((part) => /^[A-Za-z0-9][A-Za-z0-9-]*$/.test(part)) ? `/${segments.join("/")}` : null;
}

/** Every change the console can ask for. The API decides whether this person may; this list only keeps the gateway small. */
const CHANGES = [
  /^\/v1\/session\/(login|logout|password)$/, /^\/v1\/jobs(\/preview)?$/, /^\/v1\/jobs\/[0-9a-f-]{36}\/(cancel|retry)$/,
  /^\/v1\/accounts(\/[0-9a-f-]{36}(\/reset-password)?)?$/, /^\/v1\/tenants(\/[0-9a-f-]{36})?$/, /^\/v1\/(targets|scheduler\/pools)\/[0-9a-f-]{36}$/,
  /^\/v1\/agents\/[0-9a-f-]{36}\/revoke$/,
];
export const changePath = (segments: readonly string[]): string | null => {
  const path = upstreamPath(segments);
  return path && CHANGES.some((pattern) => pattern.test(path)) ? path : null;
};

/** Only these leave the browser's request. In particular no address that a client claims for itself. */
export const FORWARDED = ["cookie", "origin", "x-csrf-token", "x-user-active", "idempotency-key", "content-type"] as const;

/** Where to go after signing in. Only a page of this console, never an address from elsewhere. */
export function returnPath(value: string | null): string {
  return value !== null && /^\/console(\/[A-Za-z0-9/-]*)?(\?[A-Za-z0-9=&%._+-]*)?$/.test(value) ? value : "/console";
}

export function loopback(address: string): URL | null {
  try {
    const url = new URL(address);
    const local = ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
    return local && url.protocol === "http:" && !url.username && !url.password && url.pathname === "/" ? url : null;
  } catch {
    return null;
  }
}

/** A foreign page can point its own name at 127.0.0.1. Its requests still carry that name. */
export function localHost(host: string | null): boolean {
  return host !== null && /^(127\.0\.0\.1|localhost|\[::1\])(:\d{1,5})?$/.test(host);
}

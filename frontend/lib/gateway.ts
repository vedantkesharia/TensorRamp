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

/** With HTTPS there is exactly one address, and requests that did not come through the edge do not carry it. Without it: this machine. */
export function servedHost(host: string | null, origin: string | undefined): boolean {
  if (!origin) return localHost(host);
  try {
    const url = new URL(origin);
    return url.protocol === "https:" && url.host === host;
  } catch {
    return false;
  }
}

/** Reads at most `limit` bytes. A body without a stated length is not read at all: it could be endless. */
export async function readBody(request: Request, limit: number): Promise<string | 411 | 413> {
  const stated = request.headers.get("content-length");
  if (stated === null || !/^\d+$/.test(stated)) return 411;
  if (Number(stated) > limit) return 413;
  const parts: Uint8Array[] = [];
  let size = 0;
  for await (const part of (request.body ?? []) as unknown as AsyncIterable<Uint8Array>) {
    size += part.byteLength;
    if (size > limit) return 413;
    parts.push(part);
  }
  return Buffer.concat(parts).toString("utf8");
}

/** Only scripts with this request's number run, so markup that got into a page could not start one. Styles stay open: charts set them inline. */
export function contentPolicy(nonce: string, development: boolean): string {
  return ["default-src 'self'", `script-src 'self' 'nonce-${nonce}'${development ? " 'unsafe-eval'" : ""}`, "style-src 'self' 'unsafe-inline'", "img-src 'self' data:", "font-src 'self'",
    `connect-src 'self'${development ? " ws://127.0.0.1:3100" : ""}`, "object-src 'none'", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"].join("; ");
}

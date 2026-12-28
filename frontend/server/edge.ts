/**
 * The only way in when the console is used over HTTPS: ends TLS, checks what a request may look like, and passes it to the Next.js
 * server on this machine. Uses nothing but Node.js itself. Started by scripts/local_platform.py; see docs/CONSOLE_SECURITY.md.
 *
 *   node server/edge.ts --name console.internal --port 3443 --upstream http://127.0.0.1:3100 --identity server.pem
 *                       [--address 10.0.0.5 --private-network]
 *
 * It decides nothing about accounts. Nothing a client claims about its own address or protocol is passed on.
 */
import { readFileSync, statSync } from "node:fs";
import http, { type IncomingHttpHeaders, type IncomingMessage, type ServerResponse } from "node:http";
import https from "node:https";
import { isIP, type Socket } from "node:net";
import { parseArgs } from "node:util";

export const MAX_BODY = 32 * 1024;
export const LIMITS = {
  // Per minute and client address. An office or a VPN can be one address, and one page asks for about 40 files the first time and then
  // up to 40 times a minute, so files that never change have a limit of their own.
  requests: 1200, files: 12_000, logins: 10,
  connections: 256, perAddress: 64,   // open at the same time
  addresses: 10_000,                  // remembered at the same time
};
const UPSTREAM_MS = 20_000;
const LOGIN = "/api/console/v1/session/login";

/** Everything else stays here, in particular forwarded-for and similar headers and the internal ones of Next.js. */
export const PASSED = [
  "accept", "accept-encoding", "accept-language", "content-length", "content-type", "cookie", "host", "idempotency-key", "if-modified-since", "if-none-match",
  "next-router-prefetch", "next-router-segment-prefetch", "next-router-state-tree", "next-url", "origin", "range", "rsc", "user-agent", "x-csrf-token", "x-user-active",
];
const HOP = new Set(["connection", "keep-alive", "proxy-authenticate", "te", "trailer", "transfer-encoding", "upgrade"]);

export interface Refusal { status: number; code: string; message: string }
const refusal = (status: number, code: string, message: string): Refusal => ({ status, code, message });

/** Why this request is not passed on, or null. */
export function inspect(method: string | undefined, url: string | undefined, headers: IncomingHttpHeaders, host: string): Refusal | null {
  if (headers.host !== host) return refusal(421, "wrong_host", "This name is not served here");
  if (!url?.startsWith("/") || url.startsWith("//") || url.length > 4096 || /[\\\0\s]/.test(url)) return refusal(400, "bad_request", "Invalid address");
  if (!["GET", "HEAD", "POST"].includes(method ?? "")) return refusal(405, "not_supported", "This method is not supported");
  const length = headers["content-length"];
  if (headers["transfer-encoding"] !== undefined) return refusal(411, "length_required", "The request must state its length");
  if (method !== "POST") return length && length !== "0" ? refusal(400, "bad_request", "This method has no body") : null;
  if (length === undefined || !/^\d{1,9}$/.test(length)) return refusal(411, "length_required", "The request must state its length");
  if (Number(length) > MAX_BODY) return refusal(413, "too_large", "The request is too large");
  const site = headers["sec-fetch-site"];  // set by the browser itself; other clients leave it out
  return site !== undefined && site !== "same-origin" ? refusal(403, "foreign_origin", "The request does not come from the console") : null;
}

export function passed(headers: IncomingHttpHeaders): Record<string, string | string[]> {
  return Object.fromEntries(PASSED.flatMap((name) => headers[name] === undefined ? [] : [[name, headers[name] as string | string[]]]));
}

/** At most `limit` per minute and key. Bounded memory: with too many keys the oldest one is forgotten. */
export class Rate {
  readonly limit: number;
  private readonly seen = new Map<string, { from: number; count: number }>();
  private readonly reached: (key: string) => void;
  /** `reached` is called once per minute and key, when the limit begins to refuse. */
  constructor(limit: number, reached: (key: string) => void = () => {}) { this.limit = limit; this.reached = reached; }
  allows(key: string, now = Date.now()): boolean {
    const known = this.seen.get(key);
    if (known && now - known.from < 60_000) {
      if (++known.count === this.limit + 1) this.reached(key);
      return known.count <= this.limit;
    }
    this.seen.delete(key);
    if (this.seen.size >= LIMITS.addresses) this.seen.delete(this.seen.keys().next().value!);
    this.seen.set(key, { from: now, count: 1 });
    return true;
  }
}

/** One IPv6 customer usually has a whole /64, so it counts as one address. */
export function client(address: string | undefined): string {
  const plain = (address ?? "").replace(/^::ffff:(?=\d+\.)/, "");
  if (isIP(plain) !== 6) return plain;
  const [head = "", tail] = plain.split("::");
  const groups = head.split(":").filter(Boolean);
  if (tail !== undefined) while (groups.length < 8 - tail.split(":").filter(Boolean).length) groups.push("0");
  return groups.slice(0, 4).map((part) => part.toLowerCase().replace(/^0+(?=.)/, "")).join(":") + "::/64";
}

export function checkAddress(address: string, privateNetwork: boolean): void {
  const loopback = address === "::1" || /^127\.\d+\.\d+\.\d+$/.test(address);
  const internal = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(address) || /^f[cd][0-9a-f]{2}:/i.test(address);
  if (!isIP(address) || !(loopback || (privateNetwork && internal))) throw new Error("Only an address of this machine, or with --private-network a private one, is accepted. Never a public address and never all addresses.");
}

/** HSTS counts for a whole host name on every port. For localhost it would break every other local http page of this browser. */
export const strict = (name: string) => isIP(name.replace(/^\[|\]$/g, "")) === 0 && name !== "localhost" && !name.endsWith(".localhost");

export interface Options { name: string; port: number; address: string; upstream: string; identity: string; privateNetwork?: boolean; limits?: { requests: number; logins: number } }

export function createEdge(options: Options) {
  checkAddress(options.address, options.privateNetwork ?? false);
  const upstream = new URL(options.upstream);
  if (upstream.protocol !== "http:" || upstream.hostname !== "127.0.0.1" || upstream.pathname !== "/") throw new Error("The frontend must be a plain address of this machine");
  if (statSync(options.identity).mode & 0o077) throw new Error("The file with the private key must be readable by its owner only");
  const identity = readFileSync(options.identity);
  const host = options.port === 443 ? options.name : `${options.name}:${options.port}`;
  const note = (kind: string) => (address: string) => console.log(JSON.stringify({ time: new Date().toISOString(), event: "limit_reached", kind, client: address }));
  const requests = new Rate(options.limits?.requests ?? LIMITS.requests, note("requests")), files = new Rate(LIMITS.files, note("files")), logins = new Rate(options.limits?.logins ?? LIMITS.logins, note("logins"));
  const open = new Map<string, number>();
  const agent = new http.Agent({ keepAlive: true, maxSockets: 64 });
  const security: Record<string, string> = {
    "x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "x-frame-options": "DENY", "cross-origin-opener-policy": "same-origin",
    ...(strict(options.name) ? { "strict-transport-security": "max-age=31536000" } : {}),
  };

  function refuse(request: IncomingMessage, response: ServerResponse, why: Refusal, more: Record<string, string> = {}) {
    if (response.headersSent) return void response.destroy();
    const body = JSON.stringify({ code: why.code, message: why.message });
    response.writeHead(why.status, { ...security, "content-type": "application/json", "cache-control": "no-store", "content-length": Buffer.byteLength(body), connection: "close", ...more });
    response.end(request.method === "HEAD" ? undefined : body);
  }

  function handle(request: IncomingMessage, response: ServerResponse) {
    const from = client(request.socket.remoteAddress);
    const unchanging = request.method === "GET" && request.url!.startsWith("/_next/static/");
    if (!(unchanging ? files : requests).allows(from)) return refuse(request, response, refusal(429, "too_many_requests", "Too many requests. Try again in a minute."), { "retry-after": "60" });
    // Node.js keeps the first of two host names; another server behind it might take the second.
    const names = request.rawHeaders.filter((value, place) => place % 2 === 0 && value.toLowerCase() === "host").length;
    const why = names === 1 ? inspect(request.method, request.url, request.headers, host) : refusal(400, "bad_request", "Exactly one host name is needed");
    if (why) return refuse(request, response, why);
    // One address cannot use up the logins of everybody else. Any spelling Next.js might still route to the login counts.
    if (request.method === "POST" && decodeURIComponentSafe(request.url!).split("?")[0]!.replace(/\/+/g, "/").replace(/\/$/, "").toLowerCase() === LOGIN && !logins.allows(from)) {
      return refuse(request, response, refusal(429, "too_many_attempts", "Too many logins from your address. Try again in a minute."), { "retry-after": "60" });
    }
    const onward = http.request({ host: upstream.hostname, port: upstream.port, method: request.method, path: request.url, headers: passed(request.headers), agent, timeout: UPSTREAM_MS });
    onward.on("response", (answer) => {
      const headers = Object.fromEntries(Object.entries(answer.headers).filter(([name]) => !HOP.has(name)));
      response.writeHead(answer.statusCode ?? 502, { ...headers, ...security });
      answer.pipe(response);
      answer.on("error", () => response.destroy());
    });
    onward.on("timeout", () => onward.destroy(new Error("timeout")));
    onward.on("error", (error) => refuse(request, response, error.message === "timeout" ? refusal(504, "timeout", "The console did not answer in time") : refusal(502, "console_unavailable", "The console is not running")));
    response.on("close", () => { if (!response.writableFinished) onward.destroy(); });
    request.pipe(onward);
  }

  const server = https.createServer({
    key: identity, cert: identity, minVersion: "TLSv1.2", ciphers: "TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256:TLS_AES_128_GCM_SHA256:ECDHE+AESGCM:ECDHE+CHACHA20",
    honorCipherOrder: true, handshakeTimeout: 10_000, headersTimeout: 10_000, requestTimeout: 15_000, keepAliveTimeout: 5_000, maxHeaderSize: 16 * 1024, insecureHTTPParser: false,
  }, handle);
  server.maxConnections = LIMITS.connections;
  server.on("connection", (socket: Socket) => {
    const from = client(socket.remoteAddress), count = (open.get(from) ?? 0) + 1;
    open.set(from, count);
    socket.on("close", () => { const left = open.get(from)! - 1; if (left) open.set(from, left); else open.delete(from); });
    if (count > LIMITS.perAddress) socket.destroy();
  });
  server.on("checkContinue", (request, response) => refuse(request, response, refusal(417, "not_supported", "Send the request without waiting")));
  server.on("upgrade", (_request, socket) => socket.destroy());
  server.on("connect", (_request, socket) => socket.destroy());
  server.on("tlsClientError", (_error, socket) => socket.destroy());
  server.on("clientError", (_error, socket) => { if (socket.writable) socket.end("HTTP/1.1 400 Bad Request\r\nconnection: close\r\n\r\n"); else socket.destroy(); });
  return server;
}

function decodeURIComponentSafe(value: string): string {
  try { return decodeURIComponent(value); } catch { return value; }
}

if (import.meta.main) {
  const { values } = parseArgs({ options: { name: { type: "string" }, port: { type: "string", default: "3443" }, address: { type: "string", default: "127.0.0.1" }, upstream: { type: "string", default: "http://127.0.0.1:3100" }, identity: { type: "string" }, "private-network": { type: "boolean", default: false } } });
  if (!values.name || !values.identity) throw new Error("--name and --identity are needed");
  const server = createEdge({ name: values.name, port: Number(values.port), address: values.address, upstream: values.upstream, identity: values.identity, privateNetwork: values["private-network"] });
  server.listen(Number(values.port), values.address, () => console.log(JSON.stringify({ event: "edge_started", address: values.address, port: Number(values.port) })));
  const stop = () => { server.close(() => process.exit(0)); server.closeIdleConnections(); setTimeout(() => { server.closeAllConnections(); process.exit(0); }, 10_000).unref(); };
  process.on("SIGTERM", stop);
  process.on("SIGINT", stop);
}

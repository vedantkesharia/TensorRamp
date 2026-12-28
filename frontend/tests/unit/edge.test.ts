import assert from "node:assert/strict";
import { test } from "node:test";
import { contentPolicy, readBody, servedHost } from "../../lib/gateway.ts";
import { checkAddress, client, inspect, passed, Rate, strict } from "../../server/edge.ts";

const HOST = "console.internal:3443";
const code = (method: string, url: string, headers: Record<string, string>) => inspect(method, url, { host: HOST, ...headers }, HOST)?.code ?? null;

test("the edge passes ordinary requests and names what is wrong with others", () => {
  assert.equal(code("GET", "/console?view=jobs", {}), null);
  assert.equal(code("POST", "/api/console/v1/jobs", { "content-length": "10", "sec-fetch-site": "same-origin" }), null);
  for (const host of ["console.internal", "evil.example:3443", "127.0.0.1:3443", "console.internal:3443.evil.example", ""]) assert.equal(code("GET", "/", { host }), "wrong_host", host);
  for (const url of ["http://169.254.169.254/", "//evil.example/", "*", "/a b", "/a\\b", "/" + "a".repeat(5000)]) assert.equal(code("GET", url, {}), "bad_request", url.slice(0, 40));
  for (const method of ["PUT", "DELETE", "OPTIONS", "TRACE", "CONNECT", "PATCH"]) assert.equal(code(method, "/", {}), "not_supported");
  assert.deepEqual([code("POST", "/", {}), code("POST", "/", { "transfer-encoding": "chunked" }), code("GET", "/", { "transfer-encoding": "chunked" }), code("POST", "/", { "content-length": "-1" })], Array(4).fill("length_required"));
  assert.deepEqual([code("POST", "/", { "content-length": "32769" }), code("GET", "/", { "content-length": "5" }), code("POST", "/", { "content-length": "1", "sec-fetch-site": "cross-site" })], ["too_large", "bad_request", "foreign_origin"]);
});

test("no claim of a client about its address or protocol is passed on", () => {
  const sent = { host: HOST, cookie: "a=b", "x-forwarded-for": "127.0.0.1", "x-forwarded-host": "evil", "x-forwarded-proto": "http", forwarded: "for=127.0.0.1", "x-real-ip": "127.0.0.1", "x-middleware-subrequest": "proxy", "x-nonce": "guess", "content-security-policy": "none", connection: "x" };
  assert.deepEqual(Object.keys(passed(sent)).sort(), ["cookie", "host"]);
});

test("limits count per client and forget the oldest", () => {
  const rate = new Rate(2);
  assert.deepEqual([rate.allows("a", 0), rate.allows("a", 1), rate.allows("a", 2), rate.allows("b", 2), rate.allows("a", 60_001)], [true, true, false, true, true]);
  assert.deepEqual([client("::ffff:10.0.0.5"), client("2001:db8:0:7:1:2:3:4"), client("2001:db8:0:7::9"), client("::1")], ["10.0.0.5", "2001:db8:0:7::/64", "2001:db8:0:7::/64", "0:0:0:0::/64"]);
});

test("the edge listens on this machine or, if allowed, on a private address", () => {
  for (const address of ["127.0.0.1", "::1"]) checkAddress(address, false);
  for (const address of ["10.1.2.3", "192.168.1.9", "172.16.0.1", "fd00::1"]) { checkAddress(address, true); assert.throws(() => checkAddress(address, false)); }
  for (const address of ["0.0.0.0", "::", "8.8.8.8", "172.32.0.1", "169.254.169.254", "localhost", ""]) assert.throws(() => checkAddress(address, true), address);
  assert.deepEqual(["console.internal", "localhost", "a.localhost", "127.0.0.1", "[::1]"].map(strict), [true, false, false, false, false]);
});

test("with HTTPS the frontend serves one address only", () => {
  const origin = `https://${HOST}`;
  assert.deepEqual([servedHost(HOST, origin), servedHost("127.0.0.1:3100", origin), servedHost(null, origin), servedHost("127.0.0.1:3100", undefined), servedHost("evil.example", undefined), servedHost("a", "http://a"), servedHost("a", "nonsense")], [true, false, false, true, false, false, false]);
});

test("a body is read only up to its limit and never without a stated length", async () => {
  const request = (size: number, headers: Record<string, string>) => new Request("http://x/", { method: "POST", headers, body: "a".repeat(size) });
  assert.equal(await readBody(request(5, { "content-length": "5" }), 10), "aaaaa");
  assert.equal(await readBody(request(5, {}), 10), 411);
  assert.deepEqual([await readBody(request(50, { "content-length": "50" }), 10), await readBody(request(50, { "content-length": "5" }), 10)], [413, 413]);
});

test("a page allows only its own scripts", () => {
  const policy = contentPolicy("abc", false);
  assert.match(policy, /script-src 'self' 'nonce-abc';/);
  assert.ok(!/script-src[^;]*unsafe/.test(policy) && policy.includes("frame-ancestors 'none'") && policy.includes("base-uri 'none'"));
});

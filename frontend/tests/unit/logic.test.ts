import assert from "node:assert/strict";
import { test } from "node:test";
import { differences, losses, stage } from "../../lib/experiments.ts";
import { ago, bytes, decimal, duration, median, words } from "../../lib/format.ts";
import { changePath, localHost, loopback, returnPath, upstreamPath } from "../../lib/gateway.ts";
import { levels, relation, spread, type Cell } from "../../lib/inference.ts";
import { draftOf, limits, newTenant } from "../../lib/management.ts";
import { check, GIB, request, start, type Options } from "../../lib/submission.ts";
import { attemptLanes, ticks } from "../../lib/timeline.ts";

test("the gateway reaches only known console sections", () => {
  assert.equal(upstreamPath(["v1", "jobs"]), "/v1/jobs");
  assert.equal(upstreamPath(["v1", "inference", "benchmarks", "ac1895e4-98f2-5ea8-ad13-1f37e7ea8b4f", "cells"]), "/v1/inference/benchmarks/ac1895e4-98f2-5ea8-ad13-1f37e7ea8b4f/cells");
  for (const path of [["jobs"], ["v1"], ["v1", "admin"], ["v2", "jobs"], ["v1", "jobs", ".."], ["v1", "jobs", "../../jobs"], ["v1", "jobs", "a/b"], ["v1", "jobs", "%2e%2e"], ["v1", "jobs", ""], ["openapi.json"], ["v1", "jobs", "a?x=1"], ["v1", "__proto__"]]) assert.equal(upstreamPath(path), null, path.join("/"));
});

test("only loopback upstreams and local host names are accepted", () => {
  assert.equal(loopback("http://127.0.0.1:8010")?.port, "8010");
  for (const url of ["http://example.com", "https://127.0.0.1:8010", "http://user:pass@127.0.0.1:8010", "http://127.0.0.1:8010/jobs", "http://127.0.0.1.evil.example", "file:///etc/passwd", ""]) assert.equal(loopback(url), null, url);
  for (const host of ["127.0.0.1:3100", "localhost:3100", "[::1]:3100", "localhost"]) assert.ok(localHost(host));
  for (const host of [null, "", "evil.example", "localhost.evil.example", "127.0.0.1.evil.example:3100", "evil.example:3100"]) assert.ok(!localHost(host), String(host));
});

test("a missing value is never shown as zero", () => {
  assert.deepEqual([decimal(null), decimal(undefined), decimal(NaN), bytes(null), duration(null)], ["–", "–", "–", "–", "–"]);
  assert.deepEqual([decimal(0), bytes(0), duration(0)], ["0.00", "0 B", "0 s"]);
});

test("units and names", () => {
  assert.deepEqual([bytes(1024 ** 3 * 2.66), duration(0.0106), duration(0.419), duration(6.3), duration(125), duration(90000)], ["2.66 GiB", "11 ms", "419 ms", "6.3 s", "2 min 5 s", "1 d 1 h"]);
  assert.deepEqual([words("quota_ram_bytes"), words("fifo")], ["Quota RAM bytes", "FIFO"]);
  assert.equal(ago("2026-01-01T00:00:00Z", Date.parse("2026-01-03T01:00:00Z")), "2 d ago");
  assert.deepEqual([median([3, 1, 2]), median([4, 1]), median([])], [2, 2.5, null]);
});

const cell = (repeat: number, value: number | null, more: Partial<Cell> = {}): Cell => ({ name: `c${repeat}`, server: "lora", target: "base", concurrency: 16, repeat, state: "complete", offered: 1, succeeded: 1, failures: {}, metrics: { speed: value }, unavailable: {}, report_sha256: "", ...more });

test("a benchmark value needs every completed repeat", () => {
  assert.deepEqual(spread([cell(1, 10), cell(2, 30), cell(3, 20), cell(1, 99, { target: "adapter" })], "speed", { target: "base" }), { median: 20, low: 10, high: 30, repeats: 3 });
  assert.equal(spread([cell(1, 10), cell(2, null)], "speed", {}), null);
  assert.equal(spread([], "speed", {}), null);
  assert.deepEqual(levels([cell(1, 1), cell(1, 1, { concurrency: 4 })]), [4, 16]);
  assert.deepEqual([relation(0.384), relation(1.036), relation(0.99), relation(null)], ["0.38×", "+3.6%", "−1.0%", "–"]);
});

test("a resumed run contributes only the steps it executed", () => {
  const run = (key: string, starting_step: number, steps: number[]) => ({ key, run: { starting_step, history: steps.map((step) => ({ step, loss: step / 10 })) } as never });
  assert.deepEqual(losses([run("a", 0, [1, 2, 3]), run("b", 2, [1, 2, 3])]), [{ step: 1, a: 0.1 }, { step: 2, a: 0.2 }, { step: 3, a: 0.3, b: 0.3 }]);
  assert.equal(stage({ stage: null, starting_step: 47, status: "completed" }), "resumed");
  assert.equal(stage({ stage: null, starting_step: 0, status: "interrupted" }), "interrupted");
});

test("configuration differences name the exact setting", () => {
  assert.deepEqual(differences({ m: "lora", c: { a: 1, b: [1] } }, { m: "qlora", c: { a: 1, b: [2] }, x: 1 }), [{ path: "c.b", a: "[1]", b: "[2]" }, { path: "m", a: "lora", b: "qlora" }, { path: "x", a: "–", b: "1" }]);
});

test("attempts without a recorded start are counted, not guessed", () => {
  const attempt = (id: string, claimed_at: string | null, ended_at: string | null) => ({ id, claimed_at, ended_at, ready_at: null, fencing_token: 1, state: "succeeded", restore_step: 0 }) as never;
  const found = attemptLanes([attempt("a", "2026-01-01T00:00:10Z", "2026-01-01T00:00:15Z"), attempt("b", null, "2026-01-01T00:00:20Z")], []);
  assert.equal(found.lanes.length, 1);
  assert.deepEqual([found.missing, found.length, found.lanes[0]!.restored], [1, 5, null]);
  assert.deepEqual(attemptLanes([attempt("b", null, null)], []).lanes, []);
  assert.deepEqual(ticks(10), [0, 2, 4, 6, 8, 10]);
});

const uuid = "ac1895e4-98f2-5ea8-ad13-1f37e7ea8b4f";
test("changes pass only on their exact paths", () => {
  for (const path of ["session/login", "session/logout", "session/password", "jobs", "jobs/preview", `jobs/${uuid}/cancel`, `jobs/${uuid}/retry`, "accounts", `accounts/${uuid}`, `accounts/${uuid}/reset-password`, "tenants", `tenants/${uuid}`, `targets/${uuid}`, `scheduler/pools/${uuid}`, `agents/${uuid}/revoke`]) assert.equal(changePath(["v1", ...path.split("/")]), `/v1/${path}`);
  for (const path of ["session", "workers", `jobs/${uuid}`, `jobs/${uuid}/delete`, "jobs/x/cancel", `jobs/${uuid}/cancel/x`, "audit", "submission", "targets", "management", "readiness", "scheduler", "scheduler/pools", `agents/${uuid}`, `tenants/${uuid}/delete`]) assert.equal(changePath(["v1", ...path.split("/")]), null, path);
});

test("the login returns only to pages of this console", () => {
  for (const path of ["/console", "/console/jobs", `/console/jobs/${uuid}`, "/console/jobs?status=queued&q=a%20b"]) assert.equal(returnPath(path), path);
  for (const path of [null, "", "https://evil.example", "//evil.example", "/\\evil.example", "/consolex", "/console@evil", "javascript:alert(1)", "/api/console/v1/jobs", "/console/../login"]) assert.equal(returnPath(path), "/console", String(path));
});

const options = {
  tenants: [{ id: uuid, max_cpu_millicores: 1500, max_ram_bytes: 4 * GIB }], targets: [{ id: "t", name: "x", workloads: ["cpu-mlp"], cpu_millicores: 4000, ram_bytes: 2 * GIB }],
  workloads: [{ id: "cpu-mlp", settings: { steps: { kind: "integer", default: 120, minimum: 1, maximum: 2000, choices: null }, batch_size: { kind: "integer", default: 32, minimum: null, maximum: null, choices: [16, 32] }, rate: { kind: "number", default: 0.02, minimum: 0.001, maximum: 1, choices: null } } }],
  minimum_cpu_millicores: 250, minimum_ram_bytes: GIB,
} as unknown as Options;

test("the form accepts its own defaults and turns text into exact numbers", () => {
  const draft = { ...start(options), cores: "1.25", memory: "1.5" };
  assert.deepEqual(check(options, draft), {});
  const sent = request(draft);
  assert.deepEqual([sent.cpu_millicores, sent.ram_bytes, sent.settings?.steps, sent.checkpoint_every], [1250, 1.5 * GIB, 120, 40]);
});

test("the form names every field outside its limits", () => {
  const draft = start(options), wrong = (values: object) => Object.keys(check(options, { ...draft, ...values }));
  assert.deepEqual(wrong({ cores: "1.6" }), ["cores"], "the tenant allows less than the target has");
  assert.deepEqual(wrong({ memory: "3" }), ["memory"], "the target has less than the tenant allows");
  for (const value of ["", "0", "1.5", "1e2", "0x10", "-3", "2001", "abc"]) assert.ok(wrong({ settings: { ...draft.settings, steps: value } }).includes("steps"), value);
  assert.deepEqual(wrong({ settings: { ...draft.settings, batch_size: "17", rate: "2" } }), ["batch_size", "rate"]);
  assert.deepEqual(wrong({ every: "121", attempts: "6", priority: "101", seed: "4294967296" }), ["seed", "every", "priority", "attempts"]);
  assert.deepEqual(wrong({ target: "other", tenant: "other" }).slice(0, 2), ["tenant", "target"]);
});

test("a tenant form gives exact limits, and names every wrong field", () => {
  const found = limits({ ...newTenant, name: " Research ", cores: "1.5", memory: "0.5", budget: "12.34" });
  assert.deepEqual(found, { errors: {}, limits: { max_jobs: 2, max_cpu_millicores: 1500, max_ram_bytes: GIB / 2, max_gpus: 0, max_vram_bytes: 0, budget_microusd: 12_340_000, weight: 1 } });
  assert.deepEqual(Object.keys(limits({ name: " ", jobs: "0", cores: "-1", memory: "1e3", gpus: "1.5", vram: "", budget: "x", weight: "101" }).errors).sort(), ["budget", "cores", "gpus", "jobs", "memory", "name", "vram", "weight"]);
  const tenant = { name: null, max_jobs: 3, max_cpu_millicores: 2500, max_ram_bytes: 3 * GIB, max_gpus: 1, max_vram_bytes: 0, budget_microusd: 1, weight: 2 } as unknown as Parameters<typeof draftOf>[0];
  const { max_jobs, max_cpu_millicores, max_ram_bytes, budget_microusd } = limits({ ...draftOf(tenant), name: "x" }).limits;
  assert.deepEqual([max_jobs, max_cpu_millicores, max_ram_bytes, budget_microusd], [3, 2500, 3 * GIB, 1], "reading and saving changes nothing");
});

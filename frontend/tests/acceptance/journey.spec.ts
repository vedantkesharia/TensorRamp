import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import path from "node:path";
import { fill, status, submit } from "../support/jobs";

/** The first day with the platform, in order: nothing is prepared, and every service, container, checkpoint and MLflow run is real. */
const run = JSON.parse(process.env.ACCEPTANCE!) as { web: string; mlflow: string; prometheus: string; report: string; administrator: { username: string; password: string } };
const root = path.resolve("..");
const facts: Record<string, unknown> = {};
const jobs: Record<string, string> = {};
let admin: Page, operator: Page;
const person = { username: "first-operator", password: "" };

const command = (text: string) => execFileSync("sh", ["-c", text], { cwd: root, encoding: "utf8", timeout: 110_000 });
const platform = (text: string) => command(`sh scripts/tensorramp.sh --environment acceptance ${text}`);
const sql = (text: string) => execFileSync("docker", ["exec", "-i", "tensorramp-postgres", "psql", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "tensorramp", "-d", "tensorramp_acceptance"], { input: text, encoding: "utf8" }).trim();
const readiness = (page: Page) => page.locator("main section").filter({ has: page.getByRole("heading", { name: /Ready to run jobs|before jobs can run/ }) });
const waiting = (page: Page, title: string) => expect(page.getByRole("heading", { name: `Waiting: ${title}` })).toBeVisible({ timeout: 40_000 });
const progress = (page: Page) => page.getByRole("progressbar", { name: "Saved progress" });
const moved = (page: Page) => expect(progress(page)).toHaveAttribute("aria-valuenow", /^[1-9]/, { timeout: 60_000 });
const counts = () => sql(`SELECT json_build_object('jobs', (SELECT count(*) FROM training_jobs), 'checkpoints', (SELECT md5(string_agg(metadata_sha256, ',' ORDER BY id)) FROM managed_checkpoints),
  'results', (SELECT count(*) FROM managed_results), 'delivered', (SELECT count(*) FROM tracking_outbox WHERE state = 'delivered'), 'accounts', (SELECT count(*) FROM console_accounts), 'tenants', (SELECT count(*) FROM tenant_quotas))`);

/** The same request a page sends, for what no button does: sending it twice. */
const post = (page: Page, route: string, body: unknown, key?: string) => page.evaluate(async ([route, body, key]) => {
  const { csrf_token } = await (await fetch("/api/console/v1/session")).json();
  const answer = await fetch(`/api/console/v1/${route}`, { method: "POST", body: JSON.stringify(body), headers: { "content-type": "application/json", "x-csrf-token": csrf_token, ...(key ? { "idempotency-key": key as string } : {}) } });
  return { status: answer.status, body: await answer.json() };
}, [route, body, key] as const);

/** From inside the page, so that the address of the console works as it does for a person. */
const read = (page: Page, route: string) => page.evaluate(async (route) => {
  const answer = await fetch(`/api/console/v1/${route}`);
  return { status: answer.status, body: await answer.json() };
}, route);

async function signIn(page: Page, username: string, password: string) {
  await page.goto(run.web + "/login");
  await page.getByLabel("Name").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

async function quota(values: Record<string, string>, tenant?: string) {
  await admin.goto(run.web + "/console/management");
  await admin.getByRole("button", { name: tenant ? `Change ${tenant}` : "New tenant" }).click();
  for (const [label, value] of Object.entries(values)) await admin.getByLabel(label, { exact: true }).fill(value);
  await admin.getByRole("button", { name: tenant ? "Save" : "Create tenant" }).click();
  await expect(admin.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
}

test.describe.configure({ mode: "serial" });
test.beforeAll(async ({ browser }) => { admin = await (await browser.newContext()).newPage(); operator = await (await browser.newContext()).newPage(); });
test.afterAll(() => writeFileSync(run.report, JSON.stringify({ facts, jobs }, null, 1)));

test("a new administrator sees what is missing", async () => {
  await signIn(admin, run.administrator.username, run.administrator.password);
  const list = readiness(admin);
  await expect(list.getByRole("heading")).toHaveText("4 steps are missing before jobs can run");
  for (const title of ["A tenant with a quota", "A worker on this machine", "An approved execution target", "A scheduler that asks for work"]) await expect(list.getByRole("listitem").filter({ hasText: title })).toContainText("Not done");
  await expect(list).not.toContainText("Needs attention", { timeout: 60_000 });  // MLflow, Prometheus and the exporter answer
});

test("the tenant gets a name and a quota", async () => {
  await quota({ Name: "Applied research", "Jobs at the same time": "1", "CPU cores": "1.5", "Memory in GiB": "2" });
  await expect(admin.getByRole("region", { name: "Tenants" })).toContainText("Applied research");
  await expect(admin.getByRole("region", { name: "Quota, reservations and capacity" }).getByRole("row", { name: /^CPU cores/ })).toContainText("1.5");
});

test("the shown command starts a worker, and an administrator approves it", async () => {
  await admin.goto(run.web + "/console");
  const shown = await readiness(admin).getByRole("listitem").filter({ hasText: "A worker on this machine" }).getByLabel("Command").innerText();
  expect(shown).toBe('sh scripts/tensorramp.sh --environment acceptance worker --name "Local CPU" --cpu 2 --memory-gib 2');
  command(`${shown} --option=--checkpoint-pause-seconds --option 1.5`);  // the pause leaves time to look and to interrupt
  await admin.goto(run.web + "/console/management?view=targets");
  await expect(admin.locator("main")).toContainText("Waits for approval");
  await admin.getByRole("button", { name: "Approve Local CPU" }).click();
  await admin.getByRole("dialog").getByRole("button", { name: "Approve target" }).click();
  await expect(admin.getByRole("button", { name: "Withdraw Local CPU" })).toBeVisible();
  await admin.goto(run.web + "/console");
  await expect(readiness(admin).getByRole("heading")).toHaveText("Ready to run jobs", { timeout: 30_000 });
});

test("an operator gets an account and has to choose a password", async () => {
  await admin.goto(run.web + "/console/administration");
  await admin.getByRole("button", { name: "New account" }).click();
  await admin.getByLabel("Name").fill(person.username);
  await admin.getByLabel("Role").selectOption("operator");
  await admin.getByLabel("Applied research").check();
  await admin.getByRole("button", { name: "Create account" }).click();
  const temporary = await admin.getByRole("status").locator("code").innerText();
  await signIn(operator, person.username, temporary);
  await expect(operator).toHaveURL(/\/console\/account$/);
  person.password = `chosen-${crypto.randomUUID()}`;
  await operator.getByLabel("Current password", { exact: true }).fill(temporary);
  await operator.getByLabel("New password", { exact: true }).fill(person.password);
  await operator.getByLabel("Repeat the new password").fill(person.password);
  await operator.getByRole("button", { name: "Change password" }).click();
  await expect(operator.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  await operator.goto(run.web + "/console/jobs");
  await expect(operator.getByRole("heading", { name: "Training jobs" })).toBeVisible();
  expect((await post(operator, "tenants", { name: "x", limits: { max_jobs: 1, max_cpu_millicores: 1, max_ram_bytes: 1 } })).status).toBe(403);
});

test("a LoRA job trains, saves checkpoints and arrives in MLflow", async () => {
  await fill(operator, run.web, "LoRA on a generated model", { "Optimizer steps": "6", "Save a checkpoint every": "2" });
  jobs.lora = await submit(operator);
  await status(operator, "Running");
  await expect(progress(operator)).toHaveAttribute("aria-valuenow", /^[24]$/, { timeout: 60_000 });
  await status(operator, "Succeeded");
  await expect(operator.getByRole("figure", { name: "Training loss by step" })).toBeVisible();
  await expect(operator.getByRole("region", { name: "Checkpoints" }).locator("tbody tr")).toHaveCount(3);
  await expect(operator.getByText("adapter_model.safetensors")).toBeVisible();
  await expect(operator.getByText(/In MLflow since/)).toBeVisible({ timeout: 60_000 });
  const remote = sql(`SELECT remote_run_id FROM tracking_outbox WHERE job_id = '${jobs.lora}'`);
  const found = await (await operator.request.get(`${run.mlflow}/api/2.0/mlflow/runs/get?run_id=${remote}`)).json();
  expect(found.run.info.run_id).toBe(remote);
  expect(JSON.stringify(found), "the run in MLflow names this job").toContain(jobs.lora);
  facts.mlflow_metrics = (found.run.data.metrics ?? []).length;
});

test("the same request twice makes one job", async () => {
  const [tenant, target] = [sql("SELECT id FROM tenant_quotas"), sql("SELECT group_id FROM submission_targets")];
  const body = { workload: "cpu-mlp", tenant_id: tenant, target_id: target, settings: { steps: 20, batch_size: 32 }, seed: 1, checkpoint_every: 10, cpu_millicores: 1000, ram_bytes: 1024 ** 3, priority: 0, max_attempts: 3 };
  const options = (await read(operator, "submission")).body.workloads.find((item: { id: string }) => item.id === "cpu-mlp").settings as Record<string, { default: number }>;
  body.settings = { ...Object.fromEntries(Object.entries(options).map(([name, item]) => [name, item.default])), steps: 20 } as typeof body.settings;
  const key = crypto.randomUUID();
  const answers = await Promise.all([1, 2, 3].map(() => post(operator, "jobs", body, key)));
  expect(answers.map((answer) => answer.status).filter((code) => code >= 300), JSON.stringify(answers)).toEqual([]);
  expect(new Set(answers.map((answer) => answer.body.job_id)).size).toBe(1);
  jobs.duplicate = answers[0]!.body.job_id;
  expect((await post(operator, "jobs", { ...body, seed: 2 }, key)).status, "the same key for something else").toBe(409);
  expect(sql(`SELECT count(*) FROM training_jobs`)).toBe("2");
  await operator.goto(`${run.web}/console/jobs/${jobs.duplicate}`);
  await status(operator, "Succeeded");
});

test("a quota holds a job back until an administrator raises it", async () => {
  await operator.goto(run.web + "/console/jobs/new");
  await operator.getByRole("button", { name: "Continue", exact: true }).click();
  await operator.getByRole("button", { name: "Continue", exact: true }).click();
  await operator.getByLabel("CPU cores", { exact: true }).fill("2");
  await operator.getByRole("button", { name: "Review", exact: true }).click();
  await expect(operator.getByText("Between 0.25 and 1.5")).toBeVisible();
  await fill(operator, run.web, "Small classifier", { "Training steps": "2000", "Save a checkpoint every": "20" });
  jobs.cancelled = await submit(operator);
  await moved(operator);
  await fill(operator, run.web, "Small classifier", { "Training steps": "120", "Save a checkpoint every": "10" });
  jobs.interrupted = await submit(operator);
  await waiting(operator, "The tenant runs as many jobs as it may");
  await expect(operator.getByRole("region", { name: "Request, quota and capacity" }).getByRole("row", { name: /^Jobs at once/ })).toContainText("1 of 1");
  await quota({ "Jobs at the same time": "2" }, "Applied research");
  await waiting(operator, "The tenant's processor quota is used up");
  await quota({ "CPU cores": "2" }, "Applied research");
  await status(operator, "Running");
});

test("a killed container is replaced and the job continues from its checkpoint", async () => {
  await moved(operator);
  const container = sql(`SELECT container_id FROM resource_reservations WHERE job_id = '${jobs.interrupted}' AND state = 'claimed'`);
  expect(container).toMatch(/^[0-9a-f]{64}$/);
  execFileSync("docker", ["container", "kill", "--signal", "KILL", container]);
  await status(operator, "Succeeded", 110_000);
  await expect(operator.getByLabel("Attempts over time", { exact: true })).toContainText(/continues from step [1-9]/);
  facts.interrupted_attempts = Number(sql(`SELECT count(*) FROM execution_attempts WHERE job_id = '${jobs.interrupted}'`));
});

test("a running job is cancelled and gives its capacity back", async () => {
  await operator.goto(`${run.web}/console/jobs/${jobs.cancelled}`);
  await operator.getByRole("button", { name: "Cancel job" }).click();
  await operator.getByRole("dialog").getByRole("button", { name: "Cancel job" }).click();
  await status(operator, "Cancelled");
  await expect.poll(() => sql(`SELECT count(*) FROM resource_reservations WHERE job_id = '${jobs.cancelled}' AND state <> 'released'`), { timeout: 30_000 }).toBe("0");
});

test("without a worker the job waits and says so", async () => {
  platform("stop --keep-database");
  const before = counts();
  platform("start --without-worker");
  expect(counts(), "stopping and starting changes nothing").toBe(before);
  await admin.goto(run.web + "/console");
  await expect(admin.getByRole("heading", { name: "Overview" }), "the session outlives a restart").toBeVisible();
  await expect(readiness(admin).getByRole("heading")).toContainText("missing", { timeout: 30_000 });
  await fill(operator, run.web, "Small classifier", { "Training steps": "200", "Save a checkpoint every": "10" });
  jobs.restarted = await submit(operator);
  await waiting(operator, "No scheduler asks for work on its target");
  platform("start");
  await status(operator, "Running");
  await moved(operator);
});

test("a stop of the whole platform interrupts a job, and the next start continues it", async () => {
  const saved = Number(await progress(operator).getAttribute("aria-valuenow"));
  expect(platform("stop --keep-database")).toContain("will continue from their last checkpoint");
  expect(platform("start")).toContain("worker        started");
  await operator.goto(`${run.web}/console/jobs/${jobs.restarted}`);
  await status(operator, "Succeeded", 110_000);
  const from = Number(/continues from step (\d+)/.exec(await operator.getByLabel("Attempts over time", { exact: true }).innerText())?.[1]);
  expect(from).toBeGreaterThanOrEqual(saved);
  facts.restart = { saved_before_stop: saved, continued_from: from };
  await operator.goto(`${run.web}/console/jobs/${jobs.lora}`);
  await expect(operator.getByText("adapter_model.safetensors")).toBeVisible();
  await expect(operator.getByText(/In MLflow since/)).toBeVisible();
});

test("a revoked person loses access at once", async () => {
  await admin.goto(run.web + "/console/administration");
  await admin.getByRole("button", { name: `Change ${person.username}` }).click();
  await admin.getByLabel("Applied research").uncheck();
  await admin.getByRole("button", { name: "Save" }).click();
  await expect(admin.getByRole("button", { name: "Save" })).toHaveCount(0);
  expect((await read(operator, `jobs/${jobs.lora}`)).status).toBe(404);
  await admin.getByRole("button", { name: `Disable ${person.username}` }).click();
  await admin.getByRole("dialog").getByRole("button", { name: "Disable account" }).click();
  await expect(admin.getByRole("button", { name: `Enable ${person.username}` })).toBeVisible();
  await operator.goto(run.web + "/console/jobs");
  await expect(operator).toHaveURL(/\/login/);
  await signIn(operator, person.username, person.password);
  await expect(operator.getByRole("alert").filter({ hasText: /./ }).first()).toBeVisible();
});

test("Prometheus counted what happened, without names", async () => {
  const value = async (query: string) => { const found = await (await admin.request.get(`${run.prometheus}/api/v1/query?query=${encodeURIComponent(query)}`)).json(); return Number(found.data.result[0]?.value[1] ?? NaN); };
  const expected: [string, number][] = [['tensorramp_jobs{state="succeeded"}', 4], ['tensorramp_jobs{state="cancelled"}', 1], ['tensorramp_console_actions_total{action="job_submitted"}', 5], ['tensorramp_console_actions_total{action="job_cancelled"}', 1],
    ['tensorramp_console_refusals_total{kind="authentication"}', 1], ['tensorramp_execution_targets{state="approved"}', 1], ['sum(tensorramp_outbox_events{state="delivered"})', 4], ['up{job="console"}', 1], ['tensorramp_console_service_up{service="mlflow"}', 1]];
  for (const [query, wanted] of expected) await expect.poll(() => value(query), { message: query, timeout: 40_000 }).toBe(wanted);
  facts.metrics = Object.fromEntries(await Promise.all(expected.map(async ([query]) => [query, await value(query)])));
  facts.expired_attempts = await value('tensorramp_attempts_finished_total{outcome="expired"}');
  await admin.goto(run.web + "/console/administration?view=audit");
  const trail = admin.getByRole("region", { name: "Audit trail" });
  for (const text of ["Tenant changed", "Target approved", "Job submitted", "Job cancelled"]) await expect(trail).toContainText(text);
});

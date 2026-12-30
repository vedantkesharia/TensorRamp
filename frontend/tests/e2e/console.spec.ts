import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fixtures } from "../../playwright.config";

const axe = readFileSync(createRequire(import.meta.url).resolve("axe-core/axe.min.js"), "utf8");
const pages = ["/", "/console", "/console/jobs", "/console/workers", "/console/scheduler", "/console/recovery", "/console/experiments", "/console/inference", "/console/observability", "/console/system", "/console/jobs/new", "/console/account", "/console/management", "/console/management?view=targets", "/console/management?view=agents", "/console/administration", "/console/administration?view=audit"];
const dense = ["/console", "/console/jobs?origin=managed&status=succeeded", "/console/workers", "/console/workers?view=reservations", "/console/workers?view=tenants", "/console/scheduler", "/console/scheduler?view=pools", "/console/scheduler?view=preemptions", "/console/scheduler?view=dispatches", "/console/recovery?view=managed", "/console/recovery?view=checkpoints", "/console/observability", "/console/jobs/new", "/console/management", "/console/management?view=targets", "/console/management?view=agents", "/console/administration", "/console/administration?view=audit"];

async function healthy(page: Page, url: string) {
  const errors: string[] = [];
  page.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(url);
  await expect(page.locator("h1")).toBeVisible();
  await expect(page.getByRole("status", { name: "Loading" })).toHaveCount(0);
  await expect(page.getByText("Loading", { exact: true })).toHaveCount(0);
  await expect(page.locator("[role=alert]:not(#__next-route-announcer__)").filter({ hasText: /./ })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await page.evaluate(axe);  // not as a script tag: the content policy of the pages refuses scripts that are not theirs
  const found = await page.evaluate(async () => (await (window as never as { axe: { run: (options: object) => Promise<{ violations: { id: string; nodes: { target: string[]; failureSummary: string }[] }[] }> } }).axe.run({ resultTypes: ["violations"] })).violations.map((item) => `${item.id}: ${item.nodes.length}x ${item.nodes[0]!.target} ${item.nodes[0]!.failureSummary.slice(0, 200)}`));
  expect(found).toEqual([]);
  expect(errors).toEqual([]);
}

for (const [mode, width, colorScheme] of [["desktop light", 1440, "light"], ["phone dark", 390, "dark"]] as const) {
  test.describe(mode, () => {
    test.use({ viewport: { width, height: 860 }, colorScheme });
    for (const path of pages) test(`development ${path}`, ({ page }) => healthy(page, path));
    for (const path of dense) test(`test data ${path}`, ({ page }) => healthy(page, fixtures + path));
  });
}

test("two filters changed at the same moment both count", async ({ page }) => {
  await page.goto(`${fixtures}/console/jobs`);
  await expect(page.locator("tbody tr")).toHaveCount(25);
  await page.evaluate(() => {
    for (const [label, value] of [["Origin", "managed"], ["Status", "cancelled"], ["Method", "full"]]) {
      const id = [...document.querySelectorAll("label")].find((item) => item.textContent === label)!.htmlFor;
      const select = document.getElementById(id) as HTMLSelectElement;
      select.value = value!;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
  await expect(page).toHaveURL(/origin=managed&status=cancelled&method=full/);
  await expect(page.getByLabel("Status")).toHaveValue("cancelled");
});

test("the job list filters, pages and opens a job", async ({ page }) => {
  await page.goto(`${fixtures}/console/jobs`);
  await page.getByLabel("Origin").selectOption("managed");
  await page.getByLabel("Status").selectOption("succeeded");
  await expect(page).toHaveURL(/origin=managed&status=succeeded|status=succeeded&origin=managed/);
  const row = page.locator("tbody tr");
  await expect(row).toHaveCount(25);
  for (const text of await row.locator("td:nth-child(2)").allTextContents()) expect(text).toBe("Succeeded");
  const first = await row.first().locator("th").textContent();
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText(/^26–50 of /)).toBeVisible();
  expect(await row.first().locator("th").textContent()).not.toBe(first);
  await page.getByRole("button", { name: "Previous page" }).click();
  await expect(row.first().locator("th")).toHaveText(first!);
  await page.reload();
  await expect(page.getByLabel("Origin")).toHaveValue("managed");
  await row.first().getByRole("link").click();
  await expect(page.getByRole("heading", { name: "Attempts" })).toBeVisible();
});

test("search finds a model and explains an empty result", async ({ page }) => {
  await page.goto("/console/jobs");
  const search = page.getByRole("searchbox");
  await search.fill("synthetic-mlp");
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await search.fill("no such model");
  await expect(page.getByText("No job matches these filters")).toBeVisible();
  await page.getByRole("button", { name: "Clear filters" }).first().click();
  await expect(page.locator("tbody tr")).toHaveCount(5);
});

test("an imported job is never shown as managed", async ({ page }) => {
  await page.goto("/console/jobs/bfd52493-3471-457a-9d90-992996832747");
  await expect(page.getByText("Imported result", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Recorded runs" })).toBeVisible();
  for (const name of ["Attempts", "Reservations", "Execution"]) await expect(page.getByRole("heading", { name, exact: true })).toHaveCount(0);
  await page.goto("/console");
  await expect(page.getByText("No managed workload in this environment.")).toBeVisible();
});

test("a recovered job shows its attempts and checkpoints", async ({ page, request }) => {
  const { items } = await (await request.get(`${fixtures}/api/console/v1/recoveries?physical_only=true&limit=1`)).json();
  await page.goto(`${fixtures}/console/jobs/${items[0].job.id}`);
  await expect(page.getByLabel("Attempts over time", { exact: true })).toContainText("Attempt 2");
  await expect(page.getByLabel("Attempts over time", { exact: true })).toContainText(/continues from step \d+/);
});

test("a missing job is explained", async ({ page }) => {
  await page.goto("/console/jobs/00000000-0000-4000-8000-000000000000");
  await expect(page.getByText("Job not found")).toBeVisible();
});

test("training comparison follows the registry", async ({ page, request }) => {
  await page.goto("/console/experiments");
  const pair = (await (await request.get("/api/console/v1/experiment-pairs")).json())[0];
  const speed = async (id: string) => Math.round((await (await request.get(`/api/console/v1/experiments/${id}`)).json()).runs.find((run: { stage: string }) => run.stage === "uninterrupted").input_tokens_per_second).toLocaleString("en-US");
  const row = page.getByRole("row", { name: /^Training speed/ });
  await expect(row).toContainText(await speed(pair.lora_job_id));
  await expect(row).toContainText(await speed(pair.qlora_job_id));
  await page.getByRole("button", { name: "QLoRA recovery" }).click();
  await expect(page.getByText("Resumed from checkpoint")).toBeVisible();
  await page.getByRole("button", { name: "Unseen" }).click();
  await expect(page.getByText(/^LoRA raised field accuracy/)).toBeVisible();
  await page.getByLabel("Compare with").selectOption({ index: 4 });
  await expect(page.getByRole("note")).toContainText("not directly comparable");
  await page.getByLabel("Compare with").selectOption("");
  await expect(page.getByRole("heading", { name: "Configuration differences" })).toHaveCount(0);
});

test("inference analytics follow the registry", async ({ page, request }) => {
  const list = await (await request.get("/api/console/v1/inference/benchmarks")).json();
  const cells: { server: string; target: string; concurrency: number; offered: number; succeeded: number; metrics: Record<string, number> }[] = await (await request.get(`/api/console/v1/inference/benchmarks/${list[0].id}/cells`)).json();
  const main = cells.filter((cell) => cell.server === "lora");
  await page.goto("/console/inference");
  await expect(page.getByText(`${main.length} of ${main.length} cells`)).toBeVisible();
  await expect(page.getByText(`${main.reduce((sum, cell) => sum + cell.succeeded, 0).toLocaleString("en-US")} of ${main.reduce((sum, cell) => sum + cell.offered, 0).toLocaleString("en-US")} measured requests succeeded`)).toBeVisible();
  const middle = (target: string, concurrency: number) => Math.round(main.filter((cell) => cell.target === target && cell.concurrency === concurrency).map((cell) => cell.metrics.output_tokens_per_second!).sort((a, b) => a - b)[1]!).toLocaleString("en-US");
  const row = page.getByRole("region", { name: /^Comparison at concurrency/ }).getByRole("row", { name: /^Output tokens/ });
  await expect(row).toContainText(middle("base", 16));
  await expect(row).toContainText(middle("adapter", 16));
  await page.getByRole("button", { name: "4 at once" }).click();
  await expect(row).toContainText(middle("base", 4));
  await page.getByRole("button", { name: "Time to first token" }).click();
  await expect(page.getByText(/A p99 needs at least 200 requests/).first()).toBeVisible();
  await page.getByRole("button", { name: "LoRA support on and off" }).click();
  await expect(page).toHaveURL(/compare=overhead/);
  await expect(page.getByText("Base-only server").first()).toBeVisible();
  await expect(page.getByText("Neither serving mode established the maximum capacity of the GPU.")).toBeVisible();
});

test("a lost API is visible, keeps the last data and recovers", async ({ page }) => {
  await page.goto("/console");
  await expect(page.getByRole("button", { name: "Registry connected" })).toBeVisible();
  await page.route("**/api/console/**", (route) => route.fulfill({ status: 502, json: { code: "console_api_unavailable", message: "The console API is not running" } }));
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByText(/Refresh failed. Data from/)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Jobs by state" })).toBeVisible();
  await page.goto("/console/jobs");
  await expect(page.getByText("The console API is not running").first()).toBeVisible();
  await expect(page.getByText("sh scripts/tensorramp.sh start")).toBeVisible();
  await page.unroute("**/api/console/**");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.locator("tbody tr")).toHaveCount(5);
});

test("a loading page says so", async ({ page }) => {
  let release = () => {};
  const wait = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/v1/jobs**", async (route) => { await wait; await route.continue(); });
  await page.goto("/console/jobs");
  await expect(page.getByRole("status").filter({ hasText: "Loading" })).toBeVisible();
  release();
  await expect(page.locator("tbody tr")).toHaveCount(5);
});

test("a firing alert is readable on a phone", async ({ page }) => {
  const alert = { name: "TensorRampAlertDelivery", state: "firing", severity: "warning", summary: "Prometheus cannot deliver alerts to the local receiver. They are visible only in Prometheus and Grafana.", active_at: new Date().toISOString() };
  await page.route("**/v1/services", (route) => route.fulfill({ json: { checked_at: new Date().toISOString(), alerts_available: true, alert_rules: 26, alerts: [alert], services: [], dashboards: [] } }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/console/observability");
  const summary = page.getByRole("cell", { name: /cannot deliver alerts/ });
  await expect(summary).toBeVisible();
  expect((await summary.boundingBox())!.width).toBeGreaterThan(200);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});

test("unknown alerts are not shown as zero", async ({ page }) => {
  await page.route("**/v1/services", (route) => route.fulfill({ json: { checked_at: new Date().toISOString(), alerts_available: false, alert_rules: 0, alerts: [], dashboards: [], services: ["Prometheus", "Metrics exporter", "Grafana", "MLflow"].map((name) => ({ name, status: "down", detail: "Not reachable.", url: null })) } }));
  await page.goto("/console");
  await expect(page.getByRole("link", { name: /^Alerts/ })).toContainText("Unknown");
  await page.goto("/console/observability");
  await expect(page.getByText("Alert state is unknown")).toBeVisible();
  await expect(page.getByText(/scripts\/tensorramp.sh start/).first()).toBeVisible();
});

test("keyboard: skip link, phone navigation and theme", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/console");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.getByRole("button", { name: "Open navigation" }).press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open navigation" })).toBeFocused();
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Scheduler" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Scheduler" })).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.getByRole("button", { name: "Use dark theme" }).click();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("test data is labelled on every page", async ({ page }) => {
  for (const path of ["/console", "/console/workers", "/console/inference"]) {
    await page.goto(fixtures + path);
    await expect(page.getByRole("note").first()).toContainText("Test data.");
  }
});

test("the gateway passes only known requests", async ({ page, request }) => {
  for (const method of ["put", "patch", "delete"] as const) expect((await request[method]("/api/console/v1/jobs", { data: {} })).status()).toBe(405);
  for (const path of ["workers", "scheduler", "jobs/x/cancel"]) expect((await request.post(`/api/console/v1/${path}`, { data: {} })).status(), path).toBe(404);
  expect((await request.post("/api/console/v1/jobs", { data: {} })).status(), "no origin, no confirmation token").toBe(403);
  for (const path of ["/api/console/jobs", "/api/console/openapi.json", "/api/console/v1/admin", "/api/console/v1/jobs/%2e%2e%2f%2e%2e/x"]) expect((await request.get(path)).status(), path).toBe(404);
  expect((await request.get("/console", { headers: { host: "evil.example" } })).status()).toBe(421);
  const headers = (await request.get("/console")).headers();
  expect(headers["content-security-policy"]).toContain("connect-src 'self'");
  expect(headers["x-powered-by"]).toBeUndefined();
  const foreign: string[] = [];
  page.on("request", (item) => { if (!item.url().startsWith(process.env.CONSOLE_URL!) && !item.url().startsWith("data:")) foreign.push(item.url()); });
  for (const path of ["/", "/console/observability"]) { await page.goto(path); await page.waitForLoadState("networkidle").catch(() => {}); }
  expect(foreign).toEqual([]);
});

test("the landing page labels its results and leads to the console", async ({ page }) => {
  await page.goto("/");
  for (const label of ["Kubernetes, CPU only", "Real GPU, run by hand", "Simulated GPU", "AWS rehearsal, no GPU"]) await expect(page.getByText(label, { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Not shown yet")).toBeVisible();
  await page.getByRole("link", { name: "Open console" }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
});

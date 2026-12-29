import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { fixtures } from "../../playwright.config";
import { fill, status, submit } from "../support/jobs";
import { run, state } from "./setup";

/** Everything here is real: accounts, scheduler, leases, CPU containers, checkpoints and MLflow. The data is the generated test data. */
const url = (path: string) => fixtures + path;
const actions = (page: Page) => page.getByRole("button", { name: /^(Cancel job|Submit again)$/ });

/** The local test database, for faults a browser cannot cause: a killed container, a session that is too old. */
const sql = (text: string) => execFileSync("docker", ["exec", "-i", "tensorramp-postgres", "sh", "-c", 'psql -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d tensorramp_test'], { input: text, encoding: "utf8" }).trim();

test.describe("jobs", () => {
  test.use({ storageState: state("operator") });
  test.setTimeout(150_000);

  test("lifecycle: from the login page to a result in MLflow", async ({ browser }) => {
    const page = await (await browser.newContext({ storageState: undefined })).newPage();
    await page.goto(url("/console/jobs/new"));
    await expect(page).toHaveURL(/\/login\?next=%2Fconsole%2Fjobs%2Fnew$/);
    await page.getByLabel("Name").fill(run().accounts.operator.username);
    await page.getByLabel("Password").fill(run().accounts.operator.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: "What should run?" })).toBeVisible();
    await fill(page, fixtures, "LoRA on a generated model", { "Optimizer steps": "6", "Save a checkpoint every": "2" }, { Priority: "5" });
    await expect(page.locator("main")).toContainText(run().target);
    const job = await submit(page);
    await status(page, "Running");
    await expect(actions(page)).toHaveText("Cancel job");
    const progress = page.getByRole("progressbar", { name: "Saved progress" });
    await expect(progress).toHaveAttribute("aria-valuenow", /^[24]$/, { timeout: 60_000 });  // seen while it runs, without a reload
    await status(page, "Succeeded");
    await expect(progress).toHaveAttribute("aria-valuenow", "6");
    await expect(page.getByRole("figure", { name: "Training loss by step" })).toBeVisible();
    await expect(page.getByText(/In MLflow since/)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("region", { name: "Checkpoints" }).locator("tbody tr")).toHaveCount(3);
    await expect(page.getByRole("region", { name: "Reservations" }).locator("tbody")).toContainText("Released");
    await expect(page.getByText("adapter_model.safetensors")).toBeVisible();
    const found = await (await page.request.post(`${run().mlflow}/api/2.0/mlflow/runs/search`, { data: { experiment_ids: (await (await page.request.post(`${run().mlflow}/api/2.0/mlflow/experiments/search`, { data: { max_results: 100 } })).json()).experiments.map((item: { experiment_id: string }) => item.experiment_id) } })).text();
    expect(found, "the real MLflow server has a run of this job").toContain(job);
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login$/);
    await page.goBack();
    await expect(page).toHaveURL(/\/login/);
  });

  test("a killed worker is replaced and continues from its checkpoint", async ({ page }) => {
    await fill(page, fixtures, "Small classifier", { "Training steps": "40", "Save a checkpoint every": "10" });
    const job = await submit(page);
    await expect(page.getByRole("progressbar", { name: "Saved progress" })).toHaveAttribute("aria-valuenow", /^(10|20)$/, { timeout: 60_000 });
    const container = sql(`SELECT container_id FROM resource_reservations WHERE job_id = '${job}' AND state = 'claimed'`);
    expect(container).toMatch(/^[0-9a-f]{64}$/);
    execFileSync("docker", ["container", "kill", "--signal", "KILL", container]);
    await status(page, "Succeeded", 90_000);
    const lanes = page.getByLabel("Attempts over time", { exact: true });
    await expect(lanes).toContainText("Attempt 2");
    await expect(lanes).toContainText(/continues from step (10|20|30)/);
  });

  test("a running job is cancelled, frees its capacity after proof, and can be submitted again", async ({ page }) => {
    await fill(page, fixtures, "Small classifier", { "Training steps": "400", "Save a checkpoint every": "20" });
    const job = await submit(page);
    await expect(page.getByRole("progressbar", { name: "Saved progress" })).toHaveAttribute("aria-valuenow", /^[1-9]/, { timeout: 60_000 });
    await page.getByRole("button", { name: "Cancel job" }).click();
    const dialog = page.getByRole("dialog", { name: "Cancel this job?" });
    await dialog.getByRole("button", { name: "Keep it" }).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", { name: "Cancel job" }).click();
    await dialog.getByRole("button", { name: "Cancel job" }).click();
    await status(page, "Cancelled");
    await expect(page.getByRole("region", { name: "Reservations" }).locator("tbody")).toContainText("Released", { timeout: 45_000 });
    expect(sql(`SELECT r.runtime_state || ' ' || (SELECT count(*) FROM scheduling_events e WHERE e.job_id = r.job_id AND e.kind = 'container_removed') FROM resource_reservations r WHERE job_id = '${job}'`)).toBe("terminated 1");
    await expect(page.getByText(/Job cancelled by e2e-operator/)).toBeVisible();
    await page.getByRole("button", { name: "Submit again" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Submit again" }).click();
    await page.waitForURL((address) => /[0-9a-f-]{36}$/.test(address.pathname) && !address.pathname.endsWith(job));
    await expect(page.getByText(/^Repeats job/)).toBeVisible();
    await page.getByRole("button", { name: "Cancel job" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Cancel job" }).click();
    await status(page, "Cancelled");
  });

  test("a lost answer and a second click do not create a second job", async ({ page }) => {
    await fill(page, fixtures, "Small classifier", { "Training steps": "8", "Save a checkpoint every": "8" });
    let lost = 0;
    const answers: string[] = [];
    await page.route("**/api/console/v1/jobs", async (route) => {
      const answer = await route.fetch();
      answers.push(`${answer.status()} ${(await answer.json()).job_id}`);
      if (lost++ === 0) await route.abort(); else await route.fulfill({ response: answer });
    });
    await page.getByRole("button", { name: "Submit job", exact: true }).click();
    await expect(page.getByRole("alert").filter({ hasText: "does not answer" })).toBeVisible();
    const job = await submit(page);
    expect(answers).toEqual([`201 ${job}`, `200 ${job}`]);
  });

  test("the form explains what is wrong before anything is sent", async ({ page }) => {
    await page.goto(url("/console/jobs/new"));
    for (const name of ["GPU training", "LoRA on a pretrained model", "QLoRA"]) await expect(page.getByRole("term").filter({ hasText: name }).first()).toBeVisible();
    await expect(page.getByRole("radio")).toHaveCount(2);
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    const steps = page.getByLabel("Training steps");
    await steps.fill("99999");
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(steps).toBeFocused();
    await expect(steps).toHaveAccessibleDescription(/Between 1 and 2000/);
    await steps.fill("20");
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(page.getByLabel("Save a checkpoint every")).toHaveAccessibleDescription(/Between 1 and 20/);
    await page.getByLabel("Save a checkpoint every").fill("5");
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await page.getByLabel("CPU cores").fill("64");
    await page.getByRole("button", { name: "Review", exact: true }).click();
    await expect(page.getByLabel("CPU cores")).toHaveAccessibleDescription(/Between 0.25 and 2/);
    await page.getByLabel("CPU cores").fill("1");
    await page.getByRole("button", { name: "Review", exact: true }).click();
    await page.getByRole("button", { name: "Back", exact: true }).click();
    await expect(page.getByLabel("CPU cores")).toHaveValue("1");
  });
});

test("a viewer sees jobs and no way to change them", async ({ browser }) => {
  const page = await (await browser.newContext({ storageState: state("viewer") })).newPage();
  await page.goto(url("/console/jobs"));
  await expect(page.getByRole("heading", { level: 1, name: "Training jobs" })).toBeVisible();
  await expect(page.locator("tbody tr").first()).toBeVisible();
  await expect(page.getByRole("link", { name: "New job" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Accounts and audit" })).toHaveCount(0);
  await page.locator("tbody tr").first().getByRole("link").click();
  await expect(page.getByRole("heading", { name: "Configuration" })).toBeVisible();
  await expect(actions(page)).toHaveCount(0);
  await page.goto(url("/console/jobs/new"));
  await expect(page.getByText("Your role cannot submit jobs")).toBeVisible();
  await page.goto(url("/console/administration"));
  await expect(page.getByText("Only administrators can open this page")).toBeVisible();
  // Without the page, with the session and its valid confirmation token.
  const session = await (await page.request.get(url("/api/console/v1/session"))).json();
  const answer = await page.request.post(url("/api/console/v1/accounts"), { data: { username: "intruder", role: "administrator" }, headers: { origin: fixtures, "x-csrf-token": session.csrf_token } });
  expect([answer.status(), (await answer.json()).code]).toEqual([403, "not_allowed"]);
});

test("jobs of another tenant do not exist for a stranger", async ({ browser }) => {
  const known = sql(`SELECT s.job_id FROM supervised_jobs s JOIN job_submissions j ON j.job_id = s.job_id WHERE s.tenant_id <> '${run().tenant}' LIMIT 1`) || sql("SELECT job_id FROM supervised_jobs WHERE tenant_id IS NOT NULL LIMIT 1");
  const page = await (await browser.newContext({ storageState: state("stranger") })).newPage();
  await page.goto(url(`/console/jobs/${known}`));
  await expect(page.getByText("Job not found")).toBeVisible();
  await page.goto(url(`/console/jobs?q=${known}`));
  await expect(page.getByText("No job matches these filters")).toBeVisible();
});

test("an expired session leads to the login and back to the same page", async ({ browser }) => {
  const context = await browser.newContext({ storageState: undefined }), page = await context.newPage(), { username, password } = run().accounts.leaver;
  const signIn = async () => { await page.getByLabel("Name").fill(username); await page.getByLabel("Password").fill(password); await page.getByRole("button", { name: "Sign in" }).click(); };
  await page.goto(url("/login?next=https://evil.example/"));
  await signIn();
  await expect(page).toHaveURL(url("/console"));
  await page.goto(url("/console/scheduler?view=pools"));
  await expect(page.getByRole("heading", { level: 1, name: "Scheduler" })).toBeVisible();
  sql(`UPDATE console_sessions SET last_active_at = now() - interval '31 minutes' WHERE ended_at IS NULL AND account_id = (SELECT id FROM console_accounts WHERE username = '${username}')`);
  // Two refusals arrive one after the other: the later one must not take the login page for the way back.
  await page.evaluate(() => {
    const send = window.fetch;
    let sent = 0;
    window.fetch = async (...request) => { const answer = await send(...request), body = await answer.text(); if (sent++) await new Promise((done) => setTimeout(done, 400)); return new Response(body, answer); };
  });
  await page.evaluate(() => { document.querySelectorAll<HTMLButtonElement>("button[aria-label='Refresh']").forEach((button) => button.click()); }).catch(() => {});
  await page.getByRole("button", { name: "Refresh" }).first().click({ timeout: 2000 }).catch(() => {});  // unless a refresh in the background was faster
  await page.waitForTimeout(800);
  await expect(page.getByText(/Your session has ended/)).toBeVisible();
  await signIn();
  await expect(page).toHaveURL(url("/console/scheduler?view=pools"));
  const cookies = (await context.cookies(url("/api/console/v1/session")));
  expect(cookies.map((item) => [item.httpOnly, item.sameSite, item.path])).toEqual([[true, "Strict", "/api/console"]]);
  expect(await page.evaluate(() => [document.cookie, ...Object.values(localStorage), ...Object.values(sessionStorage)].join(" "))).not.toMatch(new RegExp(cookies[0]!.value));
});

test("a wrong password says nothing about the account", async ({ browser }) => {
  const page = await (await browser.newContext({ storageState: undefined })).newPage();
  const texts: string[] = [];
  for (const name of [run().accounts.viewer.username, "nobody-here"]) {
    await page.goto(url("/login"));
    await page.getByLabel("Name").fill(name);
    await page.getByLabel("Password").fill("not the password");
    await page.getByRole("button", { name: "Sign in" }).click();
    const alert = page.getByRole("alert").filter({ hasText: /./ }).first();
    await expect(alert).toBeVisible();
    texts.push((await alert.textContent())!);
    await expect(page.getByLabel("Password")).toHaveValue("");
  }
  expect(texts[0]).toBe(texts[1]);
});

test("an administrator creates, limits and disables an account", async ({ page, browser }) => {
  const name = `e2e-new-${Date.now().toString(36)}`;
  await page.goto(url("/console/administration"));
  await page.getByRole("button", { name: "New account" }).click();
  await page.getByLabel("Name").fill(name);
  await page.getByRole("button", { name: "Create account" }).click();
  const issued = await page.locator("code").textContent();
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText(issued!)).toHaveCount(0);
  const other = await (await browser.newContext({ storageState: undefined })).newPage();
  await other.goto(url("/login"));
  await other.getByLabel("Name").fill(name);
  await other.getByLabel("Password").fill(issued!);
  await other.getByRole("button", { name: "Sign in" }).click();
  await expect(other).toHaveURL(url("/console/account"));
  await other.goto(url("/console/jobs"));
  await expect(other).toHaveURL(url("/console/account"));
  await other.getByLabel("Current password").fill(issued!);
  await other.getByLabel("New password", { exact: true }).fill("a phrase for this test");
  await other.getByLabel("Repeat the new password").fill("a phrase for this test");
  await other.getByRole("button", { name: "Change password" }).click();
  await expect(other.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  await page.getByRole("button", { name: `Disable ${name}` }).click();
  await page.getByRole("button", { name: "Disable account" }).click();
  await expect(page.getByRole("button", { name: `Enable ${name}` })).toBeVisible();
  await other.getByRole("button", { name: "Refresh" }).first().click({ timeout: 2000 }).catch(() => {});
  await expect(other).toHaveURL(/\/login\?reason=ended/);
  await page.getByRole("button", { name: "Audit trail" }).click();
  await expect(page.getByRole("region", { name: "Audit trail" })).toContainText(name);
});

test("the login page and an open dialog work by keyboard and on a phone", async ({ page, browser }) => {
  const visitor = await (await browser.newContext({ storageState: undefined, viewport: { width: 390, height: 844 } })).newPage();
  await visitor.goto(url("/login"));
  await expect(visitor.getByRole("heading", { name: "Sign in" })).toBeVisible();
  expect(await visitor.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await page.goto(url("/console/account"));
  await page.getByRole("button", { name: "Sign out everywhere" }).press("Enter");
  await expect(page.getByRole("dialog").getByRole("button", { name: "Go back" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

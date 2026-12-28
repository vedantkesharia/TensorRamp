import { expect, test } from "@playwright/test";

/** What only applies with HTTPS. Runs before the journey, on the same new platform; started by scripts/acceptance.py --https. */
const run = JSON.parse(process.env.ACCEPTANCE!) as { web: string; name: string; direct: { web: string; api: string }; administrator: { username: string; password: string } };

test("sign in, look around and sign out over HTTPS with a strict script policy", async ({ page, context }) => {
  const refused: string[] = [], plain: string[] = [];
  page.on("console", (message) => { if (/Content Security Policy|Mixed Content/i.test(message.text())) refused.push(message.text()); });
  page.on("request", (request) => { if (!request.url().startsWith(run.web) && !request.url().startsWith("data:")) plain.push(request.url()); });
  const answer = await page.goto(run.web + "/login");
  const headers = answer!.headers();
  expect(headers["strict-transport-security"]).toBe("max-age=31536000");
  const [, nonce] = /script-src 'self' 'nonce-([A-Za-z0-9+/=]{24})'/.exec(headers["content-security-policy"]!)!;
  expect(headers["content-security-policy"]).not.toMatch(/script-src[^;]*unsafe/);
  expect(/nonce-([^']+)/.exec((await page.reload())!.headers()["content-security-policy"]!)![1], "every answer has its own number").not.toBe(nonce);
  expect((await answer!.securityDetails())?.protocol).toBe("TLS 1.3");

  await page.getByLabel("Name").fill(run.administrator.username);
  await page.getByLabel("Password").fill(run.administrator.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  const cookie = (await context.cookies()).find((item) => item.name.includes("session"))!;
  expect(cookie).toMatchObject({ name: "__Host-tensorramp_session_3444", secure: true, httpOnly: true, sameSite: "Strict", path: "/", domain: run.name });
  expect(await page.evaluate(() => document.cookie)).toBe("");

  for (const path of ["/", "/console", "/console/jobs", "/console/jobs/new", "/console/management", "/console/administration", "/console/account"]) {
    await page.goto(run.web + path);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await page.waitForLoadState("networkidle");
  }
  expect(refused).toEqual([]);
  expect(plain, "nothing is loaded from another address").toEqual([]);

  // A script that got into a page does not run.
  await page.evaluate(() => { const script = document.createElement("script"); script.textContent = "window.planted = 1"; document.body.append(script); document.body.insertAdjacentHTML("beforeend", "<img src=x onerror='window.planted = 2'>"); });
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => (window as { planted?: number }).planted)).toBeUndefined();

  // The stolen cookie of a session that was ended is worth nothing.
  await page.getByRole("button", { name: /Sign out|account/i }).first().click();
  if (await page.getByRole("menuitem", { name: "Sign out" }).count()) await page.getByRole("menuitem", { name: "Sign out" }).click();
  await page.waitForURL(/\/login/);
  await context.addCookies([cookie]);
  expect(await page.evaluate(async () => (await fetch("/api/console/v1/jobs")).status)).toBe(401);
});

test("the servers behind the edge cannot be used directly", async ({ page, request }) => {
  expect((await request.get(run.direct.web + "/login")).status()).toBe(421);
  expect((await request.get(run.direct.web + "/api/console/v1/session")).status()).toBe(421);
  const direct = await request.post(run.direct.api + "/v1/session/login", { data: run.administrator, headers: { origin: run.direct.web } });
  expect(direct.status(), "the API accepts only the HTTPS address as origin").toBe(403);
  // A foreign page (here the API's own address, another origin) can neither send a change nor read an answer.
  await page.goto(run.direct.api + "/health");
  const foreign = await page.evaluate(async (web) => Promise.all([
    fetch(web + "/api/console/v1/session", { credentials: "include" }).then(() => "read", () => "blocked"),
    fetch(web + "/api/console/v1/session/login", { method: "POST", mode: "no-cors", credentials: "include", body: "{}" }).then((answer) => answer.type, () => "blocked"),
  ]), run.web);
  expect(foreign[0]).toBe("blocked");
  expect(["opaque", "blocked"]).toContain(foreign[1]);
});

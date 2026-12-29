import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { fill, status, submit } from "../support/jobs";

/** Everything is real: the pods, the HTTPS edge, the restricted database accounts, the training pod and its loss. */
const run = JSON.parse(process.env.ACCEPTANCE!) as { web: string; kubectl: string[]; report: string; administrator: { username: string; password: string } };
const kubectl = (...more: string[]) => execFileSync("kubectl", [...run.kubectl, ...more], { encoding: "utf8", timeout: 60_000 }).trim();

test("sign in over HTTPS, set a quota, approve a node, train, lose the pod, recover", async ({ page, context }) => {
  const answer = await page.goto(run.web + "/");
  expect(answer!.status(), "the landing page has its evidence in the image").toBe(200);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  expect((await answer!.securityDetails())?.protocol).toBe("TLS 1.3");
  expect(answer!.headers()["strict-transport-security"]).toBeTruthy();
  expect(await page.evaluate(async () => (await fetch("/api/console/v1/jobs")).status)).toBe(401);

  await page.goto(run.web + "/login");
  await page.getByLabel("Name").fill(run.administrator.username);
  await page.getByLabel("Password").fill(run.administrator.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  const cookie = (await context.cookies()).find((item) => item.name.includes("session"))!;
  expect(cookie).toMatchObject({ secure: true, httpOnly: true, sameSite: "Strict" });

  await page.goto(run.web + "/console/management");
  await page.getByRole("button", { name: "New tenant" }).click();
  for (const [label, value] of Object.entries({ Name: "Cluster research", "Jobs at the same time": "1", "CPU cores": "1", "Memory in GiB": "1" })) await page.getByLabel(label, { exact: true }).fill(value);
  await page.getByRole("button", { name: "Create tenant" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  await page.goto(run.web + "/console/management?view=targets");
  await page.getByRole("button", { name: "Approve Node one" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Approve target" }).click();
  await expect(page.getByRole("button", { name: "Withdraw Node one" })).toBeVisible();

  await fill(page, run.web, "LoRA on a generated model", { "Optimizer steps": "20", "Save a checkpoint every": "2" });
  await page.getByRole("button", { name: "Review", exact: true }).count();
  const job = await submit(page), began = Date.now();
  await expect(page.getByRole("progressbar", { name: "Saved progress" })).toHaveAttribute("aria-valuenow", /^([4-9]|1\d)$/, { timeout: 60_000 });
  const pod = kubectl("-n", "tensorramp-workers", "get", "pods", "-l", "app.kubernetes.io/component=training", "-o", "name");
  expect(pod.split("\n")).toHaveLength(1);
  kubectl("-n", "tensorramp-workers", "delete", pod, "--wait=false");
  const lost = Date.now();
  await status(page, "Succeeded", 90_000);
  const finished = Date.now();
  await expect(page.getByText(/continues from step \d+/)).toBeVisible();
  await expect(page.getByLabel("Training loss by step")).toBeVisible();
  await expect(page.getByRole("region", { name: "Reservations" }).getByText("Released")).toHaveCount(2);
  await page.goto(run.web + "/console/workers");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();

  await page.getByRole("button", { name: /Sign out/i }).first().click();
  await page.waitForURL(/\/login/);
  await context.addCookies([cookie]);
  expect(await page.evaluate(async () => (await fetch("/api/console/v1/jobs")).status), "a stolen cookie of an ended session").toBe(401);
  writeFileSync(run.report, JSON.stringify({ job, submitted_to_finished: (finished - began) / 1000, pod_deleted_to_finished: (finished - lost) / 1000 }));
});

import { expect, type Page } from "@playwright/test";

/** What a person does to submit a job, for every browser test. */
export async function fill(page: Page, base: string, workload: "Small classifier" | "LoRA on a generated model", values: Record<string, string>, resources: Record<string, string> = {}) {
  await page.goto(base + "/console/jobs/new");
  await page.getByRole("radio", { name: new RegExp(`^${workload}`) }).check();
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  for (const [label, value] of Object.entries(values)) await page.getByLabel(label, { exact: true }).fill(value);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  for (const [label, value] of Object.entries(resources)) await page.getByLabel(label, { exact: true }).fill(value);
  await page.getByRole("button", { name: "Review", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Check and submit" })).toBeVisible();
}

export async function submit(page: Page) {
  await page.getByRole("button", { name: "Submit job", exact: true }).click();
  await page.waitForURL(/\/console\/jobs\/[0-9a-f-]{36}$/);
  return page.url().split("/").at(-1)!;
}

export const status = (page: Page, name: string, timeout = 60_000) => expect(page.locator("main section").first().locator("svg + *, span").filter({ hasText: new RegExp(`^${name}$`) }).first()).toBeVisible({ timeout });

import { request } from "@playwright/test";
import { mkdirSync } from "node:fs";

interface Login { username: string; password: string }
export interface Run { accounts: Record<"development" | "administrator" | "operator" | "viewer" | "stranger" | "leaver", Login>; target: string; tenant: string; mlflow: string }
export const run = (): Run => JSON.parse(process.env.CONSOLE_E2E ?? "null");
export const state = (name: string) => `test-results/${name}.json`;

/** Signs every account in once. The files hold sessions of this run only; test-results is ignored by Git and the accounts are disabled afterwards. */
export default async function setup() {
  if (!run()) throw new Error("Start the browser tests with: python scripts/console_e2e.py");
  mkdirSync("test-results", { recursive: true });
  const { CONSOLE_URL: development, FIXTURES_URL: testing } = process.env as Record<string, string>;
  const login = async (context: Awaited<ReturnType<typeof request.newContext>>, url: string, data: Login) => {
    const answer = await context.post(`${url}/api/console/v1/session/login`, { data, headers: { origin: url } });
    if (!answer.ok()) throw new Error(`Login of a test account failed: ${answer.status()}`);
  };
  for (const name of ["administrator", "operator", "viewer", "stranger"] as const) {
    const context = await request.newContext();
    if (name === "administrator") await login(context, development!, run().accounts.development);
    await login(context, testing!, run().accounts[name]);
    await context.storageState({ path: state(name) });
    await context.dispose();
  }
}

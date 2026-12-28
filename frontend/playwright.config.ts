import { defineConfig } from "@playwright/test";

/** Started by scripts/console_e2e.py, which provides both consoles, the accounts and a real CPU supervisor. Uses the installed Chrome. */
export default defineConfig({
  testDir: "tests/e2e", fullyParallel: true, workers: 4, timeout: 20_000, reporter: "line", outputDir: "test-results",
  globalSetup: "./tests/e2e/setup.ts",
  use: { actionTimeout: 10_000, storageState: "test-results/administrator.json", channel: "chrome", baseURL: process.env.CONSOLE_URL ?? "http://127.0.0.1:3100", contextOptions: { reducedMotion: "reduce" } },
});
export const fixtures = process.env.FIXTURES_URL ?? "http://127.0.0.1:3101";

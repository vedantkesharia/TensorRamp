import { defineConfig } from "@playwright/test";

/** Started by scripts/acceptance.py: one long journey on a new, empty platform. Uses the installed Chrome. */
const { spki, name } = JSON.parse(process.env.ACCEPTANCE ?? "{}") as { spki?: string; name?: string };
const args = spki ? [`--ignore-certificate-errors-spki-list=${spki}`, `--host-resolver-rules=MAP ${name} 127.0.0.1`] : [];

export default defineConfig({
  testDir: "tests/acceptance", workers: 1, timeout: 120_000, reporter: "list", outputDir: "test-results/acceptance", maxFailures: 1, expect: { timeout: 15_000 },
  use: { actionTimeout: 10_000, channel: "chrome", launchOptions: { args }, contextOptions: { reducedMotion: "reduce" } },
});

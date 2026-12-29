import base from "./playwright.acceptance.config";

/** Started by scripts/kubernetes_drills.py console: a person's way through the console of a cluster, over HTTPS. */
export default { ...base, testDir: "tests/cluster", outputDir: "test-results/cluster" };

# TensorRamp operating rules
Work only in this workspace. Preserve existing changes. Never inspect unrelated projects or credentials. No AWS authentication, AWS CLI/API calls, Bedrock, paid services, cloud provisioning, substantial downloads, Drive access, or GPU workloads without explicit approval. No global installs or system changes. Never commit secrets. Treat simulated and unverified capabilities honestly. Maintain the ignored docs/PROJECT_HANDOFF.md with session commands, results, costs, limitations and next steps.

## Shared Claude Code, Codex and GitHub Copilot workflow
Before implementation, read this file, docs/PROJECT_HANDOFF.md, docs/IMPLEMENTATION_STATUS.md and relevant decisions; inspect Git status and relevant changes if Git is available, and verify the actual repository state. Identify completed work, failures and blockers. All agents use the same Git-ignored handoff, never separate progress files. After each meaningful session update its concise current state and bounded recent history with date/time, agent, changes, commands, dependencies, actual test results, blockers, environment, cloud/GPU/Bedrock use, costs, active resources, budgets and exact next step. Never include secrets. Do not work concurrently on the same files without coordination. Prior actions by any agent do not authorize weakening safety restrictions.

## Permanent handoff protocol
`docs/PROJECT_HANDOFF.md` is the shared operational source of truth for Claude Code, Codex and GitHub Copilot. It stays ignored by Git. Where it disagrees with the code, database or evidence, verify, then correct the handoff.

**At the start of every session**
- Read this file and `docs/PROJECT_HANDOFF.md`.
- Before a new milestone, also read `docs/IMPLEMENTATION_STATUS.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`, `docs/TESTING.md` and the relevant decisions.

**During the session**
- Record progress in the handoff after significant changes.
- Save progress there before starting an expensive or long-running test.

**At the end of every session, including interrupted or incomplete ones**, update the handoff with:
- actual test results and failures, and open blockers;
- infrastructure state, resource use and additional spending, even if $0;
- the exact next milestone and whether it is approved.

Add new entries above older ones. Preserve historical entries; correct one with a dated note instead of rewriting it.

**Status words.** Keep `IMPLEMENTATION_STATUS.md` and the roadmaps consistent with the code and evidence, and use these words:

| Word | Meaning |
|---|---|
| Implemented | Code exists; say what was tested |
| Locally verified | Tests or runs passed on the development machine |
| Simulated | Shown only with fakes, stand-ins or simulated hardware |
| GPU-verified | Backed by validated evidence from a real GPU |
| Partially completed | Some required parts are missing; name them |
| Pending | Not done, or awaiting approval |

Never present incomplete evidence as a completed experiment, or tests that passed in several runs as one run.

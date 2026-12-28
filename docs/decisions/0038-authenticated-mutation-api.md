# 0038: Authenticated changes from the browser

Status: **accepted on 2026-12-28 with the changes below, implemented and locally verified.** The user approved local password login and job management from the browser. Guide: `../CONSOLE_SECURITY.md`.

## Context

The console could only read (0037). The job API has no login and was safe only because it listens on loopback. Submitting, cancelling and retrying from a browser must answer who is asking, what they may do, and what happens when a request is repeated or forged.

## Decision

**Identity.** Local accounts in PostgreSQL. The first administrator is created on the command line, which asks for the password. No default account, no self-registration. Passwords are hashed with Argon2id (64 MiB, 3 passes).

**Session.** 256 random bits in an `HttpOnly`, `SameSite=Strict` cookie; the database stores its hash. It ends after 30 idle minutes, after 12 hours, on logout, on a password change and when an account is disabled.

**Three roles.** Viewer, operator, administrator. An account has one role and a list of tenants; administrators see all.

**Tenant limits live below the queries.** For everybody but administrators, a read transaction finds views (`tensorramp_console`) in place of the job tables. The views show only granted tenants, and nothing if no tenant is set. A test fails if a new table with a job or tenant has no view.

**Commands, not table edits.** Submit, cancel and retry call the existing enrollment and cancellation functions in one transaction that locks the session and account. The browser chooses a workload and numbers. Images, models, datasets, paths and commands come from the server.

**Execution targets need an operator.** Only a CPU container group with a scheduling pool can be approved, on the command line. The approval is bound to the image.

**The old job API is closed.** Every route with data answers 403 unless the process is started with `TENSORRAMP_TRUSTED_JOB_API=1`.

**Audit.** One append-only row per login, change and refused attempt, without request bodies, passwords or unknown user names.

## Changed from the proposal

| Proposal | Now | Why |
|---|---|---|
| One new package for Argon2id | None | The pinned `cryptography` 51 has it |
| Four roles | Three | "Researcher" and "operator" differed only in jobs of others in the same tenant; the user asked for three |
| A separate process for commands | One process, two engines | Both would need the same session check. Reading keeps its read-only transactions |
| Operators change quotas and pools | Command line only | Not needed to run jobs, and it decides spending |
| Pause and resume | Not offered | The scheduler can pause a job to make room for another. There is no safe pause on request, so no button pretends there is |
| A retry continues the old job | New job from step 0 | Continuing after a final failure would reopen a closed history. Recovery within a job still continues from its checkpoint |
| Database role with `SELECT` only | Still open | The read-only transaction can be left by code that runs in the process |

## Later: an identity provider

`console_auth.open_session` is the boundary. A provider would verify a person, map them to a `console_accounts` row and call it; everything behind the session stays. Needed first: a table that binds issuer and subject to an account, a state and nonce store for the redirect, TLS, and `SameSite=Lax` for the return request only. Roles and tenants must stay in this database.

## Consequences

- Old scripts that call the HTTP job API must set the variable. The test suite and the local Kubernetes values do.
- Whoever can use the command line or the database on this machine has full control. This is not a boundary against them.
- Use on a network needs TLS, a review and its own approval.

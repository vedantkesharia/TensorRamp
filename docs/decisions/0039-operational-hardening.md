# 0039: Restricted database accounts, one local command, management in the console

Status: **accepted on 2026-12-27, implemented and locally verified.** Guides: `../LOCAL_DEVELOPMENT.md`, `../CONSOLE_SECURITY.md`.

## Context

Every process except the metrics exporter used the PostgreSQL superuser. Starting the platform took a dozen commands. Tenants, quotas and execution targets could only be set on the command line, and a new administrator could not see why no job ran.

## Decisions

**One database role per purpose.** `tensorramp.database_roles` holds the whole plan in one table: `console_read`, `console_auth`, `console_changes`, `scheduler`, `tracking`, `registry`. PostgreSQL enforces it, by column where that matters. A test compares the real rights with the plan and fails when a new table is missing.

- The owner account (which is also the server's superuser) is left to migrations and setup commands. No service gets it.
- Reading, signing in and changing are three connections of the console. The account that changes jobs cannot read password hashes or create sessions.
- Passwords are generated, written to private files, and sent to PostgreSQL only as a verifier.
- After every migration the roles must be applied again. `setup` does it.

**One command.** `sh scripts/tensorramp.sh` with `setup`, `start`, `stop`, `status`, `worker`, `create-administrator`, `backup`. It uses what is installed. It has no code path that downloads, deletes a volume, replaces a setting or password, or starts a GPU. It stops only processes it started itself, recognised by number and start time.

**A quota is not capacity.** Tenants have a name, limits and a version. A change needs the version the person saw. A smaller quota stops no running job. A GPU number in a quota approves nothing.

**Two steps for a target.** The person at the machine offers capacity and has the image checked. An administrator approves it in the console. A new image ends the approval.

**Enrollment of remote workers stays on the command line.** It needs the certificate authority and hands out a machine's identity. The console lists remote workers and can revoke them.

**The checklist reads the real state.** Each step comes from a query or a health check, and names the command that solves it.

## Rejected

- *Row-level security.* The views of 0038 already limit non-administrators, and a second mechanism for the same rule would have to be kept equal to it.
- *A process manager or autostart.* It would change the system. The command can be run by one later.
- *Approving a target together with offering capacity.* Shorter, but nobody would decide knowingly.

## Limits

- The roles limit damage from a fault in one service. They do not separate tenants from each other: `console_read` can read all tenants, and the API chooses the view.
- The scheduler's role can change worker inventories, so a taken-over scheduler could claim more capacity than was approved.
- Whoever can read this user's files can read every password, including the owner's in `.env`.

# 0040: HTTPS for the console, local passwords, recovery and alert delivery

Status: **accepted on 2026-12-28, implemented and locally verified.** Guides: `../CONSOLE_SECURITY.md`, `../BACKUP_AND_RECOVERY.md`, `../LINUX_INSTALLATION.md`. Review: `../SECURITY_REVIEW.md`.

## Decisions

**HTTPS ends in a small own server, `frontend/server/edge.ts`.** It uses only what Node.js brings. It passes a short list of headers on, so claims about the client cannot reach the console. The console and its API stay on loopback. The mode is off by default and needs one command.

**A separate authority for the console.** Its certificate can vouch for one name only. The authority of the remote workers is another key; neither accepts the other. TensorRamp changes no trust settings of the system: a person decides that, or gives an own certificate.

**Local passwords stay.** One organization, few accounts, no public address. Argon2id, throttling, server-side sessions and immediate revocation cover this. An identity provider would add a dependency at every login and new secrets without closing a known gap.

It becomes the right choice when one of these is true: people of several organizations sign in, a second factor is required, or accounts must end centrally when somebody leaves. **The boundary is ready:** an OpenID Connect login would check the provider's answer, find the local account by issuer and subject, and end in `console_auth.open_session`. Roles, tenants, sessions, CSRF protection and audit stay as they are. Roles must not come unchecked from the provider's claims.

**A restore needs an empty place.** It never merges or overwrites. Continuing the jobs is a separate, explicit choice, because two platforms with the same jobs would break every guarantee.

**A small receiver in place of Alertmanager.** It stores alerts in a private file. Prometheus ends an alert when its data disappears; the receiver knows which source each rule depends on and then says `unknown`, not `resolved`.

## Rejected

- *nginx or Caddy.* A good choice on a server, but not installed here and not approved. The edge can be replaced: the console needs only the configured origin.
- *TLS inside Next.js or uvicorn.* It would put the key into the process with the most code.
- *Alertmanager.* Better grouping and real channels. Prometheus can be pointed at one with one line when a channel is approved.

## Limits

- Nobody is called. The receiver writes a file that somebody must read.
- No second factor.
- HTTPS was tested in Chrome on one Mac, not between machines.

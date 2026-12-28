# 0037: Read-only console API and frontend

Status: accepted, implemented and locally verified (2026-12-27).

## Context

The registry could be read only with SQL, the command line and Grafana. The existing job API has an unauthenticated `POST /jobs`. A web page that can reach that API can start work.

## Decision

1. **A separate process for reading.** `tensorramp.console_api` has 27 `GET` routes under `/v1` and no other method. The job API is unchanged. The console cannot be switched to writing by a setting, because there is no code for it.
2. **PostgreSQL enforces it too.** Every session starts with `default_transaction_read_only=on` and a 5 s statement limit. This protects against mistakes in our code. It is not a privilege boundary: the process uses the database account of the control plane. A separate `SELECT` role is part of decision 0038.
3. **Loopback only.** The server binds to `127.0.0.1` and has no host option. Both servers refuse foreign `Host` headers, so a web page elsewhere cannot reach them by pointing its name at `127.0.0.1`.
4. **The browser talks only to the frontend.** A Next.js route handler forwards `GET` for a fixed list of sections to a loopback address. It passes on no cookies and no headers. The job API is not reachable through it.
5. **State has one meaning.** Occupancy, heartbeat age and queue states reuse the queries of the metrics exporter, so Grafana and the console agree. Jobs get an origin: `managed`, `imported` or `unscheduled`. Imported jobs are stored as `queued`; the console never shows them as waiting.
6. **Nothing private in answers.** Typed responses choose the fields. Free-form JSON also passes a filter that removes known private keys and strings that look like paths, database addresses or private keys. GPUs appear as shortened hashes.
7. **Keyset pages.** Lists are bounded (100 rows at most) and ordered by time and identifier. Pages neither repeat nor skip rows while new ones arrive. Counting stops at a limit and says so.
8. **Recorded evidence is a file.** `scripts/build_evidence_catalogue.py` builds `evidence_catalogue.json` from the registry and the drill files. The landing page and the console read the same file. `--check` compares it with its sources.

## Consequences

- No migration was needed. The slowest list took under 0.2 s with 23,768 jobs in the test registry.
- Two more processes run next to the control plane.
- The console shows no logs, no checkpoint files and no weights.
- Next.js puts inline scripts into its pages, so the content policy allows inline scripts. It allows no foreign source.

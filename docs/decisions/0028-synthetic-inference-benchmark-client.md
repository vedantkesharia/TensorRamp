# Decision 0028: a loopback-only inference benchmark client with synthetic evidence

## Status

Accepted and implemented. No migration and no new dependency.

## Context

The next serving milestone needs trustworthy latency, throughput and goodput measurements before any GPU time is spent. The measurement logic can be tested on the Mac against a scripted endpoint, but those timings must never be mistaken for vLLM results.

## Decision

- **Client:** Python standard library (`http.client`, threads). `httpx` is only a test extra and `aiohttp` only a transitive package. One new connection per request; a watchdog shuts the socket down at the total deadline or on cancellation, so a server that keeps sending bytes cannot extend a request.
- **Load model:** closed loop with a fixed concurrency. Open-loop arrival rates are out of scope.
- **Contracts:** Pydantic models built on the existing `Contract`, canonical JSON and SHA-256 helpers. The report keeps raw per-request records, and `validate_report` recomputes the summary from them.
- **Unknown values:** every aggregate is either a value or an explicit `unavailable_reason`. Chunks are never counted as tokens. One missing token count makes aggregate token throughput unavailable rather than understated.
- **Approval gate:** only an explicit `http://<loopback>:<port>` is accepted, and the connected peer address is checked before sending. The server must also return the fake server's marker header. `evidence_class` has the single value `synthetic`.
- **Registry:** reports are not imported into PostgreSQL or MLflow. The registry holds training evidence, and synthetic timings would add nothing to it.

## Consequences and limits

- Pointing the client at a real vLLM server fails today. This is deliberate. Enabling it needs a reviewed change that adds a separate evidence class, server/runtime provenance and the approval scope.
- The marker prevents accidental mislabeling. It is not authentication: a local process could forge it, and a loopback port could be a forwarded tunnel.
- Closed-loop load hides queueing delay that independent arrivals would see.
- Client threads share one Python interpreter (and, with `--fake`, share it with the server). Client overhead must be checked before trusting high-concurrency numbers.

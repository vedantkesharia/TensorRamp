# Scan for published vulnerabilities

**Status: approved and done on 2026-12-30 UTC.** About 362 MB of 400 downloaded, $0. Results: `SECURITY_REVIEW.md`. **Different from the plan:** the frontend image was not built on the Mac for lack of download budget; its base image was scanned and `npm audit` covers its packages. Versions, sizes and hashes below were read from the release pages on this day. This is our own check, **not an independent audit**. For that: `REVIEW_PACKAGE.md`.

## Tools

| Tool | Checks | Download | Leaves this computer |
|---|---|---|---|
| `npm audit`, part of the installed npm | `frontend/package-lock.json` | none | Names and versions of packages, to npm |
| `pip-audit` 2.10.1 (2026-06-10) | The Python lock files | about 30 MB with what it needs (estimate) | Names and versions, to PyPI |
| `gitleaks` 8.30.1 (2026-03-21) | All files and the whole Git history, for secrets | 7.6 MB | Nothing |
| `trivy` 0.77.0 (2026-12-01) | Six images, Dockerfiles, rendered Helm charts | 47.7 MB, and its databases, about 100 to 200 MB (estimate) | Nothing about us; it only fetches the databases |

**Limit for the whole step: 400 MB, $0.** Everything goes to `.local/scan`, nothing is installed for the system.

## Trust before the first start

| Tool | Expected SHA-256 (Linux ARM64: they run in containers, see 4) |
|---|---|
| `gitleaks_8.30.1_linux_arm64.tar.gz` | `e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080` |
| `trivy_0.77.0_Linux-ARM64.tar.gz` | `fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595` |

1. **The hash of the file must equal the one above and the one in the project's own checksum file.** Both come from the same place, GitHub, so this finds a damaged or later exchanged file, not a stolen project account.
2. **`trivy` needs more.** In March 2026 its version 0.69.4 and its GitHub actions were [replaced by malicious ones](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23). So: 0.77.0 only, whose release GitHub marks as immutable. Its Sigstore signature is checked with the Python package `sigstore` against the project's release workflow and the tag `v0.77.0`. **If the signature cannot be checked, trivy is not started.**
3. **`pip-audit`** is installed in its own environment with fixed versions and hashes from PyPI, written to a lock file first and read before the installation. It needs Python 3.10 or newer; the Mac has 3.9, so it runs in the local image `python:3.12-slim-bookworm`.
4. **Closed in:** `gitleaks` and `trivy` run in a container without network, with this folder read-only, without `.env`, `.local` and the Docker socket. Images are given to `trivy` as saved files. Only the fetch of its databases has network, and that run sees no project files.

## Scope

| Asked for | How |
|---|---|
| Python, Node.js | `pip-audit` for eight lock files, `npm audit` |
| Images | `trivy` on control plane, frontend, MLflow, exporter, training image and `postgres:17` |
| Kubernetes, Dockerfiles | `trivy` on both rendered charts and all Dockerfiles |
| Secrets | `gitleaks` on files and history; our own `test_repository_hygiene.py` |
| Login, roles, tenants, workers, open ports | No scanner knows these. Tests: `test_console_security.py`, `test_access_review.py`, `test_remote_security.py`, `test_database_roles.py`; in the cluster the drill `bounds` |

**Not scanned:** running services from outside, the CUDA image (never built, 10 GB), cloud accounts.

## Afterwards

- Each finding is sorted: *reachable*, *not reachable, because…*, *no fix yet*. Every critical or high one that is reachable is fixed or explained in `SECURITY_REVIEW.md`.
- No package changes without tests. **A file that recorded evidence names by its hash is not changed**; if such a file is affected, that is a decision for the owner.
- Reports stay in `.local/scan`. `gitleaks` writes no found value, only the place.

Time for the tools: about 20 minutes. Repairs depend on what is found.

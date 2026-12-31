# Request: packages, images and new scans

**Status: not approved, nothing started.** Three separate steps. Each can be approved or refused alone. Versions "fixed in" come from the scan of 2026-12-30 (`.local/scan/reports`); all sizes are estimates. Cost of each: $0.

**Decided by the owner on 2026-12-30: A approved and done; no broad upgrades yet.** B and C stay open.

## What remains, sorted (2026-12-30)

*Blocks* means: must be repaired even before a private release for a portfolio. All of this is our reading of the code and of the advisories' titles, on scans of that day; no exploit was tried except where stated.

| Finding | Severity | Reachable in our setup? | By whom | Protection now | Blocks? |
|---|---|---|---|---|---|
| **MLflow reads and writes files through runs** (own finding; same family as CVE-2025-15036, CVE-2026-2614, CVE-2026-2651, CVE-2026-53995) | Critical | **Yes, shown by our own test** | Until today any program on the machine; then whoever has the password | Password, and the routes are closed in our guard. **Repaired without an upgrade** | **It did. Closed** |
| MLflow: jobs, AI gateway, model serving, webhooks (CVE-2026-0545, -4035, -0596, -2393, CVE-2025-15379, -14287) | Critical and high | **Not determined for each advisory.** The guard refuses these calls (tested with 21 of them); model serving and similar are commands we never run | – | Guard, loopback, network rules | No |
| MLflow: default password, missing rights of its login plugin (CVE-2026-2635, -2652, -8147, CVE-2025-15381) | Critical and high | No path found, not proven: the plugin is not used; trace calls are refused | – | Own password per environment | No |
| MLflow: foreign host names (CVE-2025-14279) | High | Closed by our guard, tested | A website | Guard, tested | No |
| MLflow: loading models, temporary folders (CVE-2024-37059, CVE-2025-10279, CVE-2026-4137, GHSA-gqvg-gmmx-x4hm) | High | **Not determined.** We load no model through MLflow and store none | – | – | No |
| sqlparse in MLflow | High | **Yes:** a search text can keep it busy | Holder of the password | Only MLflow stops; results wait in PostgreSQL | No |
| Pillow, pyarrow, urllib3 in MLflow | Critical and high | **Not determined.** No image, no upload and no outgoing request is part of our use; lazily loaded code and MLflow's own connections were not followed | – | File routes closed | No |
| anyio (CVE-2026-63374) | Critical | **Not determined for MLflow,** whose own outgoing connections were not followed. In our code no path found: our TLS is made by Python's `ssl` through uvicorn and `http.client` | – | – | No |
| Starlette (CVE-2026-48818, -54283) | High | **Not determined for each advisory.** No path found: no `StaticFiles`, no Windows, no route reads a form. `Range` requests to the checkpoint download are ignored since 2026-12-31, tested | – | – | No |
| PyTorch `weights_only` (CVE-2026-24747) | High | **Only after another break-in:** a taken-over worker would have to supply the checkpoint | Worker administrator, trusted by decision 0044 | Closed container without network, token or secrets | No |
| Transformers | High | **Not determined.** Serving, remote code and custom generation are not used. A prepared image, input or checkpoint would be a way without any network | – | No network in the container | No |
| aiohttp, fsspec, urllib3 in the training image | High | **Not determined.** No network in the container; a prepared file would be a way without it | – | – | No |
| libxml2, `gosu`, krb5, GnuPG in the PostgreSQL image | Critical and high | **Only under a condition, or not determined.** libxml2: through SQL, so through a foreign backup restored with `--accept-unproven`. `gosu`: only at the start. krb5, GnuPG: no path found | Whoever may send any SQL already owns the data | Restricted database roles | No |
| SQLite full-text search and `.recover` | High | **Not determined.** MLflow creates its own tables; no FTS5, no foreign database file in our use | – | – | No |
| glibc character conversion (CVE-2026-146838) | High | **Not determined.** We convert nothing but UTF-8 ourselves; what libraries do was not followed | – | Containers without rights | No, but renew the base images first |
| util-linux, systemd, dpkg, acl, ncurses, perl, gzip | High | **Not determined.** No mounts, no package work, no terminals in the containers | – | No root, no added rights | No |
| zlib (minizip), npm's packages in the frontend | Critical and high | **Not determined for the final image.** No path found: not used; npm is removed | – | – | No |

**Corrected 2026-12-31:** many rows said "No". Codex had not determined most of them, and neither had we: not finding a path is not a proof. They now say so. "Not determined" means **treat it as possible.** The column *Blocks* is a judgement about a private release with trusted users and machines, not a statement that the fault cannot be reached.

**A platform started before the correction keeps the hole until it is restarted.** Development was restarted on 2026-12-30 and checked.

**Result: one finding blocked, and it is closed in the code. For no other critical one is a path shown; for several it is not determined** (Pillow, anyio in MLflow, parts of MLflow). Prometheus, Grafana, k3s and the x86-64 images were never scanned, so nothing is said about them. **Renew before anything is offered to other people or networks.**

## A. Build the changed images on this Mac and repeat the Kubernetes drills

**Why:** the corrections of decision 0044 change the control plane, the exporter, MLflow and the charts. They were never run in a cluster. The admission rules were never evaluated by an API server.

| | |
|---|---|
| Build | `tensorramp-control`, `tensorramp-exporter`, `tensorramp-mlflow`. From base images and packages already on this Mac, without network. The training image does not change |
| Run | New local cluster (3 node containers), all drills, `outside` last, then delete this cluster |
| Download | None expected. If something is missing, stop and ask |
| Time and disk | An hour or two, about 5 GB for a while |
| Leaves alone | Development database, MLflow history, the training images, older images (they get a second name first) |

**Done on 2026-12-30:** 19 of 19 drills on a fresh cluster, cluster deleted, no download (`TESTING.md`). The frontend image was built too, from the local cache. **The older control and MLflow images did not get their second name** because of a mistake in a command, and are gone; they can be built again from commit `16d9b42`.

## B. Scan what is new or was never scanned

| Object | State |
|---|---|
| Rebuilt control, exporter and MLflow images | Not scanned |
| Frontend image after npm was removed | Never scanned. Built again on 2026-12-30 from the local cache, so nothing more must be loaded for it |
| Prometheus, Grafana, k3s | Never scanned. k3s is not on this Mac |
| x86-64 images built on AWS | Never scanned and deleted since |

Download: fresh Trivy databases, about 100 to 200 MB. **Limit asked for: 300 MB.** No source or secret leaves the Mac, as in `SCAN_PLAN.md`.

**A scan knows only published faults.** Debian offers no fix for any of the high findings in our base images, ; the table at the top sorts them by their use here.

## C. Renew packages

| Part | Step | Closes | Effort and risk |
|---|---|---|---|
| Control plane | Python 3.10 or newer, anyio 4.14.2, Starlette 1.3.1, a FastAPI that fits | anyio (critical), Starlette (2 high) | Middle: a new Python beside the 3.9 of macOS, only in this folder; new lock files; full regression |
| MLflow | MLflow 3.18.0 or newer, Pillow 13.0.0, sqlparse 0.6.0, pyarrow 23.0.1, urllib3 2.8.0; needs the newer Python too | 7 critical in MLflow, 5 in Pillow, most high ones. **Some MLflow findings name no fixed version** | High: changes the database with the 29 runs. Only on a copy first, compared run by run |
| CPU training image | PyTorch 2.10.0, urllib3, aiohttp, fsspec, pyarrow; Transformers 5 | PyTorch (high), Transformers (5 high) | High: other numbers in training; new image ID; the equal-result tests must be repeated. Files named by the Kaggle evidence stay as they are |
| CUDA image list | Same packages | Same | Only with a GPU session. Not now |

Download: about 300 MB for the first two, about 500 MB for the training image.

**Recommendation: C after the demonstration, as its own milestone, control plane first.** Until then the remaining risks are:

- **MLflow:** reachable for whoever has its password on this machine or in its Pod. Since 2026-12-30 it asks for one; before, any local program could reach it. It listens on loopback only, checks the host name, refuses its file routes, and no network rule lets anything in.
- **PyTorch:** a prepared checkpoint could run code inside the closed container of its own job, supplied only by a worker that was already taken over.
- **anyio, Starlette:** we found no path to the faulty code. That is our reading of the code, not a proof.

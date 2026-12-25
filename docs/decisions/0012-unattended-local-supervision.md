# Unattended local CPU supervision

Status: verified at local CPU scope. No daemon or system service is installed. `tensorramp.supervisor enroll` explicitly adds a queued job to a UUID group; unrelated queued jobs, including the Kaggle evidence job, are not discovered or executed. The group-scoped `service` discovers only its enrolled queued/running jobs. It retains the existing broker, heartbeat, natural DB-clock lease expiry, fenced checkpoint recovery and transactional CPU-result logic.

Migrations 0011–0012 persist membership, launch IDs and worker IDs, launch count, retry deadline, group directories/runtime/image and concurrency. The first service binds the group configuration; a different configuration is rejected rather than silently changing the recovery root or concurrency. A PostgreSQL session advisory lock elects one service per group. Admission also locks the durable group row and counts running jobs and unexpired startup reservations under READ COMMITTED, so losing a leader connection cannot make two service processes over-admit authoritative attempts. Each launch has a bounded DB-clock startup reservation; the broker's claim locks the job and enrollment row and accepts only its current launch ID, worker and deadline. Legacy/manual claim without the launch ID cannot bypass enrolled-job backoff. An expired startup reservation cannot claim later.

Job-row-locked reconciliation records expiration and persists bounded exponential retry deadlines; the launch counter also bounds failures before a broker can claim. A broker that dies after claiming is replaced only after its lease expires and the backoff elapses. Valid authoritative attempts are bounded; this does not prove a disconnected or non-interruptible stale OS process has physically stopped. Per-job errors are logged without stopping other jobs; transient DB errors back off. The leader stops only child processes it launched and leaves running leases recoverable on graceful termination. After a hard supervisor kill a prior broker can survive; a new service uses database state rather than signaling an unknown PID.

`tensorramp.supervisor watch` is an explicitly launched, unprivileged project-local parent. It restarts its own killed/exited service child with configurable bounded backoff and restart count; it handles SIGTERM and stops its child. Tests actually SIGKILL the service and observe the watcher start a new one without duplicating an active job. This does **not** automatically restart the watcher, install a system daemon, or recover from host/power loss. Watcher restart count is process-local, not a persistent service-manager policy. Log files are not rotated and require operator retention management.

For a selected job and new group, supply existing, canonical, disjoint directories **inside the workspace**, and an approved local image ID:

```sh
.venv/bin/python -m tensorramp.supervisor enroll --job-id "$JOB_ID" --group-id "$GROUP_ID" --retry-base-seconds 1
.venv/bin/python -m tensorramp.supervisor watch --group-id "$GROUP_ID" --store "$STORE" --staging-root "$STAGING" \
  --log-root "$LOGS" --runtime linux-container --image-id "$APPROVED_IMAGE_ID" --concurrency 1
```

Use the project-local Python/environment and dedicated local DB configuration. The watcher/service/broker write separate structured JSONL logs under the chosen log root; broker errors have separate stderr files. The checkpoint-pause option is fault-injection only, not normal operation. Existing macOS sandbox and Docker Desktop restrictions remain limited tests, not comprehensive hostile-worker isolation. The Linux-container path uses the preexisting local image and `--pull=never`; no GPU is involved. No managed LLM worker exists.

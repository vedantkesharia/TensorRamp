# 0041: Installation on other machines, e-mail for alerts, console and backup in the charts

Status: **accepted on 2026-12-28, implemented; tested on one Mac, rendered for Kubernetes.** A real Linux machine is open: `../AWS_CPU_REHEARSAL.md`.

## Decisions

**One image recipe for CPU training on both processor types.** The old one was built from layers that exist only on the first machine. The new one starts from a public image by digest and takes the same library versions by hash. The old images stay for the evidence that names them.

**A CPU worker's processor type comes from its first healthy report,** not from the approval. x86-64 and ARM64 are accepted; a later change is refused.

**The control plane records that it serves an idle worker.** Before, the console waited for the first job to believe that a remote worker was ready, and refused the first job because of it.

**One order of locks: agent, then identity.**

**E-mail over plain SMTP, from the receiver that already exists.** Every provider speaks it, and it needs no new package. The receiver keeps unsent messages on disk, joins what happens within seconds, and sends at most one message a minute. Subjects say `FIRING`, `RESOLVED`, `UNKNOWN`, `MONITORING LOST` or `MONITORING BACK`; `UNKNOWN` says in words that it is no all-clear.

**The console in the charts is one pod,** so that frontend and API talk over loopback as on one machine. It is off by default and needs a certificate and named addresses.

**Backups in a cluster are simple dumps on a volume,** nightly, seven kept. Encryption and a copy outside belong to the cluster's own tools.

**No console on AWS.** That experiment is operated by command, and every additional service there would be one more thing to check.

**MLflow answers only to this machine's names,** through a settings file of its web server, because MLflow 2 has no such option.

## Rejected

- *Alertmanager.* Still the right choice for shifts, silences and several channels. For one operator it is one more service and image.
- *Chat webhooks.* Each one ties the project to a provider.
- *A package for Linux (deb, installer as root).* The platform needs no rights beyond Docker.

## Limits

- If the whole machine is off, no mail comes. An outside check is needed for that.
- No real mail server was used.
- In a cluster the console's *System* page shows Prometheus, Grafana and MLflow as unreachable, and its own metrics are not collected.

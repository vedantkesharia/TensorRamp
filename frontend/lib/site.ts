export const repository = "https://github.com/vedantkesharia/TensorRamp";
/** Guides by the question they answer. They are files in the repository. */
export const guides = [
  ["Architecture", "docs/ARCHITECTURE.md", "Components, authority and trust boundaries"], ["What works today", "docs/IMPLEMENTATION_STATUS.md", "Each capability with its evidence level"],
  ["Local setup", "docs/LOCAL_DEVELOPMENT.md", "Database, API and first job"], ["Remote workers", "docs/REMOTE_WORKERS.md", "Enrollment, certificates and recovery"],
  ["Kubernetes", "docs/KUBERNETES_RUNBOOK.md", "Local cluster, Helm charts and drills"], ["GPU worker", "docs/CUDA_WORKER.md", "Exclusive GPU admission and its limits"],
  ["Benchmarks", "docs/BENCHMARKING.md", "How each number was measured"], ["Observability", "docs/OBSERVABILITY.md", "Metrics, alerts and dashboards"],
] as const;

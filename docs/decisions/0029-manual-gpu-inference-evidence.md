# Decision 0029: manual GPU inference evidence and the base-versus-adapter workload

## Status

Accepted; code and local tests only. No vLLM server, GPU or model has been used with it. Extends decision 0028, whose synthetic rules still apply unchanged.

## Context

The client in decision 0028 refuses real servers. The next experiment compares base Qwen2.5-0.5B-Instruct with TensorRamp's own LoRA adapter on one vLLM server, run by hand on Kaggle.

## Decision

- **Separate class:** `manual_gpu` has its own notice, methodology and list of unavailable values. It is called self-reported everywhere. A report cannot be relabeled between classes.
- **Explicit mode:** a real server needs `--manual-gpu` and a provenance file. It stays loopback-only. A server sending any fake-marker header is refused at preflight and on every response. Synthetic mode still requires the marker.
- **Server without LoRA:** allowed only when the adapter name and hashes are both null, the arguments mention no LoRA, and the server lists only the base model.
- **Provenance:** vLLM, Torch, CUDA, driver and server Python versions; full server arguments; base revision; both adapter file hashes; assigned and selected GPU UUIDs; session start. Missing or inconsistent fields fail. Credentials in the arguments are refused.
- **What is checked:** the server must list both models and report the declared vLLM version. Everything else is the operator's statement.
- **Compatibility:** new optional fields are left out when unset, so earlier workload hashes and reports are unchanged. A report written by commit `3a7f03c` is a test fixture.
- **Prompts:** built with `llm_data.messages()`, so the layout is the training layout. Documents are generated, not dataset rows.
- **SLO rule:** twice the pilot's p95, rounded up, fixed in code. This stops tuning after seeing results. The limits describe this setup, not a user requirement.
- **Adapter check:** base, adapter, base again, greedy, one request at a time. Only prompts the base model reproduces count, so server nondeterminism is not mistaken for an adapter effect.

## Consequences and limits

- Self-reported evidence can be wrong or forged. Hashes show consistency, not origin.
- Serving results are not imported into PostgreSQL or MLflow.
- The adapter check shows that outputs change, not that they are better or match the training framework.
- Running the experiment still needs separate approval.

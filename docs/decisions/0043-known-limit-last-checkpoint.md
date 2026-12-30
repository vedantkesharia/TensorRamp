# 0043: The gap between last checkpoint and result stays a known limit

Status: **accepted by the owner on 2026-12-29** (local time). *Replaced on 2026-12-30 by [0044](0044-corrections-after-the-codex-review.md): the review is over and the gap is closed.*

## Situation

A managed LoRA job that loses its container after its last checkpoint and before its result cannot finish. Each new attempt resumes at the last step, the training program refuses, and the job ends as failed. Checkpoints stay intact and no false result appears. Found on 2026-12-30 UTC, in the browser suite and on AWS.

## Decisions

- **The current release keeps this as a documented limit.**
- **No rule of the database or of checkpoint validation is weakened for it.**
- **Training code that the Kaggle evidence names by hash is not changed** without a separate, versioned plan.
- **The independent review examines whether a safe alternative exists** (`../REVIEW_PACKAGE.md`, topic A). Nothing is built before that review is complete.

## Consequence

Such a job has to be submitted again. The longer the evaluation after the last step, the more likely the case.

# Local Kubernetes check of the repairs

**Status: approved by the owner and done on 2026-12-31. Second pass: 11 of 11 drills, 73 of 73 checks, uninterrupted.** Results: `TESTING.md`. About 34 of 90 minutes of running cluster, $0, no download, cluster deleted.

**Different from the plan below:**

- The first pass started from the image of `e9b0256`. Its agent already sends the last checkpoint with the result, so it simply finished the job, and the drill `upgrade` expected something else: failed, a mistake in the drill. The second pass started from charts and images of `16d9b42`, whose agent sends it alone.
- `disaster` moves a registered file aside that is no checkpoint, and also tries an older signed backup without it.
- `transfer` holds the two places with unfinished uploads, not with slow downloads: a checkpoint of the test is only 25 KiB and fits into the buffers of the network. Slow readers are tested outside a cluster.

*The rest is the proposal as it was approved.*

**The final Codex review does not have to wait for it.** Recommended: do it after the review, so that corrections from the review need no second run.

| | |
|---|---|
| Build | **Only `tensorramp-control:local`,** from wheels already on this Mac, build network off. The present one, with the old agent, first gets the name `tensorramp-control:before-gaps` |
| Run | One temporary kind cluster (three node containers), deleted afterwards |
| Download, cost | None, $0. No cloud, no GPU. If something is missing: stop and ask |
| Limits | At most 90 minutes of running cluster and 10 GB of disk; then stop, save the evidence and delete the cluster |
| Leaves alone | Development database, MLflow history, evidence, training images, all code |

## Steps

1. Save the hashes of the development data. Name the old image, build the new one.
2. Fresh cluster **with the old control image**; two old agents.
3. **New drill `upgrade`:** a LoRA job runs on an old agent. Then the control plane is upgraded, the agent not.
   Expected: the job is not stranded, the old agent gets nothing new; after the agent is updated the job ends with one result, equal to an uninterrupted run.
4. The existing drills on the upgraded cluster: `backup-alerts` first, then `identities`, `last-checkpoint`, `transfer`, `recovery`, `restarts`, `disaster`, `outside` last.
5. **Additions to two drills:** `disaster` moves one checkpoint file of the test cluster aside, expects no backup, an alert and no older backup removed, and puts it back. `transfer` also reads a download slowly and expects 503 for the third one, while the other worker renews.
6. Delete the cluster, compare the development data, write down the result.

**Passes when** every check of every drill passes in one uninterrupted pass on one state of the code. A repeated drill is reported as repeated.

**Must be written first:** the drill `upgrade` and the two additions, in `scripts/kubernetes_drills.py`. No application code.

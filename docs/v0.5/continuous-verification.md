# Continuous verification

## Trigger contract

| Trigger | Stable identity | Selection |
|---|---|---|
| Registration | Registration event and subscription revision | Freeze matching subscriptions at registration commit. Recheck their revisions and the candidate proof at delivery. |
| Schedule | Subscription revision and UTC slot | Freeze registered family members when the slot is recorded. Recheck each candidate's eligibility before queueing. |
| CI | Repository, head SHA, workflow run, candidate and required set digest | Require an authorized project binding and pinned artifact. |
| Manual | Tenant, actor, operation and idempotency key | Pin explicit contract and candidate versions. |

A registration and a schedule are separate observations. A repeated delivery of the same event must return its original receipt. Include candidate identity in each child fan-out key when a schedule selects multiple versions. Hold pending events until probe completion or deadline. A deadline with no usable proof yields an explicit unavailable reason.

## Part 14 trigger API

| Endpoint | Contract |
|---|---|
| `POST /v1/subscriptions` | Requires `contract:write` and `Idempotency-Key`. Pin the family, active contract version and digest. Provide `schedule_utc` in daily `HH:MM` UTC format when `trigger_types` includes `schedule`. Set `replaces_subscription_id` to replace a subscription with an approved newer version of the same contract. |
| `PATCH /v1/subscriptions/{id}` | Requires `contract:write` and `Idempotency-Key`. Send `expected_revision` and the desired `status` of `paused` or `active`. |
| `GET /v1/subscriptions/{id}/history` and `GET /v1/subscriptions/{id}/slots` | Require `contract:read`. Return subscription revisions and UTC slot receipts, respectively. Slot receipts retain selected candidate IDs, run IDs, and skipped candidates or slot ranges. |
| `POST /v1/subscriptions/{id}/schedule/dispatch` | Requires `contract:write`. Materializes and delivers the latest due slot, replays an existing receipt, or returns `null` before the first slot. |
| `POST /v1/ci-verifications` | Requires `campaign:write`, `Idempotency-Key`, and a matching operator grant. Supply `project_id`, `repository`, `head_sha`, `workflow_run_id`, `candidate_version_id`, `candidate_artifact_digest`, and `required` contract tuples. The `202` response includes `event_id` and `status_url`. |
| `GET /v1/verification-trigger-events/{id}` and `POST /v1/verification-trigger-events/{id}/dispatch` | Require `contract:read` and `campaign:write`, respectively. Read or redeliver a schedule or CI event. |

Configure CI grants as a JSON array via `EVALS_VERIFICATION_CI_BINDINGS_FILE`. Each grant contains the tenant, project and actor IDs, repository and head SHA, candidate version and artifact digest, and `required_digest`. Compute that digest with the request hash of the required contract tuples serialized in contract ID order. A tuple contains `contract_id`, `contract_version`, and `contract_digest`. Delivery and release publication recheck the live grant. Publish with the event ID as `ci_trigger_id` to bind the signed report to the approved workflow and its required run set.

## Part 06 submission API

| Endpoint | Contract |
|---|---|
| `POST /v1/verifications` | Requires `campaign:write` and `Idempotency-Key`. Supply `contract_id`, `contract_version`, `contract_digest` and `candidate_version_id`. The active contract and the candidate belong to the same project. The candidate must have an eligible intervention proof. |
| `POST /v1/verifications/{run_id}/rerun` | Requires `campaign:write` and `Idempotency-Key`. Reuses the original run's contract version and candidate. |
| `GET /v1/verifications/{run_id}` | Requires `contract:read`. Returns the tenant-scoped parent, execution status and retained result when available. |
| `GET /v1/verifications/{run_id}/plan` | Requires `contract:read`. Returns the immutable parent plan and its ordered child manifests with status and successful branch receipt IDs. |

A successful manual submission returns `202` with `run_id`, `plan_digest`, ordered `child_ids` and `status_url`. The `Location` header contains `status_url`. The same actor and key can replay the same request after execution or evidence changes. Reusing the key with a changed candidate, contract or rerun link returns `409 idempotency_conflict`.

Registration and manual submissions use the same transactional plan writer. The shard order is reference, reference repeat and candidate, with groups in signed input order within each branch. A shard contains every member of its group, all planned repetitions and all eight arms. The plan endpoint exposes digests for private inputs, matched controls and scoring events. The local worker uses a fresh model instance for the reference repeat. It joins the branch measurements by the frozen cell, group, input, repetition and seed before reduction.

Include `rerun_of` to link a fresh manual execution to a completed parent with the same frozen plan. The linked submission receives new parent, child and worker receipt IDs and keeps the original plan digest. An already exposed holdout can be used by a linked rerun for fixture surveillance.

## Part 07 recovery API

| Endpoint | Contract |
|---|---|
| `POST /v1/verifications/{run_id}/cancel` | Requires `campaign:write` and `Idempotency-Key`. Cancels queued or running work and returns `run_id`, `status` and `status_url`. An already terminal run returns its current status. |
| `GET /v1/verifications/{run_id}/progress` | Requires `contract:read`. Returns attempt history, any scheduled retry time and the accepted cell measurements in frozen shard order. Each measurement includes its granting attempt, child ID and acceptance time. |

The local executor uses a 30-second renewable lease. It records a cell start before inference and commits the complete eight-arm payload after fresh-forward and hook checks. The parent accepts progress only from the live attempt. An expired attempt leaves accepted rows intact and makes an unfinished cell ambiguous. A safe resume reuses the original execution and takes a fresh attempt token after bounded backoff. An interrupted run with an ambiguous cell can be linked to a fresh run using the rerun endpoint.

Cancellation preserves accepted cells and completed child shards. A queued cancellation before exposure releases the holdout reservation. The inference supervisor enforces cancellation and process budgets, and the subprocess exits when its supervisor disappears. Only a complete join of accepted cells can produce a paired result.

## Worker orchestration

The FastAPI control plane uses the investigation queue. Registration, manual request, UTC schedule and CI all submit the same parent plan. Delivery retains the event ID, actor, trigger, schedule slot, contract digest, candidate, reference, profile and tested commit where applicable. A new scheduled slot or explicit linked rerun produces a fresh execution. A missed interval coalesces into one catch-up with an audited range of earlier slots. Paused slots produce audit records. Scheduled runs can reuse the exact signed fixture for surveillance. Registration enables the same behavior through `reuse_fixture_for_surveillance`. The release policy permits one look per candidate artifact under the frozen contract.

Parent states are queued, preflight, running, reducing and terminal. Track cancellation and infrastructure failure separately from scientific status. Preflight rejects unauthorized requests and records incompatibility for authorized pairs. Run reference, same-reference repeat and candidate as linked child plans. Shard by complete semantic group, retaining every control with its example. CPU workers may process independent shards within aggregate quotas. Serialize model residency on an 8 GB RTX 4060 Laptop GPU. Stage only bounded summaries or encrypted temporary matrices for the second pass. Count both checkpoints, repeats, controls, projection and attention costs. Reject over-budget plans before loading weights. On device loss preserve partial evidence and require explicit replanning for CPU.

Use leases, heartbeats, fencing tokens and a unique accepted attempt per child cell. Retry transient delivery with bounded backoff. After ambiguous inference loss require a linked retry and preserve existing observations. Never retry until a preferred outcome appears. Cancel between cells, terminate orphaned children and prevent late publication. Reduce in stable order from verified accepted attempts only. A future remote executor must provide pinned identity, rights, locality, budget and signed receipts before receiving authorized data. No remote fallback.

## Decision publication

1. Resolve the expected child set and compare its manifest to the accepted attempts. Reject duplicated, unregistered or mislabeled arms.
2. Recheck contract and source status, artifact integrity, runtime proof and group coverage. Record all exclusions before applying [decision rules](regression-contracts.md).
3. Write the report digest and publication event in one transaction. Publish only a verified signature bound to the intended candidate and tested commit.
4. Preserve the original decision when a new review, expiry or revocation changes current eligibility. Mark the check stale and request fresh evidence.

Emit traces for registration, claim, inference, reduction and publication. Track queue age, rejected stale writes, retry counts, missed slots, memory, runtime and evidence expiry per tenant. Keep input text out of traces. On sustained capacity pressure pause low-priority schedules and report missed slots. Never silently reduce a validation sample.

# Continuous verification

## Trigger contract

| Trigger | Stable identity | Selection |
|---|---|---|
| Registration | Registration event and subscription version | Resolve the registered version after the probe reaches a terminal state. |
| Schedule | Subscription version and UTC slot | Snapshot eligible family members at dispatch and persist the selected IDs. |
| CI | Repository, head SHA, workflow run, candidate and required set digest | Require an authorized project binding and pinned artifact. |
| Manual | Tenant, actor, operation and idempotency key | Pin explicit contract and candidate versions. |

A registration and a schedule are separate observations. A repeated delivery of the same event must return its original receipt. Include candidate identity in each child fan-out key when a schedule selects multiple versions. Hold pending events until probe completion or deadline. A deadline with no usable proof yields an explicit unavailable reason.

## Worker orchestration

Keep FastAPI as control plane and reuse the investigation queue. A committed registration writes an outbox event. After probing, resolve active subscriptions against immutable versions. Registration, manual request, UTC schedule and CI all submit the same parent plan. Persist event ID, actor, trigger, schedule slot, contract digest, candidate, reference, profile and tested commit where applicable. Freeze fan-out membership once. Duplicate deliveries return the same receipt. A new scheduled slot or explicit linked rerun produces fresh evidence. Coalesce missed slots to one recorded catch-up and show skipped slots.

Parent states are queued, preflight, running, reducing and terminal. Track cancellation and infrastructure failure separately from scientific status. Preflight rejects unauthorized requests and records incompatibility for authorized pairs. Run reference, same-reference repeat and candidate as linked child plans. Shard by complete semantic group, retaining every control with its example. CPU workers may process independent shards within aggregate quotas. Serialize model residency on an 8 GB RTX 4060 Laptop GPU. Stage only bounded summaries or encrypted temporary matrices for the second pass. Count both checkpoints, repeats, controls, projection and attention costs. Reject over-budget plans before loading weights. On device loss preserve partial evidence and require explicit replanning for CPU.

Use leases, heartbeats, fencing tokens and a unique accepted attempt per child cell. Retry transient delivery with bounded backoff. After ambiguous inference loss require a linked retry and preserve existing observations. Never retry until a preferred outcome appears. Cancel between cells, terminate orphaned children and prevent late publication. Reduce in stable order from verified accepted attempts only. A future remote executor must provide pinned identity, rights, locality, budget and signed receipts before receiving authorized data. No remote fallback.

## Decision publication

1. Resolve the expected child set and compare its manifest to the accepted attempts. Reject duplicated, unregistered or mislabeled arms.
2. Recheck contract and source status, artifact integrity, runtime proof and group coverage. Record all exclusions before applying [decision rules](regression-contracts.md).
3. Write the report digest and publication event in one transaction. Publish only a verified signature bound to the intended candidate and tested commit.
4. Preserve the original decision when a new review, expiry or revocation changes current eligibility. Mark the check stale and request fresh evidence.

Emit traces for registration, claim, inference, reduction and publication. Track queue age, rejected stale writes, retry counts, missed slots, memory, runtime and evidence expiry per tenant. Keep input text out of traces. On sustained capacity pressure pause low-priority schedules and report missed slots. Never silently reduce a validation sample.

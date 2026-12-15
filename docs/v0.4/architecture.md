# Architecture and API contracts

Target design for [Parts 02–10](context.md#part-02). All new operations below are proposed. Existing routes remain authoritative for v0.3 clients.

## Execution boundary

```text
Browser → authenticated FastAPI → immutable plan and queue transaction
                                      ↓
                             external worker lease
                                      ↓
                       isolated inference child process
                                      ↓
                redacted observations and hashed artifacts
                                      ↓
                 trace → run → finding → review → regression
```

The API checks tenant, role, target rights, operation, input dimensions and declared budget. It never loads model weights for a sweep. The worker rechecks rights, revision, device and configuration before inference and verifies cleanup after every attempt. Keep inference inside the existing supervised child. Local inline execution remains available for existing behavioral fixtures.

## Public contracts

| Interface | v0.4 behavior |
|---|---|
| GET /forensics/targets | Add verified architecture, component sites, metrics, device profiles and unavailability reasons to existing target records. No local cache paths. |
| POST /investigations | Preserve creation and idempotency. Permit approved capture-only targets for inspections. |
| POST /investigations/{id}/plans | Accept an additive diagnostic plan version for inspection, sweep and validation. Resolve target metadata server-side. Preserve existing behavioral and intervention decoding. |
| POST /investigations/{id}/runs | Return 202 with run ID and status URL. Reuse existing plan version and optional source run semantics for exact reruns. |
| GET /investigations/{id}/runs/{run} | Return planned, completed, excluded and missing cell counts, terminal outcome, trace and authorized artifact links. Page large results by stable cell order. |
| POST /investigations/{id}/runs/{run}/cancel | Record a tenant-authorized idempotent cancellation request. Return an already terminal run unchanged. |
| GET /investigations/{id}/bundle | Bind export to run_id and its plan version. See [export rules](evidence-and-replay.md). |
| Existing benchmark registration, runs and promotion | Resolve an exact collector version and proof requirements. See [collector matrix](benchmark-collectors.md). |

Treat a new validation plan as a derived experiment with a discovery citation. A rerun reuses the exact frozen plan. Never treat an edited follow-up as reproduction. Update history filters, permission checks, trace expectations and pilot counters with each operation.

## Compatibility and persistence

1. Extend plan parsing by operation and version. Omitted legacy fields must serialize identically. Never recalculate historical fixture digests or rewrite signed references.
2. Persist diagnostic details in versioned plan and result payloads. Store large arrays as access-controlled artifacts with digest, expiry and media type. Persist indexed run progress separately from raw tensors. Use additive migrations for both database engines where indexes or cancellation state are needed.
3. Identify a measurement by tenant, investigation, run, input, repetition, seed, component, layer, token mapping and condition. Include attempt ID for fencing. Use a stable cell ID derived from the frozen selection. Only the accepted attempt contributes to the aggregate.
4. Keep the current POST /forensics/causal-sweep response for legacy clients via a bounded compatibility handler that submits through the queue and waits up to the declared deadline. Persist a linked investigation and return its run reference. On wait expiry return a pending receipt with status URL and document 202 handling before enabling the change. Move the bundled Explorer to direct plan and run submission first.
5. Legacy standalone jobs retain GET support. Reconcile abandoned queued or running records only after ownership loss is established. Mark unknown completion explicitly, release capacity and retain available evidence. Never silently execute a second job.

## Worker failure and observability

- Atomically save the submission receipt, queued run and root span. An identical key and payload returns the existing receipt. Conflicting payloads fail.
- Lease before inference. Check cancellation, lease and remaining budget between cells. On child loss, fence stale writes and retain partial results. On cancellation stop the child, flush committed observations and report unexecuted cells. A deliberate retry creates a new linked run.
- Link submission, claim, inference, capture, intervention, publication and scoring spans by parent ID. Include model revision, operation, cell ID and artifact reference. Keep prompts, raw activations, credentials and large arrays out of span attributes.
- Record queue delay, child runtime, known charges, peak process memory and device memory where measured. Report unavailable, expired and corrupted evidence separately. Restrict raw access at submission, publication, inspection and export.

## Rollout and rollback

Deploy readers and additive storage before producers. Enable trained jobs for a test tenant, then enable the new UI after restart and old-plan checks. Monitor failed controls, abandoned work, missing evidence, queue delay and device exhaustion. Disable new submissions for a failing profile, drain or cancel its jobs and retain new readers. Never restore permissive promotion rules during rollback.

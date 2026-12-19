# Public API, SDK and CI

All routes below are proposed under `/v1`. Keep current unprefixed routes and strict legacy schemas. Publish versioned OpenAPI and JSON Schema, golden request and response fixtures and compatibility tests. Require authenticated scope, idempotency keys on mutations, stable cursors and explicit schema versions.

| Route | Contract |
|---|---|
| POST /model-versions, GET /model-families/{id}/versions, GET /model-versions/{id} | Submit approved snapshot, parents and derivation. Return 202 probe receipt, lineage, fingerprints and capabilities. |
| POST /comparisons/preflight, POST /comparisons, GET /comparisons/{id} | Return metric eligibility, reasons, mapping and budget. Freeze selected pair and dataset for an exploratory 202 run. Page results by stable site and group. |
| POST /findings/{id}/revisions/{rev}/mechanistic-contracts | Server resolves citations, hypothesis and validation plan. Return 201 immutable draft version and digest. Refuse client overrides of source evidence. |
| GET /mechanistic-contracts/{id}/versions/{v}, POST same path with /review, /approve or /retire | Require expected digest, record distinct approver and signed policy. Prevent legacy execution of the new kind. |
| POST /subscriptions, PATCH /subscriptions/{id}, GET /subscriptions | Bind approved contract version, family selector, trigger types, UTC schedule and quotas. Audit enable, pause and replacement. |
| POST /verifications, GET /verifications/{id}, POST /verifications/{id}/cancel or /rerun | Submit contract version, candidate, event identity and optional CI binding. Return 202, run ID and status URL. Rerun creates a linked execution. |
| GET /verifications/{id}/report or /bundle, GET /drift | Return signed JSON, authorized ZIP or paginated history filtered by family, contract, profile and time. Include freshness and omissions. |

Use 403 for denied operations, 404 for invisible objects, 409 for stale digest or conflicting key, 422 for malformed plans and 429 for quota exhaustion. A valid request with incompatible scientific prerequisites gets a recorded result. A transport failure never fabricates one.

## Client contract

**Developer integration.** Provide Python client methods register_version, preflight, compare, verify, wait and verify_bundle. CLI equivalents include `evals compare REF CAND --dataset ID`, `evals verify --contract ID@VERSION --candidate ID --wait --json` and `evals evidence verify BUNDLE --trust-root FILE`. Exit 0 PASS, 1 BLOCK, 2 INSUFFICIENT EVIDENCE, 3 client, timeout or integrity error for verification. Comparison success reports execution only. Provide an operator-installed diagnostic interface with versioned describe, estimate, collect, reduce and verify operations, typed inputs, allowlisted capabilities, timeouts and fixture tests. Never execute uploaded plugin code.

**CI and security.** A pinned GitHub Action submits through a least-privilege identity and polls the trusted service. Bind repository, tenant, tested head, candidate artifact, required contract set and manifest. Recheck head and trust at publication. Fail stale, unsigned, missing, canceled or nonpassing checks. No auto-merge or silent waiver. Keep secrets and local runners isolated from untrusted pull-request code. Publish only redacted summaries and authorized links.

## Example response

Illustrative fields for a completed incompatible comparison follow. Real reports include the identities, signatures and evidence references specified in [architecture](architecture.md).

```json
{
  "schema": "verification.v1",
  "execution": "completed",
  "decision": "INSUFFICIENT EVIDENCE",
  "reasons": ["tokenizer_mismatch", "unverified_hook"],
  "groups": {"planned": 20, "eligible": 0},
  "loss_nats": null,
  "interval_nats": null
}
```

## Integration sequence

An SDK client submits with a stable key and follows the returned status URL. On timeout it retains the receipt. Repeating a request with changed content requires a new key. Validate response schema, signature and candidate binding before interpreting the decision. A missing or unsupported schema is a client error. Persist raw evidence only in authorized stores.

The Action accepts an approved service endpoint, project, candidate ID and pinned contract set. Resolve the tested SHA from the trusted event context. Publish the signed report digest and a redacted link. Treat every nonzero verification exit as a failed required check. Reject a previously passing report if the head or contract set changes. Leave the existing campaign check independent.

An extension declares its version, rights, compatible profiles, resource estimate, typed observation schema and replay tolerance. Run a conformance fixture for determinism, invalid inputs, budget exhaustion and unavailable capabilities. Install through the operator environment and record its digest in the plan.

# Public API, SDK and CI

The v0.5 integrations use the `/v1` routes and retain the existing unprefixed interfaces. The Python package includes the versioned schemas and golden wire fixtures under `share/evals/schemas/v0.5`. Regenerate or check them with `python -m backend.sdk.schemas` or `python -m backend.sdk.schemas --check`. [OpenAPI](../../schemas/v0.5/openapi.json) · [JSON Schema](../../schemas/v0.5/integration.schema.json) · [Golden fixtures](../../schemas/v0.5/golden-integration.json)

| Route | Contract |
|---|---|
| POST /model-versions, GET /projects/{project}/model-families/{family}, GET /model-versions/{id} | Submit the operator-approved snapshot and lineage, then poll the registration event and read capabilities. |
| POST /checkpoint-comparisons/preflight, POST /checkpoint-comparisons, GET /checkpoint-comparisons/{id} | Preflight and freeze the model pair and examples. Read paged observations from `/results`. |
| POST /findings/{id}/revisions/{rev}/mechanistic-contracts | Server resolves citations, hypothesis and validation plan. Return 201 immutable draft version and digest. Refuse client overrides of source evidence. |
| GET /mechanistic-contracts/{id}/versions/{v}, POST same path with /review, /approve or /retire | Require expected digest, record distinct approver and signed policy. Prevent legacy execution of the new kind. |
| POST /subscriptions, PATCH /subscriptions/{id}, GET /subscriptions/{id} | Bind approved contract version, family selector, trigger types, UTC schedule and quotas. Audit enable, pause and replacement. |
| POST /verifications, GET /verifications/{id}, POST /verifications/{id}/cancel or /rerun | Submit contract version, candidate, event identity and optional CI binding. Return 202, run ID and status URL. Rerun creates a linked execution. |
| GET /verifications/{id}/release, GET /verification-trigger-events/{id}/release | Resolve the latest signed publication for the exact single-contract run or CI event. Unpublished decisions return `release_not_published`. |
| GET /release-decisions/{id}, GET /release-decisions/{id}/bundle, GET /release-decisions/{id}/drift | Read current signed decision, authorized offline evidence, or the scoped drift view. |

Use 403 for denied operations, 404 for invisible objects, 409 for stale digest or conflicting key, 422 for malformed plans and 429 for quota exhaustion. A valid request with incompatible scientific prerequisites gets a recorded result. A transport failure never fabricates one.

## Client contract

Use `backend.sdk.EvalsClient` as a context manager. The SDK exposes typed `register_version`, `preflight`, `compare`, `verify`, `wait`, `wait_release`, and `verify_bundle` operations. Pass an idempotency key that is stable for the same submission. Signed verdict verification checks scope, versioned response, publication freshness, and independent public trust.

```powershell
evals register-version registration.json --wait --json
evals compare REF CAND --dataset ID@VERSION --split test --wait --json
evals verify --contract ID@VERSION --candidate ID --wait --json
evals evidence verify BUNDLE --tenant TENANT --trust-root DECISION_TRUST --approval-trust APPROVAL_TRUST --json
```

`compare` also accepts a local JSON comparison plan as `--dataset`. A registered dataset version builds a bounded decoded-text comparison from the selected split. `--preflight` reports eligibility without queuing work. Set `EVALS_DECISION_TRUST_ROOT` or pass `--trust-root` for `verify --wait`. The CLI resolves the contract digest from the immutable version unless `--contract-digest` is provided. A submission without `--wait` returns an acceptance receipt. A timed-out wait returns the receipt and idempotency key to stderr for resumption.

| Verified outcome | Exit |
|---|---:|
| PASS | 0 |
| BLOCK | 1 |
| INSUFFICIENT EVIDENCE | 2 |
| Client, timeout, trust, or integrity error | 3 |

Comparison success reports exploratory execution. The legacy campaign commands retain their existing behavior.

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

## Trusted GitHub status

The supplied workflow runs on manual dispatch from the protected default branch. It installs code from the workflow's exact trusted revision and reads the pull request through GitHub's API. The GitHub job grants `contents: read`, `pull-requests: read`, and `statuses: write`. The required status context is `evals/mechanistic-verification`. [Workflow](../../.github/workflows/mechanistic-verification.yml) · [GitHub commit statuses API](https://docs.github.com/en/rest/commits/statuses) · [GitHub pull request API](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)

Configure the protected `evals-verification` GitHub environment with these values.

- `EVALS_API_URL` is the approved HTTPS service origin. `EVALS_CI_TOKEN` is a secret issued for the dedicated EVALS `ci` role.
- `EVALS_CI_BINDING` is an `ActionBinding` JSON object with the tenant, project, repository, approved head SHA, candidate ID and artifact digest, and exact required contract versions and digests. Configure the matching actor and required-set digest in the service's `EVALS_VERIFICATION_CI_BINDINGS_FILE` authority.
- `EVALS_CI_TRUST` is the separately managed tenant-keyed public decision trust JSON, including revoked key IDs. The release approver publishes through the existing service. The CI actor can submit approved triggers and follow its own trigger publications.

The Action verifies the signature, tenant, project, workflow, head, candidate, artifact, and required run set. The service rechecks its current trust and evidence during the publication read. The Action reads the PR head again immediately before posting the final status. GitHub attaches the status to the tested SHA. The output contains the report digest and an authorized dashboard link. Keep the legacy campaign status independent.

## Operator-installed extensions

The scalar v1 interface has typed `describe`, `estimate`, `collect`, `reduce`, and `verify` operations. The operator registry binds the extension ID, version, source digest, compatible profiles, granted operations, and time limit. Admission checks the estimate against the fixture budget before collection. A separate process runs each approved operation. The conformance report records the extension and fixture digests alongside the admitted plan. The registry is a local trust input for installed code.

```powershell
evals extension check --registry examples/extensions/registry.json --extension mean-example --fixture examples/extensions/fixture.json --json
```

The example exercises repeated observations, invalid input, denied operations, an unavailable profile, budget exhaustion, and a tampered reduction. [Extension fixture and implementation](../../examples/extensions)

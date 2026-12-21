# API Contracts — Governed Reference-to-Derivative Lifecycle

## Existing Endpoints (Verified on `bc5fe29`)
- `POST /findings` (`201`) — Create draft finding / revision (`CONTRACT_WRITE`, `Idempotency-Key`)
- `POST /findings/{id}/revisions/{rev}/reruns` (`202`) — Queue authenticated rerun (`CAMPAIGN_WRITE` or `Role.REVIEWER`, `Idempotency-Key`)
- `POST /findings/{id}/revisions/{rev}/reviews` (`201`) — Submit independent review (`CONTRACT_APPROVE`, blocks `author_id == reviewer_id`, `Idempotency-Key`)
- `POST /findings/{id}/contracts` (`201`), `POST /contracts/{id}/review` (`200`), `POST /contracts/{id}/approve` (`200`)

## Target Unified Endpoints (To Integrate from `codex/v0.5-continuous-verification` + Hardening)
- `POST /mechanistic/contracts` (`201`) — Compile mechanistic contract bound to verified signed source package (`EVALS_CAPITAL_SOURCE_DIR`) and `D` threshold (`0.25` nats).
- `POST /mechanistic/contracts/{id}/approve` (`200`) — Verify Ed25519 approval signature against `EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`, enforce `approver != creator != reviewer`.
- `POST /verification/subscriptions` (`201`) — Create tenant-scoped subscription bound to active mechanistic contract + checkpoint family + quota/expiry.
- `POST /verification/models/register` (`201`) — Register derivative checkpoint and dispatch queued verification runs for matching active subscriptions.
- `GET /verification/runs/{run_id}` (`200`) — Inspect reservation ledger state, group/cell consumption, and paired measurement provenance.

# EVALS — Architecture & Trust Model

## 1. Trust & Identity Boundaries

- **Authentication:** `TokenService` (`backend/core/auth.py`) issues/verifies HMAC-SHA256 bearer tokens binding `tenant_id`, `actor_id`, `role`, and optional `WorkerLease`.
- **RBAC:** `Role.DEVELOPER` (`CONTRACT_WRITE`, `CAMPAIGN_WRITE`, `TENSOR_EXPORT`), `Role.REVIEWER` (`CONTRACT_APPROVE`, `CONTRACT_READ`, plus explicit `rerun_finding` allowance at `app.py:2314`), `Role.VIEWER` (read-only), `Role.WORKER` (`TRIAL_REPORT` bound to single `trial_id`).
- **Tenant Isolation:** Enforced via `assert_tenant_scope` (`backend/core/tenancy.py`) across projects, candidates, contracts, investigations, findings, artifacts, and decisions.

## 2. Implemented vs. Missing Cryptographic Trust

```mermaid
flowchart LR
  Ref["Local Reference ZIP (SHA-256 only, unsigned)"] -->|"Gap: No Ed25519"| SrcPkg["Signed Source Package (HMAC-SHA256 only in bundles.py)"]
  SrcPkg -->|"Gap: No trust root"| Contract["RiskContract Approval (No creator/approver check)"]
  Contract -->|"Gap: No subscription/ledger"| Deriv["Derivative Execution (Modules missing)"]
```

## 3. State Machine: Finding Review & Contract Lifecycle

```mermaid
stateDiagram-v2
  [*] --> DraftFinding: POST /findings
  DraftFinding --> Agreed: POST /findings/{id}/revisions/{rev}/reviews (distinct actor + reproduced rerun)
  Agreed --> DraftContract: POST /findings/{id}/contracts
  DraftContract --> InReview: POST /contracts/{id}/review
  InReview --> ActiveContract: POST /contracts/{id}/approve (CONTRACT_APPROVE)
```

## 4. Guarantees vs. Non-Guarantees

- **Guaranteed today:** Tenant scoping; RBAC permission checks; self-review rejection on `FindingsRegistry.review` (`author_id != reviewer_id`); SHA-256 artifact integrity verification in `ArtifactStore` & `verify_bundle_archive`; HMAC-SHA256 signing of `ReleaseDecision` and bundle manifests.
- **Not guaranteed today:** Asymmetric Ed25519 non-repudiation (`signature.json`), separation between contract creator and approver, subscription enforcement, atomic 10-group reservation consumption, and derivative paired-worker governance gating.

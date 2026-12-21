# EVALS — Implementation-Level Lifecycle Trace

**Repository:** `c:\Evals\Evals`  
**Branch:** `codex/fork-workflow-on-upstream`  
**Commit SHA:** `bc5fe29348bb8d3593acd0557225134bd9d57ebe`  
**Authority:** Observed Python source code in `backend/`. Documentation is secondary.

---

## Summary Call Graph

```text
HTTP Request
  -> security_and_rate_limit_middleware (backend/api/app.py)
  -> _authenticate(request) -> TokenService.verify_token() (backend/core/auth.py)
  -> assert_permission(auth, Permission.*) (backend/core/auth.py:121-127)
  -> _require_idempotency_key(request)
  -> assert_tenant_scope(auth.to_tenant_context(), resource.tenant_id) (backend/core/tenancy.py)
  -> Service / Registry / Store (ControlPlaneStore, FindingsRegistry, ForensicsService, CampaignScheduler)
  -> Worker / ArtifactStore / SQLite or PostgreSQL
```

---

## Stage-by-Stage Implementation Trace

### A. Authenticated Reference Rerun

| Attribute | Observed Implementation |
|---|---|
| **API Routes** | `POST /investigations/{investigation_id}/runs` (`backend/api/app.py:684-690`, status `202`); `POST /findings/{finding_id}/revisions/{revision}/reruns` (`backend/api/app.py:2309-2324`, status `202`); `GET /investigations/{investigation_id}/runs/{run_id}` (`backend/api/app.py:1060`) |
| **Auth & RBAC** | Bearer HMAC-SHA256 token via `TokenService.verify_token` (`backend/core/auth.py`). Requires `Permission.CAMPAIGN_WRITE` (granted to `Role.DEVELOPER`, `Role.ADMIN`; `Role.REVIEWER` is explicitly allowed on `/findings/.../reruns` at `app.py:2314-2315`). |
| **Idempotency** | Mandatory `Idempotency-Key` header via `_require_idempotency_key(request)`. |
| **Core Function** | `queue_investigation_run` (`backend/api/app.py:692-780+`) |
| **Reproducibility & Pinning** | Checks `target.revision == snapshot["requested_revision"]` (`app.py:720-721`), `target.model_id == record["target"]["model_id"]` (`app.py:731-732`), `plan.get("runtime_fingerprint") == (target.runtime_profile or {}).get("fingerprint")` (`app.py:733-734`). Requires `EVALS_INVESTIGATION_WORKER=external` for `intervention` and `diagnostic` operations (`app.py:709-710`). |
| **Linkage** | Stores `"source_run_id": data.get("source_run_id")` and `"submitted_by": str(auth.actor_id)` (`app.py:776-780`). |
| **Worker Execution** | `backend/core/investigation_worker.py` (lease-based execution, `ArtifactStore` / `SqliteArtifactStore` / `S3ArtifactStore`, `RAW_TRACE_RETENTION_DAYS` default `30`). |

### B. Finding Review

| Attribute | Observed Implementation |
|---|---|
| **API Routes** | `POST /findings` (`backend/api/app.py:2142-2214`, status `201`); `GET /findings/{finding_id}` (`app.py:2216-2223`); `GET /findings/{finding_id}/revisions/{revision}/evidence` (`app.py:2225-2263`); `POST /findings/{finding_id}/revisions/{revision}/reviews` (`app.py:2265-2307`, status `201`) |
| **Auth & RBAC** | `POST /findings` requires `CONTRACT_WRITE` (or `Role.ADMIN`/`Role.REVIEWER`). `POST /findings/.../reviews` requires `Permission.CONTRACT_APPROVE` (`Role.REVIEWER`, `Role.ADMIN`). |
| **Self-Review Enforcement** | **Enforced at both API and persistence layers:** `app.py:2275-2276` returns `403 finding_self_review` if `auth.actor_id == finding.author_id`; `FindingsRegistry.review` (`backend/core/findings.py:105-106`) raises `PermissionError` if `finding.author_id == reviewer_id`. |
| **Diagnostic Rerun Check** | On `disposition == "agree"` when `claim.diagnostic_cells` is present (`app.py:2280-2302`), the backend requires at least one retained rerun with `source_run_id == source_id` and `submitted_by == str(auth.actor_id)` that passes `compare_diagnostic_runs(...)` (`status == "reproduced"` and `independent_actor == True`). |
| **Persistence** | `FindingsRegistry` (`backend/core/findings.py:42-160`) using SQLite tables `finding_revisions`, `finding_reviews`, and `idempotency_records`. Revisions are strictly append-only (`finding.revision == previous.revision + 1`). |
| **Gap** | Reviews are NOT cryptographically signed (no Ed25519 signature field on `FindingReview`), and `FindingReviewRequest` (`findings.py:21-23`) has `disposition` + `rationale` only (no `expires_at` field on `FindingReviewRequest`). |

### C. Signed Source Package

| Attribute | Observed Implementation |
|---|---|
| **API Route** | `GET /investigations/{investigation_id}/bundle` (`backend/api/app.py:1833-1965`) |
| **Core Functions** | `build_investigation_bundle`, `bundle_archive`, `sign_bundle_manifest`, `verify_manifest_signature`, `verify_bundle_archive` (`backend/core/bundles.py:27-170`) |
| **Signing Mechanism** | **Symmetric HMAC-SHA256 only** (`sign_bundle_manifest` using `EVALS_BUNDLE_SIGNING_SECRET`, `app.py:1946-1948`). |
| **Gap** | **No Ed25519 asymmetric signing, no `signature.json` detached signature, no `source_eligibility.json`, no `EVALS_CAPITAL_SOURCE_DIR` or `EVALS_CAPITAL_SOURCE_TRUST_FILE` support.** |

### D. Contract Approval

| Attribute | Observed Implementation |
|---|---|
| **API Routes** | `POST /findings/{finding_id}/contracts` (`app.py:2326-2383`); `POST /contracts` (`app.py:2437-2477`); `POST /contracts/{contract_id}/review` (`app.py:2479-2505`); `POST /contracts/{contract_id}/approve` (`app.py:2507-2533`) |
| **Core Functions** | `compile_contract`, `compile_contract_from_finding`, `submit_contract_for_review`, `approve_contract` (`backend/core/contracts.py:203-295`) |
| **RBAC** | `Permission.CONTRACT_WRITE` to create/review; `Permission.CONTRACT_APPROVE` (`Role.REVIEWER`, `Role.ADMIN`) to approve. |
| **Immutability** | `approve_contract` (`contracts.py:279-294`) rejects `active`/`retired` contracts (`ContractImmutabilityError`). |
| **Gaps** | 1. **No separation of duties between contract creator and approver** (`app.py:2507-2533` does not check `auth.actor_id != contract.created_by` or `!= finding_review.reviewer_id`). 2. **No Ed25519 approval signature or `EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`.** 3. No binding to `D = 0.25` nats loss test, planned looks, or calibration digest. |

### E. Model Registry

| Attribute | Observed Implementation |
|---|---|
| **Configuration** | `EVALS_MODEL_REGISTRY_PATH` read in `configured_forensics()` (`backend/api/app.py:3027-3057`) |
| **Core Functions** | `read_approved_checkpoints`, `resolve_approved_checkpoint`, `ModelRegistry` (`backend/core/model_registry.py`) |
| **Enforcement** | Verifies checkpoint file digests and tokenizer/config revisions against `HF_HUB_CACHE` when loading `ForensicsTarget`. |
| **Gap** | `RiskContract` (`backend/schemas/entities.py`) does not bind to `ApprovedCheckpoint` digests; `Campaign` binds to `CandidateManifest` (`POST /candidates`) rather than `ForensicsTarget` / `ModelRegistry`. |

### F. Subscription & G. Reservation Ledger & H. Derivative Verification

| Lifecycle Stage | Observed Implementation Status |
|---|---|
| **F. Subscription** | **Missing.** Zero subscription endpoints, tables, or enforcement checks exist in `backend/api/app.py` or `backend/core/`. |
| **G. Reservation Ledger** | **Missing.** No backend exposure/reservation ledger exists in `c:\Evals\Evals\backend\`. Only the standalone local SQLite file `local-review-ledger.sqlite` exists inside `C:\Evals\gpt2-controlled-derivative-review\reference-evidence\`. |
| **H. Derivative Verification & Execution** | **Missing.** `backend.core.paired_inference`, `backend.core.paired_verification_worker`, `backend.core.source_eligibility`, `EVALS_CAPITAL_SOURCE_DIR`, `EVALS_CAPITAL_SOURCE_TRUST_FILE`, `EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`, and `EVALS_PAIRED_CONTROL_DIR` (referenced in `gpt2-controlled-derivative-review/test_derivative_development.py`) do **not** exist in `c:\Evals\Evals\backend\`. |

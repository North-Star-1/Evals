# EVALS — Governance & Implementation Gap Analysis

**Scope:** `c:\Evals\Evals` (`bc5fe29348bb8d3593acd0557225134bd9d57ebe`) evaluated against the authenticated, cryptographically verifiable reference-to-derivative lifecycle.

---

## P0 Gaps (Blockers: Unauthorized Execution, Forged Governance, or Invalid Evidence)

### GAP-P0-01: Missing Derivative Verification, Source Eligibility, and Paired Worker Modules
- **Description:** Modules referenced by `gpt2-controlled-derivative-review/test_derivative_development.py` (`backend.core.source_eligibility`, `backend.core.paired_inference`, `backend.core.paired_verification_worker`) and env vars (`EVALS_CAPITAL_SOURCE_DIR`, `EVALS_CAPITAL_SOURCE_TRUST_FILE`, `EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`, `EVALS_PAIRED_CONTROL_DIR`) do not exist in `c:\Evals\Evals\backend\`.
- **Source Evidence:** `Select-String` across `backend/core/*.py` and `backend/api/app.py` returned 0 matches for all four env vars; files absent from `backend/core/`.
- **Consequence:** End-to-end derivative verification and execution cannot run against the repository.
- **Blocks Experiment:** **Yes.**

### GAP-P0-02: Missing Subscription & Atomic Reservation Ledger
- **Description:** No backend subscription entity, API endpoints, or atomic group/cell reservation ledger exist in `backend/core/` or `backend/api/app.py`.
- **Source Evidence:** Search for `subscription|reservation` in `backend/core/*.py` and `backend/api/app.py` returned 0 matches.
- **Consequence:** Cannot enforce dataset exposure limits, prevent duplicate/concurrent consumption, or bind derivative runs to pre-committed 10-group reservations.
- **Blocks Experiment:** **Yes.**

### GAP-P0-03: No Asymmetric (Ed25519) Source Package Signing or Trust Root
- **Description:** `backend/core/bundles.py:27-42` and `backend/api/app.py:1946-1948` only support symmetric HMAC-SHA256 (`EVALS_BUNDLE_SIGNING_SECRET`). No Ed25519 signing, `signature.json`, `source_eligibility.json`, or public-key trust file (`EVALS_CAPITAL_SOURCE_TRUST_FILE`) exists.
- **Consequence:** Any holder of the shared HMAC secret can forge a bundle; independent third-party verification against a public key is impossible.
- **Blocks Experiment:** **Yes.**

### GAP-P0-04: Contract Approval Lacks Separation of Duties & Cryptographic Binding
- **Description:** `POST /contracts/{contract_id}/approve` (`backend/api/app.py:2507-2533`) checks `Permission.CONTRACT_APPROVE` but does not enforce `auth.actor_id != contract_creator` or `!= finding_review.reviewer_id`, nor does it verify an Ed25519 approval signature (`EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`).
- **Consequence:** An actor with `ADMIN` role (or a `REVIEWER` who also holds `CONTRACT_WRITE`) could approve their own contract without an independent signature.
- **Blocks Experiment:** **Yes.**

---

## P1 Gaps (Security, Reproducibility, or Provenance Weaknesses)

### GAP-P1-01: Finding Reviews Lack Cryptographic Signatures and Expiry
- **Description:** `FindingReviewRequest` (`backend/core/findings.py:21-23`) has `disposition` and `rationale` only; `FindingReview` has no `expires_at` or Ed25519 signature.
- **Consequence:** Stale reviews cannot automatically expire at the database/API level without external policy, and review records rely solely on DB integrity.
- **Blocks Experiment:** Partial (review endpoint works, but expiry & signature requirements in the handoff cannot be stored natively).

### GAP-P1-02: `RiskContract` Not Bound to `ModelRegistry` Approved Checkpoints
- **Description:** `RiskContract` (`backend/schemas/entities.py`) and `Campaign` (`backend/api/app.py:2535`) bind to `CandidateManifest`, whereas `ForensicsService` (`app.py:3027`) loads `EVALS_MODEL_REGISTRY_PATH`.
- **Consequence:** No unified server-side check prevents model checkpoint substitution between mechanistic contract approval and campaign/trial execution.
- **Blocks Experiment:** **Yes** for automated registry-to-contract enforcement.

---

## P2 Gaps (Reliability & Operational Completeness)

### GAP-P2-01: In-Memory Stores Reset on Process Restart
- **Description:** `CampaignScheduler`, `ReleaseDecision` store (`decisions_store` in `app.py`), and `ArtifactStore` (unless `EVALS_INVESTIGATION_ARTIFACT_STORE=s3` or `SqliteArtifactStore` is used) are process-local.
- **Consequence:** Decisions and campaign states are lost across restarts unless backed by SQLite/PostgreSQL.

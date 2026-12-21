# Architecture Decisions Record (ADR) — Unified Governance Lifecycle

## ADR-001: Unify v0.5 Continuous Verification onto Active Control Plane
- **Decision:** Integrate the `codex/v0.5-continuous-verification` modules (`source_eligibility`, `mechanistic_contracts`, `mechanistic_lifecycle`, `verification_subscriptions`, `registration_dispatch`, `verification_holdout`, `paired_inference`, `paired_verification_worker`) with `ControlPlaneStore`, `FindingsRegistry`, and `ModelRegistry` rather than creating duplicate services.
- **Rationale:** Avoids parallel entity models and preserves backward compatibility with existing Parts 1–20 APIs.

## ADR-002: Ed25519 Asymmetric Trust Roots with Domain Separation
- **Decision:** Use Ed25519 signatures with canonical JSON serialization (`_canonical_json_bytes`), SHA-256 manifest/artifact digests, explicit `key_id`, `purpose` domain tags (`evals.source_eligibility.v1`, `evals.mechanistic_approval.v1`, `evals.finding_review.v1`), and external trust files (`EVALS_CAPITAL_SOURCE_TRUST_FILE`, `EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`) supporting key rotation and revocation.
- **Rationale:** Symmetric HMAC (`bundles.py`) cannot provide independent non-repudiation; embedding public keys inside untrusted ZIPs is explicitly rejected.

## ADR-003: Strict Non-Bypassable Separation of Duties
- **Decision:** Enforce `author_id != reviewer_id != contract_creator_id != approver_id` in backend service and persistence layers, even for `Role.ADMIN`.
- **Rationale:** Prevents privilege escalation where an admin or dual-role user self-reviews or self-approves a governed derivative run. Note: Distinct `actor_id`s are necessary but insufficient to prove distinct humans without external IdP/SSO attestation.

## ADR-004: Atomic Database Transactions for Subscriptions & Reservations
- **Decision:** Enforce group/cell reservations using SQLite `BEGIN IMMEDIATE` / PostgreSQL row-level transactions with unique constraints on `(run_id, group_id)` and `(subscription_id, group_id, identity_key)` derived dynamically from the frozen plan.
- **Rationale:** Process-local locks cannot prevent double consumption across external workers.

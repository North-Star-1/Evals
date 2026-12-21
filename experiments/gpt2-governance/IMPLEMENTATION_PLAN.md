# Implementation Plan — Phases 2–10

## Dependency Graph

```text
Phase 2 (Ed25519 Trust & Signing)
  ├──► Phase 3 (Independent Reviews & Contract Approvals)
  ├──► Phase 4 (Unified Model Registry & Checkpoint Binding)
  └──► Phase 5 (Subscriptions & Atomic Reservation Ledger)
         └──► Phase 6 (Central Execution Authorization Gate)
                ├──► Phase 7 (Source Eligibility & Paired Verification Worker)
                └──► Phase 8 (Durable Persistence & Migrations)
                       └──► Phase 9 (TDD Negative-Path & Concurrency Suite)
                              └──► Phase 10 (Executable PowerShell Runbook)
```

## Phase Breakdown (Pending Approval Before Code Edits)
- **Phase 2:** Add Ed25519 trust loader, key rotation/revocation, domain-separated `SignatureEnvelope` (`source_eligibility`, `finding_review`, `mechanistic_approval`), and preserve legacy HMAC compatibility.
- **Phase 3:** Extend `FindingReview` (signed, `expires_at`, `comparison_run_ids`) and `MechanisticContract` (creator != approver != reviewer, even for `ADMIN`, immutable digest binding).
- **Phase 4:** Bind `RiskContract` / `MechanisticContract` to `ApprovedCheckpoint` digests (`EVALS_MODEL_REGISTRY_PATH`) and re-verify file hashes at worker load time.
- **Phase 5:** Persist `VerificationSubscription` and atomic `HoldoutReservation` / `ReservationIdentity` in SQLite/PostgreSQL (`BEGIN IMMEDIATE` + unique constraints, dynamic group/cell count from frozen plan).
- **Phase 6:** Implement central `authorize_derivative_execution` gate called by both API dispatch and `PairedVerificationWorker`.
- **Phase 7:** Integrate/harden `source_eligibility`, `paired_inference`, and `paired_verification_worker` (`EVALS_CAPITAL_SOURCE_DIR`, `EVALS_PAIRED_CONTROL_DIR`) without executing the actual GPT-2 derivative.
- **Phase 8:** Ensure `CampaignScheduler`, `ReleaseDecision`, and `ArtifactStore` persist durably across restarts with safe schema migrations.
- **Phase 9–10:** Run TDD red-green suite for all 19 security/concurrency scenarios and update PowerShell runbook scripts.

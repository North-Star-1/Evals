# EVALS — Security & Negative-Path Test Matrix

| Scenario | Expected Behavior | Actual Enforcement Location | Existing Test Coverage | Verified? | Severity if Absent |
|---|---|---|---|---|---|
| Unauthenticated evaluation request | `401 unauthorized` | `_authenticate(request)` (`app.py`) | Yes (`test_control_plane_api.py`, `test_evidence_api.py`, `test_decisions_api.py`) | Verified in Parts 9–12 | P0 |
| Unauthorized reviewer (Developer/Viewer) | `403 forbidden` | `assert_permission(auth, Permission.CONTRACT_APPROVE)` (`app.py:2270`) | Yes (Part 16 tests) | Verified in Part 16 | P0 |
| Self-review attempt (`author_id == reviewer_id`) | `403 finding_self_review` | `app.py:2275-2276` & `FindingsRegistry.review` (`findings.py:105-106`) | Yes (Part 16 tests) | Verified in Part 16 | P0 |
| Unauthorized contract approver | `403 forbidden` | `assert_permission(auth, Permission.CONTRACT_APPROVE)` (`app.py:2510`) | Yes (`test_contract_api.py`) | Verified | P0 |
| Same-person contract creation & approval | `403` separation-of-duties error | **Absent** (`app.py:2507-2533` does not compare `actor_id` vs creator/reviewer) | Missing | Not verified | P0 |
| Modified reference evidence / artifact | `422 evidence_integrity_error` | `ArtifactStore.get_artifact` (`evidence.py`) & `verify_bundle_archive` (`bundles.py:161-162`) | Yes (`test_evidence_verifier.py`, `test_evidence_api.py`) | Verified in Part 10 | P0 |
| Invalid source package signature | Reject with `422`/`400` | HMAC-only in `verify_manifest_signature` (`bundles.py:36-42`); **Ed25519 absent** | Partial (HMAC only) | Partial | P0 |
| Untrusted signing key | Reject unknown `key_id` | **Absent** (`EVALS_CAPITAL_SOURCE_TRUST_FILE` not implemented) | Missing | Not verified | P0 |
| Missing artifact | `404` / `422` (`ArtifactNotFoundError`) | `DeterministicVerifier.verify_stored_evidence` (`evidence.py`) | Yes (`test_evidence_verifier.py`) | Verified in Part 10 | P0 |
| Mismatched package digest | `ValueError` ("Bundle manifest digest mismatch") | `verify_bundle_archive` (`bundles.py:143-144`) | Yes (bundle tests) | Verified | P0 |
| Modified approved contract | `409 contract_lifecycle_conflict` (`ContractImmutabilityError`) | `approve_contract` (`contracts.py:281-284`) | Yes (`test_contract_compiler.py`) | Verified | P0 |
| Unapproved contract in campaign | `409` (`CampaignNotApprovedError`) | `CampaignScheduler.create_campaign` (`scheduler.py`) | Yes (`test_worker_scheduler.py`) | Verified in Part 9 | P0 |
| Revoked or expired contract | Reject execution | `retire_contract` (`contracts.py:297-303`); **expiry not on contract** | Partial | Partial | P1 |
| Unregistered / unpinned model | Reject (`unavailable_reason` or `INSUFFICIENT EVIDENCE`) | `configured_forensics` (`app.py:3027-3057`) & `ReleaseGateEvaluator` (`release_gate.py`) | Yes (`test_release_gate.py`) | Verified in Part 11 | P0 |
| Model revision substitution | Reject mismatch vs frozen plan | `queue_investigation_run` (`app.py:720-721`, `731-732`) | Yes | Partial (not bound to `RiskContract`) | P0 |
| Missing / revoked / expired subscription | Reject execution | **Absent** (no subscription module) | Missing | Not verified | P0 |
| Missing / expired / duplicate / replayed / concurrent reservation | Atomic reject | **Absent** (no backend reservation ledger) | Missing | Not verified | P0 |
| Source-to-derivative provenance mismatch | Reject execution | **Absent** (`paired_verification_worker` missing) | Missing | Not verified | P0 |
| Direct execution / worker governance bypass | Reject without lease/token | `Role.WORKER` scoped to `trial_id` (`app.py:644-652`) | Yes (`test_campaign_orchestrator_api.py`) | Verified in Part 9 | P0 |

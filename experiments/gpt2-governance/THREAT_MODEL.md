# Threat Model — Governed Reference-to-Derivative Lifecycle

| Threat | Attack Vector | Mitigation |
|---|---|---|
| **T1: Forged Source Package** | Attacker crafts `bundle.zip` + `signature.json` with self-generated Ed25519 key | Reject any key not present and active (non-revoked, non-expired) in `EVALS_CAPITAL_SOURCE_TRUST_FILE`; verify `manifest_digest` and all member SHA-256 hashes without extracting ZIP |
| **T2: Cross-Context Signature Replay** | Replay a valid `source_eligibility` signature as a contract approval or across tenants | Include `purpose`, `tenant_id`, `project_id`, `finding_id`, `revision`, and `review_id` in canonical signed payload |
| **T3: Self-Review / Self-Approval / Admin Bypass** | Same actor (or `ADMIN`) authors finding, submits review, creates contract, and approves | Enforce `len({author_id, reviewer_id, creator_id, approver_id}) == 4` (or distinct `reviewer_id` & `approver_id`) regardless of `Role.ADMIN` |
| **T4: TOCTOU Model Substitution** | Swap checkpoint weights or mutable alias between contract approval and worker execution | Bind contract to immutable `checkpoint_digest` + `file_digests`; worker re-verifies SHA-256 of safetensors/config/tokenizer at load time |
| **T5: Double Consumption / Race on Holdout Groups** | Two concurrent workers claim or score the same holdout group/cell | Atomic DB transaction (`BEGIN IMMEDIATE` / `SELECT FOR UPDATE`) + unique reservation constraints; claim requires `first_access_at` commit |
| **T6: Direct Worker / API Governance Bypass** | Caller invokes worker or execution endpoint directly without preflight/reservation | Central server-side `authorize_derivative_execution` gate enforced inside both API dispatch and `PairedVerificationWorker.claim/execute` |

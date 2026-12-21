# Phase 0 — Audit Validation Report

**Checked-out Branch:** `codex/fork-workflow-on-upstream` (`bc5fe29348bb8d3593acd0557225134bd9d57ebe`)  
**Uncommitted Changes:** Untracked `experiments/` only (`git status -s`).  
**Adjacent Worktree / Branch Discovered:** `codex/v0.5-continuous-verification` (`710e804`, prunable worktree `C:/Users/ishaa/.codex/worktrees/evals-v05/Evals`).

---

## 1. Validation of Previous Audit Findings

1. **Missing v0.5 Modules on `bc5fe29` (Confirmed on Checked-Out Branch, Found on `codex/v0.5-continuous-verification`):**
   - On `bc5fe29`, `backend.core.source_eligibility`, `backend.core.paired_inference`, `backend.core.paired_verification_worker`, `backend.core.mechanistic_contracts`, `backend.core.mechanistic_lifecycle`, `backend.core.verification_subscriptions`, `backend.core.registration_dispatch`, and `backend.core.verification_holdout` do **not** exist.
   - **Critical Discovery:** All 9 modules **do exist** in the same repository on branch `codex/v0.5-continuous-verification` (`710e804`), along with `EVALS_CAPITAL_SOURCE_DIR`, `EVALS_CAPITAL_SOURCE_TRUST_FILE`, `EVALS_MECHANISTIC_APPROVAL_TRUST_FILE`, and `EVALS_PAIRED_CONTROL_DIR`.
2. **Does `POST /findings/{id}/revisions/{rev}/reruns` Execute or Just Record?**
   - Verified via call graph (`app.py:2309-2324` → `queue_investigation_run` `app.py:692-809` → `store.accept_investigation_run` → `InvestigationWorker.claim` / `execute` `investigation_worker.py:133-160`).
   - It **queues a real execution job** in `investigation_runs`. For `intervention` and `diagnostic` operations, `app.py:709-710` requires `EVALS_INVESTIGATION_WORKER=external`, so an external `InvestigationWorker` process claims and runs it.
3. **Contract Approval Separation of Duties on `bc5fe29` (Confirmed Gap):**
   - `POST /contracts/{contract_id}/approve` (`app.py:2507-2533`) checks `Permission.CONTRACT_APPROVE` only; it does not enforce `auth.actor_id != creator` or `!= reviewer`.
4. **GPT-2 Reference Evidence (`C:\Evals\gpt2-controlled-derivative-review\reference-evidence`):**
   - Unmodified; `verify_reference.py` passed read-only (`160` arm measurements, `6.20556869506836` nats, `derivative_executions: 0`, `independent_review_pending: true`).

---

## 2. Validated Path Forward

Rather than re-inventing parallel modules on `bc5fe29`, Phase 1–10 should **integrate and harden** the v0.5 continuous verification architecture (`codex/v0.5-continuous-verification` @ `710e804`) onto the active branch (or unify them cleanly), closing any remaining gaps (e.g., admin bypass prevention, TOCTOU model checks, SQLite/Postgres durability for `CampaignScheduler`/`ReleaseDecision`, and full negative-path test coverage).

# What Was Done and Why

## 1. What We Did (Phase 0 & Phase 1)
1. **Validated the Repository & Git State (Phase 0):**
   - Inspected all local/remote branches, worktrees, and adjacent folders in `c:\Evals`.
   - **Key Finding:** While the currently checked-out branch `codex/fork-workflow-on-upstream` (`bc5fe29`) lacks the v0.5 continuous verification modules (`source_eligibility`, `mechanistic_contracts`, `mechanistic_lifecycle`, `verification_subscriptions`, `registration_dispatch`, `verification_holdout`, `paired_inference`, `paired_verification_worker`), all 9 modules **already exist** in the same repository on branch `codex/v0.5-continuous-verification` (`710e804`).
   - Verified the rerun call graph (`POST /findings/{id}/revisions/{rev}/reruns` → `queue_investigation_run` → `store.accept_investigation_run` → `InvestigationWorker`), confirming it queues real worker-executed runs (requiring `EVALS_INVESTIGATION_WORKER=external` for `intervention`/`diagnostic`).
   - Re-verified `C:\Evals\gpt2-controlled-derivative-review\reference-evidence` read-only via `verify_reference.py` (`160` arms, `6.20556869506836` nats, unmodified).
2. **Specified the Unified Governance Architecture (Phase 1):**
   - Authored `AUDIT_VALIDATION.md`, `ARCHITECTURE_DECISIONS.md`, `THREAT_MODEL.md`, `IMPLEMENTATION_PLAN.md`, `API_CONTRACTS.md`, and `DATABASE_MIGRATIONS.md` under `experiments/gpt2-governance/`.

## 2. Why We Stopped Before Editing Production Code
- Per the execution protocol ("Begin with Phase 0 and Phase 1. Present your validated findings and implementation plan before proceeding with architectural changes"), we did not modify `backend/` yet so you can approve integrating/hardening `codex/v0.5-continuous-verification` (`710e804`) onto the active branch before Phase 2–10 implementation begins.

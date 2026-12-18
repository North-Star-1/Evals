# EVALS v0.4.1 | Release Evidence

**Status:** In progress on branch `codex/v0.4.1-scientific-credibility` (2026-12-16).

## 1. Phase 1 — Baseline Verification Results

| Check | Command | Result | Environment & Notes |
|---|---|---|---|
| Frontend & Shared | `bun test frontend/tests/ shared/tests/` | **84 passed, 0 failed** | Bun `1.3.14`, Windows x64 |
| Synthetic Reference | `.venv311\Scripts\python.exe -m backend.core.reference_suite` | **16/16 passed** | `.venv311` Python `3.11.9` |
| Backend Default | `.venv311\Scripts\python.exe -m pytest -q -rs backend/tests/` | **676 passed, 17 skipped** | Skips: Playwright (5), Postgres (3), OTel (1), GPT-2 env (5), Qwen env (3) |
| Trained GPT-2 | `EVALS_TEST_TRAINED_GPT2=1 EVALS_TEST_V04_REFERENCE=1 pytest ... -k "not qwen"` | **26 passed, 3 deselected** | `openai-community/gpt2` (`607a30d783dfa663caf39e06633721c8d4cfcd7e`), CPU float32 |
| Trained Qwen | — | **Pending local cache staging** | `Qwen/Qwen2.5-0.5B` (`060db6499f32faf8b98477b0a26969ef7d8b9987`) not present in local HF cache |

## 2. Phase 2–4 — Persistent Review & Human Verification Status

- Persistent review environment setup: **Configured** via `scripts/setup_review_env.py` (`data/review-env/evals_review.db`, pinned GPT-2 registered, separate `author` & `reviewer` identities, `review-capitals` dataset & reference investigation seeded).
- Independent human review (Gate 4): **Pending genuine human reviewer**.
- External ML engineer pilot: **Pending real participant execution**.

## 3. Phase 5 — v0.4.1 Scientific Credibility Verification

| Check | Command | Result | Notes |
|---|---|---|---|
| Frontend & Shared | `bun test frontend/tests/ shared/tests/` | **85 passed, 0 failed** | Includes `explorer.test.mjs` epistemic label & axis test |
| Synthetic Reference | `.venv311\Scripts\python.exe -m backend.core.reference_suite` | **16/16 passed** | Unchanged synthetic protocol coverage |
| Backend Full Suite | `.venv311\Scripts\python.exe -m pytest -q -rs backend/tests/` | **683 passed, 17 skipped** | Includes 7 new `test_v041_causal_credibility.py` tests; 0 failures |
| Trained GPT-2 Reference | `EVALS_TEST_TRAINED_GPT2=1 EVALS_TEST_V04_REFERENCE=1 pytest backend/tests/test_v04_reference.py -k gpt2` | **1 passed, 1 deselected** | Post-edit end-to-end discovery + 10-group validation on CPU float32 (34.60s) |

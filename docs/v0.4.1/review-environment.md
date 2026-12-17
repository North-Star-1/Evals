# EVALS v0.4.1 | Persistent Review Environment

## 1. Purpose

Phase 2 requires a persistent, non-ephemeral review environment where reference investigations, frozen plans, measurements, traces, artifact digests, and linked reruns survive API/worker restarts and are accessible via browser with separate author and reviewer identities.

## 2. Configuration

- **Database:** `EVALS_DB_PATH=data/review-env/evals_review.db` (SQLite persistent storage, gitignored).
- **Artifact Store:** `EVALS_INVESTIGATION_ARTIFACT_STORE=sqlite` (or `local` under `data/review-env/artifacts/`).
- **Model Registry:** `EVALS_MODEL_REGISTRY_PATH=data/review-env/model_registry.json` containing pinned checkpoints for `author` and `reviewer` tenant access.
  - `openai-community/gpt2` pinned at `607a30d783dfa663caf39e06633721c8d4cfcd7e` (verified in local HF cache).
  - `Qwen/Qwen2.5-0.5B` pinned at `060db6499f32faf8b98477b0a26969ef7d8b9987` (registered when staged in `HF_HUB_CACHE`).
- **Identities (Non-Privileged Test/Review Personas):**
  - `author` (`Role.DEVELOPER`): creates investigations, freezes plans, submits discovery & validation runs.
  - `reviewer` (`Role.REVIEWER`): independently reopens investigations, inspects held-out groups, executes linked reruns, and records agreement/disagreement/inconclusive decisions.
- **External Worker:** Run `.venv311\Scripts\python.exe -m backend.core.investigation_worker` as a separate OS process sharing `EVALS_DB_PATH` and `EVALS_MODEL_REGISTRY_PATH` with the FastAPI server (`uvicorn backend.api.app:create_app --factory`).

## 3. Bootstrap & Verification

Run `scripts/setup_review_env.py` to initialize `data/review-env/`, register pinned checkpoints, seed the reference GPT-2 investigation (discovery + held-out validation + evidence digests), and output reviewer tokens and browser URLs (`/app/#investigations`).

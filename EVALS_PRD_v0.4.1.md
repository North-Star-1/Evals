# EVALS v0.4.1 | Scientific Credibility & Release Validation

**Status:** Execution plan approved · Branch `codex/v0.4.1-scientific-credibility` · Based on `main` (`af7c8cc`)

## 1. Problem Statement

v0.4 established multi-model forensics, durable diagnostic sweeps, held-out validation plans, and evidence-linked findings. However, independent audit and the reference GPT-2 run exposed critical scientific and operational gaps:

1. **Trivial Final-Layer Output Restoration:** The GPT-2 reference run selected `residual` layer 11 at the final prompt token (`token 4`, `" is"`). All 10 patched scores exactly matched clean scores, and all 10 matched random controls (earlier tokens at layer 11) exactly matched changed scores. Because layer 11 residual at the final token feeds directly into `ln_f` + `lm_head`, patching it overwrites the output state directly without testing any intermediate mechanism.
2. **Incomplete Causal Controls & Sensitivity:** Validation only tests forward patching (`changed -> clean` via donor) against a single random-position control. It lacks causally comparable negative controls (e.g., non-final-layer or upstream-reachable controls), reverse patching / bidirectional interventions (`clean -> changed` / sufficiency vs. necessity), and intervention sensitivity analysis (ablation, noise/scale perturbation).
3. **Statistical & Hypothesis Rigor:** Discovery search size (number of cells tested) and selection history are not systematically carried into validation; validation hypotheses and stopping rules are not explicitly frozen before execution; multiple comparisons across sites/metrics are not corrected; independent-group uncertainty reporting needs clearer dispersion/sample-size diagnostics; and normalized restoration can obscure small absolute effects if raw deltas are not co-reported prominently.
4. **Evidence & Explorer Epistemology:** `L0`–`L5` levels and UI labels can conflate intervention support, statistical replication, independent reproduction, and reviewer approval. Explorer panels need explicit separation so observational or trivial output-restoration runs cannot be labeled as mechanism localization.
5. **Artifact & Retention Security:** Bundles currently use SHA-256 file manifests without cryptographic HMAC/keyed signatures, and sensitive activation retention/export controls need stricter enforcement and auditability.
6. **Empirical Compute & Memory Estimation:** Preflight budget estimation relies on static arithmetic formulas rather than empirically calibrated runtime and RSS measurements.
7. **Persistent Review & Pilot Readiness:** Reference investigations previously ran in ephemeral test databases. A persistent review environment with separate author/reviewer identities, pinned checkpoints, and prepared pilot materials is required for genuine human Gate 4 sign-off and external pilot execution.

## 2. Scope & Boundaries

### In Scope (v0.4.1)
- **Phase 1:** Independent verification of v0.4 baseline (`676 passed, 17 skipped` default pytest, `26 passed` trained GPT-2, `84 passed` Bun, `16 passed` synthetic reference).
- **Phase 2:** Persistent SQLite/artifact review environment (`data/review-env/`), external worker configuration, pinned checkpoint registration, separate author/reviewer identities, and persistent reference investigations.
- **Phase 3 & 4:** Human review instructions, verification checklists, and external ML engineer pilot materials (leaving actual human decisions pending).
- **Phase 5 (Items 21–35):** Scientific credibility upgrades across `forensics_adapter.py`, `diagnostic_experiments.py`, `forensics_scoring.py`, `finding_evidence.py`, `bundles.py`, `forensics_budget.py`, `api/app.py`, and `frontend/src/explorer.js`.

### Out of Scope (Deferred to v0.5+)
- Cross-checkpoint comparison (`v0.5`).
- Continuous regression contracts & CI/CD integration (`v0.5`).
- Fine-grained individual head/neuron editing and full circuit discovery (`v0.5`/`v0.6`).
- Fabricating human sign-off or pilot participant outcomes.

## 3. Success Criteria

- Trivial final-layer output restoration (final layer + residual + final prompt token) is automatically detected, flagged as `output_state_restoration`, and blocked from receiving `L3` mechanism-localization support.
- Validation supports causally comparable negative controls, bidirectional (forward + reverse) interventions, and sensitivity analysis.
- Discovery search size, selection history, frozen hypotheses/stopping rules, multiple-comparison corrections (Bonferroni / Benjamini-Hochberg), absolute effects alongside restoration, and separated epistemological axes are persisted and exposed in API, bundle exports, and Explorer UI.
- Bundles include HMAC-SHA256 signed manifests with offline verification.
- Sensitive activation retention and tensor export controls enforce explicit scope/expiry and audit logging.
- Empirical compute/memory estimation calibrates preflight estimates against observed worker measurements.
- Backward compatibility with v0.4 plans, runs, and bundles is preserved.

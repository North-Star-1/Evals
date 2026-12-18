# EVALS v0.4.1 | Acceptance Tests

| Case | Requirement | Verification Criteria |
|---|---|---|
| **V041-01** | Trivial final-layer output restoration detection (21, 22) | Patching `residual` at `layer = num_layers - 1` and `token_index = prompt_len - 1` sets `trivial_output_restoration = True` and `localization_class = "output_state_restoration"`. `assess_evidence` blocks `L3` mechanism support. |
| **V041-02** | Causally comparable negative controls (23) | Controls at `layer == num_layers - 1` with `random_position < prompt_len - 1` are flagged `control_causally_reachable = False` (`non_causal_control`). Controls at earlier layers report `control_causally_reachable = True`. |
| **V041-03** | Reverse patching & bidirectional interventions (24) | Validation with `bidirectional=True` records `reverse_patched` and `reverse_effect`, and evaluates `bidirectional_consistent`. |
| **V041-04** | Intervention sensitivity analysis (25) | Validation with `sensitivity_scales=[0.0, 0.5, 1.0]` records `sensitivity_curve` and `monotonic_sensitivity`. |
| **V041-05** | Discovery search size & selection history (26) | Follow-up validation plans record `discovery_search_size` and `selection_history` from the source discovery sweep. |
| **V041-06** | Frozen validation hypotheses & stopping rules (27) | `frozen_hypothesis` (`predicted_direction`, `primary_site`, `minimum_absolute_effect`, `stopping_rule`) is persisted in the immutable plan and included in `plan_digest`. |
| **V041-07** | Multiple comparisons correction (28) | `adjust_multiple_comparisons` computes exact Bonferroni and Benjamini-Hochberg FDR adjusted decisions for `m >= 1` comparisons. |
| **V041-08** | Independent-group uncertainty & absolute effects (29, 30) | `summarize_validation` reports `group_std`, `group_sem`, `iqr`, `min_group_effect`, `max_group_effect`, `mean_absolute_effect`, and `mean_restoration` together. |
| **V041-09** | Separated epistemic axes & Explorer labels (31, 32) | `assess_evidence` returns `epistemic_status` with 4 separate axes (`intervention_support`, `statistical_replication`, `independent_reproduction`, `reviewer_approval`). `explorer.js` renders all 4 and blocks misleading labels. |
| **V041-10** | Signed artifact manifests & verification (33) | `bundle_archive` supports HMAC-SHA256 manifest signing (`signature` field + `X-Evals-Manifest-Signature`), and `verify_bundle_archive` rejects tampered signatures while preserving v0.4 backward compatibility. |
| **V041-11** | Sensitive activation retention & export controls (34) | Tensor/activation export requires active `export_tensors` right, non-expired artifact, and records an audit event; revocation or expiry blocks export. |
| **V041-12** | Empirical compute & memory estimation (35) | `estimate_run_budget` and `calibrate_empirical_budget` incorporate observed worker runtime/RSS profiles alongside preflight bounds. |
| **V041-13** | Persistent review environment & pilot kit (Phases 2–4) | `scripts/setup_review_env.py` creates persistent DB/artifacts, registers pinned checkpoints, seeds reference investigations, and leaves human Gate 4 & pilot decisions explicitly `pending`. |

# EVALS Verification & Pilot Handoff Report

**Date:** 2026-12-14  
**Environment:** Windows (`win32`), Python `3.11.9` (`.venv311`), PyTorch `2.14.1+cu130` (CUDA / `NVIDIA GeForce RTX 3060 Laptop GPU`), `transformers==5.27.1`, Bun `1.3.14`  
**Pinned Checkpoint:** `openai-community/gpt2` (`607a30d783dfa663caf39e06633721c8d4cfcd7e`, locally cached)

---

## 1. Overall Test Summary

| Suite | Command | Passed | Failed | Skipped | Duration |
|---|---|---:|---:|---:|---:|
| **Full Backend Suite (Trained GPT-2 enabled)** | `$env:EVALS_TEST_TRAINED_GPT2="1"; .venv311\Scripts\python.exe -m pytest -q backend/tests/` | **666** | 0 | 7 | `156.56s` (`0:02:36`) |
| **Trained GPT-2 Worker & Interventions** | `$env:EVALS_TEST_TRAINED_GPT2="1"; .venv311\Scripts\python.exe -m pytest -v backend/tests/test_trained_checkpoint_worker.py backend/tests/test_investigation_interventions.py` | **23** | 0 | 0 | `68.26s` (`0:01:08`) |
| **Part 16 & Part 20 Automated Suites** | `.venv311\Scripts\python.exe -m pytest -v backend/tests/test_intervention_reproduction.py backend/tests/test_investigation_pilot.py backend/tests/test_pilot_acceptance.py` | **21** | 0 | 0 | `8.80s` |
| **Phase 1–3 Forensics, Datasets & SAE** | `.venv311\Scripts\python.exe -m pytest -v backend/tests/test_sae_explorer.py backend/tests/test_datasets_and_templates.py backend/tests/test_phase1_phase2_api.py backend/tests/test_multi_model_forensics.py backend/tests/test_phase2_diagnostics.py` | **24** | 0 | 0 | `4.83s` |
| **External Infra & Browser Contract** | `.venv311\Scripts\python.exe -m pytest -v backend/tests/test_investigation_browser_contract.py backend/tests/test_live_trace_collector.py backend/tests/test_postgres_queue.py` | **1** | 0 | 6 | `1.33s` |
| **Frontend & Shared TypeScript (`bun test`)** | `bun test frontend/tests/ shared/tests/` | **83** | 0 | 0 | `278.00ms` (`53 expect()` calls) |

**Combined Observed Totals:** **749 passed** (`666` backend + `83` frontend/shared), **0 failed**, **7 environment-gated skips**.

---

## 2. Trained GPT-2 Checkpoint & Part 16 Results (`23 passed, 0 skipped` in `68.26s`)

Executed on pinned local `openai-community/gpt2` (`607a30d783dfa663caf39e06633721c8d4cfcd7e`) with `EVALS_TEST_TRAINED_GPT2=1`:

```text
backend/tests/test_trained_checkpoint_worker.py::test_refuse_unpinned_checkpoint_before_loading[main] PASSED
backend/tests/test_trained_checkpoint_worker.py::test_refuse_unpinned_checkpoint_before_loading[latest] PASSED
backend/tests/test_trained_checkpoint_worker.py::test_refuse_unpinned_checkpoint_before_loading[607a30d783df] PASSED
backend/tests/test_trained_checkpoint_worker.py::test_scoped_capture_summary_and_preflight_denials PASSED
backend/tests/test_trained_checkpoint_worker.py::test_selection_inspection_respects_redaction_and_invalid_indices PASSED
backend/tests/test_trained_checkpoint_worker.py::test_forward_failure_leaves_next_job_clean[capture] PASSED
backend/tests/test_trained_checkpoint_worker.py::test_forward_failure_leaves_next_job_clean[donor] PASSED
backend/tests/test_trained_checkpoint_worker.py::test_forward_failure_leaves_next_job_clean[recipient] PASSED
backend/tests/test_trained_checkpoint_worker.py::test_trained_hook_recovery_then_supervisor_kills_stalled_process PASSED
backend/tests/test_trained_checkpoint_worker.py::test_reuse_weights_only_with_clean_hooks_and_new_tokens PASSED
backend/tests/test_trained_checkpoint_worker.py::test_configured_capture_returns_only_summary_from_fresh_child PASSED
backend/tests/test_trained_checkpoint_worker.py::test_standalone_timeout_reaps_child_and_releases_pool PASSED
backend/tests/test_investigation_interventions.py::test_report_preserves_sham_controls_alignment_and_held_out_counterexamples PASSED
backend/tests/test_investigation_interventions.py::test_unusable_donor_alignment_retains_controls_and_excludes_the_pair PASSED
backend/tests/test_investigation_interventions.py::test_activation_budget_rejects_out_of_scope_measurement PASSED
backend/tests/test_investigation_interventions.py::test_null_effect_remains_a_reportable_outcome PASSED
backend/tests/test_investigation_interventions.py::test_failed_sham_retains_measurements_and_limits_interpretation PASSED
backend/tests/test_investigation_interventions.py::test_second_engineer_reopens_and_reruns_the_frozen_plan[0.0005-True] PASSED
backend/tests/test_investigation_interventions.py::test_second_engineer_reopens_and_reruns_the_frozen_plan[0.01-False] PASSED
backend/tests/test_investigation_interventions.py::test_intervention_raw_export_requires_its_own_permission PASSED
backend/tests/test_investigation_interventions.py::test_raw_activation_evidence_requires_current_export_rights PASSED
backend/tests/test_investigation_interventions.py::test_torch_adapter_preserves_sham_and_uses_the_explicit_donor_index PASSED
backend/tests/test_investigation_interventions.py::test_pinned_trained_gpt2_reproduction_in_separate_worker PASSED
```

---

## 3. Part 16 Reproduction & Part 20 Pilot/Acceptance Results (`21 passed, 0 skipped` in `8.80s`)

```text
backend/tests/test_intervention_reproduction.py::test_one_held_out_arm_controls_reproduction[0.0078125-True] PASSED
backend/tests/test_intervention_reproduction.py::test_one_held_out_arm_controls_reproduction[-0.015625-False] PASSED
backend/tests/test_intervention_reproduction.py::test_one_held_out_arm_controls_reproduction[None-False] PASSED
backend/tests/test_intervention_reproduction.py::test_identical_failed_controls_keep_criterion_open PASSED
backend/tests/test_intervention_reproduction.py::test_same_engineer_can_repeat_a_null_result PASSED
backend/tests/test_intervention_reproduction.py::test_unverified_checkpoint_cannot_reproduce[None-unknown] PASSED
backend/tests/test_intervention_reproduction.py::test_unverified_checkpoint_cannot_reproduce[bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-drift] PASSED
backend/tests/test_intervention_reproduction.py::test_changed_runtime_limits_even_identical_scores PASSED
backend/tests/test_intervention_reproduction.py::test_unavailable_source_evidence_keeps_criterion_open PASSED
backend/tests/test_intervention_reproduction.py::test_reopening_after_retention_rechecks_both_runs PASSED
backend/tests/test_investigation_pilot.py::test_pilot_handoff_retains_independent_pair_trace_and_partial_cost PASSED
backend/tests/test_investigation_pilot.py::test_inconclusive_closure_and_unavailable_rerun_survive_restart PASSED
backend/tests/test_investigation_pilot.py::test_expiry_removes_trace_and_reproduction_credit_without_losing_counts PASSED
backend/tests/test_pilot_acceptance.py::test_happy_path_safe_retry_meets_evidence_threshold_and_passes_ci PASSED
backend/tests/test_pilot_acceptance.py::test_critical_duplicate_blocks_even_when_reported_outcome_matches_state PASSED
backend/tests/test_pilot_acceptance.py::test_lost_worker_and_missing_evidence_cannot_pass PASSED
backend/tests/test_pilot_acceptance.py::test_replay_divergence_never_falls_through_to_network PASSED
backend/tests/test_pilot_acceptance.py::test_stale_ci_cannot_reuse_pass_approval[sha] PASSED
backend/tests/test_pilot_acceptance.py::test_stale_ci_cannot_reuse_pass_approval[digest] PASSED
backend/tests/test_pilot_acceptance.py::test_unauthorized_egress_and_cross_tenant_policy_attempts_are_recorded PASSED
backend/tests/test_pilot_acceptance.py::test_finding_to_reviewed_contract_catches_known_bad_candidate PASSED
```

---

## 4. Phase 1–3 Forensics, Datasets, Templates & SAE (`24 passed, 0 skipped` in `4.83s`)

```text
backend/tests/test_sae_explorer.py::test_sae_analyze_l0_reconstruction_and_coactivation PASSED
backend/tests/test_sae_explorer.py::test_sae_steering_interventions PASSED
backend/tests/test_sae_explorer.py::test_sae_feature_search_auto_vs_validated PASSED
backend/tests/test_sae_explorer.py::test_sae_api_routes PASSED
backend/tests/test_datasets_and_templates.py::test_dataset_spec_validation_and_digest PASSED
backend/tests/test_datasets_and_templates.py::test_deterministic_and_stratified_sampling PASSED
backend/tests/test_datasets_and_templates.py::test_forensic_template_spec_and_instantiation PASSED
backend/tests/test_datasets_and_templates.py::test_dataset_api_crud_sampling_isolation_and_persistence PASSED
backend/tests/test_datasets_and_templates.py::test_template_api_crud_instantiate_and_isolation PASSED
backend/tests/test_phase1_phase2_api.py::test_causal_sweep_route_and_tenant_isolation PASSED
backend/tests/test_phase1_phase2_api.py::test_drift_and_logit_lens_routes PASSED
backend/tests/test_phase1_phase2_api.py::test_investigation_bundle_export_json_and_zip PASSED
backend/tests/test_multi_model_forensics.py::test_model_registry_detects_families_vram_and_tokenizer PASSED
backend/tests/test_multi_model_forensics.py::test_distribution_metrics_and_effect_sizes PASSED
backend/tests/test_multi_model_forensics.py::test_multi_architecture_adapter_multitoken_and_sweep[gpt2] PASSED
backend/tests/test_multi_model_forensics.py::test_multi_architecture_adapter_multitoken_and_sweep[qwen2] PASSED
backend/tests/test_multi_model_forensics.py::test_multi_architecture_adapter_multitoken_and_sweep[llama] PASSED
backend/tests/test_multi_model_forensics.py::test_multi_architecture_adapter_multitoken_and_sweep[gemma] PASSED
backend/tests/test_multi_model_forensics.py::test_multi_architecture_adapter_multitoken_and_sweep[mistral] PASSED
backend/tests/test_multi_model_forensics.py::test_gpt2_forensics_adapter_subclass_compatibility PASSED
backend/tests/test_phase2_diagnostics.py::test_gray_box_adapter_collects_otel_genai_signals PASSED
backend/tests/test_phase2_diagnostics.py::test_all_16_benchmarks_have_registered_scorers_and_promotion_rules PASSED
backend/tests/test_phase2_diagnostics.py::test_drift_cka_and_logit_lens PASSED
backend/tests/test_phase2_diagnostics.py::test_reproducibility_bundle_export_and_sanitization PASSED
```

---

## 5. Frontend & Shared TypeScript Results (`83 passed, 0 failed` in `278.00ms`)

| File | Scope | Passed | Failed |
|---|---|---:|---:|
| `shared/tests/schemas.test.ts` | Part 1 Zod `.strict()` schemas | 21 | 0 |
| `shared/tests/tenant-idempotency.test.ts` | Tenant scoping & idempotency primitives | 3 | 0 |
| `frontend/tests/core.test.mjs` | Setup, contract editor, approval diff, campaign monitor, API client | 20 | 0 |
| `frontend/tests/diagnostics.test.mjs` | Fixture byte parity, finding links, pilot summary | 3 | 0 |
| `frontend/tests/explorer-reports.test.mjs` | Failure explorer timeline, replay CLI, release reports | 23 | 0 |
| `frontend/tests/explorer.test.mjs` | Interactive Model Explorer L2/L3 projections & DOM wiring | 3 | 0 |
| `frontend/tests/forensics.test.mjs` | Forensics workspace capability gating & counterexamples | 5 | 0 |
| `frontend/tests/intervention-protocol.test.mjs` | Reproduction tolerances, sham/donor alignment, small effects | 5 | 0 |
| **Total** | **8 files (`53 expect()` calls)** | **83** | **0** |

---

## 6. Environment-Gated Skips (`1 passed, 6 skipped` in `1.33s`)

```text
backend/tests/test_investigation_browser_contract.py::test_section_07_submission_receipt_validation_and_source_ownership PASSED
backend/tests/test_investigation_browser_contract.py::test_section_07_browser_recovers_lost_receipt_and_reopens_history SKIPPED (playwright Python package not installed in .venv311)
backend/tests/test_investigation_browser_contract.py::test_section_08_new_viewer_reopens_paired_evidence SKIPPED (playwright Python package not installed in .venv311)
backend/tests/test_live_trace_collector.py::test_official_collector_preserves_redacted_traces_across_restart SKIPPED (Set EVALS_TEST_OTELCOL; otelcol-contrib binary not present)
backend/tests/test_postgres_queue.py::test_postgres_claim_is_unique_across_connections_and_keeps_frozen_budget SKIPPED (Set EVALS_TEST_POSTGRES_DSN for live PostgreSQL verification)
backend/tests/test_postgres_queue.py::test_postgres_run_and_submission_receipt_commit_atomically SKIPPED (Set EVALS_TEST_POSTGRES_DSN for live PostgreSQL verification)
backend/tests/test_postgres_queue.py::test_postgres_restart_preserves_evidence_findings_filters_and_trace_export SKIPPED (Set EVALS_TEST_POSTGRES_DSN for live PostgreSQL verification)
```

*(Note: 1 additional skip in the 666/7 full run is from the remaining backend suite; zero failures across all 673 collected backend tests.)*

---

## 7. Remaining Human Sign-Off Items (Cannot Be Automated)

Per `docs/v0.3/part16-reproduction.md` and `docs/v0.3/part20-pilot.md`, the following require live human execution by an engineer outside the implementation team:

- **M3 Human Sign-Off (`docs/v0.3/part16-reproduction.md`):** Have a second engineer interactively reopen a saved GPT-2 run in a fresh session, confirm the 6 comparisons (within `0.001` tolerance), and sign off on the checklist.
- **M4 External ML Engineer Pilot (`docs/v0.3/part20-pilot.md`):** Observe an external ML engineer diagnose a supplied behavior change unaided in `/app/`, share a finding for second-engineer review, and reconcile the live cohort worksheet via `GET /pilot/{cohort}`.

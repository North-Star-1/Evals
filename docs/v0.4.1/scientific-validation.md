# EVALS v0.4.1 | Scientific Validation & Causal Credibility

## 1. The Final-Layer Output Restoration Problem (Items 21–22)

### Root Cause
In a causal decoder-only transformer with $L$ layers (`0 .. L-1`) and prompt length $T$ (`0 .. T-1`), the residual stream output of layer $L-1$ at token $T-1$ feeds directly into the final layer normalization (`ln_f` / `norm`) and unembedding head (`lm_head`).
- Patching `residual` at `(layer = L-1, token = T-1)` from donor prompt $D$ into recipient prompt $R$ overwrites the exact pre-head representation of $R$ with that of $D$.
- Consequently, `S(patched) == S(clean)` identically, regardless of where the factual or behavioral computation actually occurred.
- Worse, any matched random control at `(layer = L-1, token < T-1)` has zero causal path to token $T-1$ because no subsequent attention layer exists after $L-1$. Thus `S(random_control) == S(changed)` identically.
- This produces `restoration = 1.0` and `matched_effect = clean - changed` with zero variance, creating a false positive for mechanism localization.

### Detection & Classification Rules
1. **Structural Detection:** Any intervention targeting `component == "residual"`, `layer == num_layers - 1`, and `token_index == prompt_len - 1` (final prompt token) is classified as `trivial_output_restoration = True` with `localization_class = "output_state_restoration"`.
2. **Empirical Signature:** Even for non-final-layer sites, if `abs(patched - clean) <= 1e-6` and `abs(random_control - changed) <= 1e-6` while `abs(clean - changed) > epsilon`, flag `output_state_overwrite_suspect = True` so investigators inspect whether downstream routing is bypassed.
3. **Epistemic Restriction:** Runs flagged as `output_state_restoration` CANNOT achieve `L3` mechanism-localization support. `assess_evidence` caps their mechanism claim at `L0`/`L2` with explicit reason `"Final-layer residual patching at the final prompt token performs direct output-state restoration rather than intermediate mechanism localization."`

## 2. Causally Comparable Negative Controls (Item 23)

A random control is only causally comparable if the patched token position can causally influence the target prediction position (i.e., `layer < num_layers - 1` when `token_index < prompt_len - 1`, or a non-target intermediate component/layer).
- `_matched_positions` / `_matched_validation` records `control_causally_reachable: bool`:
  - `True` if `layer < num_layers - 1` or `random_position == prompt_len - 1`.
  - `False` if `layer == num_layers - 1` and `random_position < prompt_len - 1` (since causal attention cannot read earlier tokens at the final layer).
- When `control_causally_reachable` is `False`, the control is marked `control_comparability = "non_causal_control"` and cannot support a differential mechanism claim.

## 3. Reverse Patching & Bidirectional Interventions (Item 24)

Forward patching (`changed -> clean`, patching donor into recipient) tests **sufficiency** to restore the clean behavior.
Reverse patching (`clean -> changed`, patching recipient into donor) tests **necessity** by corrupting the clean prompt at the same site.
- Support optional `bidirectional: bool = False` in validation plans.
- When enabled, collect `reverse_patched` (donor prompt patched with recipient activation at the same site) alongside `patched`.
- Compute `reverse_effect = S(reverse_patched) - S(clean)` and `bidirectional_consistent: bool` (forward moves toward clean, reverse moves toward changed).

## 4. Intervention Sensitivity Analysis (Item 25)

A localized mechanism should exhibit graded sensitivity rather than brittle all-or-nothing behavior, and should be compared against ablation.
- Support optional `sensitivity_scales: list[float]` (e.g., `[0.0, 0.5, 1.0]`, where `0.0` is ablation/zeroing, `0.5` is convex blend `0.5 * recipient + 0.5 * donor`, `1.0` is full patch).
- Record `sensitivity_curve` (`scale -> score, delta`) and `monotonic_sensitivity: bool`.

## 5. Discovery Search Size, Frozen Hypotheses & Multiple Comparisons (Items 26–30)

1. **Discovery Search Size & Selection History (Item 26):** Every follow-up validation plan records `discovery_search_size` (total cells evaluated in the discovery sweep, e.g., 24) and `selection_history` (top-k ranked candidate cells, selection rule, and whether final-layer output restoration cells were filtered).
2. **Frozen Hypotheses & Stopping Rules (Item 27):** Validation plans include a `frozen_hypothesis` block (`predicted_direction`, `primary_site`, `minimum_absolute_effect`, `stopping_rule` e.g. `fixed_n_groups`, `planned_groups`) hashed into the immutable plan digest before execution.
3. **Multiple Comparisons (Item 28):** When evaluating multiple sites or exploratory cells, compute corrected p-values / adjusted thresholds using **Bonferroni** (`alpha / m`) and **Benjamini-Hochberg FDR** (`rank / m * alpha`), reporting `num_comparisons = m`, `alpha`, `bonferroni_threshold`, and `bh_rejected`.
4. **Independent-Group Uncertainty & Absolute Effects (Items 29–30):**
   - Report `group_std`, `group_sem`, `min_group_effect`, `max_group_effect`, and `iqr` alongside the 95% bootstrap CI.
   - Always co-report `mean_absolute_effect` (raw `patched - changed` and `patched - random_control` in native units) alongside `mean_restoration` so small absolute gaps cannot hide behind `restoration = 1.0`.

## 6. Epistemic Axes & Explorer Labels (Items 31–32)

Separate four independent axes instead of collapsing everything into one `L0`–`L5` badge:
1. `intervention_support`: `none` | `output_restoration_only` | `sham_passed_single` | `causal_mechanism_supported` | `contradicted` | `inconclusive`
2. `statistical_replication`: `not_applicable` | `single_input_discovery` | `underpowered` | `replicated` | `null_or_mixed`
3. `independent_reproduction`: `pending` | `reproduced` | `divergent` | `unavailable`
4. `reviewer_approval`: `pending` | `approved` | `disagreed` | `expired`

The Explorer UI displays all four axes explicitly and prevents `output_restoration_only` or `single_input_discovery` from displaying mechanism-localization confirmation.

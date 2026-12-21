"""Pure statistical and distribution scoring primitives for model forensics (v0.4)."""
from __future__ import annotations

import math
from collections import defaultdict
from random import Random
from statistics import fmean, stdev
from typing import Sequence


RESTORATION_EPSILON = 0.001
VALIDATION_ARMS = ("clean", "changed", "sham", "patched", "random_control")


def _softmax(logits: Sequence[float]) -> list[float]:
    if not logits:
        raise ValueError("Logits sequence must not be empty")
    max_val = max(logits)
    exps = [math.exp(x - max_val) for x in logits]
    total = sum(exps)
    return [v / total for v in exps]


def _entropy(probs: Sequence[float]) -> float:
    return -sum(p * math.log(max(p, 1e-12)) for p in probs if p > 0.0)


def compute_distribution_metrics(
    baseline_logits: Sequence[float],
    intervened_logits: Sequence[float],
    *,
    target_token_id: int,
    foil_token_id: int | None = None,
    corrupted_target_prob: float | None = None,
) -> dict[str, float | int | None]:
    """Compute logit/log-prob diffs, KL/JS divergence, rank/entropy changes, and restoration."""
    if len(baseline_logits) != len(intervened_logits):
        raise ValueError("Logit vectors must have identical vocabulary length")
    if not (0 <= target_token_id < len(baseline_logits)):
        raise ValueError("target_token_id out of vocabulary range")

    p_base = _softmax(baseline_logits)
    p_int = _softmax(intervened_logits)

    eps = 1e-12
    base_prob = p_base[target_token_id]
    int_prob = p_int[target_token_id]

    log_prob_diff = _token_log_probability(intervened_logits, target_token_id) - _token_log_probability(
        baseline_logits, target_token_id,
    )
    if foil_token_id is not None:
        if not (0 <= foil_token_id < len(baseline_logits)):
            raise ValueError("foil_token_id out of vocabulary range")
        base_logit_diff = baseline_logits[target_token_id] - baseline_logits[foil_token_id]
        int_logit_diff = intervened_logits[target_token_id] - intervened_logits[foil_token_id]
        logit_diff = int_logit_diff - base_logit_diff
    else:
        logit_diff = intervened_logits[target_token_id] - baseline_logits[target_token_id]

    # KL(P_base || P_int) and symmetric Jensen-Shannon divergence
    kl_div = sum(
        pb * math.log(max(pb, eps) / max(pi, eps))
        for pb, pi in zip(p_base, p_int)
        if pb > 0.0
    )
    m_dist = [0.5 * (pb + pi) for pb, pi in zip(p_base, p_int)]
    js_div = 0.5 * sum(
        pb * math.log(max(pb, eps) / max(pm, eps))
        for pb, pm in zip(p_base, m_dist)
        if pb > 0.0
    ) + 0.5 * sum(
        pi * math.log(max(pi, eps) / max(pm, eps))
        for pi, pm in zip(p_int, m_dist)
        if pi > 0.0
    )

    base_rank = sum(1 for v in baseline_logits if v > baseline_logits[target_token_id]) + 1
    int_rank = sum(1 for v in intervened_logits if v > intervened_logits[target_token_id]) + 1

    restoration: float | None = None
    if corrupted_target_prob is not None:
        restoration = restoration_ratio(base_prob, corrupted_target_prob, int_prob)

    return {
        "baseline_prob": base_prob,
        "intervened_prob": int_prob,
        "prob_diff": int_prob - base_prob,
        "logit_diff": logit_diff,
        "log_prob_diff": log_prob_diff,
        "kl_divergence": max(0.0, kl_div),
        "js_divergence": max(0.0, js_div),
        "baseline_rank": base_rank,
        "intervened_rank": int_rank,
        "rank_change": base_rank - int_rank,
        "baseline_entropy": _entropy(p_base),
        "intervened_entropy": _entropy(p_int),
        "entropy_change": _entropy(p_int) - _entropy(p_base),
        "restoration_score": restoration,
    }


def _token_log_probability(logits: Sequence[float], index: int) -> float:
    peak = max(logits)
    return (logits[index] - peak) - math.log(sum(math.exp(value - peak) for value in logits))


def restoration_ratio(clean: float, changed: float, patched: float, epsilon: float = RESTORATION_EPSILON):
    gap = clean - changed
    return (patched - changed) / gap if abs(gap) > epsilon else None


def summarize_discovery(effects: list[dict]) -> dict:
    """Describe locations from one observed input without a population interval."""
    deltas = [row["delta"] for row in effects if isinstance(row.get("delta"), (int, float))]
    return {
        "n": int(bool(effects)), "discovery_cells": len(effects), "independent_inputs": int(bool(effects)),
        "independent_groups": int(bool(effects)), "seeds": int(bool(effects)),
        "mean_diff": fmean(deltas) if deltas else None, "ci_95_low": None, "ci_95_high": None,
        "std_diff": None, "cohens_d": None,
        "interval_unavailable_reason": "Discovery locations share a single input and seed.",
    }


def adjust_multiple_comparisons(
    p_values: Sequence[float],
    *,
    alpha: float = 0.05,
    method: str = "bh",
) -> dict:
    """Apply explicit Bonferroni and Benjamini-Hochberg FDR corrections."""
    if not (0.0 < alpha < 1.0) or not math.isfinite(alpha):
        raise ValueError("alpha must be strictly between 0 and 1")
    if method not in {"bonferroni", "bh"}:
        raise ValueError("method must be 'bonferroni' or 'bh'")
    m = len(p_values)
    if m == 0:
        return {
            "num_comparisons": 0,
            "alpha": alpha,
            "method": method,
            "bonferroni_threshold": None,
            "bonferroni_rejected": [],
            "bh_adjusted_p_values": [],
            "bh_rejected": [],
        }
    for p in p_values:
        if not isinstance(p, (int, float)) or not math.isfinite(p) or not (0.0 <= p <= 1.0):
            raise ValueError("All p-values must be finite floats in [0, 1]")

    bonf_thresh = alpha / m
    bonf_rejected = [p <= bonf_thresh for p in p_values]

    indexed = sorted(enumerate(p_values), key=lambda item: item[1])
    raw_bh = [0.0] * m
    running_min = 1.0
    for rank_idx in range(m - 1, -1, -1):
        orig_idx, p_val = indexed[rank_idx]
        rank = rank_idx + 1
        adj = min(running_min, (p_val * m) / rank)
        running_min = adj
        raw_bh[orig_idx] = min(1.0, adj)
    bh_rejected = [adj <= alpha for adj in raw_bh]
    return {
        "num_comparisons": m,
        "alpha": alpha,
        "method": method,
        "bonferroni_threshold": bonf_thresh,
        "bonferroni_rejected": bonf_rejected,
        "bh_adjusted_p_values": raw_bh,
        "bh_rejected": bh_rejected,
    }


def _percentile(sorted_values: Sequence[float], fraction: float) -> float:
    index = (len(sorted_values) - 1) * fraction
    lower, upper = math.floor(index), math.ceil(index)
    return sorted_values[lower] + (index - lower) * (sorted_values[upper] - sorted_values[lower])


def _group_interval(values: list[float]) -> tuple[float, float]:
    random = Random(7)
    samples = sorted(fmean(random.choices(values, k=len(values))) for _ in range(10_000))
    return _percentile(samples, 0.025), _percentile(samples, 0.975)


def summarize_validation(rows: list[dict], *, site_id: str, sham_tolerance: float,
                         epsilon: float = RESTORATION_EPSILON, direction: str = "increase",
                         num_comparisons: int = 1, alpha: float = 0.05, capital_controls: bool = False) -> dict:
    """Aggregate prejoined validation arms by seed, input and independent factual group."""
    if (not math.isfinite(sham_tolerance) or sham_tolerance < 0 or not math.isfinite(epsilon) or epsilon < 0
            or direction not in {"increase", "decrease"} or num_comparisons < 1
            or not (0.0 < alpha < 1.0)):
        raise ValueError("Invalid validation tolerances, direction, or multiple-comparison settings")
    inputs = defaultdict(list)
    abs_inputs = defaultdict(list)
    gap_inputs = defaultdict(list)
    restoration_values: list[float] = []
    measured, planned_groups, planned_inputs, seeds = [], set(), set(), set()
    missing_primary = False
    trivial_restoration_rows = 0
    eligible_rows = 0
    groups_by_input = {}
    arms = ("clean", "changed", "changed_sham", "patched", "matched_control") if capital_controls else VALIDATION_ARMS
    for row in rows:
        previous = groups_by_input.setdefault(row["input_id"], row["group_id"])
        if not previous or previous != row["group_id"]:
            raise ValueError("Validation input must belong to one stable independent group")
    for row in sorted(rows, key=lambda item: (item["group_id"], item["input_id"], item["seed"], item["repetition"])):
        group, input_id, seed = row["group_id"], row["input_id"], row["seed"]
        planned_groups.add(group)
        planned_inputs.add((group, input_id))
        locator = (group, input_id, seed)
        repeated_seed = locator in seeds
        seeds.add(locator)
        retained = row.get("scores", {})
        scores = {arm: retained.get(arm) for arm in arms}
        output = {**row, "scores": retained if capital_controls else scores, "used_for_group_estimate": False}
        measured.append(output)
        reason = row.get("exclusion_reason")
        if row.get("site_id") != site_id:
            reason = "site_mismatch"
        elif not all(type(score) in {int, float} and math.isfinite(score) for score in scores.values()):
            reason = reason or "missing_or_invalid_arm"
        if not reason:
            clean, changed, sham, patched, control = (scores[arm] for arm in arms)
            gap = clean - changed
            output.update(clean_gap=gap, patch_effect=patched - changed, sham_effect=sham - changed,
                          matched_effect=patched - control, restoration=restoration_ratio(clean, changed, patched, epsilon),
                          gap_matches_direction=gap > 0 if direction == "increase" else gap < 0)
            if abs(sham - changed) > sham_tolerance:
                reason = "sham_outside_tolerance"
            if output["restoration"] is None:
                output["restoration_unavailable_reason"] = "clean_gap_within_epsilon"
        output["exclusion_reason"] = reason or ("repeated_seed" if repeated_seed else None)
        if not repeated_seed and reason:
            missing_primary = True
        if not output["exclusion_reason"]:
            output["used_for_group_estimate"] = True
            eligible_rows += 1
            if output.get("trivial_output_restoration") is True or output.get("localization_class") == "output_state_restoration":
                trivial_restoration_rows += 1
            inputs[(group, input_id)].append(output["matched_effect"])
            abs_inputs[(group, input_id)].append(output["patch_effect"])
            gap_inputs[(group, input_id)].append(output["clean_gap"])
            if output.get("restoration") is not None:
                restoration_values.append(output["restoration"])

    groups = defaultdict(list)
    abs_groups = defaultdict(list)
    gap_groups = defaultdict(list)
    for (group, _), seed_effects in inputs.items():
        groups[group].append(fmean(seed_effects))
    for (group, _), seed_effects in abs_inputs.items():
        abs_groups[group].append(fmean(seed_effects))
    for (group, _), seed_effects in gap_inputs.items():
        gap_groups[group].append(fmean(seed_effects))

    group_means = {group: fmean(values) for group, values in sorted(groups.items())}
    abs_group_means = [fmean(values) for _, values in sorted(abs_groups.items())]
    gap_group_means = [fmean(values) for _, values in sorted(gap_groups.items())]
    values = list(group_means.values())
    sorted_vals = sorted(values)
    deviation = stdev(values) if len(values) >= 2 else None
    sem = (deviation / math.sqrt(len(values))) if deviation is not None else None
    iqr = (_percentile(sorted_vals, 0.75) - _percentile(sorted_vals, 0.25)) if len(sorted_vals) >= 4 else None
    low, high = _group_interval(values) if len(values) >= 10 else (None, None)
    complete = set(group_means) == planned_groups and not missing_primary
    all_trivial_restoration = eligible_rows > 0 and trivial_restoration_rows == eligible_rows
    result = "inconclusive"
    if complete and low is not None and high is not None:
        if low > 0 or high < 0:
            result = "supported" if (low > 0) == (direction == "increase") else "contradicted"
    return {
        "measurements": measured, "group_effects": group_means,
        "planned_groups": len(planned_groups), "eligible_groups": len(group_means),
        "planned_inputs": len(planned_inputs), "eligible_inputs": len(inputs),
        "planned_seed_units": len(seeds), "eligible_seed_units": sum(len(values) for values in inputs.values()),
        "planned_repetitions": len(rows), "repeated_seed_measurements": len(rows) - len(seeds),
        "mean_matched_effect": fmean(values) if values else None,
        "mean_absolute_effect": fmean(abs_group_means) if abs_group_means else None,
        "mean_clean_gap": fmean(gap_group_means) if gap_group_means else None,
        "mean_restoration": fmean(restoration_values) if restoration_values else None,
        "restoration_defined_count": len(restoration_values),
        "group_std": deviation,
        "group_sem": sem,
        "group_iqr": iqr,
        "min_group_effect": min(values) if values else None,
        "max_group_effect": max(values) if values else None,
        "ci_95_low": low, "ci_95_high": high,
        "interval_unavailable_reason": ("Fewer than ten eligible independent groups." if low is None else None),
        "interval_method": {"unit": "independent_group", "generator": "python-random-mt19937", "seed": 7,
                            "resamples": 10_000} if low is not None else None,
        "dispersion_warning": "Independent group means have zero dispersion." if deviation == 0 else None,
        "multiple_comparisons": {
            "num_comparisons": num_comparisons,
            "alpha": alpha,
            "bonferroni_threshold": alpha / num_comparisons,
            "fdr_method": "bh",
        },
        "localization_class": "output_state_restoration" if all_trivial_restoration else "intermediate_mechanism",
        "mechanism_supported": (result == "supported") and not all_trivial_restoration,
        "counterexamples": [row for row in measured if row["used_for_group_estimate"] and (
            row["matched_effect"] <= 0 if direction == "increase" else row["matched_effect"] >= 0
        )],
        "outcome": result,
    }

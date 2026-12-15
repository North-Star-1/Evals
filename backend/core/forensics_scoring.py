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


def _group_interval(values: list[float]) -> tuple[float, float]:
    random = Random(7)
    samples = sorted(fmean(random.choices(values, k=len(values))) for _ in range(10_000))

    def percentile(fraction: float) -> float:
        index = (len(samples) - 1) * fraction
        lower, upper = math.floor(index), math.ceil(index)
        return samples[lower] + (index - lower) * (samples[upper] - samples[lower])

    return percentile(0.025), percentile(0.975)


def summarize_validation(rows: list[dict], *, site_id: str, sham_tolerance: float,
                         epsilon: float = RESTORATION_EPSILON, direction: str = "increase") -> dict:
    """Aggregate prejoined validation arms by seed, input and independent factual group."""
    if (not math.isfinite(sham_tolerance) or sham_tolerance < 0 or not math.isfinite(epsilon) or epsilon < 0
            or direction not in {"increase", "decrease"}):
        raise ValueError("Invalid validation tolerances or direction")
    inputs = defaultdict(list)
    measured, planned_groups, planned_inputs, seeds = [], set(), set(), set()
    missing_primary = False
    groups_by_input = {}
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
        scores = {arm: row.get("scores", {}).get(arm) for arm in VALIDATION_ARMS}
        output = {**row, "scores": scores, "used_for_group_estimate": False}
        measured.append(output)
        reason = row.get("exclusion_reason")
        if row.get("site_id") != site_id:
            reason = "site_mismatch"
        elif not all(type(score) in {int, float} and math.isfinite(score) for score in scores.values()):
            reason = reason or "missing_or_invalid_arm"
        if not reason:
            clean, changed, sham, patched, control = (scores[arm] for arm in VALIDATION_ARMS)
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
            inputs[(group, input_id)].append(output["matched_effect"])

    groups = defaultdict(list)
    for (group, _), seed_effects in inputs.items():
        groups[group].append(fmean(seed_effects))
    group_means = {group: fmean(values) for group, values in sorted(groups.items())}
    values = list(group_means.values())
    deviation = stdev(values) if len(values) >= 2 else None
    low, high = _group_interval(values) if len(values) >= 10 else (None, None)
    complete = set(group_means) == planned_groups and not missing_primary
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
        "ci_95_low": low, "ci_95_high": high,
        "interval_unavailable_reason": ("Fewer than ten eligible independent groups." if low is None else None),
        "interval_method": {"unit": "independent_group", "generator": "python-random-mt19937", "seed": 7,
                            "resamples": 10_000} if low is not None else None,
        "dispersion_warning": "Independent group means have zero dispersion." if deviation == 0 else None,
        "counterexamples": [row for row in measured if row["used_for_group_estimate"] and (
            row["matched_effect"] <= 0 if direction == "increase" else row["matched_effect"] >= 0
        )],
        "outcome": result,
    }

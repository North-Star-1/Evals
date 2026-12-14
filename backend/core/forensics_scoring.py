"""Pure statistical and distribution scoring primitives for model forensics (v0.4)."""
from __future__ import annotations

import math
from typing import Sequence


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
    base_prob = max(p_base[target_token_id], eps)
    int_prob = max(p_int[target_token_id], eps)

    log_prob_diff = math.log(int_prob) - math.log(base_prob)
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
        denom = base_prob - corrupted_target_prob
        if abs(denom) > 1e-9:
            restoration = (int_prob - corrupted_target_prob) / denom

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


def summarize_effect_sizes(
    baseline_scores: Sequence[float],
    intervened_scores: Sequence[float],
) -> dict[str, float]:
    """Compute paired mean difference, 95% confidence interval, and Cohen's d."""
    if len(baseline_scores) != len(intervened_scores):
        raise ValueError("Paired sample lists must have equal length")
    n = len(baseline_scores)
    if n == 0:
        raise ValueError("At least one observation is required")

    diffs = [i - b for b, i in zip(baseline_scores, intervened_scores)]
    mean_diff = sum(diffs) / n
    if n == 1:
        return {
            "n": 1,
            "mean_diff": mean_diff,
            "std_diff": 0.0,
            "ci_95_low": mean_diff,
            "ci_95_high": mean_diff,
            "cohens_d": 0.0,
        }

    var = sum((d - mean_diff) ** 2 for d in diffs) / (n - 1)
    std = math.sqrt(max(var, 0.0))
    se = std / math.sqrt(n)
    margin = 1.96 * se
    cohens_d = mean_diff / std if std > 1e-12 else 0.0
    return {
        "n": n,
        "mean_diff": mean_diff,
        "std_diff": std,
        "ci_95_low": mean_diff - margin,
        "ci_95_high": mean_diff + margin,
        "cohens_d": cohens_d,
    }

"""Model version drift comparison (AD3) and logit/tuned lens trajectories (MI3)."""
from __future__ import annotations

import math
from typing import Any, Callable, Sequence

from backend.core.forensics_scoring import _entropy, _softmax


def linear_cka(acts_a: Sequence[Sequence[float]], acts_b: Sequence[Sequence[float]]) -> float:
    """Compute linear Centered Kernel Alignment (CKA) similarity in [0, 1]."""
    if len(acts_a) != len(acts_b):
        raise ValueError("Activation matrices must have the same number of samples")
    n = len(acts_a)
    if n < 2:
        raise ValueError("CKA requires at least 2 sample vectors")

    def _center_rows(mat: Sequence[Sequence[float]]) -> list[list[float]]:
        cols = len(mat[0])
        if cols == 0 or any(len(row) != cols for row in mat):
            raise ValueError("Activation rows must be non-empty and uniform width")
        means = [sum(mat[r][c] for r in range(n)) / n for c in range(cols)]
        return [[mat[r][c] - means[c] for c in range(cols)] for r in range(n)]

    ca = _center_rows(acts_a)
    cb = _center_rows(acts_b)

    def _gram(m: list[list[float]]) -> list[list[float]]:
        return [[sum(a * b for a, b in zip(m[i], m[j])) for j in range(n)] for i in range(n)]

    ga = _gram(ca)
    gb = _gram(cb)
    hsic_ab = sum(ga[i][j] * gb[i][j] for i in range(n) for j in range(n))
    hsic_aa = sum(ga[i][j] * ga[i][j] for i in range(n) for j in range(n))
    hsic_bb = sum(gb[i][j] * gb[i][j] for i in range(n) for j in range(n))
    denom = math.sqrt(max(hsic_aa * hsic_bb, 0.0))
    if denom <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, hsic_ab / denom))


def compare_model_versions(
    *,
    baseline_outputs: Sequence[str],
    candidate_outputs: Sequence[str],
    baseline_probs: Sequence[float] | None = None,
    candidate_probs: Sequence[float] | None = None,
    baseline_activations: Sequence[Sequence[float]] | None = None,
    candidate_activations: Sequence[Sequence[float]] | None = None,
    baseline_tokenizer_version: str | None = None,
    candidate_tokenizer_version: str | None = None,
) -> dict[str, Any]:
    """Compare baseline vs changed checkpoint (AD3: output, prob, CKA drift & alignment)."""
    if len(baseline_outputs) != len(candidate_outputs):
        raise ValueError("Paired output lists must have equal length")
    if not baseline_outputs:
        raise ValueError("At least one paired output is required")

    flips = sum(1 for a, b in zip(baseline_outputs, candidate_outputs) if a != b)
    flip_rate = flips / len(baseline_outputs)

    warnings: list[str] = []
    if (
        baseline_tokenizer_version
        and candidate_tokenizer_version
        and baseline_tokenizer_version != candidate_tokenizer_version
    ):
        warnings.append(
            f"Tokenizer mismatch ({baseline_tokenizer_version} vs {candidate_tokenizer_version}); token-level alignment is approximate."
        )

    mean_prob_drift: float | None = None
    max_prob_drift: float | None = None
    if baseline_probs is not None and candidate_probs is not None:
        if len(baseline_probs) != len(candidate_probs):
            raise ValueError("Paired probability lists must have equal length")
        diffs = [abs(b - a) for a, b in zip(baseline_probs, candidate_probs)]
        mean_prob_drift = sum(diffs) / len(diffs)
        max_prob_drift = max(diffs)

    cka_similarity: float | None = None
    if baseline_activations is not None and candidate_activations is not None:
        cka_similarity = linear_cka(baseline_activations, candidate_activations)

    return {
        "sample_count": len(baseline_outputs),
        "output_flip_count": flips,
        "output_flip_rate": flip_rate,
        "mean_prob_drift": mean_prob_drift,
        "max_prob_drift": max_prob_drift,
        "cka_similarity": cka_similarity,
        "alignment_warnings": warnings,
    }


def compute_logit_lens(
    layer_logits: dict[int, Sequence[float]],
    *,
    top_k: int = 5,
    id_to_token: Callable[[int], str] | None = None,
    target_token_id: int | None = None,
) -> dict[str, Any]:
    """Compute layer-wise top-k predictions, entropy, and stabilization layer (MI3)."""
    if not layer_logits:
        raise ValueError("layer_logits must not be empty")
    if top_k < 1:
        raise ValueError("top_k must be >= 1")

    ordered_layers = sorted(layer_logits.keys())
    trajectory: list[dict[str, Any]] = []
    for layer in ordered_layers:
        logits = layer_logits[layer]
        probs = _softmax(logits)
        ranked = sorted(range(len(probs)), key=lambda idx: probs[idx], reverse=True)[:top_k]
        top_entries = [
            {
                "token_id": idx,
                "token": id_to_token(idx) if id_to_token else str(idx),
                "probability": probs[idx],
            }
            for idx in ranked
        ]
        entry: dict[str, Any] = {
            "layer": layer,
            "top_token_id": ranked[0],
            "top_token": top_entries[0]["token"],
            "top_probability": probs[ranked[0]],
            "entropy": _entropy(probs),
            "top_k": top_entries,
        }
        if target_token_id is not None:
            if not (0 <= target_token_id < len(probs)):
                raise ValueError("target_token_id out of vocabulary range")
            entry["target_probability"] = probs[target_token_id]
        trajectory.append(entry)

    final_top_id = trajectory[-1]["top_token_id"]
    stabilization_layer = ordered_layers[-1]
    for step in reversed(trajectory):
        if step["top_token_id"] == final_top_id:
            stabilization_layer = step["layer"]
        else:
            break

    return {
        "layers": ordered_layers,
        "final_top_token_id": final_top_id,
        "stabilization_layer": stabilization_layer,
        "trajectory": trajectory,
    }

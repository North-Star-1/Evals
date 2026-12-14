"""Sparse Autoencoder (SAE) feature explorer (MI2): encoding, L0/reconstruction, co-activation, steering, and SAELens bridge."""
from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import Field, model_validator

from backend.schemas.entities import StrictModel


class SaeFeatureDescription(StrictModel):
    """Human-validated or auto-generated description for an SAE feature."""

    description: str = Field(min_length=1, max_length=1000)
    validated: bool = False


class SaeWeights(StrictModel):
    """Linear Sparse Autoencoder weights (encoder/decoder)."""

    d_in: int = Field(ge=1, le=16384)
    d_sae: int = Field(ge=1, le=65536)
    w_enc: list[list[float]] = Field(min_length=1)
    b_enc: list[float] = Field(min_length=1)
    w_dec: list[list[float]] = Field(min_length=1)
    b_dec: list[float] = Field(min_length=1)
    activation: Literal["relu", "topk"] = "relu"
    top_k: int | None = Field(default=None, ge=1, le=4096)
    center_input: bool = True

    @model_validator(mode="after")
    def _validate_shapes(self) -> SaeWeights:
        if len(self.w_enc) != self.d_in or any(len(row) != self.d_sae for row in self.w_enc):
            raise ValueError(f"w_enc must have shape ({self.d_in}, {self.d_sae})")
        if len(self.b_enc) != self.d_sae:
            raise ValueError(f"b_enc must have length {self.d_sae}")
        if len(self.w_dec) != self.d_sae or any(len(row) != self.d_in for row in self.w_dec):
            raise ValueError(f"w_dec must have shape ({self.d_sae}, {self.d_in})")
        if len(self.b_dec) != self.d_in:
            raise ValueError(f"b_dec must have length {self.d_in}")
        if self.activation == "topk" and self.top_k is None:
            raise ValueError("top_k must be set when activation is 'topk'")
        return self


class SaeFeatureIntervention(StrictModel):
    """Single feature-level steering operation."""

    feature_index: int = Field(ge=0)
    mode: Literal["scale", "clamp", "add"]
    value: float


class SaeAnalyzeRequest(StrictModel):
    """API request for SAE activation analysis."""

    activations: list[list[float]] = Field(min_length=1, max_length=2048)
    weights: SaeWeights
    top_k: int = Field(default=10, ge=1, le=100)
    coactivation_threshold: float = Field(default=0.0, ge=0.0)
    feature_descriptions: dict[int, SaeFeatureDescription] = Field(default_factory=dict)


class SaeSteerRequest(StrictModel):
    """API request for SAE feature steering/interventions."""

    activations: list[list[float]] = Field(min_length=1, max_length=2048)
    weights: SaeWeights
    interventions: list[SaeFeatureIntervention] = Field(min_length=1, max_length=128)


class SaeFeatureSearchRequest(StrictModel):
    """API request for searching SAE feature descriptions."""

    query: str = Field(min_length=1, max_length=256)
    validated_only: bool = False
    limit: int = Field(default=20, ge=1, le=200)
    feature_descriptions: dict[int, SaeFeatureDescription] = Field(default_factory=dict)


def _validate_activations(activations: list[list[float]], d_in: int) -> None:
    if not activations:
        raise ValueError("activations must not be empty")
    for idx, vec in enumerate(activations):
        if len(vec) != d_in:
            raise ValueError(f"Activation row {idx} length {len(vec)} != d_in {d_in}")


def _description_entry(
    feature_idx: int,
    descriptions: dict[int, SaeFeatureDescription | dict[str, Any]] | None,
) -> tuple[str | None, Literal["validated", "auto", "unlabeled"]]:
    if not descriptions or feature_idx not in descriptions:
        return None, "unlabeled"
    entry = descriptions[feature_idx]
    if isinstance(entry, SaeFeatureDescription):
        return entry.description, "validated" if entry.validated else "auto"
    validated = bool(entry.get("validated", False))
    return entry.get("description"), "validated" if validated else "auto"


def encode_features(activations: list[list[float]], weights: SaeWeights) -> list[list[float]]:
    """Encode input activations into sparse SAE feature activations."""
    _validate_activations(activations, weights.d_in)
    encoded: list[list[float]] = []
    for vec in activations:
        centered = (
            [vec[i] - weights.b_dec[i] for i in range(weights.d_in)]
            if weights.center_input
            else vec
        )
        pre = [
            sum(centered[i] * weights.w_enc[i][j] for i in range(weights.d_in))
            + weights.b_enc[j]
            for j in range(weights.d_sae)
        ]
        acts = [val if val > 0.0 else 0.0 for val in pre]
        if weights.activation == "topk" and weights.top_k is not None and weights.top_k < weights.d_sae:
            top_indices = {
                idx
                for idx, _ in sorted(enumerate(acts), key=lambda pair: pair[1], reverse=True)[
                    : weights.top_k
                ]
            }
            acts = [val if idx in top_indices else 0.0 for idx, val in enumerate(acts)]
        encoded.append(acts)
    return encoded


def decode_features(features: list[list[float]], weights: SaeWeights) -> list[list[float]]:
    """Decode sparse SAE feature activations back to model activation space."""
    reconstructed: list[list[float]] = []
    for feat in features:
        if len(feat) != weights.d_sae:
            raise ValueError(f"Feature vector length {len(feat)} != d_sae {weights.d_sae}")
        vec = [
            sum(feat[j] * weights.w_dec[j][i] for j in range(weights.d_sae))
            + weights.b_dec[i]
            for i in range(weights.d_in)
        ]
        reconstructed.append(vec)
    return reconstructed


def _reconstruction_metrics(
    original: list[list[float]], reconstructed: list[list[float]]
) -> dict[str, float]:
    n_tokens = len(original)
    d_in = len(original[0])
    sq_err = 0.0
    cos_sum = 0.0
    means = [sum(row[i] for row in original) / n_tokens for i in range(d_in)]
    total_var = 0.0

    for orig, rec in zip(original, reconstructed):
        dot = 0.0
        norm_o = 0.0
        norm_r = 0.0
        for i in range(d_in):
            diff = orig[i] - rec[i]
            sq_err += diff * diff
            total_var += (orig[i] - means[i]) ** 2
            dot += orig[i] * rec[i]
            norm_o += orig[i] * orig[i]
            norm_r += rec[i] * rec[i]
        denom = math.sqrt(norm_o) * math.sqrt(norm_r)
        cos_sum += (dot / denom) if denom > 0.0 else 0.0

    mse = sq_err / (n_tokens * d_in)
    fvu = (sq_err / total_var) if total_var > 0.0 else 0.0
    return {
        "mse": mse,
        "rmse": math.sqrt(mse),
        "cosine_similarity": cos_sum / n_tokens,
        "fvu": fvu,
    }


def analyze_sae_activations(
    activations: list[list[float]],
    weights: SaeWeights,
    *,
    top_k: int = 10,
    coactivation_threshold: float = 0.0,
    feature_descriptions: dict[int, SaeFeatureDescription | dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Analyze activations through an SAE: L0 sparsity, reconstruction error, top features, and co-activations."""
    features = encode_features(activations, weights)
    reconstructed = decode_features(features, weights)
    n_tokens = len(features)

    l0_per_token = [sum(1 for val in row if val > 0.0) for row in features]
    l0_mean = sum(l0_per_token) / n_tokens

    feature_stats: list[dict[str, Any]] = []
    active_sets: dict[int, set[int]] = {}
    for j in range(weights.d_sae):
        vals = [row[j] for row in features]
        active_tokens = {t for t, v in enumerate(vals) if v > coactivation_threshold}
        nonzero_count = sum(1 for v in vals if v > 0.0)
        if nonzero_count == 0:
            continue
        active_sets[j] = active_tokens
        desc, status = _description_entry(j, feature_descriptions)
        feature_stats.append(
            {
                "feature_index": j,
                "mean_activation": sum(vals) / n_tokens,
                "max_activation": max(vals),
                "active_tokens": nonzero_count,
                "description": desc,
                "description_status": status,
            }
        )

    feature_stats.sort(key=lambda item: (item["max_activation"], item["mean_activation"]), reverse=True)
    top_features = feature_stats[:top_k]

    top_indices = [item["feature_index"] for item in top_features]
    coactivations: list[dict[str, Any]] = []
    for idx_a in range(len(top_indices)):
        for idx_b in range(idx_a + 1, len(top_indices)):
            fa, fb = top_indices[idx_a], top_indices[idx_b]
            set_a = active_sets.get(fa, set())
            set_b = active_sets.get(fb, set())
            union = set_a | set_b
            if not union:
                continue
            inter = set_a & set_b
            if not inter:
                continue
            coactivations.append(
                {
                    "feature_a": fa,
                    "feature_b": fb,
                    "coactive_tokens": len(inter),
                    "jaccard": len(inter) / len(union),
                }
            )
    coactivations.sort(key=lambda pair: (pair["jaccard"], pair["coactive_tokens"]), reverse=True)

    return {
        "d_in": weights.d_in,
        "d_sae": weights.d_sae,
        "n_tokens": n_tokens,
        "l0_mean": l0_mean,
        "l0_per_token": l0_per_token,
        "reconstruction": _reconstruction_metrics(activations, reconstructed),
        "top_features": top_features,
        "coactivations": coactivations,
    }


def steer_sae_features(
    activations: list[list[float]],
    weights: SaeWeights,
    interventions: list[SaeFeatureIntervention],
) -> dict[str, Any]:
    """Apply feature-level steering interventions (scale, clamp, add) and decode back."""
    for item in interventions:
        if item.feature_index >= weights.d_sae:
            raise ValueError(
                f"feature_index {item.feature_index} out of bounds for d_sae={weights.d_sae}"
            )

    features = encode_features(activations, weights)
    baseline_reconstructed = decode_features(features, weights)
    l0_before = sum(sum(1 for val in row if val > 0.0) for row in features) / len(features)

    steered_features = [list(row) for row in features]
    for row in steered_features:
        for op in interventions:
            idx = op.feature_index
            if op.mode == "scale":
                row[idx] *= op.value
            elif op.mode == "clamp":
                row[idx] = op.value
            elif op.mode == "add":
                row[idx] += op.value

    l0_after = sum(sum(1 for val in row if val > 0.0) for row in steered_features) / len(
        steered_features
    )
    steered_activations = decode_features(steered_features, weights)

    delta_l2 = []
    for base, mod in zip(baseline_reconstructed, steered_activations):
        sq = sum((mod[i] - base[i]) ** 2 for i in range(weights.d_in))
        delta_l2.append(math.sqrt(sq))

    return {
        "l0_before": l0_before,
        "l0_after": l0_after,
        "delta_l2_mean": sum(delta_l2) / len(delta_l2),
        "steered_activations": steered_activations,
    }


def search_sae_features(
    feature_descriptions: dict[int, SaeFeatureDescription | dict[str, Any]],
    query: str,
    *,
    validated_only: bool = False,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Search SAE feature descriptions by substring, optionally filtering to human-validated entries."""
    needle = query.strip().lower()
    if not needle:
        return []
    matches: list[dict[str, Any]] = []
    for idx in sorted(feature_descriptions.keys()):
        desc, status = _description_entry(idx, feature_descriptions)
        if desc is None:
            continue
        if validated_only and status != "validated":
            continue
        if needle in desc.lower():
            matches.append(
                {
                    "feature_index": idx,
                    "description": desc,
                    "description_status": status,
                }
            )
        if len(matches) >= limit:
            break
    return matches


def load_sae_lens_weights(
    release: str, sae_id: str, *, device: str = "cpu"
) -> SaeWeights:
    """Load a pretrained SAE via optional `sae_lens` package into `SaeWeights`."""
    try:
        from sae_lens import SAE  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "sae_lens is not installed; install sae-lens to load pretrained SAELens checkpoints"
        ) from exc

    sae, _, _ = SAE.from_pretrained(release=release, sae_id=sae_id, device=device)
    cfg = sae.cfg
    return SaeWeights(
        d_in=int(cfg.d_in),
        d_sae=int(cfg.d_sae),
        w_enc=sae.W_enc.detach().cpu().tolist(),
        b_enc=sae.b_enc.detach().cpu().tolist(),
        w_dec=sae.W_dec.detach().cpu().tolist(),
        b_dec=sae.b_dec.detach().cpu().tolist(),
        center_input=bool(getattr(cfg, "apply_b_dec_to_input", True)),
    )

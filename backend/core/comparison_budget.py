"""Conservative resource estimates for a paired comparison with a fresh reference repeat."""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import Field, NonNegativeInt

from backend.core.forensics_budget import _float32_weight_bytes
from backend.schemas.entities import StrictModel


class ComparisonLimits(StrictModel):
    max_forward_passes: Annotated[int, Field(strict=True, gt=0, le=100_000)] = 2048
    max_activation_elements: Annotated[int, Field(strict=True, gt=0, le=1_000_000)] = 1_000_000
    max_memory_mb: Annotated[int, Field(strict=True, gt=0, le=262_144)] = 8192


class BranchCost(StrictModel):
    forward_passes: NonNegativeInt
    activation_elements: NonNegativeInt
    attention_elements: NonNegativeInt
    projection_elements: NonNegativeInt
    peak_tokens: NonNegativeInt
    working_bytes: NonNegativeInt
    retained_bytes: NonNegativeInt


class ComparisonCost(StrictModel):
    reference: BranchCost
    reference_repeat: BranchCost
    candidate: BranchCost
    total_forward_passes: NonNegativeInt
    activation_elements: NonNegativeInt
    attention_elements: NonNegativeInt
    projection_elements: NonNegativeInt
    reduction_bytes: NonNegativeInt
    estimated_peak_memory_bytes: NonNegativeInt


@dataclass(frozen=True)
class ResourceShape:
    weights: int
    hidden: int
    vocab: int
    layers: int
    heads: int

    @classmethod
    def read(cls, snapshot: Path, profile: dict):
        arch = profile["architecture"]
        weights = _float32_weight_bytes(snapshot / "model.safetensors")
        return cls(weights, arch["hidden_size"], arch["vocab_size"], arch["layers"], arch["attention_heads"])

    def estimate(self, name, *, lengths, repeats, sites, heads, generation_tokens, score_passes) -> BranchCost:
        samples = len(lengths) * repeats
        peak = max(lengths)
        activations = attention = projections = retained = 0
        if name == "decoded_text":
            forwards = generation_tokens * samples
            retained = 4 * generation_tokens * samples
        elif name in {"next_token_probability", "candidate_margin", "sequence_log_probability", "sequence_contrast",
                      "token_distribution"}:
            forwards = score_passes * samples
            retained = 4 * samples * (self.vocab if name == "token_distribution" else 2)
        elif name == "prediction_trajectory":
            forwards = samples * sites
            projections = 3 * self.vocab * forwards  # Direct logits and two projected residual rows.
            retained = 16 * forwards
        elif name in {"activation_cosine", "linear_cka"}:
            forwards = samples * sites
            activations = self.hidden * forwards
            retained = 4 * activations
            if name == "linear_cka":
                # Reduction stacks rows and stages a float64 copy of one site's features.
                retained += 16 * self.hidden * samples
        elif name == "attention":
            forwards = samples * sites
            attention = heads * repeats * sum(length ** 2 for length in lengths)
            retained = 4 * heads * repeats * sum(lengths)
        elif name == "intervention_dependency":
            forwards = (8 * score_passes + 4) * samples * sites
            activations = 4 * self.hidden * samples * sites  # Patched, reverse, matched and half strength.
            retained = 8 * 8 * samples * sites
        else:
            raise AssertionError("Unexpected comparison metric")

        # Runtime RSS is measured separately. The estimate assumes eager attention and serial model residency.
        scratch = (peak * (self.vocab + self.layers * self.hidden) + self.layers * self.heads * peak ** 2)
        projection_scratch = 3 * self.vocab if projections else 0
        return BranchCost(
            forward_passes=forwards, activation_elements=activations, attention_elements=attention,
            projection_elements=projections, peak_tokens=peak,
            working_bytes=self.weights + 4 * (scratch + projection_scratch), retained_bytes=retained,
        )


def total_cost(metrics: list[tuple[BranchCost, BranchCost, int]]) -> ComparisonCost | None:
    if not metrics:
        return None

    def fold(branch: int):
        costs = [row[branch] for row in metrics]
        return BranchCost(
            forward_passes=sum(cost.forward_passes for cost in costs),
            activation_elements=sum(cost.activation_elements for cost in costs),
            attention_elements=sum(cost.attention_elements for cost in costs),
            projection_elements=sum(cost.projection_elements for cost in costs),
            peak_tokens=max(cost.peak_tokens for cost in costs),
            working_bytes=max(cost.working_bytes for cost in costs),
            retained_bytes=sum(cost.retained_bytes for cost in costs),
        )

    reference, candidate = fold(0), fold(1)
    reduction = sum(row[2] for row in metrics)
    retained = 2 * reference.retained_bytes + candidate.retained_bytes
    return ComparisonCost(
        reference=reference, reference_repeat=reference, candidate=candidate,
        total_forward_passes=2 * reference.forward_passes + candidate.forward_passes,
        activation_elements=2 * reference.activation_elements + candidate.activation_elements,
        attention_elements=2 * reference.attention_elements + candidate.attention_elements,
        projection_elements=2 * reference.projection_elements + candidate.projection_elements,
        reduction_bytes=reduction,
        estimated_peak_memory_bytes=max(reference.working_bytes, candidate.working_bytes, reduction) + retained,
    )


def exceeded_limits(cost: ComparisonCost, limits: ComparisonLimits) -> list[str]:
    return [name for name, observed, limit in (
        ("forward_pass_limit_exceeded", cost.total_forward_passes, limits.max_forward_passes),
        ("activation_limit_exceeded", cost.activation_elements, limits.max_activation_elements),
        ("memory_limit_exceeded", cost.estimated_peak_memory_bytes, limits.max_memory_mb * 1024 ** 2),
    ) if observed > limit]

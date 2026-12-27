"""Permissioned, bounded model observation and matched internal interventions."""
from __future__ import annotations

from copy import deepcopy
import math
from statistics import fmean
from typing import Annotated, Any, Callable, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import StrictModel


class Capabilities(StrictModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["black_box", "gray_box", "white_box"]
    allowed_signals: tuple[str, ...]
    can_intervene: bool
    can_export_tensors: bool
    unavailable_signals: dict[str, str] = Field(default_factory=dict)


def resolve_capabilities(*, mode: str, rights: list[str], available_signals: list[str]) -> Capabilities:
    """Resolve operator-verified rights against signals actually provided."""
    if "observe" not in rights:
        raise PermissionError("Observation rights are required")
    permitted = {
        "black_box": {"text", "tool_activity", "response_metadata"},
        "gray_box": {"text", "tool_activity", "response_metadata", "logits", "hidden_states", "telemetry"},
        "white_box": {"text", "tool_activity", "response_metadata", "logits", "hidden_states", "telemetry", "activations"},
    }
    if mode not in permitted:
        raise ValueError("Unknown access mode")
    if mode == "white_box" and "instrument" not in rights:
        raise PermissionError("White-box access requires instrumentation rights")
    signals = tuple(sorted(permitted[mode].intersection(available_signals)))
    internal = mode == "white_box" and "activations" in signals
    return Capabilities(
        mode=mode, allowed_signals=signals,
        can_intervene=internal and "intervene" in rights,
        can_export_tensors=internal and "export_tensors" in rights,
    )


def validate_revision(revision: str) -> None:
    import re
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", revision):
        raise ValueError("A pinned model commit revision is required")


class TokenAlignmentError(ValueError):
    """The declared donor and recipient positions cannot be used."""


class CapturePlan(StrictModel):
    tenant_id: UUID
    model_id: Annotated[str, Field(min_length=1, max_length=256)]
    model_revision: Annotated[str, Field(min_length=1, max_length=128)]
    approved: bool
    layers: list[Annotated[int, Field(strict=True, ge=0, le=255)]] = Field(min_length=1, max_length=256)
    token_indices: list[Annotated[int, Field(strict=True, ge=0, le=4095)]] = Field(min_length=1, max_length=4096)
    max_elements: Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
    max_runtime_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 120
    retain_raw_tensors: bool = False
    retention_seconds: Annotated[int, Field(strict=True, ge=1, le=2_592_000)]


class CaptureResult(StrictModel):
    model_id: str
    model_revision: str
    summaries: dict[str, dict[str, float | int]]
    activation_histograms: dict[str, list[int]] = Field(default_factory=dict)
    raw_tensors: dict[str, Any] | None = None
    retention_seconds: int


def _activation_counts(values, low, high):
    """Count values in equal-width intervals without preserving feature indices."""
    if low == high:
        return [len(values)]
    bins = [0] * 24
    for value in values:
        index = int(((value - low) / (high - low)) * len(bins))
        bins[min(index, len(bins) - 1)] += 1
    return bins


def capture_activations(*, plan: CapturePlan, tenant_id: UUID, capabilities: Capabilities, adapter: Any) -> CaptureResult:
    """Run a trusted adapter, always removing temporary instrumentation."""
    plan = CapturePlan.model_validate(plan.model_dump())
    if plan.tenant_id != tenant_id:
        raise TenantIsolationError("Cross-tenant capture denied")
    if not plan.approved or "activations" not in capabilities.allowed_signals or capabilities.mode != "white_box":
        raise PermissionError("Approved white-box activation scope is required")
    if plan.retain_raw_tensors and not capabilities.can_export_tensors:
        raise PermissionError("Raw tensor export permission is required")
    validate_revision(plan.model_revision)
    if (plan.model_id, plan.model_revision) != (adapter.model_id, adapter.revision):
        raise ValueError("Adapter identity differs from the approved capture")
    try:
        # Real adapters receive this cap before executing the model.
        if hasattr(adapter, "validate_selection"):
            adapter.validate_selection(plan.layers, plan.token_indices, plan.max_elements)
        tensors = adapter.capture(layers=plan.layers, token_indices=plan.token_indices)
        if set(tensors) != {f"layer.{layer}" for layer in plan.layers}:
            raise ValueError("Adapter returned unexpected activation layers")
        total = 0
        summaries = {}
        histograms = {}
        for name, matrix in tensors.items():
            if len(matrix) != len(plan.token_indices):
                raise ValueError("Adapter returned unexpected token selection")
            values = [value for row in matrix for value in row]
            total += len(values)
            if total > plan.max_elements:
                raise ValueError("Activation element budget exceeded")
            if not values or any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
                raise ValueError("Invalid activation values")
            summaries[name] = {"element_count": len(values), "mean": fmean(values), "min": min(values), "max": max(values)}
            if len(values) >= 32:
                histograms[name] = _activation_counts(values, summaries[name]["min"], summaries[name]["max"])
        return CaptureResult(
            activation_histograms=histograms,
            model_id=plan.model_id, model_revision=plan.model_revision, summaries=summaries,
            raw_tensors=deepcopy(tensors) if plan.retain_raw_tensors else None,
            retention_seconds=plan.retention_seconds,
        )
    finally:
        adapter.clear_hooks()


class InterventionReport(StrictModel):
    model_revision: str
    mean_effect: float
    counterexample_seeds: list[int]
    observations: list[dict[str, Any]]
    limitations: list[str]


class InternalIntervention(StrictModel):
    kind: Literal["patch", "ablate"]
    layer: Annotated[int, Field(strict=True, ge=0, le=255)]
    token_index: Annotated[int, Field(strict=True, ge=0, le=4095)]


def run_internal_intervention(
    *, capabilities: Capabilities, approved: bool, model_revision: str, seeds: list[int],
    intervention: dict[str, Any], execute: Callable[..., dict[str, Any]],
) -> InterventionReport:
    if approved is not True or not capabilities.can_intervene or capabilities.mode != "white_box":
        raise PermissionError("Approved intervention rights are required")
    validate_revision(model_revision)
    InternalIntervention.model_validate(intervention)
    if not seeds or len(seeds) > 100 or len(set(seeds)) != len(seeds) or any(type(seed) is not int or seed < 0 for seed in seeds):
        raise ValueError("Use between 1 and 100 distinct nonnegative seeds")
    observations, effects, counterexamples = [], [], []
    for seed in seeds:
        control = deepcopy(execute(seed=seed, intervention=None))
        changed = deepcopy(execute(seed=seed, intervention=deepcopy(intervention)))
        for output in (control, changed):
            score = output.get("score")
            if type(score) not in (int, float) or not math.isfinite(score):
                raise ValueError("Intervention scores must be finite")
        effect = changed["score"] - control["score"]
        if not math.isfinite(effect):
            raise ValueError("Intervention effect must be finite")
        effects.append(effect)
        if effect < 0:
            counterexamples.append(seed)
        observations.append({"seed": seed, "control": control, "intervention": changed, "effect": effect})
    return InterventionReport(
        model_revision=model_revision, mean_effect=fmean(effects),
        counterexample_seeds=counterexamples, observations=observations,
        limitations=["Effects describe the matched inputs and selected intervention only.",
                     "Scores do not establish comprehensive mechanisms or hidden reasoning."],
    )


def worker_pool_for(plan: CapturePlan) -> str:
    return "forensics_gpu"

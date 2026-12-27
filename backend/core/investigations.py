"""Frozen comparison contracts and model-only behavioral measurements."""

from statistics import fmean
from math import isfinite
from time import monotonic
from typing import Annotated, Callable, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_serializer, model_validator

from backend.core.hypothesis import classify_effect
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.gray_box import GrayBoxAdapter, unavailable
from backend.schemas.entities import StrictModel


Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Prompt = Annotated[str, Field(min_length=1, max_length=8192)]
Seed = Annotated[int, Field(strict=True, ge=0, le=2**32 - 1)]


class InvestigationRequest(StrictModel):
    target_id: Label
    pilot_cohort: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")] | None = None
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    project_id: UUID | None = None


class ComparisonInput(StrictModel):
    id: Label
    baseline_prompt: Prompt
    changed_prompt: Prompt
    expected_output: Prompt
    group: Literal["comparison", "repeatability", "held_out"] = "comparison"


class ComparisonMetric(StrictModel):
    name: Literal["exact_match"]
    units: Literal["fraction"]


class ComparisonBudget(StrictModel):
    max_runtime_seconds: Annotated[int, Field(strict=True, ge=1, le=300)]
    max_cpu_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] | None = None
    max_memory_mb: Annotated[int, Field(strict=True, ge=32, le=262144)] | None = None

    @model_serializer(mode="wrap")
    def serialize_budget(self, serialize):
        # Preserve old frozen-plan and benchmark digests when optional process
        # limits were not declared.
        return {name: value for name, value in serialize(self).items() if value is not None}


class ComparisonPlanSettings(StrictModel):
    question: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    input_set_version: Label
    expected_direction: Literal["decrease", "increase", "no_change"]
    repetitions: Annotated[int, Field(strict=True, ge=1, le=10)]
    seeds: list[Seed] = Field(min_length=1, max_length=10)
    resource_limit: ComparisonBudget
    prompt_version: Label | None = None
    tokenizer_version: Label | None = None
    adapter_version: Label | None = None
    model_config_version: Label | None = None
    generation_settings: dict[str, str | int | float | bool] | None = None
    runtime_fingerprint: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None

    @model_serializer(mode="wrap")
    def serialize_runtime(self, serialize):
        result = serialize(self)
        if self.runtime_fingerprint is None:
            result.pop("runtime_fingerprint", None)
        return result

    @model_validator(mode="after")
    def validate_pairs(self):
        if len(self.seeds) != self.repetitions:
            raise ValueError("Provide one seed per repetition")
        if len({item.id for item in self.inputs}) != len(self.inputs):
            raise ValueError("Input IDs must be unique")
        return self


class ComparisonPlan(ComparisonPlanSettings):
    inputs: list[ComparisonInput] = Field(min_length=1, max_length=20)
    metric: ComparisonMetric
    access_mode: Literal["black_box", "gray_box"] = "black_box"
    requested_signals: list[Label] = Field(default_factory=list, max_length=8)

    def validate_repeatability(self) -> None:
        for item in self.inputs:
            if item.group == "repeatability" and item.baseline_prompt != item.changed_prompt:
                raise ValueError("Repeatability pairs require identical prompts")


class InvestigationRunRequest(StrictModel):
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    source_run_id: UUID | None = None


def target_snapshot(target_id: str, target: ForensicsTarget) -> dict:
    return {
        "target_id": target_id,
        "model_id": target.model_id,
        "requested_revision": target.revision or None,
        "access_mode": "black_box",
    }


def compare(
    service: ForensicsService, tenant_id: UUID, requested_target: dict, plan: ComparisonPlan,
    record: Callable[[dict], None],
) -> dict:
    target = service.comparison_target(
        tenant_id, requested_target["target_id"], plan.access_mode, plan.requested_signals,
    )
    if target.model_id != requested_target["model_id"]:
        raise ValueError("Configured target identity changed")
    requested_revision = requested_target["requested_revision"]
    deadline = monotonic() + plan.resource_limit.max_runtime_seconds
    pairs = []
    revision_incomplete = False
    checkpoint = None

    def adapter_for_prompt(prompt):
        nonlocal checkpoint
        if checkpoint is not None:
            checkpoint.set_inputs(prompt=prompt)
            return checkpoint
        adapter = target.adapter_factory(prompt=prompt)
        if isinstance(adapter, TransformerForensicsAdapter):
            checkpoint = adapter
        return adapter

    for example in plan.inputs:
        for repetition, seed in enumerate(plan.seeds, start=1):
            pair = {"input_id": example.id, "group": example.group, "repetition": repetition, "seed": seed}
            baseline = _observe(target, requested_revision, example, "baseline", seed, deadline, plan.requested_signals,
                                adapter_for_prompt)
            record({**pair, **baseline})
            changed = _observe(target, requested_revision, example, "changed", seed, deadline, plan.requested_signals,
                               adapter_for_prompt)
            record({**pair, **changed})
            effect = None
            if baseline["score"] is not None and changed["score"] is not None:
                effect = changed["score"] - baseline["score"]
            baseline_revision, changed_revision = baseline["observed_revision"], changed["observed_revision"]
            revision_drift = (
                baseline["revision_status"] == "drift" or changed["revision_status"] == "drift"
                or (baseline_revision is not None and changed_revision is not None
                    and baseline_revision != changed_revision)
            )
            if effect is not None and (baseline_revision is None) != (changed_revision is None):
                revision_incomplete = True
            status = classify_effect(
                effect, plan.expected_direction, 0,
                valid=not revision_drift and (baseline_revision is None) == (changed_revision is None),
            )
            counterexample = status == "contradicted"
            pairs.append({
                **pair, "effect": effect, "counterexample": counterexample, "hypothesis_status": status,
                "revision_drift": revision_drift,
            })
    effects = [pair["effect"] for pair in pairs if pair["effect"] is not None]
    limitations = []
    if any(pair["revision_drift"] for pair in pairs):
        limitations.append("Observed model revision changed during the comparison or differs from the approved revision.")
    if revision_incomplete:
        limitations.append("One arm of a scored pair did not report a model revision.")
    return {
        "status": "succeeded" if effects else "failed",
        "outcome": "inconclusive" if len(effects) != len(pairs) or limitations else (
            "measured_effect" if any(effects) else "null_effect"
        ),
        "limitations": limitations,
        "pairs": pairs,
        "scored_pairs": len(effects),
        "planned_pairs": len(pairs),
        "mean_effect": fmean(effects) if effects else None,
        "unavailable_signals": {
            "activations": "Activations are unavailable in behavioral comparisons.",
            "tool_activity": "This comparison does not collect tool activity.",
            "usage": "This adapter does not collect usage for comparisons.",
            "cost": "This adapter does not collect cost for comparisons.",
        },
    }


def _observe(
    target: ForensicsTarget, requested_revision: str | None, example: ComparisonInput,
    condition: str, seed: int, deadline: float, requested_signals: list[str],
    adapter_for_prompt,
) -> dict:
    observation = {
        "condition": condition, "collection_status": "failed", "score": None, "output": None,
        "observed_revision": None, "revision_status": "unknown", "duration_ms": None,
        "usage": None, "cost": None,
    }
    started = monotonic()
    if requested_signals:
        observation["signals"] = {
            signal: unavailable("The approved adapter did not collect this signal.")
            for signal in requested_signals if signal != "text"
        }
    if started >= deadline:
        return {**observation, "missing_reason": "Runtime budget exhausted before inference."}
    try:
        prompt = example.baseline_prompt if condition == "baseline" else example.changed_prompt
        adapter = adapter_for_prompt(prompt)
        if getattr(adapter, "model_id", None) != target.model_id:
            raise ValueError("Adapter model identity mismatch")
        try:
            if isinstance(adapter, GrayBoxAdapter):
                response = adapter.generate(seed=seed, timeout=min(10, max(0.001, deadline - monotonic())))
            else:
                response = adapter.generate(seed=seed)
            for signal in observation.get("signals", {}):
                value = response.get("signals", {}).get(signal)
                if value is not None and monotonic() < deadline:
                    observation["signals"][signal] = value
            output = response["text"]
        finally:
            revision = getattr(adapter, "revision", None) or None
            observation["observed_revision"] = revision
            observation["revision_status"] = (
                "unknown" if not revision or not requested_revision else
                "matched" if revision == requested_revision else "drift"
            )
        if not isinstance(output, str) or len(output) > 32768:
            raise ValueError("Invalid comparison output")
        finished = monotonic()
        observation["duration_ms"] = (finished - started) * 1000
        if finished >= deadline:
            return {**observation, "missing_reason": "Inference exceeded the runtime budget."}
        usage = response.get("usage")
        if isinstance(usage, dict):
            observation["usage"] = {
                key: value for key, value in usage.items()
                if key in {"input_tokens", "output_tokens"} and type(value) is int and value >= 0
            } or None
        cost = response.get("cost")
        if type(cost) in {int, float} and cost >= 0 and isfinite(cost):
            observation["cost"] = cost
        return {
            **observation, "collection_status": "collected", "output": {"text": output},
            "score": int(output.strip() == example.expected_output.strip()), "missing_reason": None,
        }
    except Exception:
        return {
            **observation, "duration_ms": (monotonic() - started) * 1000,
            "missing_reason": "The approved adapter could not collect text.",
        }

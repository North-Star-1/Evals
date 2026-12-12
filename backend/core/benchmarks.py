"""Frozen benchmark specifications and scoring for paired exact-match runs."""

from hashlib import sha256
import json
from statistics import fmean
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.core.investigations import ComparisonBudget, ComparisonMetric, ComparisonPlan, Label, Prompt, Seed
from backend.schemas.entities import StrictModel


class BenchmarkArms(StrictModel):
    baseline: Prompt
    changed: Prompt


class BenchmarkCase(StrictModel):
    id: Label
    arms: BenchmarkArms
    expected_output: Prompt


class BenchmarkAcceptance(StrictModel):
    minimum_changed_accuracy: float = Field(ge=0, le=1)


class BenchmarkSpec(StrictModel):
    id: str = Field(pattern=r"^(MI[1-4]|BE[1-3]|OB[1-4]|AD[1-3]|DX[1-2])$")
    version: int = Field(strict=True, ge=1, le=2**63 - 1)
    name: Label
    fixture_digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    cases: list[BenchmarkCase] = Field(min_length=1, max_length=20)
    supported_models: list[Label] = Field(min_length=1, max_length=20)
    access_mode: Literal["black_box", "gray_box"]
    required_signals: list[Label] = Field(min_length=1, max_length=8)
    adapter_version: Label
    scorer_version: Label
    arms: tuple[Literal["baseline"], Literal["changed"]]
    controls: list[Prompt] = Field(min_length=1, max_length=20)
    limitations: list[Prompt] = Field(min_length=1, max_length=20)
    resource_limit: ComparisonBudget
    seeds: list[Seed] = Field(min_length=1, max_length=10)
    metric: ComparisonMetric
    acceptance_rule: BenchmarkAcceptance
    absolute_tolerance: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_fixture(self):
        fixture = [case.model_dump(mode="json") for case in self.cases]
        digest = sha256(json.dumps(fixture, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if self.fixture_digest != "sha256:" + digest:
            raise ValueError("Fixture digest does not match benchmark cases")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Benchmark case IDs must be unique")
        return self

    def comparison_plan(self) -> dict:
        if self.scorer_version != "exact-match-v1":
            raise ValueError("The pinned scorer version is unavailable")
        return ComparisonPlan(
            input_set_version=self.fixture_digest, expected_direction="no_change",
            inputs=[
                {
                    "id": case.id, "baseline_prompt": case.arms.baseline,
                    "changed_prompt": case.arms.changed, "expected_output": case.expected_output,
                }
                for case in self.cases
            ],
            repetitions=len(self.seeds), seeds=self.seeds, resource_limit=self.resource_limit,
            metric=self.metric, adapter_version=self.adapter_version, access_mode=self.access_mode,
            requested_signals=self.required_signals,
        ).model_dump(mode="json")

    def run_snapshot(self) -> dict:
        return {**self.model_dump(mode="json", include={
            "id", "version", "fixture_digest", "adapter_version", "scorer_version", "required_signals",
            "metric", "acceptance_rule", "absolute_tolerance", "controls", "limitations",
        }), "planned_pairs": len(self.cases) * len(self.seeds)}


class BenchmarkRunRequest(StrictModel):
    investigation_id: UUID


class BenchmarkPromotion(StrictModel):
    reference_run_id: UUID
    reproduction_run_id: UUID


def score_paired_run(benchmark: dict, observations: list[dict], pairs: list[dict]) -> dict:
    required = set(benchmark["required_signals"]) - {"text"}
    missing_signal = False
    grouped = {}
    for row in observations:
        grouped.setdefault((row["input_id"], row["repetition"]), {})[row["condition"]] = row
    references, baseline_scores, changed_scores = [], [], []
    for pair in pairs:
        arms = grouped.get((pair["input_id"], pair["repetition"]), {})
        if set(arms) != {"baseline", "changed"}:
            continue
        if any(
            arm.get("signals", {}).get(signal, {}).get("status") != "available"
            for arm in arms.values() for signal in required
        ):
            missing_signal = True
            continue
        if pair["revision_drift"] or any(arm["collection_status"] != "collected" for arm in arms.values()):
            continue
        scores_by_arm = {
            condition: int(arm["metric_input"]["observed_text"].strip() == arm["metric_input"]["expected_output"].strip())
            for condition, arm in arms.items()
        }
        if any(arm["score"] != scores_by_arm[condition] for condition, arm in arms.items()):
            continue
        for condition, scores in (("baseline", baseline_scores), ("changed", changed_scores)):
            arm = arms[condition]
            scores.append(scores_by_arm[condition])
            references.append({
                "input_id": pair["input_id"], "repetition": pair["repetition"], "condition": condition,
                "artifact_id": arm["artifact_id"], "artifact_digest": arm["artifact_digest"],
                "span_id": arm["span_id"], "attempt_id": arm["attempt_id"],
            })
    eligible = len(baseline_scores)
    excluded = benchmark["planned_pairs"] - eligible
    baseline = fmean(baseline_scores) if eligible else None
    changed = fmean(changed_scores) if eligible else None
    delta = changed - baseline if eligible else None
    if excluded:
        status = "unavailable_signal" if missing_signal else "evaluator_failure"
    elif changed < benchmark["acceptance_rule"]["minimum_changed_accuracy"]:
        status = "measured_failure"
    else:
        status = "null_effect" if delta == 0 else "measured_pass"
    return {
        "status": status, "eligible_pairs": eligible, "excluded_pairs": excluded,
        "baseline_accuracy": baseline, "changed_accuracy": changed, "score_delta": delta,
        "evidence_refs": references,
    }

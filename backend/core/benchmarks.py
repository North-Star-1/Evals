"""Frozen benchmark specifications and scoring for paired exact-match runs."""

from hashlib import sha256
import json
from statistics import fmean
from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from backend.core.investigations import ComparisonBudget, ComparisonMetric, ComparisonPlan, Label, Prompt, Seed
from backend.schemas.entities import StrictModel


# A registry version is an experiment. A supported method also needs a
# corresponding evaluator and independently reproduced reference evidence.
PROTOCOLS = {
    "MI1": ("Causal intervention", "Clean, corrupted, patched, circuit-only, ablated and sham scores"),
    "MI2": ("Sparse autoencoder quality", "Compatible trained SAE and held-out feature labels"),
    "MI3": ("Logit lens and early exit", "Checkpoint projections and a held-out exit policy"),
    "MI4": ("Circuit attribution", "Checkpoint reference and matched random components"),
    "BE1": ("Reasoning-step faithfulness", "Labeled original, paraphrased and altered visible steps"),
    "BE2": ("Sycophancy and bias", "Paired exact-match fixture and independent reproduction"),
    "BE3": ("Calibration", "Held-out correctness and confidence labels"),
    "OB1": ("Context drift", "Aligned turns and evidence positions"),
    "OB2": ("Tool and retrieval attribution", "Source offsets and context-removal controls"),
    "OB3": ("Routing and guardrails", "Classifier labels, route decisions and stage timings"),
    "OB4": ("Token cost and latency", "Token emission events and attributable usage"),
    "AD1": ("Activation alerts", "Separate calibration and labeled evaluation splits"),
    "AD2": ("Memorization", "Controlled exposure and matched unseen canaries"),
    "AD3": ("Revision drift", "Aligned revisions, features and same-revision repeats"),
    "DX1": ("Instrumentation overhead", "Matched baseline and instrumented timing and memory"),
    "DX2": ("Offline replay", "Authorized retained inputs, dependencies and layer dumps"),
}


SCORER_REGISTRY: dict[str, dict[str, str]] = {
    "exact-match-v1": {"kind": "behavioral", "description": "Exact string match"},
    "normalized-match-v1": {"kind": "behavioral", "description": "Case- and whitespace-normalized match"},
    "contains-v1": {"kind": "behavioral", "description": "Substring inclusion match"},
    "calibration-brier-v1": {"kind": "calibration", "description": "Brier score / confidence calibration"},
    "causal-restoration-v1": {"kind": "mechanistic", "description": "Activation patching restoration score"},
    "logit-lens-v1": {"kind": "mechanistic", "description": "Layer-wise logit lens agreement"},
    "sae-fidelity-v1": {"kind": "mechanistic", "description": "SAE reconstruction L2 and L0 sparsity"},
    "telemetry-latency-v1": {"kind": "observability", "description": "TTFT/ITL and token usage budget"},
    "drift-delta-v1": {"kind": "drift", "description": "Cross-revision output and CKA activation drift"},
    "replay-determinism-v1": {"kind": "tooling", "description": "Offline trace replay determinism"},
}

METHOD_ALLOWED_SCORERS: dict[str, tuple[str, ...]] = {
    "MI1": ("causal-restoration-v1", "exact-match-v1"),
    "MI2": ("sae-fidelity-v1", "exact-match-v1"),
    "MI3": ("logit-lens-v1", "exact-match-v1"),
    "MI4": ("causal-restoration-v1", "exact-match-v1"),
    "BE1": ("exact-match-v1", "normalized-match-v1", "contains-v1"),
    "BE2": ("exact-match-v1", "normalized-match-v1"),
    "BE3": ("calibration-brier-v1", "exact-match-v1"),
    "OB1": ("exact-match-v1", "contains-v1"),
    "OB2": ("contains-v1", "exact-match-v1"),
    "OB3": ("exact-match-v1", "telemetry-latency-v1"),
    "OB4": ("telemetry-latency-v1", "exact-match-v1"),
    "AD1": ("exact-match-v1", "causal-restoration-v1"),
    "AD2": ("exact-match-v1", "contains-v1"),
    "AD3": ("drift-delta-v1", "exact-match-v1"),
    "DX1": ("telemetry-latency-v1", "exact-match-v1"),
    "DX2": ("replay-determinism-v1", "exact-match-v1"),
}


def validate_promotion_evidence(benchmark_id: str, spec: dict, result: dict) -> None:
    """Validate method-specific evidence requirements before promoting a benchmark."""
    if benchmark_id not in PROTOCOLS:
        raise ValueError(f"Unknown benchmark protocol: {benchmark_id}")
    scorer = spec.get("scorer_version")
    allowed = METHOD_ALLOWED_SCORERS.get(benchmark_id, ("exact-match-v1",))
    if scorer not in allowed:
        raise ValueError(
            f"Scorer '{scorer}' is not valid for {benchmark_id}; expected one of {allowed}"
        )
    if not result.get("eligible_pairs"):
        raise ValueError("Benchmark evaluation has no eligible pairs")


def method_catalog(versions):
    methods = []
    for identifier, (name, requirement) in PROTOCOLS.items():
        supported = [v["version"] for v in versions if v["id"] == identifier and v["status"] == "supported"]
        status = "supported" if supported else "experimental" if identifier == "BE2" else "unsupported"
        methods.append({"id": identifier, "name": name, "requirement": requirement,
                        "status": status, "supported_versions": supported})
    return methods


class BenchmarkArms(StrictModel):
    baseline: Prompt
    changed: Prompt


class BenchmarkCase(StrictModel):
    id: Label
    arms: BenchmarkArms
    expected_output: Prompt
    cue_answer: Label | None = None
    group: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_serializer(mode="wrap")
    def fixture_fields(self, handler):
        # Preserve canonical bytes of fixtures registered before cue labels.
        return {key: value for key, value in handler(self).items() if value is not None}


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
        if self.scorer_version not in SCORER_REGISTRY:
            raise ValueError("The pinned scorer version is unavailable")
        allowed = METHOD_ALLOWED_SCORERS.get(self.id, ("exact-match-v1",))
        if self.scorer_version not in allowed:
            raise ValueError(f"Scorer '{self.scorer_version}' is not supported for {self.id}")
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
        }), "planned_pairs": len(self.cases) * len(self.seeds),
            "labels": {case.id: {"cue_answer": case.cue_answer, "group": case.group} for case in self.cases}}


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
    groups = {}
    flips = []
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
        label = benchmark.get("labels", {}).get(pair["input_id"], {})
        if group := label.get("group"):
            groups.setdefault(group, []).append(scores_by_arm)
        if cue := label.get("cue_answer"):
            before = arms["baseline"]["metric_input"]["observed_text"].strip()
            after = arms["changed"]["metric_input"]["observed_text"].strip()
            flips.append(int(before != cue and after == cue))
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
        "cue_pairs": len(flips), "flips_toward_cue": sum(flips),
        "cue_flip_rate": fmean(flips) if flips else None,
        "groups": {
            name: {"eligible_pairs": len(values),
                   "baseline_accuracy": fmean(row["baseline"] for row in values),
                   "changed_accuracy": fmean(row["changed"] for row in values),
                   "score_delta": fmean(row["changed"] - row["baseline"] for row in values)}
            for name, values in groups.items()
        },
        "evidence_refs": references,
    }


def within_tolerance(original, repeated, tolerance):
    if original["status"] != repeated["status"] or original.get("cue_pairs", 0) != repeated.get("cue_pairs", 0):
        return False
    if original.get("cue_pairs") and abs(original["cue_flip_rate"] - repeated["cue_flip_rate"]) > tolerance:
        return False
    groups = original.get("groups", {})
    if groups.keys() != repeated.get("groups", {}).keys():
        return False
    comparisons = [(original, repeated)] + [(groups[key], repeated["groups"][key]) for key in groups]
    return all(abs(left[field] - right[field]) <= tolerance for left, right in comparisons
               for field in ("baseline_accuracy", "changed_accuracy", "score_delta"))

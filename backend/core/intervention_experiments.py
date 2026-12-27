"""Frozen white-box comparisons and reproduction against a saved run."""

from math import isfinite
from datetime import datetime, timezone
from statistics import fmean
from time import monotonic
from typing import Annotated, Callable, Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.core.hypothesis import classify_effect
from backend.core.forensics import CapturePlan, TokenAlignmentError, capture_activations, validate_revision
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.forensics_service import ForensicsService
from backend.core.investigations import ComparisonBudget, ComparisonPlanSettings, Label, Prompt
from backend.schemas.entities import StrictModel


TokenIndex = Annotated[int, Field(strict=True, ge=0, le=4095)]
CONDITIONS = ("baseline", "sham", "intervention")


class TokenAlignment(StrictModel):
    rule: Literal["explicit_token_indices"]
    recipient_token_index: TokenIndex
    donor_token_index: TokenIndex | None = None


class InterventionInput(StrictModel):
    id: Label
    group: Literal["repeatability", "held_out"]
    prompt: Prompt
    donor_prompt: Prompt | None = None
    token_alignment: TokenAlignment


class InterventionMetric(StrictModel):
    name: Literal["next_token_probability"]
    units: Literal["probability"]
    target_token: Annotated[str, Field(min_length=1, max_length=128)]


class InterventionSelection(StrictModel):
    kind: Literal["patch", "ablate"]
    layer: Annotated[int, Field(strict=True, ge=0, le=255)]


class InterventionBudget(ComparisonBudget):
    max_activation_elements: Annotated[int, Field(strict=True, ge=1, le=1_000_000)]


class InterventionPlan(ComparisonPlanSettings):
    operation: Literal["intervention"]
    inputs: list[InterventionInput] = Field(min_length=1, max_length=20)
    metric: InterventionMetric
    absolute_tolerance: Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]
    intervention: InterventionSelection
    resource_limit: InterventionBudget
    retain_raw_tensors: bool = False

    @model_validator(mode="after")
    def validate_alignment(self):
        held_out = set()
        repeatability = {item.prompt for item in self.inputs if item.group == "repeatability"}
        for item in self.inputs:
            if item.group == "held_out":
                if item.prompt in repeatability or item.prompt in held_out:
                    raise ValueError("Held-out recipient prompts must be distinct from all other inputs")
                held_out.add(item.prompt)
            has_prompt = item.donor_prompt is not None
            has_index = item.token_alignment.donor_token_index is not None
            if self.intervention.kind == "patch" and not (has_prompt and has_index):
                raise ValueError("Each patch input requires a donor prompt and token index")
            if self.intervention.kind == "ablate" and (has_prompt or has_index):
                raise ValueError("Ablation uses only a recipient token index")
        return self


def run_intervention_experiment(
    service: ForensicsService, tenant_id: UUID, requested_target: dict, plan: InterventionPlan,
    record: Callable[[dict], None],
) -> dict:
    target_id = requested_target["target_id"]
    target = service.intervention_target(tenant_id, target_id, retain_raw_tensors=plan.retain_raw_tensors)
    capabilities = service.capabilities(tenant_id, target_id, "white_box")
    revision = requested_target["requested_revision"]
    validate_revision(revision)
    deadline = monotonic() + plan.resource_limit.max_runtime_seconds
    pairs = []
    executions = {}
    limitations = set()
    if (target.model_id, target.revision) != (requested_target["model_id"], revision):
        return {
            "status": "failed", "outcome": "inconclusive", "scored_pairs": 0,
            "planned_pairs": len(plan.inputs) * plan.repetitions, "mean_effect": None, "pairs": [],
            "limitations": ["The approved model revision changed after the investigation was created."],
            "error": "Pinned model identity is unavailable.",
        }

    checkpoint = None
    for example in plan.inputs:
        position = example.token_alignment.recipient_token_index
        layer = plan.intervention.layer
        adapter, execute, capture, capture_timing = None, None, None, None
        selected_tokens = None
        reason = "The approved adapter could not prepare the intervention."
        try:
            if checkpoint is None:
                adapter = target.adapter_factory(prompt=example.prompt, patch_prompt=example.donor_prompt)
            else:
                checkpoint.set_inputs(prompt=example.prompt, patch_prompt=example.donor_prompt)
                adapter = checkpoint
            if (getattr(adapter, "model_id", None), getattr(adapter, "revision", None)) != (target.model_id, revision):
                reason = "Observed adapter identity differs from the pinned checkpoint."
                raise ValueError(reason)
            execution = {
                key: getattr(adapter, key, None) for key in (
                    "device", "dtype", "adapter_version", "tokenizer_version", "model_config_version",
                )
            }
            if isinstance(adapter, TransformerForensicsAdapter):
                reason = "The trained adapter or tokenizer differs from the frozen plan."
                for key in ("adapter_version", "tokenizer_version", "model_config_version"):
                    pinned = getattr(plan, key)
                    if pinned is not None and execution[key] != pinned:
                        raise ValueError(reason)
                if plan.runtime_fingerprint:
                    execution["runtime_fingerprint"] = adapter.runtime_fingerprint
                    execution["dependency_versions"] = target.runtime_profile["dependencies"]
                checkpoint = adapter
            executions[example.id] = execution
            reason = "The selected layer or activation element budget is invalid."
            adapter.validate_selection([layer], [position], plan.resource_limit.max_activation_elements)
            if checkpoint is not None:
                selected_tokens = checkpoint.describe_selection(position, example.token_alignment.donor_token_index)
            reason = "The score target does not resolve to a usable single token."
            if isinstance(adapter, TransformerForensicsAdapter):
                execute = adapter.executor(target_token=plan.metric.target_token, metric="next_token_probability")
            else:
                execute = adapter.executor(target_token=plan.metric.target_token)
            if callable(getattr(adapter, "capture", None)):
                capture_plan = CapturePlan(
                    tenant_id=tenant_id, model_id=target.model_id, model_revision=revision, approved=True,
                    layers=[layer], token_indices=[position], max_elements=plan.resource_limit.max_activation_elements,
                    retain_raw_tensors=plan.retain_raw_tensors, retention_seconds=3600,
                )
                reason = "Scoped activation capture could not be collected."
                capture_started = datetime.now(timezone.utc)
                try:
                    capture = capture_activations(
                        plan=capture_plan, tenant_id=tenant_id, capabilities=capabilities, adapter=adapter,
                    )
                finally:
                    capture_ended = datetime.now(timezone.utc)
                    capture_timing = {
                        "started_at": capture_started.isoformat(), "ended_at": capture_ended.isoformat(),
                        "status": "collected" if capture is not None else "failed",
                        "missing_reason": None if capture is not None else reason,
                    }
            elif plan.retain_raw_tensors:
                reason = "The approved adapter cannot capture raw tensors."
                raise ValueError(reason)
            reason = None
        except TokenAlignmentError:
            execute = None
            reason = "Recipient token alignment is unavailable."
            limitations.add(reason)
        except Exception:
            execute = None
            limitations.add(reason)
        finally:
            if adapter is not None:
                adapter.clear_hooks()

        for repetition, seed in enumerate(plan.seeds, start=1):
            measurements = {}
            pair = {"input_id": example.id, "group": example.group, "repetition": repetition, "seed": seed}
            selection = {"layer": layer, "token_index": position}
            for condition in CONDITIONS:
                intervention = None
                if condition == "sham":
                    intervention = {**selection, "kind": "sham"}
                if condition == "intervention":
                    intervention = {**selection, "kind": plan.intervention.kind}
                    if plan.intervention.kind == "patch":
                        intervention["donor_token_index"] = example.token_alignment.donor_token_index
                score, missing, duration = _score_arm(adapter, execute, seed, intervention, deadline, reason)
                arm = {
                    **pair, "condition": condition, "score": score, "missing_reason": missing,
                    "collection_status": "collected" if missing is None else "failed", "duration_ms": duration,
                    "observed_revision": getattr(adapter, "revision", None), "usage": None, "cost": None,
                    "revision_status": _revision_status(adapter, revision),
                    "device": getattr(adapter, "device", None),
                    "layer": layer, "token_alignment": example.token_alignment.model_dump(mode="json"),
                    "output": {"score": score} if score is not None else None,
                }
                if arm["revision_status"] == "unknown":
                    arm.update(score=None, output=None, collection_status="failed",
                               missing_reason="The observed checkpoint revision is unknown.")
                elif arm["revision_status"] == "drift":
                    arm.update(score=None, output=None, collection_status="failed",
                               missing_reason="Observed model revision changed during inference.")
                if condition == "baseline" and selected_tokens and arm["output"] is not None:
                    arm["output"]["selected_tokens"] = selected_tokens
                if condition == "baseline" and repetition == 1 and capture is not None:
                    arm["activation_summaries"] = capture.summaries
                    arm["raw_tensors"] = capture.raw_tensors
                if condition == "baseline" and repetition == 1 and capture_timing is not None:
                    arm["capture"] = capture_timing
                if isinstance(adapter, TransformerForensicsAdapter):
                    arm["hook_cleanup"] = adapter.verify_cleanup()
                record(arm)
                measurements[condition] = arm["score"]
                if arm["missing_reason"]:
                    limitations.add(arm["missing_reason"])
            pairs.append({**pair, **_interpret(measurements, plan)})

    eligible = [pair for pair in pairs if pair["control_passed"] is True and pair["effect"] is not None]
    accepted_effects = [pair["effect"] for pair in eligible]
    groups = {}
    for group in ("repeatability", "held_out"):
        effects = [pair["effect"] for pair in eligible if pair["group"] == group]
        groups[group] = {
            "planned_pairs": sum(pair["group"] == group for pair in pairs),
            "scored_pairs": len(effects),
            "mean_effect": fmean(effects) if effects else None,
        }
    if not groups["held_out"]["planned_pairs"]:
        limitations.add("No held-out prompts were declared. Results cover repeatability only.")
    if any(pair["control_passed"] is False for pair in pairs):
        limitations.add("Sham score exceeded the frozen tolerance on one or more pairs.")
    limitations.add("Effects are scoped to the tested inputs and checkpoint. No sampling uncertainty interval was estimated.")
    return {
        "status": "succeeded" if any(pair["effect"] is not None for pair in pairs) else "failed",
        "outcome": "inconclusive" if len(accepted_effects) != len(pairs) else (
            "measured_effect" if any(abs(effect) > plan.absolute_tolerance for effect in accepted_effects) else "null_effect"
        ),
        "groups": groups,
        "pairs": pairs, "scored_pairs": len(accepted_effects), "planned_pairs": len(pairs),
        "mean_effect": fmean(accepted_effects) if accepted_effects else None,
        "execution": {
            **next(iter(executions.values()), {}), "inputs": executions,
            "model_id": target.model_id, "model_revision": revision,
            "inference_settings": {
                "score": plan.metric.name, "seeds": plan.seeds,
                **(checkpoint.inference_settings if checkpoint is not None else {}),
            },
        },
        "limitations": sorted(limitations),
        "unavailable_signals": {"usage": "Usage was not collected.", "cost": "Cost was not collected."},
    }


def _revision_status(adapter, expected):
    observed = getattr(adapter, "revision", None)
    return "unknown" if not observed else "matched" if observed == expected else "drift"


def _score_arm(adapter, execute, seed, intervention, deadline, preparation_error):
    started = monotonic()
    if execute is None:
        return None, preparation_error, 0
    if started >= deadline:
        return None, "Runtime budget exhausted before inference.", 0
    score, missing = None, None
    try:
        value = execute(seed=seed, intervention=intervention)["score"]
        if type(value) not in {int, float} or not isfinite(value) or not 0 <= value <= 1:
            raise ValueError("Invalid next-token probability")
        score = value
    except ValueError as exc:
        missing = (
            "Donor token alignment is unavailable."
            if isinstance(exc, TokenAlignmentError) or "align" in str(exc).casefold()
            else "The approved adapter could not score this arm."
        )
    except Exception:
        missing = "The approved adapter could not score this arm."
    finally:
        adapter.clear_hooks()
    finished = monotonic()
    if finished >= deadline:
        score, missing = None, "Inference exceeded the runtime budget."
    return score, missing, (finished - started) * 1000


def _interpret(scores, plan: InterventionPlan) -> dict:
    baseline, sham, changed = (scores[condition] for condition in CONDITIONS)
    sham_effect = sham - baseline if sham is not None and baseline is not None else None
    effect = changed - baseline if changed is not None and baseline is not None else None
    control_passed = abs(sham_effect) <= plan.absolute_tolerance if sham_effect is not None else None
    status = classify_effect(effect, plan.expected_direction, plan.absolute_tolerance, valid=control_passed)
    return {"effect": effect, "sham_effect": sham_effect, "control_passed": control_passed,
            "hypothesis_status": status,
            "counterexample": {"supported": False, "contradicted": True}.get(status)}


def reproduce_intervention(source: dict, rerun: dict, tolerance: float) -> dict:
    plan = source["plan"]
    expected = {
        (item["id"], repetition, seed, condition)
        for item in plan["inputs"]
        for repetition, seed in enumerate(plan["seeds"], start=1)
        for condition in CONDITIONS
    }
    limitations = []
    unknown_versions = set()

    def index(run, label):
        arms = run["observations"]
        indexed = {
            (arm["input_id"], arm["repetition"], arm["seed"], arm["condition"]): arm
            for arm in arms
        }
        if len(indexed) != len(arms) or indexed.keys() - expected:
            limitations.append(f"{label} observations contain duplicate or unexpected arms.")
        for status in ("unknown", "drift"):
            if any((arm.get("revision_status") or "unknown") == status for arm in arms):
                limitations.append(f"{label} checkpoint revision status is {status}.")
        executions = run.get("execution", {}).get("inputs", {})
        for field in ("adapter_version", "tokenizer_version", "model_config_version"):
            if any(not executions.get(item["id"], {}).get(field) for item in plan["inputs"]):
                unknown_versions.add(field)
        return indexed

    original, repeated = index(source, "Source"), index(rerun, "Rerun")
    deltas, missing = [], []
    for key in sorted(expected):
        before, after = original.get(key, {}), repeated.get(key, {})
        left, right = before.get("score"), after.get("score")
        row = {
            "input_id": key[0], "repetition": key[1], "seed": key[2], "condition": key[3],
            "source_score": left, "rerun_score": right,
        }
        if left is None or right is None:
            for label, arm in (("source", before), ("rerun", after)):
                if arm.get("score") is None:
                    row[f"{label}_reason"] = arm.get("missing_reason") or "No score recorded."
            missing.append(row)
        else:
            deltas.append({**row, "absolute_difference": abs(left - right)})

    maximum = max((item["absolute_difference"] for item in deltas), default=None)
    if missing or not deltas:
        limitations.append("Some source or rerun arms lacked a comparable score.")
    expected_pairs = {key[:3] for key in expected}
    for label, run in (("Source", source), ("Rerun", rerun)):
        pairs = run.get("pairs", [])
        passed = {(p["input_id"], p["repetition"], p["seed"]) for p in pairs if p.get("control_passed") is True}
        if len(pairs) != len(expected_pairs) or passed != expected_pairs:
            limitations.append(f"{label} sham controls failed or were unavailable.")
    if not source.get("execution") or source.get("execution") != rerun.get("execution"):
        limitations.append("Source and rerun execution metadata differed or was unavailable.")
    if maximum is not None and maximum > tolerance:
        limitations.append("At least one score difference exceeded the frozen tolerance.")
    author, engineer = source.get("submitted_by"), rerun.get("submitted_by")
    return {
        "source_run_id": source["run_id"], "absolute_tolerance": tolerance, "measurements": deltas,
        "missing_measurements": missing, "planned_measurements": len(expected),
        "source_pairs": source.get("pairs", []), "unknown_versions": sorted(unknown_versions),
        "max_absolute_difference": maximum, "within_tolerance": not limitations, "limitations": limitations,
        "independent_actor": bool(author and engineer and author != engineer),
    }

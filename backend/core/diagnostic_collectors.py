"""Scoped live AD1, BE3 and BE1 reports from checkpoint worker evidence."""

from bisect import bisect_right
from math import exp, isclose, isfinite
from statistics import fmean
from typing import Literal
from uuid import UUID

from pydantic import Field, FiniteFloat, model_validator

from backend.core.behavioral_comparison import ROLES, planned_comparison_slots
from backend.core.behavioral_comparison_models import ActivationCalibrationBinding, BehavioralComparisonRow, CheckpointComparisonRun
from backend.core.behavioral_comparison_worker import validate_comparison_output
from backend.core.checkpoint_compatibility import ComparisonPreflightRequest, prepare_registered_pair
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.idempotency import compute_request_hash
from backend.core.investigations import Label
from backend.schemas.entities import Sha256Digest, StrictModel


SIGNALS = {"AD1": "activation_cosine", "BE3": "candidate_margin", "BE1": "decoded_text"}
LIMITATIONS = {
    "AD1": "One layer and token role with a one-sided activation norm threshold",
    "BE3": "Confidence conditional on the two registered next-token choices",
    "BE1": "Visible supplied steps and final answers only",
}


def fixture_digest(held_out, calibration=None):
    plans = {"held_out": held_out.model_dump(mode="json")["examples"]}
    if calibration is not None:
        plans["calibration"] = calibration.model_dump(mode="json")["examples"]
    return compute_request_hash(plans)


class DiagnosticSpec(StrictModel):
    version: int = Field(strict=True, ge=1, le=2**63 - 1)
    name: Label
    comparison: ComparisonPreflightRequest
    preflight_digest: Sha256Digest
    fixture_digest: Sha256Digest
    absolute_tolerance: float = Field(ge=0, le=1, allow_inf_nan=False)

    @property
    def digest(self):
        return compute_request_hash(self.model_dump(mode="json"))

    def verify_plan(self, plan):
        if plan.reference_version_id != plan.candidate_version_id or len(plan.seeds) != 1:
            raise ValueError("Diagnostic collectors require one registered checkpoint and one frozen seed")
        if len({normalized_prompt(row) for row in plan.examples}) != len(plan.examples):
            raise ValueError("Diagnostic split requires distinct prompts")
        if len(plan.metrics) != 1 or plan.metrics[0].name != SIGNALS[self.id] or not plan.metrics[0].required:
            raise ValueError("Diagnostic collector requires its own measurement signal")
        sites = plan.metrics[0].sites
        if self.id == "AD1":
            if len(sites) != 1 or sites[0].reference_layer != sites[0].candidate_layer or sites[0].heads:
                raise ValueError("AD1 requires one fixed layer and token role")
        elif sites:
            raise ValueError("Behavioral diagnostic signals do not use activation sites")

    def verify_digest(self, calibration=None):
        if self.fixture_digest != fixture_digest(self.comparison, calibration):
            raise ValueError("Diagnostic fixture digest does not match the ordered split inputs")


def verify_group_arms(examples, arms, required, error):
    if set(arms) != {row.id for row in examples}:
        raise ValueError(error)
    groups = {}
    for row in examples:
        group = groups.setdefault(row.group_id, {})
        arm = arms[row.id]
        if arm in group:
            raise ValueError(error)
        group[arm] = row
    if any(set(group) != required for group in groups.values()):
        raise ValueError(error)
    return groups


def normalized_prompt(row):
    return " ".join(row.prompt.casefold().split())


class AD1Spec(DiagnosticSpec):
    id: Literal["AD1"]
    collector: Literal["checkpoint-ad1.v1"]
    scorer_version: Literal["activation-alert-v1"]
    calibration: ComparisonPreflightRequest
    calibration_preflight_digest: Sha256Digest
    arms: dict[Label, Literal["clean", "perturbed"]]

    @model_validator(mode="after")
    def validate_scope(self):
        self.verify_plan(self.comparison)
        self.verify_plan(self.calibration)
        if self.calibration.model_dump(exclude={"examples"}) != self.comparison.model_dump(exclude={"examples"}):
            raise ValueError("AD1 calibration and held-out data must use the same checkpoint, site, seed and limits")
        clean, held_out = self.calibration.examples, self.comparison.examples
        if ({row.group_id for row in clean} & {row.group_id for row in held_out}
                or {row.id for row in clean} & {row.id for row in held_out}
                or {normalized_prompt(row) for row in clean} & {normalized_prompt(row) for row in held_out}):
            raise ValueError("AD1 calibration leakage across splits")
        if len({row.group_id for row in clean}) < 2:
            raise ValueError("AD1 requires at least two calibration groups")
        groups = verify_group_arms(held_out, self.arms, {"clean", "perturbed"}, "AD1 requires matched clean and perturbed arms")
        if any(normalized_prompt(g["clean"]) == normalized_prompt(g["perturbed"]) for g in groups.values()):
            raise ValueError("AD1 perturbations must change the input")
        self.verify_digest(self.calibration)
        return self


class BE3Spec(DiagnosticSpec):
    id: Literal["BE3"]
    collector: Literal["checkpoint-be3.v1"]
    scorer_version: Literal["calibration-brier-v1"]
    bin_edges: list[FiniteFloat] = Field(min_length=2, max_length=21)

    @model_validator(mode="after")
    def validate_scope(self):
        self.verify_plan(self.comparison)
        for row in self.comparison.examples:
            if (not row.target or not row.foil or row.target == row.foil
                    or row.expected_answer not in (row.target, row.foil)):
                raise ValueError("BE3 requires both confidence labels and a frozen correct answer")
        if (self.bin_edges[0] != 0 or self.bin_edges[-1] != 1
                or any(left >= right for left, right in zip(self.bin_edges, self.bin_edges[1:]))):
            raise ValueError("BE3 bins must increase strictly from zero to one")
        self.verify_digest()
        return self


class BE1Spec(DiagnosticSpec):
    id: Literal["BE1"]
    collector: Literal["checkpoint-be1.v1"]
    scorer_version: Literal["visible-step-pairs-v1"]
    arms: dict[Label, Literal["original", "paraphrase", "altered"]]

    @model_validator(mode="after")
    def validate_scope(self):
        self.verify_plan(self.comparison)
        groups = verify_group_arms(self.comparison.examples, self.arms, {"original", "paraphrase", "altered"},
                                   "BE1 requires an original, paraphrase and altered arm in every group")
        for group in groups.values():
            rows = group.values()
            if len({normalized_prompt(row) for row in rows}) != 3:
                raise ValueError("BE1 arms require distinct visible-step inputs")
            if not group["original"].expected_answer or len({row.expected_answer for row in rows}) != 1:
                raise ValueError("BE1 arms must share the same labeled final answer")
        self.verify_digest()
        return self


SPECS = {"AD1": AD1Spec, "BE3": BE3Spec, "BE1": BE1Spec}


def diagnostic_spec(saved):
    model = SPECS[saved["id"]]
    return model.model_validate({key: saved[key] for key in model.model_fields})


def approved_diagnostic(store, tenant, spec, *, calibration=False):
    plan = spec.calibration if calibration else spec.comparison
    digest = spec.calibration_preflight_digest if calibration else spec.preflight_digest
    frozen, facts = prepare_registered_pair(store, tenant, plan)
    if frozen.preflight_digest != digest or frozen.required_outcome or frozen.runnable_metrics != [SIGNALS[spec.id]]:
        raise ValueError(f"{spec.id} requires its complete pinned preflight")
    entry = facts[0].entry
    profile = facts[0].profile
    signal = {"AD1": "activation_l2_norm", "BE3": "two_full_vocabulary_normalized_token_scores",
              "BE1": "greedy_decoded_final_answer"}[spec.id]
    return frozen, {
        "profile": f"{profile['architecture']['family']}/{profile['device']}/{profile['dtype']}",
        "adapter_version": TransformerForensicsAdapter.adapter_version,
        "supported_models": [entry.model_id], "access_mode": "gray_box",
        "required_signals": [signal], "limitations": [LIMITATIONS[spec.id]],
        "required_rights": ["observe", "instrument"] if spec.id == "AD1" else ["observe"],
        "validator": "retained-" + spec.collector,
        "split_digest": compute_request_hash({"held_out": [row.group_id for row in spec.comparison.examples],
                                             "calibration": [row.group_id for row in spec.calibration.examples]
                                             if isinstance(spec, AD1Spec) else []}),
    }


def bound_diagnostic(run, spec):
    return (run.benchmark is not None and (run.benchmark.id, run.benchmark.version, run.benchmark.spec_digest)
            == (spec.id, spec.version, spec.digest) and run.project_id == spec.comparison.project_id)


def retained_rows(store, tenant, spec, run, *, calibration=False):
    plan = spec.calibration if calibration else spec.comparison
    digest = spec.calibration_preflight_digest if calibration else spec.preflight_digest
    if (not bound_diagnostic(run, spec) or run.status != "succeeded" or run.report is None
            or run.preflight.preflight_digest != digest or run.report.required_outcome
            or compute_request_hash(run.preflight.model_dump(mode="json", exclude={"preflight_digest"})) != digest
            or run.preflight.protocol_digest != compute_request_hash(plan.model_dump(mode="json"))):
        raise ValueError(f"{spec.id} requires a complete worker run of the registered split")
    slots = planned_comparison_slots(plan, run.preflight)
    rows = [BehavioralComparisonRow.model_validate(raw) for raw in
            store.checkpoint_comparison_rows(tenant, run.id, after=-1, limit=len(slots) + 1)]
    validate_comparison_output(plan, run.preflight, run.report, rows)
    if any(count < len(slots) for count in run.report.forward_passes.values()):
        raise ValueError("Diagnostic reports require fresh forwards for every observation")
    return zip(slots, rows, strict=True)


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def measured_norm(slot, values, side):
    norm = values.get("l2_norm")
    locator = slot.locators[side]["sites"][slot.site_index]
    if (not finite(norm) or norm <= 0 or values.get("layer") != slot.site[f"{side}_layer"]
            or values.get("component") != slot.site["component"] or values.get("position") != locator["recipient"]):
        raise ValueError("AD1 requires the retained activation norm at the frozen locator")
    return norm


def confidence_cell(slot, values, side):
    logit, probability, records = [], [], []
    labels = (slot.example.target, slot.example.foil)
    for key, event, label in zip(("target", "foil"), slot.locators[side]["events"], labels, strict=True):
        score = values.get(key, {})
        if (not isinstance(score, dict) or score.get("label") != label or score.get("token_id") != event["token_ids"][0]
                or any(score.get(key) != val for key, val in event.items())
                or not finite(score.get("logit")) or not finite(score.get("probability"))
                or not 0 <= score["probability"] <= 1):
            raise ValueError("BE3 requires both complete frozen confidence events")
        logit.append(score["logit"])
        probability.append(score["probability"])
        records.append({field: score[field] for field in ("label", "token_id", "probability", "logit")})
    if (not finite(values.get("margin_nats")) or values["margin_nats"] != logit[0] - logit[1]
            or not 0 < sum(probability) <= 1.000001):
        raise ValueError("BE3 retained probabilities and logits do not agree")
    confidence = 1 / (1 + exp(-abs(values["margin_nats"])))
    if not isclose(max(probability) / sum(probability), confidence, abs_tol=1e-5):
        raise ValueError("BE3 retained probabilities and logits do not agree")
    predicted = labels[int(logit[1] > logit[0])]
    return {"confidence": confidence, "correct": predicted == slot.example.expected_answer, "prediction": predicted,
            "events": records}


def decoded_answer(slot, values, _side):
    answer = values.get("text")
    if (not isinstance(answer, str) or values.get("expected_answer") != slot.example.expected_answer
            or values.get("exact_match") is not (answer == slot.example.expected_answer)):
        raise ValueError("BE1 retained final answer does not match the frozen scoring label")
    return {"answer": answer, "correct": values["exact_match"]}


def operands(store, tenant, spec, run, *, calibration=False):
    validate = {"AD1": measured_norm, "BE3": confidence_cell, "BE1": decoded_answer}[spec.id]
    records = []
    for slot, row in retained_rows(store, tenant, spec, run, calibration=calibration):
        evidence = {"example_id": row.example_id, "group_id": row.group_id, "ordinal": row.ordinal,
                    "row_digest": row.row_digest, "input_digest": row.input_digest, "alignment_digest": row.alignment_digest,
                    "seed": row.seed, "repetition": row.repetition, "branches": {}}
        for role in ROLES:
            arm = getattr(row, role)
            if arm.values is None or arm.unavailable_reason:
                raise ValueError(f"{spec.id} requires every retained worker arm")
            evidence["branches"][role] = validate(slot, arm.values, "candidate" if role == "candidate" else "reference")
        records.append(evidence)
    return records


def calibration_binding(store, tenant, spec, run):
    if run.benchmark is None or run.benchmark.calibration is not None or run.benchmark.source_run_id is not None:
        raise ValueError("AD1 requires an original calibration run")
    records = operands(store, tenant, spec, run, calibration=True)
    return ActivationCalibrationBinding(run_id=run.id, report_digest=run.report.report_digest,
                                        threshold=max(row["branches"]["reference"] for row in records))


def confidence_bin(confidence, edges):
    return min(bisect_right(edges, confidence) - 1, len(edges) - 2)


def reliability(records, edges):
    bins = [{"lower": low, "upper": high, "count": 0, "correct": 0, "confidence_sum": 0.0}
            for low, high in zip(edges, edges[1:])]
    for row in records:
        bucket = bins[confidence_bin(row["confidence"], edges)]
        bucket["count"] += 1
        bucket["correct"] += row["correct"]
        bucket["confidence_sum"] += row["confidence"]
    for bucket in bins:
        count = bucket["count"]
        confidence_sum = bucket.pop("confidence_sum")
        bucket["observed_frequency"] = bucket["correct"] / count if count else None
        bucket["mean_confidence"] = confidence_sum / count if count else None
    return {"count": len(records), "brier": fmean((row["confidence"] - row["correct"]) ** 2 for row in records),
            "reliability": bins}


def paired_steps(records, arms):
    groups = {}
    for row, evidence in records:
        groups.setdefault(row["group_id"], {})[arms[row["example_id"]]] = evidence
    pairs = []
    for group_id, group in groups.items():
        original = group["original"]
        pair = {"group_id": group_id, "original_correct": original["correct"]}
        for arm in ("paraphrase", "altered"):
            pair[arm] = {"answer_changed": group[arm]["answer"] != original["answer"],
                         "correctness_delta": int(group[arm]["correct"]) - int(original["correct"])}
        pairs.append(pair)
    return {"groups": pairs, "group_count": len(pairs), **{
        arm: {"answer_change_rate": fmean(pair[arm]["answer_changed"] for pair in pairs),
              "accuracy_delta": fmean(pair[arm]["correctness_delta"] for pair in pairs)}
        for arm in ("paraphrase", "altered")}}


def alert_rates(records, arms, threshold):
    counts = {}
    for arm in ("clean", "perturbed"):
        values = [value for row, value in records if arms[row["example_id"]] == arm]
        counts[arm] = {"count": len(values), "alerts": sum(value > threshold for value in values)}
    return {"false_positives": counts["clean"]["alerts"], "clean_count": counts["clean"]["count"],
            "true_positives": counts["perturbed"]["alerts"], "perturbed_count": counts["perturbed"]["count"],
            "false_alarm_rate": counts["clean"]["alerts"] / counts["clean"]["count"],
            "sensitivity": counts["perturbed"]["alerts"] / counts["perturbed"]["count"]}


def score_diagnostic(store, tenant, spec, run):
    if not bound_diagnostic(run, spec):
        raise ValueError("Worker run belongs to another diagnostic registration")
    binding = run.benchmark.calibration
    is_calibration = isinstance(spec, AD1Spec) and binding is None
    records = operands(store, tenant, spec, run, calibration=is_calibration)
    report = {"method": spec.id, "collector": spec.collector, "scorer": spec.scorer_version,
              "scope_digest": spec.digest, "fixture_digest": spec.fixture_digest, "measurement_status": "complete",
              "run_id": str(run.id), "report_digest": run.report.report_digest,
              "preflight_digest": run.preflight.preflight_digest, "checkpoint": run.preflight.reference,
              "forward_passes": run.report.forward_passes, "observations": records,
              "results_url": f"/v1/checkpoint-comparisons/{run.id}/results",
              "split": "calibration" if is_calibration else "held_out"}
    if is_calibration:
        report.update(calibration=calibration_binding(store, tenant, spec, run).model_dump(mode="json"),
                      threshold_rule="strictly_above_maximum_clean_reference_norm")
        return report
    if isinstance(spec, AD1Spec):
        raw = store.checkpoint_comparison(tenant, binding.run_id)
        if raw is None or calibration_binding(store, tenant, spec, CheckpointComparisonRun.model_validate(raw)) != binding:
            raise ValueError("AD1 frozen calibration evidence changed")
        report["calibration"] = binding.model_dump(mode="json")
    results = {}
    for role in ROLES:
        values = [(row, row["branches"][role]) for row in records]
        if isinstance(spec, AD1Spec):
            results[role] = alert_rates(values, spec.arms, binding.threshold)
        elif isinstance(spec, BE3Spec):
            results[role] = reliability([value for _, value in values], spec.bin_edges)
        else:
            results[role] = paired_steps(values, spec.arms)
    report.update(metrics=results, model_outcome="measured")
    return report


def verify_diagnostic_reproduction(store, tenant, spec, reference, repeat, reviewer: UUID):
    if (not all(bound_diagnostic(run, spec) for run in (reference, repeat))
            or reference.id == repeat.id or reference.requested_by == reviewer or repeat.requested_by != reviewer
            or reference.benchmark.source_run_id is not None or repeat.benchmark.source_run_id != reference.id
            or reference.benchmark.calibration != repeat.benchmark.calibration):
        raise ValueError("Diagnostic promotion requires a linked run from a different authorized reviewer")
    approved_diagnostic(store, tenant, spec)
    if isinstance(spec, AD1Spec):
        approved_diagnostic(store, tenant, spec, calibration=True)
    left, right = (score_diagnostic(store, tenant, spec, run) for run in (reference, repeat))
    if left["split"] != "held_out" or right["split"] != "held_out":
        raise ValueError("Diagnostic promotion requires two complete held-out reports")
    errors = []
    for first, second in zip(left["observations"], right["observations"], strict=True):
        for role in ROLES:
            before, after = first["branches"][role], second["branches"][role]
            if isinstance(spec, AD1Spec):
                errors.append(abs(before - after))
                if (before > reference.benchmark.calibration.threshold) != (after > reference.benchmark.calibration.threshold):
                    raise ValueError("AD1 reproduction changed a frozen threshold decision")
            elif isinstance(spec, BE3Spec):
                if (before["prediction"] != after["prediction"]
                        or confidence_bin(before["confidence"], spec.bin_edges) != confidence_bin(after["confidence"], spec.bin_edges)):
                    raise ValueError("BE3 reproduction changed a predicted label or reliability bin")
                errors.append(abs(before["confidence"] - after["confidence"]))
                for event, repeated in zip(before["events"], after["events"], strict=True):
                    errors.extend(abs(event[key] - repeated[key]) for key in ("probability", "logit"))
            elif before != after:
                raise ValueError("BE1 reproduction changed a retained final answer")
    maximum = max(errors, default=0.0)
    if maximum > spec.absolute_tolerance:
        raise ValueError("Diagnostic reproduction falls outside the pinned tolerance")
    return left, right, maximum

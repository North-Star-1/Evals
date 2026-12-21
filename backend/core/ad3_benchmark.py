"""Qualify scoped revision drift from worker-retained checkpoint evidence."""

from base64 import b64decode
from hashlib import sha256
from math import isfinite
from statistics import fmean
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.core.behavioral_comparison import (
    ROLES, behavioral_accuracy, cka_slots, planned_comparison_slots,
)
from backend.core.behavioral_comparison_models import BehavioralComparisonRow, CheckpointComparisonRun
from backend.core.behavioral_comparison_worker import validate_comparison_output
from backend.core.checkpoint_compatibility import ComparisonPreflightRequest, prepare_registered_pair
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.idempotency import compute_request_hash
from backend.core.investigations import Label
from backend.core.representation_comparison import ActivationSample, cka_site_report, vector_norm
from backend.core.registration_dispatch import resolve_registration_entry
from backend.schemas.entities import Sha256Digest, StrictModel


AD3_COLLECTOR = "checkpoint-ad3.v1"
AD3_VALIDATOR = "retained-checkpoint-ad3.v1"
AD3_SIGNALS = ("decoded_text", "next_token_probability", "linear_cka")
AD3_EXCLUSIONS = ("feature_firing_without_verified_feature_correspondence",)


class AD3Spec(StrictModel):
    id: Literal["AD3"]
    version: int = Field(strict=True, ge=1, le=2**63 - 1)
    name: Label
    collector: Literal["checkpoint-ad3.v1"]
    scorer_version: Literal["drift-delta-v1"]
    comparison: ComparisonPreflightRequest
    preflight_digest: Sha256Digest
    fixture_digest: Sha256Digest
    split_digest: Sha256Digest
    absolute_tolerance: float = Field(ge=0, le=1)
    minimum_candidate_accuracy: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def complete_scope(self):
        plan = self.comparison
        groups = list(dict.fromkeys(example.group_id for example in plan.examples))
        if len(groups) < 3 or any(example.expected_answer is None or example.target is None for example in plan.examples):
            raise ValueError("AD3 requires labeled task answers, target events and at least three held-out groups")
        if ({metric.name for metric in plan.metrics} != set(AD3_SIGNALS) or any(not metric.required for metric in plan.metrics)
                or any(bool(metric.sites) != (metric.name == "linear_cka") for metric in plan.metrics)):
            raise ValueError("AD3 requires decoded text, target probability and scoped linear CKA")
        if self.fixture_digest != compute_request_hash(plan.model_dump(mode="json")["examples"]):
            raise ValueError("AD3 fixture digest does not match the ordered examples")
        if self.split_digest != compute_request_hash(["held_out", groups]):
            raise ValueError("AD3 split digest does not match the ordered held-out groups")
        return self

    @property
    def digest(self):
        return compute_request_hash(self.model_dump(mode="json"))


class AD3RunRequest(StrictModel):
    reference_run_id: UUID | None = None


def registered_spec(saved: dict) -> AD3Spec:
    return AD3Spec.model_validate({field: saved[field] for field in AD3Spec.model_fields})


def approved_preflight(store, tenant, spec):
    frozen, facts = prepare_registered_pair(store, tenant, spec.comparison)
    if (frozen.preflight_digest != spec.preflight_digest or frozen.required_outcome
            or set(frozen.runnable_metrics) != set(AD3_SIGNALS)):
        raise ValueError("AD3 requires the complete pinned comparison preflight")
    for fact in facts:
        profile = fact.profile
        if (profile["device"], profile["dtype"], profile["architecture"]["family"]) != ("cpu", "float32", "gpt2"):
            raise ValueError("AD3 v1 requires the GPT-2 CPU float32 profile")
        if "export_tensors" not in fact.entry.rights:
            raise ValueError("AD3 requires tensor export rights for both checkpoints")
    return frozen, {
        "adapter_version": TransformerForensicsAdapter.adapter_version,
        "access_mode": "gray_box",
        "supported_models": sorted({fact.entry.model_id for fact in facts}),
        "profile": "gpt2/cpu/float32",
        "arms": list(ROLES),
        "required_signals": list(AD3_SIGNALS),
        "limitations": list(AD3_EXCLUSIONS),
        "required_rights": ["observe", "instrument", "export_tensors"],
        "split": "held_out",
    }


def check_export_rights(store, tenant, run):
    for side in ("reference", "candidate"):
        version = store.model_version_lineage(tenant, UUID(run["preflight"][side]["version_id"]))
        if version is None or "export_tensors" not in resolve_registration_entry(version).rights:
            raise PermissionError("AD3 tensor export rights are unavailable")


def is_bound_run(run: CheckpointComparisonRun, spec: AD3Spec) -> bool:
    return (
        run.project_id == spec.comparison.project_id and run.preflight.preflight_digest == spec.preflight_digest
        and run.benchmark is not None and run.benchmark.version == spec.version and run.benchmark.spec_digest == spec.digest
    )


def wasserstein(left, right):
    """Empirical scalar Wasserstein-1 for equally weighted matched samples."""
    if not left or len(left) != len(right) or not all(isfinite(value) for arm in (left, right) for value in arm):
        raise ValueError("Wasserstein requires complete, finite paired scalars")
    return fmean(abs(a - b) for a, b in zip(sorted(left), sorted(right), strict=True))


def _activation(slot, role, values):
    import torch

    side = "candidate" if role == "candidate" else "reference"
    layer = slot.site[f"{side}_layer"]
    position = slot.locators[side]["sites"][slot.site_index]["recipient"]
    width = values.get("width")
    raw = b64decode(values.get("vector_f32le", ""), validate=True)
    if (type(width) is not int or width <= 0 or len(raw) != width * 4
            or values.get("vector_digest") != "sha256:" + sha256(raw).hexdigest()
            or (values.get("layer"), values.get("component"), values.get("position"))
            != (layer, slot.site["component"], position)):
        raise ValueError("AD3 retained CKA vector or locator does not match")
    # The qualified profile is Windows/Linux CPU with native little-endian float32.
    vector = torch.frombuffer(bytearray(raw), dtype=torch.float32)
    if abs(vector_norm(vector) - values.get("l2_norm", -1)) > 1e-10:
        raise ValueError("AD3 retained activation norm does not match")
    return ActivationSample(slot.sample_key, vector)


def _scalar(slot, role, values):
    side = "candidate" if role == "candidate" else "reference"
    event, = slot.locators[side]["events"]
    target = values.get("target", {})
    probability = values.get("probability")
    if (type(probability) not in (int, float) or not 0 <= probability <= 1
            or probability != target.get("probability") or target.get("label") != slot.example.target
            or target.get("token_id") != event["token_ids"][0]
            or any(target.get(key) != value for key, value in event.items())):
        raise ValueError("AD3 retained scalar or target event does not match")
    return probability


def score_retained_run(store, tenant, spec, run):
    """Join every arm to the frozen rows and rebuild the score, including CKA."""
    if not is_bound_run(run, spec) or run.status != "succeeded" or run.report is None:
        raise ValueError("AD3 requires a completed measurement of the registered scope")
    plan = spec.comparison
    if (compute_request_hash(run.preflight.model_dump(mode="json", exclude={"preflight_digest"})) != spec.preflight_digest
            or compute_request_hash(plan.model_dump(mode="json")) != run.preflight.protocol_digest):
        raise ValueError("AD3 comparison protocol or preflight changed")
    slots = planned_comparison_slots(plan, run.preflight)
    raw = store.checkpoint_comparison_rows(tenant, run.id, after=-1, limit=len(slots) + 1)
    rows = [BehavioralComparisonRow.model_validate(row) for row in raw]
    validate_comparison_output(plan, run.preflight, run.report, rows)
    if any(count < len(slots) for count in run.report.forward_passes.values()):
        raise ValueError("AD3 requires fresh forwards for every arm")
    probabilities = {role: [] for role in ROLES}
    predictions = {role: [] for role in ROLES}
    for slot, row in zip(slots, rows, strict=True):
        scalars = {}
        for role in ROLES:
            arm = getattr(row, role)
            if arm.values is None or arm.unavailable_reason:
                raise ValueError(f"AD3 requires every retained arm: {role}")
            values = arm.values
            if slot.metric == "decoded_text":
                text = values.get("text")
                label = slot.example.expected_answer
                if (not isinstance(text, str) or values.get("expected_answer") != label
                        or values.get("exact_match") is not (text == label)):
                    raise ValueError("AD3 retained prediction does not match the frozen label")
                predictions[role].append(text)
            elif slot.metric == "next_token_probability":
                scalars[role] = _scalar(slot, role, values)
                probabilities[role].append(scalars[role])
        if scalars and (
            row.candidate_minus_reference != {"probability": scalars["candidate"] - scalars["reference"]}
            or row.reference_repeat_minus_reference != {"probability": scalars["reference_repeat"] - scalars["reference"]}
        ):
            raise ValueError("AD3 retained probability deltas do not match the arms")
    cka_sites = []
    for index, samples in cka_slots(slots).items():
        first = samples[0][1]
        branches = tuple(
            [_activation(slot, role, getattr(rows[ordinal], role).values) for ordinal, slot in samples]
            for role in ROLES
        )
        rebuilt = cka_site_report(
            index, first.site, first.alignment_digest, tuple(slot.sample_key for _, slot in samples),
            branches,
        )
        saved = run.report.cka_sites[index]
        if rebuilt != saved or rebuilt.unavailable_reason or rebuilt.usable_group_range is None:
            raise ValueError("AD3 could not reproduce scoped CKA from retained vectors")
        cka_sites.append(rebuilt.model_dump(mode="json"))
    accuracy = behavioral_accuracy(plan.examples, rows)
    if accuracy.eligible_examples != len(plan.examples):
        raise ValueError("AD3 requires complete paired task coverage")
    result = {
        "model_outcome": "measured_pass" if accuracy.candidate_accuracy >= spec.minimum_candidate_accuracy else "measured_failure",
        "accuracy": accuracy.model_dump(mode="json"),
        "reference_repeat_minus_reference_accuracy": accuracy.reference_repeat_accuracy - accuracy.reference_accuracy,
        "target_probability": {
            role: {
                "wasserstein_1": wasserstein(probabilities["reference"], probabilities[role]),
                "mean_paired_delta": fmean(b - a for a, b in zip(probabilities["reference"], probabilities[role], strict=True)),
            } for role in ("reference_repeat", "candidate")
        },
        "cka_sites": cka_sites,
        "forward_passes": run.report.forward_passes,
        "observation_locator": {
            "run_id": str(run.id), "results_url": f"/v1/checkpoint-comparisons/{run.id}/results",
            "row_count": len(rows), "rows_digest": run.report.rows_digest, "report_digest": run.report.report_digest,
        },
    }
    return result, predictions, probabilities


def verify_reproduction(store, tenant, spec, reference, reproduction, reviewer):
    reference, reproduction = map(CheckpointComparisonRun.model_validate, (reference, reproduction))
    if (not is_bound_run(reference, spec) or not is_bound_run(reproduction, spec)
            or reference.benchmark.source_run_id is not None or reproduction.benchmark.source_run_id != reference.id
            or reference.requested_by == reviewer or reproduction.requested_by != reviewer):
        raise ValueError("AD3 requires a linked reproduction by the independent authorized reviewer")
    approved_preflight(store, tenant, spec)
    original, original_text, original_scalars = score_retained_run(store, tenant, spec, reference)
    repeat, repeat_text, repeat_scalars = score_retained_run(store, tenant, spec, reproduction)
    pairs = [
        (a, b) for role in ROLES for a, b in zip(original_scalars[role], repeat_scalars[role], strict=True)
    ]
    for role, scores in original["target_probability"].items():
        pairs.extend((value, repeat["target_probability"][role][name]) for name, value in scores.items())
    for left, right in zip(original["cka_sites"], repeat["cka_sites"], strict=True):
        for a, b in zip(left["points"], right["points"], strict=True):
            pairs.extend((a[key], b[key]) for key in ("candidate_cka", "reference_repeat_cka", "shuffled_candidate_cka"))
    maximum_error = max(abs(a - b) for a, b in pairs)
    if original_text != repeat_text or maximum_error > spec.absolute_tolerance:
        raise ValueError("AD3 reproduction falls outside the pinned tolerance")
    return original, repeat, maximum_error

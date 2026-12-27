"""Immutable parent and whole-group child manifests for paired verification."""

from __future__ import annotations

from collections import defaultdict
from math import isfinite
from statistics import fmean
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, FiniteFloat, PositiveInt, model_serializer, model_validator

from backend.core.diagnostic_experiments import DatasetBinding, DiagnosticPlan, SweepInput, planned_sweep_cells
from backend.core.idempotency import compute_request_hash
from backend.core.paired_inference_results import (
    CapitalArmScores, PairedAssessment, PairedBranch, PairedCellAssessment, PairedGroupEffect, PairedGroupExclusion,
    PairedInferenceError, PairedInferenceResult,
)
from backend.schemas.entities import Sha256Digest, StrictModel

if TYPE_CHECKING:
    from backend.core.registration_dispatch import ModelVersion, VerificationRun
    from backend.core.source_eligibility import VerifiedCapitalSource


BranchRole = Literal["reference", "reference_repeat", "candidate"]
RunStatus = Literal["queued", "running", "succeeded", "failed", "rejected", "cancelled", "interrupted"]
ROLES: tuple[BranchRole, ...] = ("reference", "reference_repeat", "candidate")
ARMS = tuple(CapitalArmScores.model_fields)
PairedActivationLimit = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]


class SubmitVerification(StrictModel):
    contract_id: UUID
    contract_version: PositiveInt
    contract_digest: Sha256Digest
    candidate_version_id: UUID
    rerun_of: UUID | None = None
    compatibility_challenge: Literal[True] | None = None

    @model_validator(mode="after")
    def challenge_is_fresh(self):
        if self.compatibility_challenge and self.rerun_of is not None:
            raise ValueError("A compatibility challenge cannot rerun an execution")
        return self

    @model_serializer(mode="wrap")
    def preserve_legacy_request(self, serialize):
        data = serialize(self)
        if self.compatibility_challenge is None:
            data.pop("compatibility_challenge", None)
        return data


class VerificationSubmissionReceipt(StrictModel):
    run_id: UUID
    plan_digest: Sha256Digest
    child_ids: tuple[UUID, ...]
    status_url: str


class FrozenCheckpoint(StrictModel):
    artifact_digest: Sha256Digest
    target_id: str | None = None
    revision: str | None = None
    registration_digest: Sha256Digest | None = None
    runtime_fingerprint: Sha256Digest | None = None
    model_version_id: UUID | None = None
    capability_proof_id: Sha256Digest | None = None
    unavailable_reason: str | None = None


class FrozenCell(StrictModel):
    cell_id: Sha256Digest
    group_id: str
    input_id: str
    repetition: int
    seed: int
    component: Literal["residual", "attn", "mlp"]
    layer: int
    token_index: int
    donor_token_index: int | None
    input_digest: Sha256Digest
    control_digest: Sha256Digest
    scoring_digest: Sha256Digest


class FrozenGroup(StrictModel):
    id: str
    cells: tuple[FrozenCell, ...]


class FrozenPairedPlan(StrictModel):
    schema_version: Literal["paired-plan.v1"] = "paired-plan.v1"
    tenant_id: UUID
    project_id: UUID
    contract_id: UUID
    contract_version: int
    contract_digest: Sha256Digest
    source_manifest_digest: Sha256Digest
    source_plan_digest: Sha256Digest
    protocol_digest: Sha256Digest
    source_reference_run_id: UUID
    dataset: DatasetBinding
    metric: str
    units: str
    arms: tuple[str, ...] = ARMS
    groups: tuple[FrozenGroup, ...]
    reference: FrozenCheckpoint
    candidate: FrozenCheckpoint
    paired_activation_limit: PairedActivationLimit | None = None
    digest: Sha256Digest

    @model_serializer(mode="wrap")
    def preserve_legacy_plan(self, serialize):
        data = serialize(self)
        if self.paired_activation_limit is None:
            data.pop("paired_activation_limit", None)
        return data

    def require_digest(self, expected: str | None) -> None:
        if self.digest != expected or self.digest != compute_request_hash(self.model_dump(mode="json", exclude={"digest"})):
            raise PairedInferenceError("verification_plan_mismatch")


class VerificationChildManifest(StrictModel):
    id: UUID
    run_id: UUID
    plan_digest: Sha256Digest
    role: BranchRole
    group_id: str
    ordinal: int
    group_digest: Sha256Digest
    cell_ids: tuple[Sha256Digest, ...]
    arms: tuple[str, ...]
    digest: Sha256Digest


class VerificationChild(StrictModel):
    manifest: VerificationChildManifest
    status: RunStatus
    worker_receipt_id: UUID | None = None
    accepted_cells: int = 0


class VerificationPlanView(StrictModel):
    plan: FrozenPairedPlan
    children: tuple[VerificationChild, ...]


def scoring_event(plan: DiagnosticPlan, example: SweepInput) -> dict:
    return {
        "target_token": example.target_token or plan.metric.target_token,
        "foil_token": example.foil_token or plan.metric.foil_token,
        "metric": plan.metric.name,
        "reduction": plan.metric.reduction,
    }


def freeze_paired_plan(
    run: VerificationRun, candidate: ModelVersion, source: VerifiedCapitalSource, reference: FrozenCheckpoint,
    *, paired_activation_limit: PairedActivationLimit | None = None,
) -> FrozenPairedPlan:
    plan = source.plan
    inputs = {item.id: compute_request_hash(item.model_dump(mode="json")) for item in plan.inputs}
    scoring = {item.id: compute_request_hash(scoring_event(plan, item)) for item in plan.inputs}
    controls = {key: compute_request_hash(value.model_dump(mode="json")) for key, value in source.source.controls.items()}
    groups: dict[str, list[FrozenCell]] = {}
    for row in planned_sweep_cells(plan):
        item = row["input_id"]
        groups.setdefault(row["group_id"], []).append(FrozenCell(
            **row, input_digest=inputs[item], control_digest=controls[item], scoring_digest=scoring[item],
        ))
    body = FrozenPairedPlan(
        tenant_id=run.tenant_id, project_id=run.project_id, contract_id=run.contract_id,
        contract_version=run.contract_version, contract_digest=run.contract_digest,
        source_manifest_digest=source.manifest_digest, source_plan_digest=source.reference.plan_digest,
        protocol_digest=compute_request_hash(plan.model_dump(mode="json")), source_reference_run_id=source.reference.run_id,
        dataset=plan.dataset, metric=plan.metric.name, units=plan.metric.units,
        groups=tuple(FrozenGroup(id=group, cells=rows) for group, rows in groups.items()),
        reference=reference, candidate=FrozenCheckpoint(
            artifact_digest=candidate.artifact_digest, target_id=candidate.target_id, revision=candidate.revision,
            registration_digest=candidate.registration_digest, runtime_fingerprint=run.runtime_fingerprint,
            model_version_id=candidate.id, capability_proof_id=run.capability_proof_id,
        ), paired_activation_limit=paired_activation_limit, digest=source.manifest_digest,
    )
    return body.model_copy(update={"digest": compute_request_hash(body.model_dump(mode="json", exclude={"digest"}))})


def child_manifests(
    plan: FrozenPairedPlan, run_id: UUID, *, ids: tuple[UUID, ...] = (),
) -> tuple[VerificationChildManifest, ...]:
    result = []
    for role in ROLES:
        for group in plan.groups:
            ordinal = len(result)
            body = VerificationChildManifest(
                id=ids[ordinal] if ids else uuid4(), run_id=run_id, plan_digest=plan.digest, role=role,
                group_id=group.id, ordinal=ordinal, group_digest=compute_request_hash(group.model_dump(mode="json")),
                cell_ids=tuple(cell.cell_id for cell in group.cells), arms=plan.arms, digest=plan.digest,
            )
            result.append(body.model_copy(update={"digest": compute_request_hash(body.model_dump(mode="json", exclude={"digest"}))}))
    return tuple(result)


def join_paired_cells(plan: FrozenPairedPlan, branches: tuple[PairedBranch, ...]) -> tuple[PairedBranch, ...]:
    def key(cell):
        return cell.cell_id, cell.group_id, cell.input_id, cell.repetition, cell.seed

    expected = tuple(key(cell) for group in plan.groups for cell in group.cells)
    expected_keys = set(expected)
    input_seeds = {(input_id, seed) for _, _, input_id, _, seed in expected}
    input_repetitions = {(input_id, repetition) for _, _, input_id, repetition, _ in expected}
    if (not expected or any(not group.cells for group in plan.groups)
            or len({group.id for group in plan.groups}) != len(plan.groups)
            or any(cell.group_id != group.id for group in plan.groups for cell in group.cells)
            or len(expected_keys) != len(expected) or len({identity[0] for identity in expected}) != len(expected)
            or len(input_seeds) != len(expected) or len(input_repetitions) != len(expected)
            or tuple(branch.role for branch in branches) != ROLES or plan.arms != ARMS):
        raise PairedInferenceError("incomplete_paired_measurements")
    ordered = []
    for branch in branches:
        rows = {key(cell): cell for cell in branch.cells}
        if len(rows) != len(branch.cells) or rows.keys() != expected_keys or any(
            not isinstance(cell.scores, CapitalArmScores)
            or any(type(getattr(cell.scores, arm, None)) not in (float, int) or not isfinite(getattr(cell.scores, arm)) for arm in ARMS)
            for cell in branch.cells
        ):
            raise PairedInferenceError("incomplete_paired_measurements")
        ordered.append(branch.model_copy(update={"cells": [rows[locator] for locator in expected]}))
    return tuple(ordered)


class PairedReductionRules(StrictModel):
    absolute_tolerance: FiniteFloat
    clean_gap_epsilon: FiniteFloat
    predicted_direction: Literal["increase", "decrease"]

    @classmethod
    def from_protocol(cls, protocol):
        return cls(
            absolute_tolerance=protocol.absolute_tolerance, clean_gap_epsilon=protocol.controls.restoration_epsilon,
            predicted_direction=protocol.frozen_hypothesis.predicted_direction,
        )


def reduce_paired_measurements(plan: FrozenPairedPlan, ordered, protocol: DiagnosticPlan) -> dict:
    """Reduce exact joined arms over the common eligible whole groups."""
    return reduce_paired_arms(plan, ordered, PairedReductionRules.from_protocol(protocol))


def reduce_paired_arms(plan: FrozenPairedPlan, ordered, rules: PairedReductionRules) -> dict:
    tolerance = rules.absolute_tolerance
    epsilon = rules.clean_gap_epsilon
    direction = rules.predicted_direction
    sign = 1 if direction == "increase" else -1
    measured = {
        cells[0].cell_id: tuple(cell.scores for cell in cells)
        for cells in zip(*(branch.cells for branch in ordered), strict=True)
    }
    checks, groups, exclusions = [], [], []
    try:
        for group in plan.groups:
            group_checks = []
            for cell in group.cells:
                arms = measured[cell.cell_id]
                reference, repeat, _ = arms
                gaps = {role: scores.clean - scores.changed for role, scores in zip(ROLES, arms, strict=True)}
                group_checks.append(PairedCellAssessment(
                    cell_id=cell.cell_id, clean_gaps=gaps,
                    near_zero_clean_gap=[role for role, gap in gaps.items() if abs(gap) <= epsilon],
                    failed_shams=[role for role, scores in zip(ROLES, arms, strict=True) if not scores.shams_pass(tolerance)],
                    reference_repeat_outside_tolerance=[
                        arm for arm in ARMS if abs(getattr(reference, arm) - getattr(repeat, arm)) > tolerance
                    ],
                ))
            checks.extend(group_checks)
            reasons = []
            if any(check.failed_shams for check in group_checks):
                reasons.append("sham_outside_tolerance")
            if any(check.reference_repeat_outside_tolerance for check in group_checks):
                reasons.append("reference_repeat_outside_tolerance")
            if reasons:
                exclusions.append(PairedGroupExclusion(
                    group_id=group.id, reasons=reasons, cell_ids=[
                        check.cell_id for check in group_checks if check.failed_shams or check.reference_repeat_outside_tolerance
                    ],
                ))
                continue
            inputs = defaultdict(list)
            for cell in group.cells:
                inputs[cell.input_id].append(
                    [sign * (scores.patched - scores.matched_control) for scores in measured[cell.cell_id]],
                )
            reference, repeat, candidate = [
                fmean(fmean(values[branch] for values in repetitions) for repetitions in inputs.values())
                for branch in range(len(ROLES))
            ]
            groups.append(PairedGroupEffect(
                group_id=group.id, reference=reference, reference_repeat=repeat, candidate=candidate, loss=reference - candidate,
            ))

        def mean(field):
            return fmean(getattr(group, field) for group in groups) if groups else None

        assessment = PairedAssessment(
            planned_groups=len(plan.groups), eligible_groups=len(groups), complete_group_coverage=not exclusions,
            predicted_direction=direction, absolute_tolerance=tolerance, clean_gap_epsilon=epsilon,
            cells=checks, exclusions=exclusions,
            mean_reference_effect=mean("reference"), mean_reference_repeat_effect=mean("reference_repeat"),
            mean_candidate_effect=mean("candidate"), mean_loss=mean("loss"),
        )
    except (ArithmeticError, ValueError) as exc:
        raise PairedInferenceError("invalid_paired_scores") from exc
    return {
        "groups": groups, "assessment": assessment,
        "reference_repeat_within_tolerance": not any(check.reference_repeat_outside_tolerance for check in checks),
        "shams_within_tolerance": not any(check.failed_shams for check in checks),
    }


def validate_paired_result(view: VerificationPlanView, result: PairedInferenceResult, protocol: DiagnosticPlan) -> PairedInferenceResult:
    if view.plan.protocol_digest != compute_request_hash(protocol.model_dump(mode="json")):
        raise PairedInferenceError("verification_plan_mismatch")
    return validate_paired_arms(view, result, PairedReductionRules.from_protocol(protocol))


def validate_paired_arms(view: VerificationPlanView, result: PairedInferenceResult, rules: PairedReductionRules) -> PairedInferenceResult:
    plan = view.plan
    if (
        result.plan_digest != plan.digest or result.source_manifest_digest != plan.source_manifest_digest
        or result.dataset_digest != plan.dataset.dataset_digest or (result.metric, result.units) != (plan.metric, plan.units)
        or any(child.status not in {"running", "succeeded"} for child in view.children)
    ):
        raise PairedInferenceError("verification_plan_mismatch")
    if plan.paired_activation_limit is not None and (
        result.resource_estimate is None or result.resource_estimate.activation_elements > plan.paired_activation_limit
    ):
        raise PairedInferenceError("paired_budget_unavailable")
    for branch, checkpoint in zip(result.branches, (plan.reference, plan.reference, plan.candidate), strict=True):
        if (branch.artifact_digest, branch.target_id, branch.revision, branch.runtime_fingerprint) != (
            checkpoint.artifact_digest, checkpoint.target_id, checkpoint.revision, checkpoint.runtime_fingerprint,
        ):
            raise PairedInferenceError("verification_plan_mismatch")
        if branch.provenance is None or branch.provenance.capability_proof_id != checkpoint.capability_proof_id:
            raise PairedInferenceError("execution_provenance_mismatch")
    ordered = join_paired_cells(plan, result.branches)
    reduction = reduce_paired_arms(plan, ordered, rules)
    if any(
        getattr(result, field) != expected for field, expected in reduction.items()
        if field != "assessment" or result.assessment is not None
    ):
        raise PairedInferenceError("paired_summary_mismatch")
    return result.model_copy(update={"branches": ordered, **reduction})

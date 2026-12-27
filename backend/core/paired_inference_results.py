"""Retained measurements for one paired verification execution."""

from typing import Literal
from uuid import UUID

from pydantic import FiniteFloat, NonNegativeInt, PositiveInt, model_serializer, model_validator

from backend.core.comparison_budget import ComparisonCost
from backend.core.fresh_inference import CACHE_POLICY
from backend.schemas.entities import Sha256Digest, StrictModel


class PairedInferenceError(ValueError):
    """An execution failure with a public reason and no scientific verdict."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class CapitalArmScores(StrictModel):
    clean: FiniteFloat
    changed: FiniteFloat
    patched: FiniteFloat
    clean_sham: FiniteFloat
    changed_sham: FiniteFloat
    matched_control: FiniteFloat
    reverse: FiniteFloat
    half_strength: FiniteFloat

    def shams_pass(self, tolerance: float) -> bool:
        return (abs(self.clean_sham - self.clean) <= tolerance
                and abs(self.changed_sham - self.changed) <= tolerance)


class PairedCell(StrictModel):
    cell_id: Sha256Digest
    group_id: str
    input_id: str
    repetition: int
    seed: int
    scores: CapitalArmScores


class MeasurementProvenance(StrictModel):
    cache_policy: Literal["bypass_measurements.v1"]
    execution_id: UUID
    forward_passes: PositiveInt
    scored_arms: PositiveInt
    response_cache_hits: Literal[0]
    activation_cache_hits: Literal[0]
    score_cache_hits: Literal[0]
    kv_cache_hits: Literal[0]
    capability_proof_id: Sha256Digest | None = None


class PairedBranch(StrictModel):
    role: Literal["reference", "reference_repeat", "candidate"]
    worker_receipt_id: UUID
    target_id: str
    revision: str
    artifact_digest: Sha256Digest
    runtime_fingerprint: Sha256Digest
    measurement_cache_hits: Literal[0] = 0
    forward_hooks_restored: Literal[True] = True
    provenance: MeasurementProvenance | None = None
    cells: list[PairedCell]


class PairedGroupEffect(StrictModel):
    group_id: str
    reference: FiniteFloat
    reference_repeat: FiniteFloat
    candidate: FiniteFloat
    loss: FiniteFloat


PairedRole = Literal["reference", "reference_repeat", "candidate"]
ExclusionReason = Literal["sham_outside_tolerance", "reference_repeat_outside_tolerance"]


class PairedCellAssessment(StrictModel):
    cell_id: Sha256Digest
    clean_gaps: dict[PairedRole, FiniteFloat]
    near_zero_clean_gap: list[PairedRole]
    failed_shams: list[PairedRole]
    reference_repeat_outside_tolerance: list[str]


class PairedGroupExclusion(StrictModel):
    group_id: str
    reasons: list[ExclusionReason]
    cell_ids: list[Sha256Digest]


class PairedAssessment(StrictModel):
    schema_version: Literal["paired-assessment.v1"] = "paired-assessment.v1"
    planned_groups: PositiveInt
    eligible_groups: NonNegativeInt
    complete_group_coverage: bool
    predicted_direction: Literal["increase", "decrease"]
    absolute_tolerance: FiniteFloat
    clean_gap_epsilon: FiniteFloat
    cells: list[PairedCellAssessment]
    exclusions: list[PairedGroupExclusion]
    mean_reference_effect: FiniteFloat | None = None
    mean_reference_repeat_effect: FiniteFloat | None = None
    mean_candidate_effect: FiniteFloat | None = None
    mean_loss: FiniteFloat | None = None


class PairedInferenceResult(StrictModel):
    execution_id: UUID
    plan_digest: Sha256Digest | None = None
    source_manifest_digest: Sha256Digest
    dataset_digest: str
    metric: str
    units: str
    purpose: Literal["fixture_surveillance"] = "fixture_surveillance"
    device: Literal["cpu", "cuda"] = "cpu"
    dtype: Literal["float32", "bfloat16"] = "float32"
    branches: tuple[PairedBranch, PairedBranch, PairedBranch]
    groups: list[PairedGroupEffect]
    reference_repeat_within_tolerance: bool
    shams_within_tolerance: bool
    alignment_digest: Sha256Digest | None = None
    resource_estimate: ComparisonCost | None = None
    assessment: PairedAssessment | None = None

    @model_validator(mode="after")
    def bound_device_dtype(self):
        if (self.device == "cuda") != (self.dtype == "bfloat16"):
            raise ValueError("Unsupported paired device and dtype")
        return self

    @model_serializer(mode="wrap")
    def preserve_legacy_result(self, serialize):
        data = serialize(self)
        if self.assessment is None:
            data.pop("assessment", None)
        return data


def verify_measurement_provenance(result, *, execution_id, capability_proof_id, artifact_digest, runtime_fingerprint):
    """Validate worker evidence before it can become a published result."""
    if result is None or any(branch.provenance is None for branch in result.branches):
        raise PairedInferenceError("missing_execution_provenance")
    if result.alignment_digest is None or result.resource_estimate is None:
        raise PairedInferenceError("missing_comparison_preflight")
    reference, repeat, candidate = result.branches
    expected_passes = 20 if result.metric == "sequence_contrast" else 12
    if (result.execution_id != execution_id
            or [branch.role for branch in result.branches] != ["reference", "reference_repeat", "candidate"]
            or (reference.artifact_digest, reference.runtime_fingerprint) != (repeat.artifact_digest, repeat.runtime_fingerprint)
            or candidate.artifact_digest != artifact_digest or candidate.runtime_fingerprint != runtime_fingerprint
            or not capability_proof_id or candidate.provenance.capability_proof_id != capability_proof_id):
        raise PairedInferenceError("execution_provenance_mismatch")
    if len({branch.worker_receipt_id for branch in result.branches}) != 3:
        raise PairedInferenceError("measurement_receipt_reuse")
    for branch in result.branches:
        proof = branch.provenance
        if (proof.cache_policy != CACHE_POLICY or proof.execution_id != execution_id or proof.scored_arms != 8 * len(branch.cells)
                or proof.forward_passes != expected_passes * len(branch.cells)
                or any((proof.response_cache_hits, proof.activation_cache_hits, proof.score_cache_hits, proof.kv_cache_hits))):
            raise PairedInferenceError("measurement_cache_reuse")
    estimate = result.resource_estimate
    if ([branch.provenance.forward_passes for branch in result.branches] != [
            estimate.reference.forward_passes, estimate.reference_repeat.forward_passes, estimate.candidate.forward_passes,
    ] or estimate.total_forward_passes != sum(branch.provenance.forward_passes for branch in result.branches)):
        raise PairedInferenceError("execution_budget_mismatch")

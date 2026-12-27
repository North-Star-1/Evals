"""Compile verified finding sources into immutable mechanistic draft versions."""

from datetime import datetime
from os import getenv
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, FiniteFloat, TypeAdapter, ValidationError, model_serializer, model_validator

from backend.core.capability_probes import CapabilityProfile, capability_profile
from backend.core.decision_calibration import CalibrationEvidence, CalibrationRequest, DecisionStudy, calibrate_decision
from backend.core.diagnostic_experiments import (
    DatasetBinding, DiagnosticMetric, DiscoverySource, FrozenHypothesis, SweepInput, SweepSelection, ValidationControls,
    planned_sweep_cells,
)
from backend.core.findings import FindingReview
from backend.core.idempotency import compute_request_hash
from backend.core.intervention_experiments import InterventionBudget
from backend.core.paired_plan import ARMS, FrozenCheckpoint, PairedActivationLimit
from backend.core.registration_dispatch import (
    RegistrationError, operator_checkpoint_registry, resolve_registered_checkpoint,
)
from backend.core.source_eligibility import (
    _MAX_ARCHIVE_BYTES, CapitalControl, SourceBinding, SourceEligibilityError, SourceSignature,
    VerifiedCapitalSource, verify_capital_source,
)
from backend.schemas.entities import Finding, FindingClaim, Sha256Digest, StrictModel


class MechanisticPolicy(StrictModel):
    F_ref: Annotated[FiniteFloat, Field(strict=True, gt=0)]
    F_candidate: Annotated[FiniteFloat, Field(strict=True, gt=0)]
    D: Annotated[FiniteFloat, Field(strict=True, ge=0)]
    planned_looks: Annotated[int, Field(strict=True, ge=1)]
    evaluation_horizon: AwareDatetime
    calibration_digest: Sha256Digest
    study: DecisionStudy | None = None
    paired_activation_limit: PairedActivationLimit | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_policy(self, serialize):
        data = serialize(self)
        if self.study is None:
            data.pop("study", None)
        if self.paired_activation_limit is None:
            data.pop("paired_activation_limit", None)
        return data


class CompileMechanisticContract(StrictModel):
    contract_slug: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    policy: MechanisticPolicy
    reference_version_id: UUID | None = None

    @model_serializer(mode="wrap")
    def omit_unselected_reference(self, serialize):
        data = serialize(self)
        if self.reference_version_id is None:
            data.pop("reference_version_id", None)
        return data


class MechanisticDraftSource(StrictModel):
    binding: SourceBinding
    manifest_digest: Sha256Digest
    plan_digest: Sha256Digest
    checkpoint_digest: Sha256Digest
    plan_version: int
    reference_run_id: UUID
    rerun_id: UUID
    review_expires_at: AwareDatetime
    evidence_expires_at: AwareDatetime
    claims: list[FindingClaim]
    review_digest: Sha256Digest | None = None
    finding_digest: Sha256Digest | None = None
    claim_scope: str | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_source(self, serialize):
        return {key: value for key, value in serialize(self).items() if value is not None}


class MechanisticSample(StrictModel):
    id: str
    group_id: str
    input_digest: Sha256Digest
    token_role: str
    recipient_token_index: int
    donor_token_index: int
    target_token: str
    foil_token: str | None

    @classmethod
    def from_input(cls, item: SweepInput, metric: DiagnosticMetric):
        return cls(
            id=item.id, group_id=item.group_id, input_digest=compute_request_hash(item.model_dump(mode="json")),
            token_role=item.token_role, recipient_token_index=item.recipient_token_index,
            donor_token_index=item.donor_token_index, target_token=item.target_token or metric.target_token,
            foil_token=item.foil_token or metric.foil_token,
        )


class MechanisticProtocol(StrictModel):
    version: Literal["diagnostic-v2"] = "diagnostic-v2"
    input_set_version: str
    inputs: list[MechanisticSample]
    controls: ValidationControls
    resource_limit: InterventionBudget
    required_arms: tuple[str, ...] = ARMS
    required_capabilities: tuple[Literal["intervention"], ...] = ("intervention",)
    source_adapter_version: str | None
    source_runtime_fingerprint: Sha256Digest | None


class MechanisticExecution(StrictModel):
    reference: FrozenCheckpoint
    candidate_family_id: UUID
    profile: CapabilityProfile

    @model_validator(mode="after")
    def bound_reference(self):
        reference = self.reference
        if (reference.unavailable_reason or not all((
            reference.model_version_id, reference.target_id, reference.revision, reference.registration_digest,
            reference.runtime_fingerprint, reference.capability_proof_id,
        )) or reference.runtime_fingerprint != self.profile.runtime_fingerprint):
            raise ValueError("A compiled execution requires a complete measured reference binding")
        return self


class MechanisticDecisionRule(StrictModel):
    effect: Literal["signed_patch_minus_matched_control"] = "signed_patch_minus_matched_control"
    independent_unit: Literal["group"] = "group"
    minimum_eligible_groups: int
    require_all_planned_groups: Literal[True] = True
    interval: Literal["paired_group_percentile"] = "paired_group_percentile"
    resamples: Literal[10000] = 10000
    resample_seed: Literal[7] = 7
    alpha: Annotated[float, Field(gt=0, lt=1)]
    calibration: CalibrationEvidence | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_decision(self, serialize):
        data = serialize(self)
        if self.calibration is None:
            data.pop("calibration", None)
        return data


class MechanisticDraftExperiment(StrictModel):
    discovery: DiscoverySource
    hypothesis: FrozenHypothesis
    site: SweepSelection
    metric: DiagnosticMetric
    dataset: DatasetBinding
    group_by_input: dict[str, str]
    matched_controls: dict[str, CapitalControl]
    seeds: list[int]
    repetitions: int
    arm_tolerance: FiniteFloat
    correction: Literal["bonferroni"] = "bonferroni"
    protocol: MechanisticProtocol | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_experiment(self, serialize):
        data = serialize(self)
        if self.protocol is None:
            data.pop("protocol", None)
        return data


class MechanisticDraftPayload(StrictModel):
    schema_version: Literal["mechanistic.v1"] = "mechanistic.v1"
    id: UUID
    version: int
    contract_slug: str
    status: Literal["draft"] = "draft"
    created_by: UUID
    created_at: AwareDatetime
    finding_hypothesis: str
    source: MechanisticDraftSource
    experiment: MechanisticDraftExperiment
    policy: MechanisticPolicy
    execution: MechanisticExecution | None = None
    decision: MechanisticDecisionRule | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_payload(self, serialize):
        data = serialize(self)
        return {key: value for key, value in data.items() if key not in {"execution", "decision"} or value is not None}


class MechanisticDraft(MechanisticDraftPayload):
    contract_digest: Sha256Digest


class TenantSourceTrust(StrictModel):
    public_keys: dict[str, Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]]
    revoked_key_ids: frozenset[str] = frozenset()


_TRUST_REGISTRY = TypeAdapter(dict[UUID, TenantSourceTrust])


def _read_evidence(path: Path, limit: int) -> bytes | None:
    try:
        with path.open("rb") as handle:
            content = handle.read(limit + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SourceEligibilityError("source_store_unavailable", "The configured source store is unreadable") from exc
    if len(content) > limit:
        raise SourceEligibilityError("source_record_too_large", "A source or trust record exceeds its size limit")
    return content


def load_tenant_trust(setting: str, tenant_id: UUID) -> TenantSourceTrust | None:
    if trust_file := getenv(setting):
        raw = _read_evidence(Path(trust_file), 256 * 1024)
        if raw is not None:
            try:
                return _TRUST_REGISTRY.validate_json(raw).get(tenant_id)
            except ValidationError as exc:
                raise SourceEligibilityError("invalid_trust_registry", "The configured public trust registry is invalid") from exc
    return None


def resolve_verified_source(binding: SourceBinding, *, now: datetime) -> VerifiedCapitalSource:
    """Read an operator-provisioned package using only the resolved source identity."""
    archive = None
    signature = None
    if root_setting := getenv("EVALS_CAPITAL_SOURCE_DIR"):
        root = Path(root_setting).resolve()
        directory = root.joinpath(
            str(binding.tenant_id), str(binding.project_id), str(binding.finding_id),
            str(binding.finding_revision), str(binding.review_id),
        )
        archive_path = (directory / "bundle.zip").resolve()
        signature_path = (directory / "signature.json").resolve()
        if not archive_path.is_relative_to(root) or not signature_path.is_relative_to(root):
            raise SourceEligibilityError("invalid_source_location", "The configured source path leaves its source directory")
        archive = _read_evidence(archive_path, _MAX_ARCHIVE_BYTES)
        if archive is not None:
            try:
                raw_signature = _read_evidence(signature_path, 4096)
                if raw_signature is not None:
                    signature = SourceSignature.model_validate_json(raw_signature)
            except ValidationError as exc:
                raise SourceEligibilityError("invalid_signature", "The detached source signature record is invalid") from exc

    trust = load_tenant_trust("EVALS_CAPITAL_SOURCE_TRUST_FILE", binding.tenant_id) if signature is not None else None
    return verify_capital_source(
        archive, signature, expected=binding, now=now,
        trusted_public_keys={key: bytes.fromhex(value) for key, value in trust.public_keys.items()} if trust else {},
        revoked_key_ids=trust.revoked_key_ids if trust else frozenset(),
    )


def freeze_mechanistic_execution(store, binding: SourceBinding, verified: VerifiedCapitalSource, version_id: UUID):
    model = store.model_version_lineage(binding.tenant_id, version_id)
    if model is None or model.project_id != binding.project_id:
        raise RegistrationError("reference_version_not_found", "Reference version not found in the source project", 404)
    if (model.artifact_digest != verified.source.checkpoint_digest
            or verified.model_id is not None and model.model_id != verified.model_id
            or verified.model_revision is not None and model.revision != verified.model_revision):
        raise RegistrationError("reference_checkpoint_mismatch", "The registered reference differs from the signed checkpoint")
    proof = next((proof for proof in store.model_capability_proofs(binding.tenant_id, model.id)
                  if proof.operation == "intervention" and proof.status == "eligible"), None)
    if proof is None or proof.artifact_digest != model.artifact_digest:
        raise RegistrationError("reference_capability_unavailable", "The reference needs an eligible intervention proof")
    entry, _, _, runtime = resolve_registered_checkpoint(model, entries=operator_checkpoint_registry())
    if (capability_profile(entry, runtime).digest != proof.profile_digest
            or runtime["architecture"]["layers"] != verified.source.num_layers):
        raise RegistrationError("reference_profile_mismatch", "The reference runtime differs from the approved scope or proof")
    return MechanisticExecution(
        reference=FrozenCheckpoint(
            model_version_id=model.id, artifact_digest=model.artifact_digest, target_id=model.target_id,
            revision=model.revision, registration_digest=model.registration_digest, capability_proof_id=proof.id,
            runtime_fingerprint=proof.profile.runtime_fingerprint,
        ),
        candidate_family_id=model.family_id, profile=proof.profile,
    )


def calibrate_mechanistic_policy(policy: MechanisticPolicy, plan) -> CalibrationEvidence | None:
    study = policy.study
    if study is None:
        return None
    hypothesis = plan.frozen_hypothesis
    if (hypothesis.stopping_rule != "fixed_n_groups" or hypothesis.alpha != 0.05 or policy.planned_looks != 1
            or study.planned_groups != hypothesis.planned_groups or study.units != plan.metric.units):
        raise SourceEligibilityError("calibration_scope_mismatch", "The study must match the frozen fixed-look groups and metric")
    if (study.development_dataset_digest == plan.dataset.dataset_digest
            or {row.group_id for row in study.groups} & {item.group_id for item in plan.inputs}):
        raise SourceEligibilityError("calibration_holdout_overlap", "Development evidence must be disjoint from the validation fixture")
    try:
        evidence = calibrate_decision(CalibrationRequest(
            study=study, F_ref=policy.F_ref, F_candidate=policy.F_candidate, D=policy.D,
        ))
    except ValueError as exc:
        raise SourceEligibilityError("calibration_scope_mismatch", "The study thresholds are outside the supported range") from exc
    if evidence.digest != policy.calibration_digest:
        raise SourceEligibilityError("calibration_digest_mismatch", "The declared digest does not match the reproduced study")
    if not (evidence.ordinary_qualified or evidence.exact_fixture_qualified):
        raise SourceEligibilityError("calibration_unqualified", "The development study did not qualify either decision rule")
    return evidence


def compile_mechanistic_draft(
    *,
    identifier: UUID,
    version: int,
    request: CompileMechanisticContract,
    finding: Finding,
    review: FindingReview,
    verified: VerifiedCapitalSource,
    execution: MechanisticExecution | None,
    calibration: CalibrationEvidence | None,
    actor_id: UUID,
    now: datetime,
) -> MechanisticDraft:
    if not review.is_current_agreement(now) or review.created_at > now:
        raise SourceEligibilityError("review_expired", "The source agreement expired before compilation")
    if now >= verified.source.evidence_expires_at:
        raise SourceEligibilityError("source_evidence_expired", "Source artifacts expired before compilation")
    if request.policy.evaluation_horizon <= now:
        raise SourceEligibilityError("invalid_evaluation_horizon", "The evaluation horizon must be in the future")

    plan = verified.plan
    cells = {row["cell_id"] for row in planned_sweep_cells(plan)}
    claims = [
        claim for claim in finding.claims
        if claim.run_id == verified.reference.run_id and claim.plan_version == verified.source.plan_version
        and claim.diagnostic_cells and all(
            citation.cell_id in cells and (
                not verified.reference_artifacts or verified.reference_artifacts[citation.cell_id] == citation.artifact_digest
            ) for citation in claim.diagnostic_cells
        )
    ]
    if (verified.source.author_id != finding.author_id or verified.source.review != review
            or verified.investigation_id is not None and verified.investigation_id != finding.investigation_id
            or not claims or len(claims) != len(finding.claims)):
        raise SourceEligibilityError("source_lineage_mismatch", "Signed evidence does not match the stored finding and review")

    source = MechanisticDraftSource(
        binding=verified.source.binding, manifest_digest=verified.manifest_digest,
        plan_digest=verified.reference.plan_digest, checkpoint_digest=verified.source.checkpoint_digest,
        plan_version=verified.source.plan_version, reference_run_id=verified.reference.run_id,
        rerun_id=verified.rerun.run_id, review_expires_at=review.expires_at,
        evidence_expires_at=verified.source.evidence_expires_at, claims=claims,
        claim_scope=finding.scope, finding_digest=compute_request_hash(finding.model_dump(mode="json")),
        review_digest=compute_request_hash(review.model_dump(mode="json")),
    )
    experiment = MechanisticDraftExperiment(
        discovery=plan.discovery, hypothesis=plan.frozen_hypothesis, site=plan.selection,
        metric=plan.metric, dataset=plan.dataset, group_by_input={row.id: row.group_id for row in plan.inputs},
        matched_controls=verified.source.controls, seeds=plan.seeds, repetitions=plan.repetitions,
        arm_tolerance=plan.absolute_tolerance,
        protocol=MechanisticProtocol(
            input_set_version=plan.input_set_version, inputs=[MechanisticSample.from_input(item, plan.metric) for item in plan.inputs],
            controls=plan.controls, resource_limit=plan.resource_limit,
            source_adapter_version=plan.adapter_version, source_runtime_fingerprint=plan.runtime_fingerprint,
        ),
    )
    draft = MechanisticDraftPayload(
        id=identifier, version=version, contract_slug=request.contract_slug, created_by=actor_id, created_at=now,
        finding_hypothesis=finding.hypothesis, source=source, experiment=experiment,
        policy=request.policy, execution=execution,
        decision=MechanisticDecisionRule(
            minimum_eligible_groups=plan.frozen_hypothesis.planned_groups, alpha=plan.frozen_hypothesis.alpha,
            calibration=calibration,
        ),
    )
    payload = draft.model_dump(mode="json")
    return MechanisticDraft.model_validate({**payload, "contract_digest": compute_request_hash(payload)})

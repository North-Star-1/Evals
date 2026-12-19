"""Compile verified finding sources into immutable mechanistic draft versions."""

from datetime import datetime
from os import getenv
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, FiniteFloat, TypeAdapter, ValidationError

from backend.core.diagnostic_experiments import (
    DatasetBinding, DiagnosticMetric, DiscoverySource, FrozenHypothesis, SweepSelection, planned_sweep_cells,
)
from backend.core.findings import FindingReview
from backend.core.idempotency import compute_request_hash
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


class CompileMechanisticContract(StrictModel):
    contract_slug: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    policy: MechanisticPolicy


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


def compile_mechanistic_draft(
    *,
    identifier: UUID,
    version: int,
    request: CompileMechanisticContract,
    finding: Finding,
    review: FindingReview,
    verified: VerifiedCapitalSource,
    actor_id: UUID,
    now: datetime,
) -> MechanisticDraft:
    if not review.is_current_agreement(now):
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
        and claim.diagnostic_cells and all(citation.cell_id in cells for citation in claim.diagnostic_cells)
    ]
    if (verified.source.author_id != finding.author_id or verified.source.review != review
            or not claims or len(claims) != len(finding.claims)):
        raise SourceEligibilityError("source_lineage_mismatch", "Signed evidence does not match the stored finding and review")

    source = MechanisticDraftSource(
        binding=verified.source.binding, manifest_digest=verified.manifest_digest,
        plan_digest=verified.reference.plan_digest, checkpoint_digest=verified.source.checkpoint_digest,
        plan_version=verified.source.plan_version, reference_run_id=verified.reference.run_id,
        rerun_id=verified.rerun.run_id, review_expires_at=review.expires_at,
        evidence_expires_at=verified.source.evidence_expires_at, claims=claims,
    )
    experiment = MechanisticDraftExperiment(
        discovery=plan.discovery, hypothesis=plan.frozen_hypothesis, site=plan.selection,
        metric=plan.metric, dataset=plan.dataset, group_by_input={row.id: row.group_id for row in plan.inputs},
        matched_controls=verified.source.controls, seeds=plan.seeds, repetitions=plan.repetitions,
        arm_tolerance=plan.absolute_tolerance,
    )
    draft = MechanisticDraftPayload(
        id=identifier, version=version, contract_slug=request.contract_slug, created_by=actor_id, created_at=now,
        finding_hypothesis=finding.hypothesis, source=source, experiment=experiment,
        policy=request.policy,
    )
    payload = draft.model_dump(mode="json")
    return MechanisticDraft.model_validate({**payload, "contract_digest": compute_request_hash(payload)})

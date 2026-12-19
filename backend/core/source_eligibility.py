"""Offline verification of reviewed capital-protocol source evidence."""

from collections.abc import Mapping
from datetime import datetime
from io import BytesIO
from typing import Annotated, Literal
from uuid import UUID
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import AwareDatetime, Field, FiniteFloat, ValidationError

from backend.core.bundles import verify_bundle_archive
from backend.core.diagnostic_experiments import DiagnosticPlan, planned_sweep_cells
from backend.core.evidence import _sha256_digest
from backend.core.finding_evidence import FindingEvidenceError
from backend.core.findings import FindingReview
from backend.core.forensics_adapter import classify_intervention_site
from backend.schemas.entities import Sha256Digest, StrictModel


_SOURCE_SCHEMA = "capital-source.v1"
_MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
_MAX_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
_REQUIRED_ARMS = (
    "clean", "changed", "patched", "clean_sham", "changed_sham",
    "matched_control", "reverse", "half_strength",
)
Arm = Literal[
    "clean", "changed", "patched", "clean_sham", "changed_sham",
    "matched_control", "reverse", "half_strength", "random_control",
]


class SourceEligibilityError(FindingEvidenceError):
    """A source prerequisite failed, with no scientific verdict."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SourceSignature(StrictModel):
    key_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    manifest_digest: Sha256Digest
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


def source_signature_message(key_id: str, manifest_digest: str) -> bytes:
    """Domain-separated bytes for the detached Ed25519 signature."""
    return f"{_SOURCE_SCHEMA}\n{key_id}\n{manifest_digest}\n".encode("ascii")


class SourceBinding(StrictModel):
    """The exact source and latest agreement supplied by an authorized resolver."""

    tenant_id: UUID
    project_id: UUID
    finding_id: UUID
    finding_revision: Annotated[int, Field(strict=True, ge=1)]
    review_id: UUID


class CapitalControl(StrictModel):
    token_role: Annotated[str, Field(min_length=1, max_length=128)]
    recipient_prompt_tokens: Annotated[int, Field(strict=True, ge=1)]
    unrelated_donor_digest: Sha256Digest
    unrelated_donor_token_index: Annotated[int, Field(strict=True, ge=0)]


class CapitalSource(StrictModel):
    schema_version: Literal["capital-source.v1"]
    evidence_scope: Literal["reviewed", "synthetic"]
    binding: SourceBinding
    author_id: UUID
    claim_kind: Literal["mechanism_hypothesis"]
    interpretation: Literal["supported"]
    review: FindingReview
    checkpoint_digest: Sha256Digest
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    num_layers: Annotated[int, Field(strict=True, ge=1)]
    controls: dict[str, CapitalControl]
    evidence_expires_at: AwareDatetime


class ArmMeasurement(StrictModel):
    cell_id: Sha256Digest
    arm: Arm
    score: Annotated[FiniteFloat, Field(strict=True)]
    donor_digest: Sha256Digest | None = None
    donor_token_index: Annotated[int, Field(strict=True, ge=0)] | None = None


class RetainedSourceRun(StrictModel):
    run_id: UUID
    source_run_id: UUID | None
    submitted_by: UUID
    worker_receipt_id: UUID
    completed_at: AwareDatetime
    status: Literal["succeeded"]
    plan_digest: Sha256Digest
    checkpoint_digest: Sha256Digest
    measurements: list[ArmMeasurement]


class VerifiedCapitalSource(StrictModel):
    source: CapitalSource
    plan: DiagnosticPlan
    reference: RetainedSourceRun
    rerun: RetainedSourceRun
    manifest_digest: Sha256Digest


def _verify_source_signature(
    signature: SourceSignature, trusted_public_keys: Mapping[str, bytes], revoked_key_ids: frozenset[str],
) -> None:
    if signature.key_id in revoked_key_ids or signature.key_id not in trusted_public_keys:
        raise SourceEligibilityError("untrusted_signer", "The source signer is unknown or revoked")
    try:
        public_key = Ed25519PublicKey.from_public_bytes(trusted_public_keys[signature.key_id])
        public_key.verify(
            bytes.fromhex(signature.signature),
            source_signature_message(signature.key_id, signature.manifest_digest),
        )
    except (InvalidSignature, ValueError) as exc:
        raise SourceEligibilityError("invalid_signature", "The source manifest signature is invalid") from exc


def _required_measurements(
    run: RetainedSourceRun, cells: list[dict], source: CapitalSource, tolerance: float,
) -> dict[tuple[str, str], ArmMeasurement]:
    planned = {cell["cell_id"]: cell for cell in cells}
    measured = {}
    for row in run.measurements:
        key = (row.cell_id, row.arm)
        if row.cell_id not in planned or key in measured:
            raise SourceEligibilityError("invalid_measurement", "Duplicate or unplanned arm measurement")
        measured[key] = row

    for cell_id, cell in planned.items():
        for arm in _REQUIRED_ARMS:
            if (cell_id, arm) not in measured:
                raise SourceEligibilityError(
                    "missing_measurement", f"Run {run.run_id}, cell {cell_id} is missing {arm}",
                )
        control = source.controls[cell["input_id"]]
        matched = measured[cell_id, "matched_control"]
        if (matched.donor_digest != control.unrelated_donor_digest
                or matched.donor_token_index != control.unrelated_donor_token_index):
            raise SourceEligibilityError("invalid_control", "The measured control used a different donor")
        for sham, baseline in (("clean_sham", "clean"), ("changed_sham", "changed")):
            if abs(measured[cell_id, sham].score - measured[cell_id, baseline].score) > tolerance:
                raise SourceEligibilityError("failed_sham", f"Run {run.run_id}, cell {cell_id} failed {sham}")
    return measured


def _check_capital_plan(plan: DiagnosticPlan, source: CapitalSource) -> list[dict]:
    hypothesis = plan.frozen_hypothesis
    if (plan.mode != "validation" or not plan.discovery or not plan.dataset or not plan.controls
            or not hypothesis or not plan.controls.bidirectional or 0.5 not in plan.controls.sensitivity_scales):
        raise SourceEligibilityError("incomplete_plan", "The frozen validation plan lacks required controls or lineage")
    inputs = {row.id: row for row in plan.inputs}
    if (len(inputs) != len(plan.inputs) or set(inputs) != set(source.controls)
            or len(plan.dataset.sample_ids) != len(inputs) or set(plan.dataset.sample_ids) != set(inputs)
            or hypothesis.planned_groups != len({row.group_id for row in plan.inputs})
            or hypothesis.primary_site != f"{plan.selection.components[0]}:{plan.selection.layers[0]}"
            or hypothesis.predicted_direction != plan.expected_direction):
        raise SourceEligibilityError("plan_mismatch", "Control mapping or frozen experiment disagrees with the plan")
    for input_id, row in inputs.items():
        control = source.controls[input_id]
        position = row.recipient_token_index
        if (control.token_role != row.token_role or position is None
                or position >= control.recipient_prompt_tokens or plan.selection.layers[0] >= source.num_layers
                or control.unrelated_donor_digest in {_sha256_digest(prompt.encode("utf-8"))
                                                     for prompt in (row.prompt, row.donor_prompt) if prompt}):
            raise SourceEligibilityError("invalid_control", "A same-role unrelated donor or its alignment is invalid")
        site = classify_intervention_site(
            layer=plan.selection.layers[0], num_layers=source.num_layers, token_index=position,
            prompt_len=control.recipient_prompt_tokens, component=plan.selection.components[0],
        )
        if site["trivial_output_restoration"]:
            raise SourceEligibilityError("direct_readout_replacement", "Final-token direct readout replacement")
    cells = planned_sweep_cells(plan)
    if len({cell["cell_id"] for cell in cells}) != len(cells):
        raise SourceEligibilityError("plan_mismatch", "The frozen plan contains duplicate worker cells")
    return cells


def verify_capital_source(
    archive: bytes | None, signature: SourceSignature | None, *, trusted_public_keys: Mapping[str, bytes],
    expected: SourceBinding, now: datetime, revoked_key_ids: frozenset[str] = frozenset(),
    allow_synthetic: bool = False,
) -> VerifiedCapitalSource:
    """Verify bounded archive bytes against an external trust root and resolved finding review."""
    if archive is None:
        raise SourceEligibilityError("missing_source_evidence", "No signed source eligibility package is available")
    if signature is None:
        raise SourceEligibilityError("missing_signature", "The detached source signature is required")
    if now.utcoffset() is None:
        raise ValueError("An aware verification time is required")
    _verify_source_signature(signature, trusted_public_keys, revoked_key_ids)

    if len(archive) > _MAX_ARCHIVE_BYTES:
        raise SourceEligibilityError("source_archive_too_large", "The source archive exceeds its size limit")
    try:
        with ZipFile(BytesIO(archive)) as bundle:
            if sum(member.file_size for member in bundle.infolist()) > _MAX_UNCOMPRESSED_BYTES:
                raise SourceEligibilityError("source_archive_too_large", "The unpacked source exceeds its size limit")
            manifest = verify_bundle_archive(BytesIO(archive), expected_manifest_digest=signature.manifest_digest)
            source = CapitalSource.model_validate_json(bundle.read("source_eligibility.json"))
            raw_plan = bundle.read("plan.json")
            plan = DiagnosticPlan.model_validate_json(raw_plan)
            reference = RetainedSourceRun.model_validate_json(bundle.read("run.json"))
            rerun = RetainedSourceRun.model_validate_json(bundle.read("rerun.json"))
    except SourceEligibilityError:
        raise
    except (KeyError, ValidationError) as exc:
        raise SourceEligibilityError("invalid_source_schema", "Required versioned source records are invalid or missing") from exc
    except (BadZipFile, ValueError, ZlibError) as exc:
        raise SourceEligibilityError("invalid_source_archive", "The signed source archive failed integrity checks") from exc

    if source.evidence_scope == "synthetic" and not allow_synthetic:
        raise SourceEligibilityError("synthetic_source", "Synthetic fixtures cannot establish production source eligibility")
    review = source.review
    if (source.binding != expected or review.id != expected.review_id or review.finding_id != expected.finding_id
            or review.finding_revision != expected.finding_revision or review.reviewer_id == source.author_id):
        raise SourceEligibilityError("source_binding_mismatch", "The archive does not bind the resolved finding and reviewer")
    if review.is_expired(now):
        raise SourceEligibilityError("review_expired", "The recorded agreement expired")
    if (review.expires_at is None or review.created_at.utcoffset() is None
            or not review.is_current_agreement(now) or review.created_at > now):
        raise SourceEligibilityError("review_not_current", "A current independent agreement with expiry is required")
    if now >= source.evidence_expires_at:
        raise SourceEligibilityError("source_evidence_expired", "The source artifacts expired")

    plan_digest = _sha256_digest(raw_plan)
    if (manifest.get("run_id") != str(reference.run_id) or manifest.get("plan_version") != source.plan_version
            or manifest.get("plan_digest") != plan_digest or reference.plan_digest != plan_digest
            or rerun.plan_digest != plan_digest or reference.checkpoint_digest != source.checkpoint_digest
            or rerun.checkpoint_digest != source.checkpoint_digest or reference.source_run_id is not None
            or rerun.source_run_id != reference.run_id or reference.run_id == rerun.run_id
            or reference.worker_receipt_id == rerun.worker_receipt_id or reference.submitted_by != source.author_id
            or rerun.submitted_by != review.reviewer_id or rerun.run_id not in review.comparison_run_ids
            or not reference.completed_at <= rerun.completed_at <= review.created_at):
        raise SourceEligibilityError("run_lineage_mismatch", "Reference, worker rerun and review lineage disagree")

    cells = _check_capital_plan(plan, source)
    original = _required_measurements(reference, cells, source, plan.absolute_tolerance)
    repeated = _required_measurements(rerun, cells, source, plan.absolute_tolerance)
    for cell in cells:
        for arm in _REQUIRED_ARMS:
            key = (cell["cell_id"], arm)
            if abs(original[key].score - repeated[key].score) > plan.absolute_tolerance:
                raise SourceEligibilityError("rerun_mismatch", f"Cell {cell['cell_id']} did not reproduce {arm}")
    return VerifiedCapitalSource(
        source=source, plan=plan, reference=reference, rerun=rerun, manifest_digest=signature.manifest_digest,
    )

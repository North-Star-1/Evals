"""Immutable operator checkpoint registrations and their subscription queue records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field

from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import (
    ApprovedCheckpoint, CheckpointRevision, CheckpointTargetId, read_approved_checkpoints,
    resolve_approved_checkpoint,
)
from backend.core.paired_inference_results import PairedInferenceResult
from backend.schemas.entities import Sha256Digest, StrictModel


if TYPE_CHECKING:
    from backend.core.diagnostic_experiments import DiagnosticPlan
    from backend.core.source_eligibility import CapitalControl


class RegistrationError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


class CreateModelVersion(StrictModel):
    project_id: UUID
    target_id: CheckpointTargetId


class ModelVersion(StrictModel):
    id: UUID
    tenant_id: UUID
    project_id: UUID
    family_id: UUID
    target_id: CheckpointTargetId
    model_id: str
    revision: CheckpointRevision
    tokenizer_revision: CheckpointRevision
    registration_digest: Sha256Digest
    artifact_digest: Sha256Digest
    registered_by: UUID
    registered_at: AwareDatetime


class ModelRegistrationReceipt(StrictModel):
    model_version: ModelVersion
    event_id: UUID
    status_url: str


class RegistrationSkip(StrictModel):
    subscription_id: UUID
    reason: str


class RegistrationEvent(StrictModel):
    id: UUID
    model_version_id: UUID
    status: Literal["pending", "completed"] = "pending"
    checkpoint_error: str | None = None
    runs: list[UUID] = Field(default_factory=list)
    skipped: list[RegistrationSkip] = Field(default_factory=list)


class VerificationExecution(StrictModel):
    id: UUID
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class VerificationRun(StrictModel):
    id: UUID
    tenant_id: UUID
    project_id: UUID
    event_id: UUID
    subscription_id: UUID
    model_version_id: UUID
    contract_id: UUID
    contract_version: int
    contract_digest: Sha256Digest
    candidate_artifact_digest: Sha256Digest
    runtime_fingerprint: Sha256Digest
    requested_by: UUID
    queued_at: AwareDatetime
    trigger: Literal["registration"] = "registration"
    status: Literal["queued", "running", "succeeded", "failed", "rejected"] = "queued"
    reason: str | None = None
    execution: VerificationExecution | None = None
    paired_result: PairedInferenceResult | None = None


@dataclass(frozen=True)
class PairedVerificationClaim:
    """Worker inputs released only after the first-exposure transaction commits."""

    run: VerificationRun
    execution: VerificationExecution
    candidate: ModelVersion
    reference_checkpoint_digest: str
    reference_num_layers: int
    source_manifest_digest: str
    plan: DiagnosticPlan
    matched_controls: dict[str, CapitalControl]


def operator_checkpoint_registry() -> list[ApprovedCheckpoint]:
    manifest = os.environ.get("EVALS_MODEL_REGISTRY_PATH")
    if not manifest:
        raise RegistrationError("model_registry_unavailable", "The operator checkpoint registry is unavailable", 503)
    try:
        return read_approved_checkpoints(manifest)
    except (OSError, ValueError) as exc:
        raise RegistrationError(
            "model_registry_unavailable", "The operator checkpoint registry could not be read", 503,
        ) from exc


def _approved_target(
    tenant_id: UUID, target_id: str, entries: list[ApprovedCheckpoint],
) -> ApprovedCheckpoint:
    for entry in entries:
        if entry.target_id == target_id and entry.tenant_id == tenant_id:
            return entry
    raise RegistrationError("approved_checkpoint_not_found", "Approved checkpoint not found", 404)


def _registration_digest(entry: ApprovedCheckpoint) -> str:
    data = entry.model_dump(mode="json", exclude={"rights", "operations"})
    return compute_request_hash({**data, "rights": sorted(entry.rights), "operations": sorted(entry.operations)})


def resolve_model_version(
    payload: CreateModelVersion, *, tenant_id: UUID, actor_id: UUID, now: datetime,
) -> ModelVersion:
    entry = _approved_target(tenant_id, payload.target_id, operator_checkpoint_registry())
    if entry.family_id is None:
        raise RegistrationError("model_family_unassigned", "The operator checkpoint has no model family")
    return ModelVersion(
        id=uuid4(), tenant_id=tenant_id, project_id=payload.project_id, family_id=entry.family_id,
        target_id=entry.target_id, model_id=entry.model_id, revision=entry.revision,
        tokenizer_revision=entry.tokenizer_revision, registration_digest=_registration_digest(entry),
        artifact_digest=compute_request_hash(entry.files), registered_by=actor_id, registered_at=now,
    )


def resolve_registered_checkpoint(
    model: ModelVersion, *, entries: list[ApprovedCheckpoint],
) -> tuple[ApprovedCheckpoint, Path, Path, dict]:
    """Resolve the exact currently approved candidate registration and runtime."""
    entry = _approved_target(model.tenant_id, model.target_id, entries)
    if _registration_digest(entry) != model.registration_digest:
        raise RegistrationError("checkpoint_registration_changed", "The pinned checkpoint registration changed")
    return entry, *resolve_operator_checkpoint(entry)


def resolve_operator_checkpoint(entry: ApprovedCheckpoint) -> tuple[Path, Path, dict]:
    from backend.core.forensics_adapter import TransformerForensicsAdapter

    if "intervention" not in entry.operations or not {"observe", "instrument", "intervene"} <= entry.rights:
        raise RegistrationError("checkpoint_rights_unavailable", "The checkpoint lacks approved intervention rights")
    hub_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    cache = Path(os.environ.get("HF_HUB_CACHE", hub_home / "hub"))
    try:
        snapshot, profile = resolve_approved_checkpoint(entry, cache, TransformerForensicsAdapter.adapter_version)
    except (OSError, ValueError) as exc:
        raise RegistrationError("checkpoint_integrity_unavailable", "The pinned checkpoint failed preflight") from exc
    return cache, snapshot, profile


def resolve_registered_runtime(model: ModelVersion) -> str:
    return resolve_registered_checkpoint(model, entries=operator_checkpoint_registry())[-1]["fingerprint"]

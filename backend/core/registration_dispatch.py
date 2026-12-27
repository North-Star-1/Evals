"""Immutable operator checkpoint registrations and their subscription queue records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_serializer, model_validator

from backend.core.idempotency import compute_request_hash
from backend.core.model_composition import ModelComposition
from backend.core.model_registry import (
    ApprovedCheckpoint, CheckpointDtype, CheckpointRevision, CheckpointTargetId, checkpoint_runtime_profile,
    configured_checkpoint_cache, read_approved_checkpoints, resolve_approved_checkpoint, verify_checkpoint_inventory,
)
from backend.core.paired_inference_results import PairedInferenceResult
from backend.core.paired_plan import FrozenCheckpoint, FrozenPairedPlan, RunStatus, VerificationChildManifest
from backend.core.verification_recovery import AcceptedVerificationCell
from backend.core.verification_triggers import CiTrigger
from backend.schemas.entities import Sha256Digest, StrictModel


if TYPE_CHECKING:
    from backend.core.diagnostic_experiments import DiagnosticPlan
    from backend.core.source_eligibility import CapitalControl


class RegistrationError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


class ModelParent(StrictModel):
    version_id: UUID
    relationship: Literal["derived_from", "alias_of"]


class CreateModelVersion(StrictModel):
    project_id: UUID
    target_id: CheckpointTargetId
    parents: list[ModelParent] | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def distinct_parents(self):
        if self.parents and len({parent.version_id for parent in self.parents}) != len(self.parents):
            raise ValueError("Parent version IDs must be distinct")
        return self


class RequestedModelProfile(StrictModel):
    device: Literal["cpu", "cuda"]
    dtype: CheckpointDtype
    adapter: str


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
    composition: ModelComposition | None = None
    files: dict[str, Sha256Digest] | None = None
    requested_profile: RequestedModelProfile | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_version(self, serialize):
        data = serialize(self)
        return {key: value for key, value in data.items()
                if key not in {"composition", "files", "requested_profile"} or value is not None}


class ModelRegistrationReceipt(StrictModel):
    model_version: ModelVersion
    event_id: UUID
    status_url: str


class ModelVersionLineage(ModelVersion):
    parents: list[ModelParent]


class ModelFamilyHistory(StrictModel):
    id: UUID
    tenant_id: UUID
    project_id: UUID
    versions: list[ModelVersionLineage]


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
    delivery_deadline: AwareDatetime | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_event(self, serialize):
        data = serialize(self)
        if self.delivery_deadline is None:
            data.pop("delivery_deadline", None)
        return data


class VerificationExecution(StrictModel):
    id: UUID
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class VerificationRun(StrictModel):
    id: UUID
    tenant_id: UUID
    project_id: UUID
    event_id: UUID
    subscription_id: UUID | None = None
    model_version_id: UUID
    contract_id: UUID
    contract_version: int
    contract_digest: Sha256Digest
    candidate_artifact_digest: Sha256Digest
    runtime_fingerprint: Sha256Digest
    capability_proof_id: Sha256Digest | None = None
    requested_by: UUID
    queued_at: AwareDatetime
    trigger: Literal["registration", "manual", "schedule", "ci"] = "registration"
    trigger_event_id: UUID | None = None
    scheduled_for: AwareDatetime | None = None
    ci: CiTrigger | None = None
    surveillance_reuse: Literal[True] | None = None
    status: RunStatus = "queued"
    plan_digest: Sha256Digest | None = None
    child_ids: tuple[UUID, ...] | None = None
    rerun_of: UUID | None = None
    holdout_owner_id: UUID | None = None
    reason: str | None = None
    next_attempt_at: AwareDatetime | None = None
    cancelled_at: AwareDatetime | None = None
    cancelled_by: UUID | None = None
    execution: VerificationExecution | None = None
    paired_result: PairedInferenceResult | None = None
    compatibility_reasons: tuple[Literal["candidate_family_mismatch", "architecture_mismatch", "tokenizer_mismatch"], ...] | None = None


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
    frozen_plan: FrozenPairedPlan
    children: tuple[VerificationChildManifest, ...]
    attempt_id: UUID
    accepted_cells: tuple[AcceptedVerificationCell, ...] = ()
    prior_runtime_seconds: float = 0
    candidate_ancestor_artifacts: frozenset[str] = frozenset()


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


def checkpoint_registration_digest(entry: ApprovedCheckpoint) -> str:
    data = entry.model_dump(mode="json", exclude={"rights", "operations"})
    return compute_request_hash({**data, "rights": sorted(entry.rights), "operations": sorted(entry.operations)})


def freeze_reference_checkpoint(model: ModelVersion, artifact_digest: str) -> FrozenCheckpoint:
    from backend.core import neutrino_runtime
    from backend.core.capability_probes import device_unavailable_reason, operation_is_approved
    from backend.core.evidence import _sha256_digest
    from backend.core.forensics_adapter import TransformerForensicsAdapter

    references = [entry for entry in operator_checkpoint_registry()
                  if entry.tenant_id == model.tenant_id and entry.family_id == model.family_id
                  and entry.artifact_digest == artifact_digest]
    references = [entry for entry in references if entry.target_id != model.target_id] or references
    if len(references) != 1:
        reason = "reference_checkpoint_ambiguous" if references else "reference_checkpoint_unavailable"
        return FrozenCheckpoint(artifact_digest=artifact_digest, unavailable_reason=reason)
    entry = references[0]
    reason = device_unavailable_reason(entry) or entry.execution_unavailable_reason
    if not operation_is_approved(entry, "intervention"):
        reason = "checkpoint_rights_unavailable"
    fingerprint = None
    if reason is None:
        cache = configured_checkpoint_cache().resolve()
        config = cache / ("models--" + entry.model_id.replace("/", "--")) / "snapshots" / entry.revision / "config.json"
        try:
            if not config.resolve().is_relative_to(cache):
                raise ValueError("The checkpoint configuration is outside the local cache")
            raw = config.read_bytes()
            if _sha256_digest(raw) != entry.files.get("config.json"):
                raise ValueError("The checkpoint configuration differs from the approved configuration")
            configuration = json.loads(raw)
            if not isinstance(configuration, dict):
                raise ValueError("The checkpoint configuration must be a JSON object")
            if entry.adapter == neutrino_runtime.ADAPTER:
                _, configuration = verify_checkpoint_inventory(entry, cache)
            fingerprint = checkpoint_runtime_profile(entry, configuration, TransformerForensicsAdapter.adapter_version)["fingerprint"]
        except (OSError, RuntimeError, ValueError):
            reason = "checkpoint_integrity_unavailable"
    return FrozenCheckpoint(
        artifact_digest=artifact_digest, target_id=entry.target_id, revision=entry.revision,
        registration_digest=checkpoint_registration_digest(entry), runtime_fingerprint=fingerprint, unavailable_reason=reason,
    )


def resolve_model_version(
    payload: CreateModelVersion, *, tenant_id: UUID, actor_id: UUID, now: datetime,
) -> ModelVersion:
    entry = _approved_target(tenant_id, payload.target_id, operator_checkpoint_registry())
    if entry.family_id is None:
        raise RegistrationError("model_family_unassigned", "The operator checkpoint has no model family")
    try:
        entry.validate_revision_identity()
    except ValueError as exc:
        raise RegistrationError("checkpoint_revision_mismatch", str(exc)) from exc
    if entry.composition is not None:
        try:
            verify_checkpoint_inventory(entry, configured_checkpoint_cache())
        except (OSError, RuntimeError, ValueError) as exc:
            raise RegistrationError(
                "checkpoint_integrity_unavailable", "The staged composition does not match its approved file inventory",
            ) from exc
    profile = None
    if entry.composition is not None or entry.dtype is not None:
        profile = RequestedModelProfile(device=entry.device, dtype=entry.dtype or "float32", adapter=entry.adapter)
    return ModelVersion(
        id=uuid4(), tenant_id=tenant_id, project_id=payload.project_id, family_id=entry.family_id,
        target_id=entry.target_id, model_id=entry.model_id, revision=entry.revision,
        tokenizer_revision=entry.tokenizer_revision, registration_digest=checkpoint_registration_digest(entry),
        artifact_digest=entry.artifact_digest, registered_by=actor_id, registered_at=now,
        composition=entry.composition, files=entry.files if entry.composition is not None else None,
        requested_profile=profile,
    )


def resolve_registered_checkpoint(
    model: ModelVersion, *, entries: list[ApprovedCheckpoint],
) -> tuple[ApprovedCheckpoint, Path, Path, dict]:
    """Resolve the exact currently approved candidate registration and runtime."""
    entry = resolve_registration_entry(model, entries=entries, require_intervention=True)
    return entry, *resolve_operator_checkpoint(entry, allow_derived=True)


def resolve_registration_entry(
    model: ModelVersion, *, entries: list[ApprovedCheckpoint] | None = None, require_intervention: bool = False,
) -> ApprovedCheckpoint:
    from backend.core.capability_probes import operation_is_approved

    entry = _approved_target(model.tenant_id, model.target_id, operator_checkpoint_registry() if entries is None else entries)
    if require_intervention and not operation_is_approved(entry, "intervention"):
        raise RegistrationError("checkpoint_rights_unavailable", "The checkpoint lacks approved intervention rights")
    if checkpoint_registration_digest(entry) != model.registration_digest or entry.artifact_digest != model.artifact_digest:
        raise RegistrationError("checkpoint_registration_changed", "The pinned checkpoint registration changed")
    return entry


def resolve_operator_checkpoint(entry: ApprovedCheckpoint, *, allow_derived: bool = False) -> tuple[Path, Path, dict]:
    from backend.core.capability_probes import device_unavailable_reason, operation_is_approved
    from backend.core.forensics_adapter import TransformerForensicsAdapter

    reason = device_unavailable_reason(entry) or entry.execution_unavailable_reason
    if reason and not (allow_derived and reason == "unverified_derived_checkpoint" and entry.supports_derived_profile):
        raise RegistrationError(reason, "No qualified execution profile for this checkpoint")
    if not operation_is_approved(entry, "intervention"):
        raise RegistrationError("checkpoint_rights_unavailable", "The checkpoint lacks approved intervention rights")
    cache = configured_checkpoint_cache()
    try:
        snapshot, profile = resolve_approved_checkpoint(
            entry, cache, TransformerForensicsAdapter.adapter_version, allow_derived=allow_derived,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise RegistrationError("checkpoint_integrity_unavailable", "The pinned checkpoint failed preflight") from exc
    return cache, snapshot, profile

"""Durable trigger identities and UTC schedule arithmetic."""

from datetime import datetime, timedelta, timezone
from os import getenv
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, PositiveInt, TypeAdapter, field_validator, model_validator

from backend.core.idempotency import compute_request_hash
from backend.schemas.entities import CommitSha, Sha256Digest, StrictModel


DELIVERY_WINDOW = timedelta(minutes=5)


class TriggerError(ValueError):
    def __init__(self, code: str, *, status: int = 409):
        super().__init__(code)
        self.code, self.status = code, status


class RequiredContract(StrictModel):
    contract_id: UUID
    contract_version: PositiveInt
    contract_digest: Sha256Digest


Repository = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")]


class CiTrigger(StrictModel):
    project_id: UUID
    repository: Repository
    head_sha: CommitSha
    workflow_run_id: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,24}$")]
    candidate_version_id: UUID
    candidate_artifact_digest: Sha256Digest
    required: tuple[RequiredContract, ...] = Field(min_length=1, max_length=20)

    @field_validator("repository")
    @classmethod
    def canonical_repository(cls, value):
        return value.lower()

    @field_validator("required")
    @classmethod
    def canonical_required(cls, values):
        if len({row.contract_id for row in values}) != len(values):
            raise ValueError("Required contracts must have distinct identities")
        return tuple(sorted(values, key=lambda row: str(row.contract_id)))

    @property
    def required_digest(self):
        return compute_request_hash([row.model_dump(mode="json") for row in self.required])

    @property
    def identity_key(self):
        return compute_request_hash(self.model_dump(mode="json"))


class CiBinding(StrictModel):
    tenant_id: UUID
    project_id: UUID
    actor_id: UUID
    repository: Repository
    head_sha: CommitSha
    candidate_version_id: UUID
    candidate_artifact_digest: Sha256Digest
    required_digest: Sha256Digest

    @field_validator("repository")
    @classmethod
    def canonical_repository(cls, value):
        return value.lower()


_CI_BINDINGS = TypeAdapter(list[CiBinding])


def authorize_ci_trigger(tenant_id: UUID, actor_id: UUID, payload: CiTrigger) -> None:
    setting = getenv("EVALS_VERIFICATION_CI_BINDINGS_FILE")
    if not setting:
        raise TriggerError("ci_binding_denied", status=403)
    try:
        with Path(setting).open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("CI binding registry exceeds its limit")
        bindings = _CI_BINDINGS.validate_json(raw)
    except (OSError, ValueError) as exc:
        raise TriggerError("ci_binding_registry_unavailable", status=503) from exc
    expected = CiBinding(
        tenant_id=tenant_id, actor_id=actor_id, project_id=payload.project_id, repository=payload.repository,
        head_sha=payload.head_sha, candidate_version_id=payload.candidate_version_id,
        candidate_artifact_digest=payload.candidate_artifact_digest, required_digest=payload.required_digest,
    )
    if expected not in bindings:
        raise TriggerError("ci_binding_denied", status=403)


class SkippedSlots(StrictModel):
    first: AwareDatetime
    last: AwareDatetime
    count: PositiveInt
    reason: Literal["coalesced", "subscription_paused"]


class TriggerSkip(StrictModel):
    model_version_id: UUID | None = None
    contract_id: UUID | None = None
    reason: str


class CiTriggerReceipt(StrictModel):
    event_id: UUID
    status_url: str


class VerificationTriggerEvent(StrictModel):
    id: UUID
    tenant_id: UUID
    project_id: UUID
    kind: Literal["schedule", "ci"]
    created_at: AwareDatetime
    deadline: AwareDatetime
    requested_by: UUID
    candidate_ids: tuple[UUID, ...]
    status: Literal["pending", "completed", "skipped"] = "pending"
    subscription_id: UUID | None = None
    subscription_revision: PositiveInt | None = None
    scheduled_for: AwareDatetime | None = None
    skipped_slots: SkippedSlots | None = None
    ci: CiTrigger | None = None
    runs: list[UUID] = Field(default_factory=list)
    skipped: list[TriggerSkip] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_kind(self):
        schedule = self.subscription_id is not None and self.subscription_revision is not None and self.scheduled_for is not None
        if self.kind == "schedule" and (not schedule or self.ci is not None):
            raise ValueError("A schedule needs a subscription, revision and slot")
        if self.kind == "ci" and (self.ci is None or schedule or self.candidate_ids != (self.ci.candidate_version_id,)):
            raise ValueError("A CI event needs its approved candidate and workflow identity")
        return self


def latest_daily_slot(now: datetime, daily_utc: str) -> datetime:
    hour, minute = map(int, daily_utc.split(":"))
    utc = now.astimezone(timezone.utc)
    today = utc.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return today if today <= utc else today - timedelta(days=1)


def first_daily_slot(created_at: datetime, daily_utc: str) -> datetime:
    return latest_daily_slot(created_at, daily_utc) + timedelta(days=1)

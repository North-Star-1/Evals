"""Provision durable subscriptions for independently approved mechanistic versions."""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_serializer, model_validator

from backend.core.findings import FindingReview
from backend.core.mechanistic_contracts import MechanisticDraft
from backend.core.mechanistic_lifecycle import MechanisticEvent, MechanisticLifecycleError, require_active_mechanistic_source
from backend.schemas.entities import Sha256Digest, StrictModel


Trigger = Literal["registration", "schedule"]
Version = Annotated[int, Field(strict=True, ge=1)]


class SubscriptionSettings(StrictModel):
    family_id: UUID
    trigger_types: list[Trigger] = Field(default_factory=lambda: ["registration"], min_length=1, max_length=2)
    schedule_utc: Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")] | None = None
    max_runs_per_day: Annotated[int, Field(strict=True, ge=1)] | None = None
    reuse_fixture_for_surveillance: bool = False

    @model_serializer(mode="wrap")
    def preserve_legacy_settings(self, serialize):
        data = serialize(self)
        if not self.reuse_fixture_for_surveillance:
            data.pop("reuse_fixture_for_surveillance", None)
        if data.get("replaces_subscription_id") is None:
            data.pop("replaces_subscription_id", None)
        return data

    @model_validator(mode="after")
    def check_schedule(self):
        if len(set(self.trigger_types)) != len(self.trigger_types):
            raise ValueError("Subscription trigger types must be distinct")
        if ("schedule" in self.trigger_types) != (self.schedule_utc is not None):
            raise ValueError("A schedule trigger requires a daily UTC time and vice versa")
        return self


class CreateVerificationSubscription(SubscriptionSettings):
    contract_id: UUID
    contract_version: Version
    expected_digest: Sha256Digest
    replaces_subscription_id: UUID | None = None


class UpdateVerificationSubscription(StrictModel):
    status: Literal["active", "paused"]
    expected_revision: Version


class VerificationSubscription(SubscriptionSettings):
    schema_version: Literal["verification-subscription.v1"] = "verification-subscription.v1"
    id: UUID
    tenant_id: UUID
    project_id: UUID
    contract_id: UUID
    contract_version: Version
    contract_digest: Sha256Digest
    status: Literal["active", "paused", "replaced"] = "active"
    revision: Version = 1
    replaces_subscription_id: UUID | None = None
    created_by: UUID
    created_at: AwareDatetime


class SubscriptionRevision(StrictModel):
    revision: Version
    status: Literal["active", "paused", "replaced"]
    actor_id: UUID
    recorded_at: AwareDatetime
    replacement_id: UUID | None = None


def provision_subscription(
    request: CreateVerificationSubscription,
    draft: MechanisticDraft,
    events: list[MechanisticEvent],
    latest_review: FindingReview | None,
    *,
    actor_id: UUID,
    clock: Callable[[], datetime],
) -> VerificationSubscription:
    if draft.execution is not None and request.family_id != draft.execution.candidate_family_id:
        raise MechanisticLifecycleError("candidate_family_mismatch", "The subscription family differs from the frozen contract scope")
    created_at, _ = require_active_mechanistic_source(
        draft, events, expected_digest=request.expected_digest, latest_review=latest_review, clock=clock,
    )
    binding = draft.source.binding
    return VerificationSubscription(
        id=uuid4(), tenant_id=binding.tenant_id, project_id=binding.project_id,
        contract_id=draft.id, contract_version=draft.version, contract_digest=draft.contract_digest,
        family_id=request.family_id, trigger_types=request.trigger_types, schedule_utc=request.schedule_utc,
        max_runs_per_day=request.max_runs_per_day, created_by=actor_id, created_at=created_at,
        reuse_fixture_for_surveillance=request.reuse_fixture_for_surveillance,
        replaces_subscription_id=request.replaces_subscription_id,
    )

"""Authorized lifecycle transitions for frozen mechanistic contract versions."""

from collections.abc import Callable
from datetime import datetime
from os import getenv
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import AwareDatetime, Field, TypeAdapter, model_serializer

from backend.core.evidence import _canonical_json_bytes
from backend.core.findings import FindingReview
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import (
    MechanisticDraft, TenantSourceTrust, _read_evidence, load_tenant_trust, resolve_verified_source,
)
from backend.core.source_eligibility import GPT2_CAPITAL_PLAN_DIGEST, SourceEligibilityError, VerifiedCapitalSource
from backend.schemas.entities import Sha256Digest, StrictModel


Action = Literal["review", "approve", "activate", "retire"]
State = Literal["draft", "review", "approved", "active", "retired"]
EventState = Literal["review", "approved", "active", "retired"]
_TRANSITIONS: dict[Action, tuple[State, EventState]] = {
    "review": ("draft", "review"),
    "approve": ("review", "approved"),
    "activate": ("approved", "active"),
    "retire": ("active", "retired"),
}


class MechanisticLifecycleError(ValueError):
    def __init__(self, code: str, message: str, *, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


class MechanisticTransition(StrictModel):
    expected_digest: Sha256Digest


class ApprovalStatement(StrictModel):
    tenant_id: UUID
    contract_id: UUID
    version: int
    contract_digest: Sha256Digest
    submitted_by: UUID
    submitted_at: AwareDatetime
    approved_by: UUID
    approved_at: AwareDatetime
    key_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    source_review_digest: Sha256Digest | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_signature_message(self, serialize):
        data = serialize(self)
        if self.source_review_digest is None:
            data.pop("source_review_digest", None)
        return data


class MechanisticApproval(ApprovalStatement):
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


class MechanisticEvent(StrictModel):
    status: EventState
    actor_id: UUID
    recorded_at: AwareDatetime
    approval: MechanisticApproval | None = None

    @model_serializer(mode="wrap")
    def omit_empty_approval(self, serialize):
        data = serialize(self)
        if self.approval is None:
            data.pop("approval", None)
        return data


class MechanisticVersion(MechanisticDraft):
    status: State = "draft"
    events: list[MechanisticEvent] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def preserve_draft_response(self, serialize):
        data = self.preserve_legacy_payload(serialize)
        if not self.events:
            data.pop("events", None)
        return data


class ApprovalSigningKey(StrictModel):
    key_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    private_key: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


_APPROVAL_KEYS = TypeAdapter(dict[UUID, ApprovalSigningKey])


def approval_message(approval: ApprovalStatement) -> bytes:
    return b"evals-mechanistic-approval.v1\n" + _canonical_json_bytes(
        approval.model_dump(mode="json", exclude={"signature"}),
    )


def verify_mechanistic_approval(approval: MechanisticApproval, trust: TenantSourceTrust | None) -> None:
    """Verify the detached approval against separately distributed public material."""
    if trust is None or approval.key_id in trust.revoked_key_ids or approval.key_id not in trust.public_keys:
        raise MechanisticLifecycleError("untrusted_approval_signer", "The approval signer is unknown or revoked")
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(trust.public_keys[approval.key_id]))
        key.verify(bytes.fromhex(approval.signature), approval_message(approval))
    except (InvalidSignature, ValueError) as exc:
        raise MechanisticLifecycleError("invalid_approval_signature", "The contract approval signature is invalid") from exc


def _approval_identity(draft: MechanisticDraft, review: MechanisticEvent) -> dict:
    return {
        "tenant_id": draft.source.binding.tenant_id,
        "contract_id": draft.id,
        "version": draft.version,
        "contract_digest": draft.contract_digest,
        "submitted_by": review.actor_id,
        "submitted_at": review.recorded_at,
        "source_review_digest": draft.source.review_digest,
    }


def _sign_approval(
    draft: MechanisticDraft, review: MechanisticEvent, *, approver: UUID, now: datetime,
) -> MechanisticApproval:
    try:
        path = getenv("EVALS_MECHANISTIC_APPROVAL_KEYS_FILE")
        data = _read_evidence(Path(path), 256 * 1024) if path else None
        signing = _APPROVAL_KEYS.validate_json(data).get(draft.source.binding.tenant_id) if data is not None else None
        if signing is None:
            raise ValueError("No signing key for this tenant")
        private_key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(signing.private_key))
    except (SourceEligibilityError, ValueError) as exc:
        raise MechanisticLifecycleError(
            "approval_signing_unavailable", "The configured operator approval key is unavailable", status=503,
        ) from exc
    statement = ApprovalStatement(
        **_approval_identity(draft, review), approved_by=approver, approved_at=now, key_id=signing.key_id,
    )
    approval = MechanisticApproval(
        **statement.model_dump(), signature=private_key.sign(approval_message(statement)).hex(),
    )
    trust = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", statement.tenant_id)
    verify_mechanistic_approval(approval, trust)
    return approval


def _check_current_source_time(draft: MechanisticDraft, review: FindingReview | None, now: datetime) -> None:
    source = draft.source
    if review is None or review.id != source.binding.review_id:
        raise SourceEligibilityError("source_review_changed", "The latest finding review differs from the frozen agreement")
    if source.review_digest is not None and compute_request_hash(review.model_dump(mode="json")) != source.review_digest:
        raise SourceEligibilityError("source_review_changed", "The finding review content differs from the frozen agreement")
    if review.is_expired(now) or now >= source.review_expires_at:
        raise SourceEligibilityError("review_expired", "The source agreement expired")
    if (not review.is_current_agreement(now) or review.expires_at != source.review_expires_at
            or source.rerun_id not in review.comparison_run_ids):
        raise SourceEligibilityError("review_not_current", "The frozen agreement and linked rerun are required")
    if now >= source.evidence_expires_at:
        raise SourceEligibilityError("source_evidence_expired", "The source artifacts expired")
    if now >= draft.policy.evaluation_horizon:
        raise MechanisticLifecycleError("evaluation_horizon_expired", "The evaluation horizon expired")


def _recheck_source(draft: MechanisticDraft, review: FindingReview | None, now: datetime) -> VerifiedCapitalSource:
    _check_current_source_time(draft, review, now)
    verified = resolve_verified_source(draft.source.binding, now=now)
    if verified.manifest_digest != draft.source.manifest_digest:
        raise SourceEligibilityError("source_manifest_changed", "The available source differs from the signed draft source")
    if verified.source.review != review:
        raise SourceEligibilityError("source_lineage_mismatch", "The signed source no longer agrees with the stored review")
    return verified


def _check_contract_digest(draft: MechanisticDraft, expected_digest: str) -> None:
    if compute_request_hash(draft.model_dump(mode="json", exclude={"contract_digest"})) != draft.contract_digest:
        raise MechanisticLifecycleError("contract_integrity_error", "The frozen contract content does not match its digest")
    if expected_digest != draft.contract_digest:
        raise MechanisticLifecycleError("mechanistic_digest_mismatch", "The requested digest does not identify this version")


def _verify_frozen_approval(draft: MechanisticDraft, events: list[MechanisticEvent], now: datetime) -> None:
    if len(events) != 2 or [event.status for event in events] != ["review", "approved"]:
        raise MechanisticLifecycleError("approval_integrity_error", "The version lacks a recorded review and approval")
    submitted, approved = events
    proof = approved.approval
    if (proof is None or proof.approved_by != approved.actor_id or proof.approved_at != approved.recorded_at
            or not submitted.recorded_at <= proof.approved_at <= now
            or proof.approved_by in {draft.created_by, submitted.actor_id}
            or any(getattr(proof, field) != value for field, value in _approval_identity(draft, submitted).items())):
        raise MechanisticLifecycleError("approval_integrity_error", "The approval does not bind the frozen version and review")
    trust = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", draft.source.binding.tenant_id)
    verify_mechanistic_approval(proof, trust)


def require_active_mechanistic_source(
    draft: MechanisticDraft,
    events: list[MechanisticEvent],
    *,
    expected_digest: str,
    latest_review: FindingReview | None,
    clock: Callable[[], datetime],
) -> tuple[datetime, VerifiedCapitalSource]:
    """Return the check time and verified source for the active contract version."""
    _check_contract_digest(draft, expected_digest)
    current = events[-1].status if events else "draft"
    if current != "active":
        raise MechanisticLifecycleError(
            "mechanistic_contract_inactive", f"Subscriptions require an active contract version. This version is {current}",
        )

    now = clock()
    if len(events) != 3 or not events[-2].recorded_at <= events[-1].recorded_at <= now:
        raise MechanisticLifecycleError("activation_integrity_error", "The version lacks a current activation event")
    _verify_frozen_approval(draft, events[:-1], now)
    verified = _recheck_source(draft, latest_review, clock())
    now = clock()
    _check_current_source_time(draft, latest_review, now)
    return now, verified


def build_mechanistic_event(
    draft: MechanisticDraft,
    events: list[MechanisticEvent],
    *,
    action: Action,
    expected_digest: str,
    actor_id: UUID,
    latest_review: FindingReview | None,
    clock: Callable[[], datetime],
    check_execution: Callable[[VerifiedCapitalSource], None] = lambda _source: None,
) -> MechanisticEvent:
    _check_contract_digest(draft, expected_digest)
    required, next_status = _TRANSITIONS[action]
    current = events[-1].status if events else "draft"
    if current != required:
        raise MechanisticLifecycleError("mechanistic_state_conflict", f"This version must be {required} to {action}")

    approval = None
    now = clock()
    if action == "review":
        _recheck_source(draft, latest_review, now)
        now = clock()
        _check_current_source_time(draft, latest_review, now)
    elif action == "approve":
        submitted = events[-1]
        if actor_id in {draft.created_by, submitted.actor_id}:
            raise MechanisticLifecycleError("mechanistic_self_approval", "An independent contract approver is required")
        if submitted.recorded_at > now:
            raise MechanisticLifecycleError("approval_integrity_error", "The review submission is dated in the future")
        verified = _recheck_source(draft, latest_review, now)
        if (draft.source.plan_digest == GPT2_CAPITAL_PLAN_DIGEST
                and actor_id in {verified.source.author_id, verified.source.review.reviewer_id}):
            raise MechanisticLifecycleError("mechanistic_self_approval", "A separate capital contract approver is required")
        check_execution(verified)
        now = clock()
        approval = _sign_approval(draft, submitted, approver=actor_id, now=now)
        _check_current_source_time(draft, latest_review, clock())
    elif action == "activate":
        _verify_frozen_approval(draft, events, now)
        check_execution(_recheck_source(draft, latest_review, clock()))
        now = clock()
        _check_current_source_time(draft, latest_review, now)
    return MechanisticEvent(status=next_status, actor_id=actor_id, recorded_at=now, approval=approval)


def mechanistic_version(draft: MechanisticDraft, events: list[MechanisticEvent]) -> MechanisticVersion:
    return MechanisticVersion(
        **draft.model_dump(exclude={"status"}), status=events[-1].status if events else "draft", events=events,
    )

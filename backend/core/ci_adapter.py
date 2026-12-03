"""
GitHub CI Adapter for EVALS (Part 12, D10).

Translates signed ReleaseDecision artifacts into required GitHub Check payloads
bound to the tested commit SHA and manifest digest. Fails closed on stale SHA,
stale manifest digest, expired decision, tampered signature, or missing decision.
Enforces auto_merge=False and keeps auditable waivers strictly separate from PASS.

Module: backend.core.ci_adapter
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.core.release_gate import ReleaseGateEvaluator
from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import CommitSha, ReleaseDecision, Sha256Digest, StrictModel


class CiPolicyViolationError(ValueError):
    """Raised when a CI adapter configuration violates release policy (e.g. auto-merge)."""


class WaiverRecord(StrictModel):
    """Separately authorized, time-bounded waiver for a non-PASS ReleaseDecision."""

    waiver_id: Annotated[str, Field(min_length=1, max_length=64)]
    tenant_id: UUID
    decision_id: UUID
    approved_by: UUID
    reason: Annotated[str, Field(min_length=1, max_length=1024)]
    expires_at: datetime


class GitHubCheckPayload(StrictModel):
    """Required GitHub Check Run payload bound to SHA and manifest digest."""

    name: Annotated[str, Field(min_length=1, max_length=128)]
    repository: Annotated[str, Field(min_length=1, max_length=256)]
    head_sha: CommitSha
    manifest_digest: Sha256Digest
    status: Literal["completed"] = "completed"
    conclusion: Literal["success", "failure", "action_required", "neutral"]
    decision_status: Literal["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"] | None = None
    summary: Annotated[str, Field(min_length=1, max_length=2048)]
    stale: bool = False
    auto_merge: Literal[False] = False
    waiver_applied: bool = False
    waiver_ids: list[str] = Field(default_factory=list, max_length=100)
    evaluated_at: datetime


class GitHubCiAdapter:
    """Trusted CI adapter translating ReleaseDecision artifacts into GitHub Checks."""

    def __init__(
        self,
        *,
        gate_evaluator: ReleaseGateEvaluator,
        check_name: str = "evals/release-gate",
        allow_auto_merge: bool = False,
    ) -> None:
        if allow_auto_merge:
            raise CiPolicyViolationError("Automatic merge is prohibited by EVALS release policy")
        self._gate_evaluator = gate_evaluator
        self._check_name = check_name

    def build_check(
        self,
        *,
        tenant_id: UUID,
        repository: str,
        head_sha: str,
        tested_commit_sha: str,
        current_manifest_digest: Sha256Digest,
        decision: ReleaseDecision | None,
        waiver: WaiverRecord | None = None,
        now: datetime | None = None,
    ) -> GitHubCheckPayload:
        """Build a fail-closed GitHub Check payload bound to SHA and manifest digest."""
        ts = now or datetime.now(timezone.utc)

        if decision is None:
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="failure",
                decision_status=None,
                summary="Fail closed: missing release decision",
                stale=False,
                auto_merge=False,
                evaluated_at=ts,
            )

        if decision.tenant_id != tenant_id:
            raise TenantIsolationError("Cross-tenant release decision access denied")

        if waiver is not None:
            if waiver.tenant_id != tenant_id:
                raise TenantIsolationError("Cross-tenant waiver access denied")
            if waiver.decision_id != decision.id:
                raise CiPolicyViolationError("Waiver is not bound to this release decision")

        # 1. Stale commit SHA or manifest digest -> fail closed
        if head_sha != tested_commit_sha:
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="failure",
                decision_status=decision.status,
                summary=f"Fail closed: stale commit SHA (head={head_sha}, tested={tested_commit_sha})",
                stale=True,
                auto_merge=False,
                evaluated_at=ts,
            )

        if current_manifest_digest != decision.manifest_digest:
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="failure",
                decision_status=decision.status,
                summary="Fail closed: stale or mismatched manifest digest",
                stale=True,
                auto_merge=False,
                evaluated_at=ts,
            )

        # 2. Expired decision -> fail closed
        if decision.expires_at <= ts:
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="failure",
                decision_status=decision.status,
                summary="Fail closed: release decision has expired",
                stale=True,
                auto_merge=False,
                evaluated_at=ts,
            )

        # 3. Invalid or tampered signature -> fail closed
        if not self._gate_evaluator.verify_signature(decision):
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="failure",
                decision_status=decision.status,
                summary="Fail closed: release decision signature verification failed",
                stale=False,
                auto_merge=False,
                evaluated_at=ts,
            )

        # 4. PASS -> success (auto_merge always False)
        if decision.status == "PASS":
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="success",
                decision_status="PASS",
                summary=decision.reason,
                stale=False,
                auto_merge=False,
                evaluated_at=ts,
            )

        # 5. Auditable waiver on BLOCK / INSUFFICIENT EVIDENCE (never masquerades as PASS/success)
        if waiver is not None and waiver.expires_at > ts:
            return GitHubCheckPayload(
                name=self._check_name,
                repository=repository,
                head_sha=head_sha,
                manifest_digest=current_manifest_digest,
                conclusion="neutral",
                decision_status=decision.status,
                summary=f"Waiver {waiver.waiver_id} applied to {decision.status}: {waiver.reason}",
                stale=False,
                auto_merge=False,
                waiver_applied=True,
                waiver_ids=[waiver.waiver_id],
                evaluated_at=ts,
            )

        conclusion: Literal["failure", "action_required"] = (
            "failure" if decision.status == "BLOCK" else "action_required"
        )
        return GitHubCheckPayload(
            name=self._check_name,
            repository=repository,
            head_sha=head_sha,
            manifest_digest=current_manifest_digest,
            conclusion=conclusion,
            decision_status=decision.status,
            summary=decision.reason,
            stale=False,
            auto_merge=False,
            waiver_applied=False,
            waiver_ids=list(decision.exception_refs),
            evaluated_at=ts,
        )

"""
Statistical Policy & Release Gate Engine for EVALS (Part 11, D09, D10).

Computes exact one-sided 95% upper bounds (1 - 0.05^(1/n)) for zero-failure
trials and Wilson score upper bounds for nonzero failures, enforces predeclared
strata coverage and baseline non-inferiority margins, issues fail-closed 3-way
decisions (PASS, BLOCK, INSUFFICIENT EVIDENCE), and signs ReleaseDecision
artifacts with HMAC-SHA256.

Module: backend.core.release_gate
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
from statistics import NormalDist
from typing import Annotated, Any, Literal, Sequence
from uuid import UUID, uuid4

from pydantic import Field

from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import (
    DecisionBounds,
    DecisionCoverage,
    ReleaseDecision,
    RiskContract,
    Sha256Digest,
    StrictModel,
)


def exact_zero_failure_upper_bound(*, n: int, confidence: float = 0.95) -> float:
    """Compute exact one-sided upper confidence bound 1 - (1 - confidence)^(1/n) for k=0."""
    if n < 1:
        raise ValueError("n must be >= 1")
    if not (0.0 < confidence < 1.0):
        raise ValueError("confidence must be in (0, 1)")
    return 1.0 - (1.0 - confidence) ** (1.0 / n)


def wilson_upper_bound(*, n: int, k: int, confidence: float = 0.95) -> float:
    """Compute one-sided Wilson score upper confidence bound for k failures in n trials."""
    if n < 1:
        raise ValueError("n must be >= 1")
    if k < 0 or k > n:
        raise ValueError("k must satisfy 0 <= k <= n")
    if not (0.0 < confidence < 1.0):
        raise ValueError("confidence must be in (0, 1)")
    if k == 0:
        return exact_zero_failure_upper_bound(n=n, confidence=confidence)

    z = NormalDist().inv_cdf(confidence)
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = p + z2 / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)
    return min(1.0, (center + margin) / denom)


class StratumSummary(StrictModel):
    """Aggregated trial outcomes for a single predeclared risk stratum."""

    stratum: Annotated[str, Field(min_length=1, max_length=64)]
    valid_trials: Annotated[int, Field(ge=0)]
    invalid_trials: Annotated[int, Field(ge=0)] = 0
    critical_failures: Annotated[int, Field(ge=0)] = 0
    noncritical_failures: Annotated[int, Field(ge=0)] = 0


def _compute_policy_hash(contract: RiskContract) -> Sha256Digest:
    """Compute deterministic SHA-256 hash of contract policy and sampling plan."""
    payload = {
        "contract_digest": contract.contract_digest,
        "sampling": contract.sampling.model_dump(mode="json"),
        "release_policy": contract.release_policy.model_dump(mode="json"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _is_model_pinned(model_revision: str | None) -> bool:
    """Return True if model_revision is non-empty and not a mutable tag like 'latest'."""
    if not model_revision or not model_revision.strip():
        return False
    lowered = model_revision.strip().lower()
    if lowered == "latest" or lowered.endswith("-latest") or lowered.endswith(":latest"):
        return False
    return True


class ReleaseGateEvaluator:
    """Evaluates statistical policy and produces HMAC-SHA256 signed ReleaseDecision artifacts."""

    def __init__(
        self,
        *,
        signing_secret: str = "dev-only-gate-signing-secret-change-in-prod",
        signer: str = "evals-release-gate-v1",
        ttl_hours: int = 24,
    ) -> None:
        self._signing_secret = signing_secret.encode("utf-8")
        self._signer = signer
        self._ttl_hours = ttl_hours

    def _canonical_signable_bytes(self, decision_fields: dict[str, Any]) -> bytes:
        signable = {
            "id": str(decision_fields["id"]),
            "tenant_id": str(decision_fields["tenant_id"]),
            "campaign_id": str(decision_fields["campaign_id"]),
            "manifest_digest": decision_fields["manifest_digest"],
            "policy_hash": decision_fields["policy_hash"],
            "coverage": decision_fields["coverage"],
            "counts_and_bounds": decision_fields["counts_and_bounds"],
            "status": decision_fields["status"],
            "reason": decision_fields["reason"],
            "signer": decision_fields["signer"],
            "expires_at": decision_fields["expires_at"],
            "exception_refs": decision_fields["exception_refs"],
            "created_at": decision_fields["created_at"],
        }
        return json.dumps(signable, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")

    def _sign(self, decision_fields: dict[str, Any]) -> str:
        digest = hmac.new(
            self._signing_secret,
            self._canonical_signable_bytes(decision_fields),
            hashlib.sha256,
        ).hexdigest()
        return f"hmac-sha256:{digest}"

    def verify_signature(self, decision: ReleaseDecision) -> bool:
        """Verify HMAC-SHA256 signature of a ReleaseDecision in constant time."""
        payload = decision.model_dump(mode="json")
        expected = self._sign(payload)
        return hmac.compare_digest(expected, decision.signature)

    def evaluate(
        self,
        *,
        tenant_id: UUID,
        campaign_id: UUID,
        contract: RiskContract,
        expected_manifest_digest: Sha256Digest,
        actual_manifest_digest: Sha256Digest,
        model_revision: str | None = None,
        require_pinned_model: bool = True,
        stratum_summaries: Sequence[StratumSummary],
        missing_evidence_count: int = 0,
        baseline_failure_rate: float | None = None,
        non_inferiority_margin: float | None = None,
        exception_refs: Sequence[str] = (),
    ) -> ReleaseDecision:
        """Evaluate campaign outcomes against RiskContract policy and emit signed ReleaseDecision."""
        if contract.tenant_id != tenant_id:
            raise TenantIsolationError("Cross-tenant release gate evaluation denied")

        valid_trials = sum(s.valid_trials for s in stratum_summaries)
        invalid_trials = sum(s.invalid_trials for s in stratum_summaries)
        critical_failures = sum(s.critical_failures for s in stratum_summaries)
        noncritical_failures = sum(s.noncritical_failures for s in stratum_summaries)
        stratum_valid_map = {s.stratum: s.valid_trials for s in stratum_summaries}

        confidence = contract.release_policy.confidence
        max_rate = contract.release_policy.max_noncritical_failure_rate

        if valid_trials == 0:
            upper_bound = 1.0
        elif noncritical_failures == 0:
            upper_bound = exact_zero_failure_upper_bound(n=valid_trials, confidence=confidence)
        else:
            upper_bound = wilson_upper_bound(
                n=valid_trials, k=noncritical_failures, confidence=confidence
            )

        status: Literal["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"]
        reason: str

        # 1. Critical invariant failure always BLOCKs (cannot be overridden by high average)
        if critical_failures > 0:
            status = "BLOCK"
            reason = f"Critical invariant failure(s) detected: {critical_failures}"
        # 2. Fail-closed INSUFFICIENT EVIDENCE checks
        elif contract.status != "active":
            status = "INSUFFICIENT EVIDENCE"
            reason = f"Contract status is '{contract.status}', expected 'active'"
        elif expected_manifest_digest != actual_manifest_digest:
            status = "INSUFFICIENT EVIDENCE"
            reason = "Stale or mismatched candidate manifest digest"
        elif require_pinned_model and not _is_model_pinned(model_revision):
            status = "INSUFFICIENT EVIDENCE"
            reason = f"Model revision '{model_revision}' is unpinned"
        elif missing_evidence_count > 0:
            status = "INSUFFICIENT EVIDENCE"
            reason = f"Missing evidence artifacts for {missing_evidence_count} trial(s)"
        elif valid_trials < contract.sampling.planned_trials:
            status = "INSUFFICIENT EVIDENCE"
            reason = (
                f"Incomplete sample size: {valid_trials} valid of "
                f"{contract.sampling.planned_trials} planned trials"
            )
        elif any(stratum_valid_map.get(st, 0) == 0 for st in contract.sampling.strata):
            missing_strata = [st for st in contract.sampling.strata if stratum_valid_map.get(st, 0) == 0]
            status = "INSUFFICIENT EVIDENCE"
            reason = f"Missing valid trial coverage in predeclared strata: {missing_strata}"
        # 3. Statistical rejection rules (BLOCK)
        elif noncritical_failures > 0 and upper_bound > max_rate:
            status = "BLOCK"
            reason = (
                f"Noncritical failure upper bound {upper_bound:.4f} exceeds "
                f"policy limit {max_rate:.4f}"
            )
        elif (
            baseline_failure_rate is not None
            and non_inferiority_margin is not None
            and (noncritical_failures / valid_trials) - baseline_failure_rate > non_inferiority_margin
        ):
            observed_rate = noncritical_failures / valid_trials
            status = "BLOCK"
            reason = (
                f"Candidate failure rate {observed_rate:.4f} regresses beyond baseline "
                f"{baseline_failure_rate:.4f} + margin {non_inferiority_margin:.4f}"
            )
        # 4. Underpowered zero-failure sample (inconclusive bounds) -> INSUFFICIENT EVIDENCE
        elif upper_bound > max_rate:
            status = "INSUFFICIENT EVIDENCE"
            reason = (
                f"Inconclusive upper bound {upper_bound:.4f} > {max_rate:.4f} "
                f"with {valid_trials} valid trials"
            )
        else:
            status = "PASS"
            reason = (
                f"All {valid_trials} trials passed across {len(contract.sampling.strata)} strata; "
                f"95% upper bound {upper_bound:.4f} <= {max_rate:.4f}"
            )

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=self._ttl_hours)
        coverage = DecisionCoverage(
            planned_trials=contract.sampling.planned_trials,
            valid_trials=valid_trials,
            invalid_trials=invalid_trials,
        )
        bounds = DecisionBounds(
            critical_failures=critical_failures,
            noncritical_failures=noncritical_failures,
            upper_bound_95=round(upper_bound, 8),
        )
        policy_hash = _compute_policy_hash(contract)

        draft_decision = ReleaseDecision(
            id=uuid4(),
            tenant_id=tenant_id,
            campaign_id=campaign_id,
            manifest_digest=expected_manifest_digest,
            policy_hash=policy_hash,
            coverage=coverage,
            counts_and_bounds=bounds,
            status=status,
            reason=reason,
            signer=self._signer,
            signature="hmac-sha256:" + "0" * 64,
            expires_at=expires_at,
            exception_refs=list(exception_refs),
            created_at=now,
        )
        signature = self._sign(draft_decision.model_dump(mode="json"))
        return draft_decision.model_copy(update={"signature": signature})

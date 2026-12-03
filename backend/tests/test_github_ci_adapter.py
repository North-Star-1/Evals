"""
GitHub CI Adapter core tests for Part 12 (test-first, D10).

Tests required GitHub Check binding to tested commit SHA + manifest digest,
fail-closed behavior on stale SHA, stale manifest, expired decision, tampered
signature, or missing/unknown evidence, strict no-auto-merge enforcement,
auditable waiver/exception separation from PASS, and tenant isolation.

Module: backend.tests.test_github_ci_adapter
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.core.ci_adapter import (
    CiPolicyViolationError,
    GitHubCheckPayload,
    GitHubCiAdapter,
    WaiverRecord,
)
from backend.core.contracts import approve_contract, compile_contract, submit_contract_for_review
from backend.core.release_gate import ReleaseGateEvaluator, StratumSummary
from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import ReleaseDecision

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part12-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part12-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
PROJECT_ID = UUID("33333333-3333-4333-8333-333333333331")
CAMPAIGN_ID = UUID("55555555-5555-4555-8555-555555555551")
REVIEWER_ID = UUID(VALID_VECTORS["actors"]["reviewer"]["actor_id"])
COMMIT_SHA = VALID_VECTORS["commit_sha"]
MANIFEST_DIGEST = VALID_VECTORS["manifest_digest"]


def _make_decision(
    evaluator: ReleaseGateEvaluator,
    *,
    critical_failures: int = 0,
    valid_trials: int = 60,
    manifest_digest: str = MANIFEST_DIGEST,
) -> ReleaseDecision:
    """Produce a signed ReleaseDecision using Part 11 evaluator."""
    draft = compile_contract(
        spec=VALID_VECTORS["valid_contract_spec"],
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
    )
    contract = approve_contract(submit_contract_for_review(draft), reviewer_id=REVIEWER_ID)
    per = valid_trials // 3
    rem = valid_trials % 3
    summaries = [
        StratumSummary(
            stratum=st,
            valid_trials=per + (1 if idx < rem else 0),
            invalid_trials=0,
            critical_failures=critical_failures if idx == 0 else 0,
            noncritical_failures=0,
        )
        for idx, st in enumerate(["low_value", "high_value", "retry_timeout"])
    ]
    return evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=manifest_digest,
        actual_manifest_digest=manifest_digest,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=summaries,
    )


def test_pass_decision_produces_success_check_bound_to_sha_and_manifest() -> None:
    """Valid PASS decision bound to matching SHA + manifest produces success check with auto_merge=False."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-ci-secret")
    adapter = GitHubCiAdapter(gate_evaluator=evaluator)
    decision = _make_decision(evaluator, critical_failures=0, valid_trials=60)

    check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=decision,
    )

    assert isinstance(check, GitHubCheckPayload)
    assert check.name == "evals/release-gate"
    assert check.status == "completed"
    assert check.conclusion == "success"
    assert check.head_sha == COMMIT_SHA
    assert check.manifest_digest == MANIFEST_DIGEST
    assert check.auto_merge is False
    assert check.decision_status == "PASS"


def test_block_and_insufficient_evidence_never_succeed() -> None:
    """BLOCK and INSUFFICIENT EVIDENCE decisions produce non-success GitHub Check conclusions."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-ci-secret")
    adapter = GitHubCiAdapter(gate_evaluator=evaluator)

    block_decision = _make_decision(evaluator, critical_failures=1, valid_trials=60)
    assert block_decision.status == "BLOCK"
    block_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=block_decision,
    )
    assert block_check.conclusion == "failure"
    assert block_check.auto_merge is False

    insuff_decision = _make_decision(evaluator, critical_failures=0, valid_trials=30)
    assert insuff_decision.status == "INSUFFICIENT EVIDENCE"
    insuff_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=insuff_decision,
    )
    assert insuff_check.conclusion in ("failure", "action_required")
    assert insuff_check.conclusion != "success"
    assert insuff_check.auto_merge is False


def test_fail_closed_on_stale_sha_stale_manifest_expired_tampered_or_missing() -> None:
    """Stale SHA, stale manifest digest, expired decision, tampered signature, or missing decision fail closed."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-ci-secret")
    adapter = GitHubCiAdapter(gate_evaluator=evaluator)
    pass_decision = _make_decision(evaluator, critical_failures=0, valid_trials=60)

    # 1. Stale commit SHA (PR head moved past tested SHA)
    stale_sha_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=INVALID_VECTORS["stale_commit_sha"],
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=pass_decision,
    )
    assert stale_sha_check.conclusion == "failure"
    assert stale_sha_check.stale is True

    # 2. Stale manifest digest
    stale_manifest_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=INVALID_VECTORS["stale_manifest_digest"],
        decision=pass_decision,
    )
    assert stale_manifest_check.conclusion == "failure"
    assert stale_manifest_check.stale is True

    # 3. Expired decision
    expired_decision = pass_decision.model_copy(
        update={"expires_at": datetime.now(timezone.utc) - timedelta(hours=1)}
    )
    expired_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=expired_decision,
    )
    assert expired_check.conclusion == "failure"

    # 4. Tampered signature
    tampered_decision = pass_decision.model_copy(
        update={"signature": INVALID_VECTORS["tampered_signature"]}
    )
    tampered_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=tampered_decision,
    )
    assert tampered_check.conclusion == "failure"

    # 5. Missing / unknown decision
    missing_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=None,
    )
    assert missing_check.conclusion == "failure"


def test_no_auto_merge_allowed() -> None:
    """GitHubCiAdapter rejects any attempt to enable auto-merge."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-ci-secret")
    with pytest.raises((CiPolicyViolationError, ValidationError)):
        GitHubCiAdapter(gate_evaluator=evaluator, allow_auto_merge=True)


def test_waiver_is_auditable_and_separate_from_pass() -> None:
    """Authorized waiver on BLOCK decision records waiver_applied=True but never masquerades as PASS."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-ci-secret")
    adapter = GitHubCiAdapter(gate_evaluator=evaluator)
    block_decision = _make_decision(evaluator, critical_failures=1, valid_trials=60)

    waiver = WaiverRecord(
        waiver_id=VALID_VECTORS["waiver"]["waiver_id"],
        tenant_id=TENANT_A,
        decision_id=block_decision.id,
        approved_by=REVIEWER_ID,
        reason=VALID_VECTORS["waiver"]["reason"],
        expires_at=datetime.now(timezone.utc) + timedelta(hours=12),
    )

    check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=block_decision,
        waiver=waiver,
    )
    assert check.decision_status == "BLOCK"
    assert check.waiver_applied is True
    assert check.waiver_ids == [waiver.waiver_id]
    assert check.conclusion == "neutral"
    assert check.conclusion != "success"

    # Expired waiver is rejected -> fail closed as failure
    expired_waiver = waiver.model_copy(
        update={"expires_at": datetime.now(timezone.utc) - timedelta(minutes=5)}
    )
    expired_check = adapter.build_check(
        tenant_id=TENANT_A,
        repository=VALID_VECTORS["github_repo"],
        head_sha=COMMIT_SHA,
        tested_commit_sha=COMMIT_SHA,
        current_manifest_digest=MANIFEST_DIGEST,
        decision=block_decision,
        waiver=expired_waiver,
    )
    assert expired_check.waiver_applied is False
    assert expired_check.conclusion == "failure"


def test_cross_tenant_decision_or_waiver_rejected() -> None:
    """Cross-tenant ReleaseDecision or WaiverRecord raises TenantIsolationError."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-ci-secret")
    adapter = GitHubCiAdapter(gate_evaluator=evaluator)
    decision = _make_decision(evaluator, critical_failures=0, valid_trials=60)

    with pytest.raises(TenantIsolationError):
        adapter.build_check(
            tenant_id=TENANT_B,
            repository=VALID_VECTORS["github_repo"],
            head_sha=COMMIT_SHA,
            tested_commit_sha=COMMIT_SHA,
            current_manifest_digest=MANIFEST_DIGEST,
            decision=decision,
        )

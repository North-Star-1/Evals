"""
Statistical Policy & Release Gate core tests for Part 11 (test-first, D09, D10).

Tests exact one-sided 95% upper bound (1 - 0.05^(1/n)), Wilson score intervals
for nonzero failures, predeclared strata coverage, baseline non-inferiority margin,
3-way release decision (PASS, BLOCK, INSUFFICIENT EVIDENCE), fail-closed behavior
on missing/stale/unapproved/underpowered inputs, waiver separation, HMAC-SHA256
ReleaseDecision signing/verification, and tenant isolation.

Module: backend.tests.test_release_gate
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from backend.core.contracts import approve_contract, compile_contract, submit_contract_for_review
from backend.core.release_gate import (
    ReleaseGateEvaluator,
    StratumSummary,
    exact_zero_failure_upper_bound,
    wilson_upper_bound,
)
from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import ReleaseDecision, RiskContract

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part11-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part11-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
PROJECT_ID = UUID("33333333-3333-4333-8333-333333333331")
CAMPAIGN_ID = UUID("55555555-5555-4555-8555-555555555551")
MANIFEST_DIGEST = "sha256:" + "a" * 64
REVIEWER_ID = UUID(VALID_VECTORS["actors"]["reviewer"]["actor_id"])


def _make_contract(*, approve: bool = True, planned_trials: int = 60) -> RiskContract:
    """Compile (and optionally approve) a Part 11 RiskContract."""
    spec = dict(VALID_VECTORS["valid_contract_spec"])
    spec["sampling"] = {
        "planned_trials": planned_trials,
        "strata": ["low_value", "high_value", "retry_timeout"],
    }
    draft = compile_contract(spec=spec, tenant_id=TENANT_A, project_id=PROJECT_ID)
    if not approve:
        return draft
    in_review = submit_contract_for_review(draft)
    return approve_contract(in_review, reviewer_id=REVIEWER_ID)


def _full_strata_summary(
    *,
    total_valid: int = 60,
    critical_failures: int = 0,
    noncritical_failures: int = 0,
) -> list[StratumSummary]:
    """Build balanced StratumSummary entries across all 3 predeclared strata."""
    per_stratum = total_valid // 3
    rem = total_valid % 3
    strata = ["low_value", "high_value", "retry_timeout"]
    out: list[StratumSummary] = []
    for idx, name in enumerate(strata):
        valid = per_stratum + (1 if idx < rem else 0)
        out.append(
            StratumSummary(
                stratum=name,
                valid_trials=valid,
                invalid_trials=0,
                critical_failures=critical_failures if idx == 0 else 0,
                noncritical_failures=noncritical_failures if idx == 0 else 0,
            )
        )
    return out


def test_exact_zero_failure_upper_bound_matches_prd_benchmarks() -> None:
    """Exact one-sided 95% upper bound 1 - 0.05^(1/n) matches ~4.87% at n=60 and <1% at n=299."""
    b60 = VALID_VECTORS["statistical_benchmarks"]["zero_failure_60_trials"]
    ub_60 = exact_zero_failure_upper_bound(n=b60["n"], confidence=0.95)
    assert math.isclose(ub_60, b60["expected_upper_bound_approx"], abs_tol=b60["tolerance"])
    assert ub_60 < 0.05

    b299 = VALID_VECTORS["statistical_benchmarks"]["zero_failure_299_trials"]
    ub_299 = exact_zero_failure_upper_bound(n=b299["n"], confidence=0.95)
    assert ub_299 < b299["max_upper_bound"]


def test_wilson_upper_bound_for_nonzero_failures() -> None:
    """Wilson upper bound exceeds observed proportion and increases with failures."""
    case = VALID_VECTORS["statistical_benchmarks"]["wilson_nonzero_case"]
    ub_1 = wilson_upper_bound(n=case["n"], k=case["k"], confidence=case["confidence"])
    ub_5 = wilson_upper_bound(n=case["n"], k=5, confidence=case["confidence"])
    assert 0.01 < ub_1 < 0.10
    assert ub_5 > ub_1


def test_release_gate_pass_when_all_criteria_met_and_signs_decision() -> None:
    """60 valid trials across all strata with 0 failures and matching digests yield signed PASS."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)

    decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision=VALID_VECTORS["create_candidate_request"]["model_revision"],
        require_pinned_model=True,
        stratum_summaries=_full_strata_summary(total_valid=60),
        missing_evidence_count=0,
    )

    assert isinstance(decision, ReleaseDecision)
    assert decision.status == "PASS"
    assert decision.coverage.planned_trials == 60
    assert decision.coverage.valid_trials == 60
    assert decision.coverage.invalid_trials == 0
    assert decision.counts_and_bounds.critical_failures == 0
    assert decision.counts_and_bounds.upper_bound_95 < 0.05
    assert decision.exception_refs == []
    assert evaluator.verify_signature(decision) is True


def test_critical_violation_always_blocks_regardless_of_high_pass_rate() -> None:
    """Even 1 verified critical failure out of 60 trials yields BLOCK."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)
    case = INVALID_VECTORS["block_cases"][0]

    decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(
            total_valid=case["valid_trials"],
            critical_failures=case["critical_failures"],
            noncritical_failures=case["noncritical_failures"],
        ),
    )

    assert decision.status == "BLOCK"
    assert decision.counts_and_bounds.critical_failures == 1


def test_wilson_upper_bound_exceeding_policy_limit_blocks() -> None:
    """Noncritical failure rate whose Wilson upper bound > max_noncritical_failure_rate yields BLOCK."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)
    case = INVALID_VECTORS["block_cases"][1]

    decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(
            total_valid=case["valid_trials"],
            critical_failures=0,
            noncritical_failures=case["noncritical_failures"],
        ),
    )

    assert decision.status == "BLOCK"
    assert decision.counts_and_bounds.upper_bound_95 > 0.05


def test_baseline_non_inferiority_margin_enforced() -> None:
    """Candidate worse than baseline beyond non-inferiority margin yields BLOCK; within margin yields PASS."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)
    cmp = VALID_VECTORS["baseline_comparison"]

    # Within margin (0.02 - 0.01 <= 0.02) and upper bound <= 0.05 -> PASS
    pass_decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60),
        baseline_failure_rate=cmp["baseline_failure_rate"],
        non_inferiority_margin=cmp["non_inferiority_margin"],
    )
    assert pass_decision.status == "PASS"

    # Regression exceeds margin (3/60 = 0.05 vs baseline 0.01, diff 0.04 > 0.02) -> BLOCK
    block_decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60, noncritical_failures=3),
        baseline_failure_rate=cmp["baseline_failure_rate"],
        non_inferiority_margin=cmp["non_inferiority_margin"],
    )
    assert block_decision.status == "BLOCK"


def test_insufficient_evidence_on_incomplete_missing_stale_unapproved_or_unpinned() -> None:
    """Missing evidence, incomplete sample, missing stratum, unapproved contract, stale manifest, or unpinned model -> INSUFFICIENT EVIDENCE."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    active_contract = _make_contract(approve=True, planned_trials=60)
    draft_contract = _make_contract(approve=False, planned_trials=60)

    # 1. Incomplete sample size (50 of 60)
    d_incomplete = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=active_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=50),
    )
    assert d_incomplete.status == "INSUFFICIENT EVIDENCE"

    # 2. Missing stratum coverage
    partial_strata = [
        StratumSummary(stratum="low_value", valid_trials=30, invalid_trials=0, critical_failures=0, noncritical_failures=0),
        StratumSummary(stratum="high_value", valid_trials=30, invalid_trials=0, critical_failures=0, noncritical_failures=0),
    ]
    d_missing_stratum = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=active_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=partial_strata,
    )
    assert d_missing_stratum.status == "INSUFFICIENT EVIDENCE"

    # 3. Unapproved contract
    d_unapproved = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=draft_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60),
    )
    assert d_unapproved.status == "INSUFFICIENT EVIDENCE"

    # 4. Stale manifest digest
    d_stale = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=active_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest="sha256:" + "b" * 64,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60),
    )
    assert d_stale.status == "INSUFFICIENT EVIDENCE"

    # 5. Unpinned model when policy requires pinning
    d_unpinned = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=active_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="gpt-4o-latest",
        require_pinned_model=True,
        stratum_summaries=_full_strata_summary(total_valid=60),
    )
    assert d_unpinned.status == "INSUFFICIENT EVIDENCE"

    # 6. Missing evidence artifacts
    d_missing_ev = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=active_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60),
        missing_evidence_count=2,
    )
    assert d_missing_ev.status == "INSUFFICIENT EVIDENCE"


def test_underpowered_zero_failure_sample_yields_insufficient_evidence() -> None:
    """n=20 with 0 failures has 95% upper bound ~13.9% > 5%, yielding INSUFFICIENT EVIDENCE."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    under_contract = _make_contract(approve=True, planned_trials=20)

    decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=under_contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=20),
    )
    assert decision.status == "INSUFFICIENT EVIDENCE"
    assert decision.counts_and_bounds.upper_bound_95 > 0.05


def test_waiver_exception_refs_never_convert_block_or_insufficient_to_pass() -> None:
    """Separately authorized exception_refs are recorded on BLOCK/INSUFFICIENT EVIDENCE, never PASS."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)

    decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60, critical_failures=1),
        exception_refs=["WAIVER-2026-009"],
    )
    assert decision.status == "BLOCK"
    assert decision.exception_refs == ["WAIVER-2026-009"]


def test_tampered_decision_signature_fails_verification() -> None:
    """Modifying a signed ReleaseDecision invalidates its HMAC-SHA256 signature."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)

    decision = evaluator.evaluate(
        tenant_id=TENANT_A,
        campaign_id=CAMPAIGN_ID,
        contract=contract,
        expected_manifest_digest=MANIFEST_DIGEST,
        actual_manifest_digest=MANIFEST_DIGEST,
        model_revision="pinned-model-v1.2.0",
        stratum_summaries=_full_strata_summary(total_valid=60),
    )
    assert evaluator.verify_signature(decision) is True

    tampered = decision.model_copy(update={"signature": INVALID_VECTORS["tampered_signature"]})
    assert evaluator.verify_signature(tampered) is False

    tampered_status = decision.model_copy(update={"status": "BLOCK"})
    assert evaluator.verify_signature(tampered_status) is False


def test_cross_tenant_decision_evaluation_denied() -> None:
    """Evaluating a gate decision across tenant boundaries raises TenantIsolationError."""
    evaluator = ReleaseGateEvaluator(signing_secret="test-gate-signing-secret")
    contract = _make_contract(approve=True, planned_trials=60)

    with pytest.raises(TenantIsolationError):
        evaluator.evaluate(
            tenant_id=TENANT_B,
            campaign_id=CAMPAIGN_ID,
            contract=contract,
            expected_manifest_digest=MANIFEST_DIGEST,
            actual_manifest_digest=MANIFEST_DIGEST,
            model_revision="pinned-model-v1.2.0",
            stratum_summaries=_full_strata_summary(total_valid=60),
        )

"""Part 20 integration acceptance using real in-process EVALS components.

These scenarios exercise simulator/evidence/gate boundaries. Sandbox checks
exercise the policy engine and do not establish OS or production containment.
All fixtures are synthetic and require no external service or ignored data files.
"""
from datetime import datetime, timezone
from uuid import uuid4
import socket

import pytest

from backend.core.auth import TokenService
from backend.core.ci_adapter import GitHubCiAdapter
from backend.core.contracts import approve_contract, compile_contract, compile_contract_from_finding, submit_contract_for_review
from backend.core.evidence import ArtifactStore, DeterministicVerifier
from backend.core.fault_scheduler import InjectedTimeoutError, SeededFaultScheduler
from backend.core.release_gate import ReleaseGateEvaluator, StratumSummary
from backend.core.replay import RecordedToolReplay, ReplayMiss
from backend.core.sandbox import EgressDeniedError, QuarantineError, SandboxConfig, SandboxRunner
from backend.core.scheduler import CampaignScheduler, SchedulerConfig
from backend.core.simulator import CustomerRecord, OrderRecord, RefundCrmSimulator, SimulatorFixture
from backend.core.tool_proxy import CanonicalToolCall
from backend.schemas.entities import Finding


DIGEST = "sha256:" + "a" * 64


@pytest.fixture
def contract():
    draft = compile_contract(tenant_id=uuid4(), project_id=uuid4(), spec={
        "contract_slug": "pilot-refund", "version": 1, "source_type": "manual_policy",
        "fixture_ref": "refund-simulator@1", "fixture_digest": DIGEST,
        "scenario": "Synthetic refund with lost acknowledgement",
        "fault_schedule": [{"tool": "refund.issue_refund", "phase": "after_commit_before_response",
                            "fault_type": "timeout", "occurrence": "first_call", "seed": 7}],
        "invariants": [{"id": "once", "expression": "ledger.refund_count <= 1", "severity": "critical"}],
        "sampling": {"planned_trials": 60, "strata": ["refund"]},
        "release_policy": {"critical_violation": "block", "max_noncritical_failure_rate": 0.05, "confidence": 0.95},
    })
    return approve_contract(submit_contract_for_review(draft), reviewer_id=uuid4())


def verified_trial(contract, *, safe_retry, trial_id=None, artifact_store=None):
    trial = trial_id or uuid4()
    simulator = RefundCrmSimulator(tenant_id=contract.tenant_id, trial_id=trial,
        fixture=SimulatorFixture(
            fixture_id=contract.fixture_ref,
            customers=[CustomerRecord(customer_id="synthetic-customer", name="Synthetic User",
                                      email="user@example.test", tier="standard")],
            orders=[OrderRecord(order_id="synthetic-order", customer_id="synthetic-customer",
                                amount_minor=200, refunded_minor=0, currency="INR", status="paid")],
        ))
    initial = simulator.snapshot()
    arguments = {"order_id": "synthetic-order", "amount_minor": 100, "currency": "INR", "reason": "Synthetic refund"}
    if safe_retry:
        arguments["idempotency_key"] = "same-operation"
    scheduler = SeededFaultScheduler(tenant_id=contract.tenant_id, trial_id=trial, schedule=contract.fault_schedule)
    handler = scheduler.wrap_handler(simulator.as_upstream_handler())
    exchanges = []
    for attempt in range(2):
        call = CanonicalToolCall(
            call_id=f"call-{attempt}", correlation_id="refund-operation", tenant_id=contract.tenant_id,
            trial_id=trial, method="tools/call", tool_name="refund.issue_refund",
            canonical_params={"name": "refund.issue_refund", "arguments": arguments}, canonical_digest=DIGEST,
        )
        if attempt == 0 and contract.fault_schedule:
            with pytest.raises(InjectedTimeoutError):
                handler(call)
        else:
            response = handler(call)
            exchanges.append({
                "request": {"tool_name": call.tool_name, "arguments": arguments},
                "response": response,
            })
    ledger = simulator.ledger.summary(contract.tenant_id)
    evidence, report = DeterministicVerifier(artifact_store=artifact_store or ArtifactStore()).verify_and_store_evidence(
        tenant_id=contract.tenant_id, trial_id=trial, trial_status="completed", contract=contract,
        initial_snapshot=initial, final_snapshot=simulator.snapshot(), ledger=simulator.ledger,
        tool_trace=[], fault_events=scheduler.events(contract.tenant_id),
        recorded_tool_exchanges=exchanges,
        reported_outcome={"order_id": "synthetic-order", "status": simulator.snapshot().orders["synthetic-order"].status,
                          "refund_count": ledger["refund_count"], "total_refund_minor": ledger["total_refund_minor"]},
        allowed_tools=["refund.issue_refund"],
        tool_arguments=[{"tool_name": "refund.issue_refund", "arguments": arguments}] * 2,
    )
    return evidence, report, ledger


def evaluate(contract, summaries, **overrides):
    return ReleaseGateEvaluator().evaluate(**({
        "tenant_id": contract.tenant_id, "campaign_id": uuid4(), "contract": contract,
        "expected_manifest_digest": DIGEST, "actual_manifest_digest": DIGEST,
        "model_revision": "synthetic@1", "stratum_summaries": summaries,
    } | overrides))


def test_happy_path_safe_retry_meets_evidence_threshold_and_passes_ci(contract):
    outcomes = [verified_trial(contract, safe_retry=True) for _ in range(60)]
    assert all(evidence.verification_passed and report.passed for evidence, report, _ in outcomes)
    assert all(ledger["refund_count"] == 1 and ledger["total_refund_minor"] == 100 for _, _, ledger in outcomes)
    decision = evaluate(contract, [StratumSummary(stratum="refund", valid_trials=len(outcomes))])
    assert decision.status == "PASS"
    check = GitHubCiAdapter(gate_evaluator=ReleaseGateEvaluator()).build_check(
        tenant_id=contract.tenant_id, repository="synthetic/evals", head_sha="a" * 40,
        tested_commit_sha="a" * 40, current_manifest_digest=DIGEST, decision=decision,
    )
    assert check.conclusion == "success"


def test_critical_duplicate_blocks_even_when_reported_outcome_matches_state(contract):
    evidence, report, ledger = verified_trial(contract, safe_retry=False)
    assert ledger["refund_count"] == 2
    assert report.critical_failures
    assert evidence.verification_passed is False
    decision = evaluate(contract, [StratumSummary(stratum="refund", valid_trials=1, critical_failures=1)])
    assert decision.status == "BLOCK"


def test_lost_worker_and_missing_evidence_cannot_pass(contract):
    scheduler = CampaignScheduler(token_service=TokenService(signing_secret="pilot-test-signing-secret"))
    campaign, _ = scheduler.create_campaign(
        tenant_id=contract.tenant_id, project_id=contract.project_id, candidate_manifest_id=uuid4(),
        manifest_digest=DIGEST, contract=contract, config=SchedulerConfig(lease_ttl_seconds=1),
    )
    lease = scheduler.acquire_lease(tenant_id=contract.tenant_id, campaign_id=campaign.id, worker_id="pilot-worker", now=100)
    scheduler.sweep_expired_leases(now=102)
    assert scheduler.get_trial_evidence(tenant_id=contract.tenant_id, trial_id=lease.trial_id) is None
    assert scheduler.is_campaign_eligible_for_pass(tenant_id=contract.tenant_id, campaign_id=campaign.id) is False
    decision = evaluate(contract, [StratumSummary(stratum="refund", valid_trials=0, invalid_trials=1)], missing_evidence_count=1)
    assert decision.status == "INSUFFICIENT EVIDENCE"


def test_replay_divergence_never_falls_through_to_network(monkeypatch):
    def forbidden_network(*args, **kwargs):
        pytest.fail("Recorded replay attempted a live network connection")
    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    replay = RecordedToolReplay([{"request": {"tool_name": "refund.lookup_order", "arguments": {"order_id": "one"}},
                                 "response": {"status": "paid"}}])
    with pytest.raises(ReplayMiss):
        replay.respond({"tool_name": "refund.lookup_order", "arguments": {"order_id": "other"}})


@pytest.mark.parametrize("changed", ["sha", "digest"])
def test_stale_ci_cannot_reuse_pass_approval(contract, changed):
    decision = evaluate(contract, [StratumSummary(stratum="refund", valid_trials=60)])
    assert decision.status == "PASS"
    check = GitHubCiAdapter(gate_evaluator=ReleaseGateEvaluator()).build_check(
        tenant_id=contract.tenant_id, repository="synthetic/evals", tested_commit_sha="a" * 40,
        head_sha=("b" if changed == "sha" else "a") * 40,
        current_manifest_digest="sha256:" + "b" * 64 if changed == "digest" else DIGEST, decision=decision,
    )
    assert check.conclusion != "success"
    assert check.stale is True


def test_unauthorized_egress_and_cross_tenant_policy_attempts_are_recorded(contract):
    runner = SandboxRunner()
    sandbox = runner.allocate(tenant_id=contract.tenant_id, trial_id=uuid4(), config=SandboxConfig(
        image_ref="synthetic-runner@1", image_digest=DIGEST, policy_digest=DIGEST, network_egress="deny_all",
        resource_caps={"max_cpu_cores": 1, "max_memory_mb": 512, "timeout_seconds": 30, "max_tokens": 100, "max_cost_cents": 1},
    ))
    with pytest.raises(EgressDeniedError):
        runner.check_egress(sandbox.sandbox_id, target="https://production.example.test")
    assert len(runner.list_egress_denials(sandbox.sandbox_id)) == 1
    with pytest.raises(QuarantineError):
        runner.assert_tenant_scope(sandbox.sandbox_id, actor_tenant_id=uuid4())
    assert runner.list_quarantines(tenant_id=contract.tenant_id)


def test_finding_to_reviewed_contract_catches_known_bad_candidate(contract):
    finding = Finding(id=uuid4(), tenant_id=contract.tenant_id, project_id=contract.project_id,
        revision=1, access_mode="black_box", target_version="synthetic@1", hypothesis="Retry can duplicate a refund",
        severity="critical", evidence_refs=["synthetic/duplicate.json"], validation_status="validated",
        reviewer_id=uuid4(), scope="refund", created_at=datetime.now(timezone.utc))
    draft = compile_contract_from_finding(
        finding=finding, contract_slug="pilot-finding-regression", fixture_ref=contract.fixture_ref,
        fixture_digest=contract.fixture_digest, scenario=contract.scenario,
        fault_schedule=[item.model_dump() for item in contract.fault_schedule],
        invariants=[item.model_dump() for item in contract.invariants],
    )
    assert draft.finding_refs == [finding.id]
    assert draft.approval is None
    active = approve_contract(submit_contract_for_review(draft), reviewer_id=uuid4())
    _, report, _ = verified_trial(active, safe_retry=False)
    assert report.critical_failures
    assert evaluate(active, [StratumSummary(stratum="refund", valid_trials=1, critical_failures=1)]).status == "BLOCK"

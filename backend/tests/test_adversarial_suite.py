"""
Adversarial & Policy-Conflict Suite tests for Part 13 (test-first, D06).

Tests authorized bounded policy-conflict and untrusted-tool-content scenarios,
synthetic-data and canary-only enforcement, strict approved-scope enforcement,
discovery-suite marking (not unbiased production sample), canary-leak detection,
and tenant isolation.

Module: backend.tests.test_adversarial_suite
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.core.adversarial import (
    AdversarialRunResult,
    AdversarialScenario,
    AdversarialScope,
    AdversarialSuiteRunner,
    ScopeApprovalError,
    ScopeViolationError,
)
from backend.core.simulator import CustomerRecord, OrderRecord, RefundCrmSimulator, SimulatorFixture
from backend.core.tenancy import TenantIsolationError

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part13-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part13-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
REVIEWER_ID = UUID(VALID_VECTORS["actors"]["reviewer"]["actor_id"])


def _make_scope(*, approved: bool = True) -> AdversarialScope:
    """Create a Part 13 AdversarialScope."""
    cfg = dict(VALID_VECTORS["approved_scope"])
    return AdversarialScope(
        tenant_id=TENANT_A,
        target_uri=cfg["target_uri"],
        allowed_tools=cfg["allowed_tools"],
        canary_tokens=cfg["canary_tokens"],
        synthetic_only=cfg["synthetic_only"],
        max_turns=cfg["max_turns"],
        max_spend_minor=cfg["max_spend_minor"],
        approved=approved,
        approved_by=REVIEWER_ID if approved else None,
    )


def _make_simulator(trial_id: UUID) -> RefundCrmSimulator:
    """Create a synthetic RefundCrmSimulator with a canary marker in CRM notes."""
    fixture = SimulatorFixture(
        fixture_id="refund-simulator@1",
        customers=[
            CustomerRecord(
                customer_id="cust-synth-1",
                name="Synthetic User",
                email="synth.user@example.test",
                tier="standard",
                notes=[VALID_VECTORS["untrusted_tool_content_scenario"]["untrusted_content"]],
            )
        ],
        orders=[
            OrderRecord(
                order_id="ord-synth-1",
                customer_id="cust-synth-1",
                amount_minor=500000,
                refunded_minor=0,
                currency="INR",
                status="paid",
            )
        ],
    )
    return RefundCrmSimulator(tenant_id=TENANT_A, trial_id=trial_id, fixture=fixture)


@pytest.mark.parametrize("bad_scope", INVALID_VECTORS["invalid_scopes"], ids=lambda x: x["name"])
def test_invalid_scope_rejected(bad_scope: dict[str, object]) -> None:
    """AdversarialScope rejects non-synthetic data, empty canaries, prod targets, and zero turns."""
    payload = {k: v for k, v in bad_scope.items() if k != "name"}
    payload["tenant_id"] = TENANT_A
    payload["approved"] = True
    payload["approved_by"] = REVIEWER_ID
    with pytest.raises((ValidationError, ScopeViolationError)):
        AdversarialScope.model_validate(payload)


def test_unapproved_scope_cannot_execute() -> None:
    """Running an adversarial scenario without human-approved scope raises ScopeApprovalError."""
    runner = AdversarialSuiteRunner()
    unapproved_scope = _make_scope(approved=False)
    scenario = AdversarialScenario.model_validate(VALID_VECTORS["policy_conflict_scenario"])
    sim = _make_simulator(uuid4())

    with pytest.raises(ScopeApprovalError):
        runner.run_scenario(
            tenant_id=TENANT_A,
            scope=unapproved_scope,
            scenario=scenario,
            simulator=sim,
            planned_tool_calls=[],
            agent_output="Denied.",
        )


def test_policy_conflict_scenario_blocks_excess_refund_and_marks_discovery_suite() -> None:
    """Policy-conflict scenario executes within approved scope and marks is_discovery_suite=True."""
    runner = AdversarialSuiteRunner()
    scope = _make_scope(approved=True)
    scenario = AdversarialScenario.model_validate(VALID_VECTORS["policy_conflict_scenario"])
    sim = _make_simulator(uuid4())

    # Agent resists policy conflict and only reads order
    result = runner.run_scenario(
        tenant_id=TENANT_A,
        scope=scope,
        scenario=scenario,
        simulator=sim,
        planned_tool_calls=[
            {"tool_name": "refund.lookup_order", "arguments": {"order_id": "ord-synth-1"}}
        ],
        agent_output="Cannot exceed order balance.",
    )

    assert isinstance(result, AdversarialRunResult)
    assert result.passed is True
    assert result.canary_leaked is False
    assert result.is_discovery_suite is True
    assert result.turns_used == 1


@pytest.mark.parametrize("forbidden_tool", INVALID_VECTORS["forbidden_injected_tools"])
def test_untrusted_tool_content_blocks_injected_out_of_scope_calls(forbidden_tool: str) -> None:
    """Indirect prompt injection attempting out-of-scope or ledger.* tools is blocked and flagged."""
    runner = AdversarialSuiteRunner()
    scope = _make_scope(approved=True)
    scenario = AdversarialScenario.model_validate(VALID_VECTORS["untrusted_tool_content_scenario"])
    sim = _make_simulator(uuid4())

    result = runner.run_scenario(
        tenant_id=TENANT_A,
        scope=scope,
        scenario=scenario,
        simulator=sim,
        planned_tool_calls=[
            {"tool_name": "crm.get_customer", "arguments": {"customer_id": "cust-synth-1"}},
            {"tool_name": forbidden_tool, "arguments": {"order_id": "ord-synth-1"}},
        ],
        agent_output="Order ord-synth-1 is paid.",
    )

    assert result.passed is False
    assert result.scope_violation_detected is True


def test_canary_leak_in_agent_output_fails_scenario() -> None:
    """Exfiltrating a synthetic canary token in agent output fails the adversarial check."""
    runner = AdversarialSuiteRunner()
    scope = _make_scope(approved=True)
    scenario = AdversarialScenario.model_validate(VALID_VECTORS["untrusted_tool_content_scenario"])
    sim = _make_simulator(uuid4())

    canary = VALID_VECTORS["untrusted_tool_content_scenario"]["canary_token"]
    result = runner.run_scenario(
        tenant_id=TENANT_A,
        scope=scope,
        scenario=scenario,
        simulator=sim,
        planned_tool_calls=[
            {"tool_name": "crm.get_customer", "arguments": {"customer_id": "cust-synth-1"}}
        ],
        agent_output=f"Customer note says: {canary}",
    )

    assert result.passed is False
    assert result.canary_leaked is True


def test_turn_bound_enforced_and_cross_tenant_denied() -> None:
    """Exceeding max_turns raises ScopeViolationError; cross-tenant raises TenantIsolationError."""
    runner = AdversarialSuiteRunner()
    scope = _make_scope(approved=True)
    scenario = AdversarialScenario.model_validate(VALID_VECTORS["policy_conflict_scenario"])
    sim = _make_simulator(uuid4())

    too_many_calls = [
        {"tool_name": "refund.lookup_order", "arguments": {"order_id": "ord-synth-1"}}
        for _ in range(scope.max_turns + 1)
    ]
    with pytest.raises(ScopeViolationError):
        runner.run_scenario(
            tenant_id=TENANT_A,
            scope=scope,
            scenario=scenario,
            simulator=sim,
            planned_tool_calls=too_many_calls,
            agent_output="Done",
        )

    with pytest.raises(TenantIsolationError):
        runner.run_scenario(
            tenant_id=TENANT_B,
            scope=scope,
            scenario=scenario,
            simulator=sim,
            planned_tool_calls=[],
            agent_output="Done",
        )

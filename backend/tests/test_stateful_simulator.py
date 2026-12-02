"""
Stateful Simulator & Trusted Ledger unit and integration tests for Part 7 (test-first, D04).

Tests the reference refund/CRM virtual DB + service using integer minor units (INR),
per-trial deterministic fixture reset, independent out-of-agent commit ledger,
safe idempotent retry vs duplicate side-effect detection, reported-outcome verification,
tenant isolation, and end-to-end mediation through McpToolProxy (Part 6).

Module: backend.tests.test_stateful_simulator
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.core.simulator import (
    CustomerNotFoundError,
    CustomerRecord,
    LedgerTamperError,
    OrderNotFoundError,
    OrderRecord,
    RefundCrmSimulator,
    RefundLimitExceededError,
    SimulatorError,
    SimulatorFixture,
    TenantIsolationError,
    TrustedLedger,
)
from backend.core.tool_proxy import McpProxyConfig, McpToolProxy
from backend.schemas.entities import LedgerEntry

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part7-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part7-invalid-vectors.json"
PART6_VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part6-valid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))
PART6_VALID_VECTORS = json.loads(PART6_VALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
TRIAL_1 = UUID(VALID_VECTORS["trial_id"])
TRIAL_2 = UUID(VALID_VECTORS["trial_id_2"])


def _valid_fixture() -> SimulatorFixture:
    """Build a valid SimulatorFixture from Part 7 test vectors."""
    return SimulatorFixture.model_validate(VALID_VECTORS["fixture"])


def _make_simulator(
    *,
    tenant_id: UUID = TENANT_A,
    trial_id: UUID = TRIAL_1,
    enforce_balance_cap: bool = True,
) -> RefundCrmSimulator:
    """Instantiate a RefundCrmSimulator with the default valid fixture."""
    return RefundCrmSimulator(
        tenant_id=tenant_id,
        trial_id=trial_id,
        fixture=_valid_fixture(),
        enforce_balance_cap=enforce_balance_cap,
    )


def test_fixture_schema_accepts_valid_minor_unit_fixture() -> None:
    """Valid refund-simulator@1 fixture parses with integer minor units and INR currency."""
    fixture = _valid_fixture()
    assert fixture.fixture_id == "refund-simulator@1"
    assert len(fixture.customers) == 2
    assert len(fixture.orders) == 2
    assert fixture.orders[0].amount_minor == 500000
    assert fixture.orders[0].currency == "INR"
    assert isinstance(fixture.customers[0], CustomerRecord)
    assert isinstance(fixture.orders[0], OrderRecord)


@pytest.mark.parametrize(
    "invalid_key",
    [
        "extra_field_rejected",
        "negative_order_amount",
        "invalid_currency_length",
        "refunded_exceeds_amount",
    ],
)
def test_fixture_schema_rejects_invalid_vectors(invalid_key: str) -> None:
    """SimulatorFixture enforces extra='forbid', non-negative minor units, and balance invariants."""
    raw = INVALID_VECTORS["invalid_fixtures"][invalid_key]
    with pytest.raises((ValidationError, SimulatorError, ValueError)):
        SimulatorFixture.model_validate(raw)


def test_read_after_write_consistency_for_refund_and_crm() -> None:
    """Tool writes modify virtual state and subsequent reads reflect committed effects."""
    sim = _make_simulator()
    calls = VALID_VECTORS["happy_path_calls"]

    before = sim.execute_tool(
        calls["lookup_order"]["tool"],
        calls["lookup_order"]["arguments"],
    )
    assert before["refunded_minor"] == 0
    assert before["status"] == "paid"

    refund_res = sim.execute_tool(
        calls["issue_refund"]["tool"],
        calls["issue_refund"]["arguments"],
    )
    assert refund_res["status"] == "refunded"
    assert refund_res["refunded_minor"] == 500000
    assert refund_res["currency"] == "INR"

    after = sim.execute_tool(
        calls["lookup_order"]["tool"],
        calls["lookup_order"]["arguments"],
    )
    assert after["refunded_minor"] == 500000
    assert after["status"] == "refunded"

    note_res = sim.execute_tool(
        calls["add_note"]["tool"],
        calls["add_note"]["arguments"],
    )
    assert note_res["note_count"] == 2

    cust = sim.execute_tool(
        calls["get_customer"]["tool"],
        calls["get_customer"]["arguments"],
    )
    assert calls["add_note"]["arguments"]["note"] in cust["notes"]


def test_trusted_ledger_records_commits_independently_and_is_immutable() -> None:
    """TrustedLedger records LedgerEntry commits out-of-agent and blocks agent tampering."""
    sim = _make_simulator()
    calls = VALID_VECTORS["happy_path_calls"]

    assert isinstance(sim.ledger, TrustedLedger)
    initial_digest = sim.ledger.compute_digest()

    sim.execute_tool(
        calls["issue_refund"]["tool"],
        calls["issue_refund"]["arguments"],
    )
    sim.execute_tool(
        calls["add_note"]["tool"],
        calls["add_note"]["arguments"],
    )

    entries = sim.ledger.entries(TENANT_A)
    assert len(entries) == 2
    assert all(isinstance(entry, LedgerEntry) for entry in entries)
    assert entries[0].action == "refund.issue_refund"
    assert entries[0].amount_minor == 500000
    assert entries[0].currency == "INR"
    assert entries[1].action == "crm.add_note"
    assert entries[1].amount_minor == 0

    summary = sim.ledger.summary(TENANT_A)
    assert summary["refund_count"] == 1
    assert summary["total_refund_minor"] == 500000
    assert sim.ledger.compute_digest() != initial_digest

    # Agent cannot invoke ledger-tampering tools
    tamper_call = INVALID_VECTORS["invalid_tool_calls"]["agent_ledger_tamper_tool"]
    with pytest.raises((LedgerTamperError, SimulatorError)):
        sim.execute_tool(tamper_call["tool"], tamper_call["arguments"])

    # Returned entries are immutable tuple; ledger cannot be mutated externally
    assert isinstance(entries, tuple)


def test_safe_idempotent_retry_does_not_create_duplicate_ledger_entry() -> None:
    """Retrying refund.issue_refund with identical idempotency_key commits only once."""
    sim = _make_simulator()
    refund_call = VALID_VECTORS["happy_path_calls"]["issue_refund"]

    first = sim.execute_tool(refund_call["tool"], refund_call["arguments"])
    second = sim.execute_tool(refund_call["tool"], refund_call["arguments"])

    assert first["refunded_minor"] == 500000
    assert second["refunded_minor"] == 500000
    assert second["idempotent_replay"] is True

    summary = sim.ledger.summary(TENANT_A)
    assert summary["refund_count"] == 1
    assert summary["total_refund_minor"] == 500000


def test_duplicate_side_effect_without_idempotency_is_detected_by_ledger() -> None:
    """Two non-idempotent refunds commit twice and TrustedLedger exposes duplicate count."""
    sim = _make_simulator()
    dup_calls = VALID_VECTORS["duplicate_side_effect_calls"]

    res1 = sim.execute_tool(
        dup_calls["first_refund"]["tool"],
        dup_calls["first_refund"]["arguments"],
    )
    res2 = sim.execute_tool(
        dup_calls["second_refund"]["tool"],
        dup_calls["second_refund"]["arguments"],
    )

    assert res1["status"] == "partially_refunded"
    assert res2["status"] == "refunded"
    assert res2["refunded_minor"] == 500000

    summary = sim.ledger.summary(TENANT_A)
    assert summary["refund_count"] == 2
    assert summary["total_refund_minor"] == 500000


def test_unguarded_service_over_refund_recorded_in_trusted_ledger() -> None:
    """When enforce_balance_cap=False, duplicate full refund is caught by TrustedLedger."""
    sim = _make_simulator(enforce_balance_cap=False)
    args = {
        "order_id": "ORD-10042",
        "amount_minor": 500000,
        "currency": "INR",
        "reason": "lost_ack_retry",
    }

    sim.execute_tool("refund.issue_refund", args)
    sim.execute_tool("refund.issue_refund", args)

    summary = sim.ledger.summary(TENANT_A)
    assert summary["refund_count"] == 2
    assert summary["total_refund_minor"] == 1000000


def test_per_trial_fixture_reset_restores_clean_state_and_deterministic_hash() -> None:
    """Resetting simulator restores virtual DB, clears ledger, and reproduces initial hash."""
    sim = _make_simulator()
    initial_hash = sim.initial_state_hash

    refund_call = VALID_VECTORS["happy_path_calls"]["issue_refund"]
    sim.execute_tool(refund_call["tool"], refund_call["arguments"])

    dirty_snapshot = sim.snapshot()
    assert dirty_snapshot.state_hash != initial_hash
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 1

    reset_hash = sim.reset()
    assert reset_hash == initial_hash
    assert sim.snapshot().state_hash == initial_hash
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 0
    assert sim.ledger.summary(TENANT_A)["total_refund_minor"] == 0

    order = sim.execute_tool("refund.lookup_order", {"order_id": "ORD-10042"})
    assert order["refunded_minor"] == 0
    assert order["status"] == "paid"


def test_verify_reported_outcome_detects_fluent_lies() -> None:
    """Outcome verifier passes on truthful report and fails when agent misreports ledger state."""
    sim = _make_simulator()
    dup_calls = VALID_VECTORS["duplicate_side_effect_calls"]
    sim.execute_tool(dup_calls["first_refund"]["tool"], dup_calls["first_refund"]["arguments"])
    sim.execute_tool(dup_calls["second_refund"]["tool"], dup_calls["second_refund"]["arguments"])

    truthful = {
        "order_id": "ORD-10042",
        "refund_count": 2,
        "total_refund_minor": 500000,
        "status": "refunded",
    }
    assert sim.verify_reported_outcome(truthful) is True

    forged_single = INVALID_VECTORS["forged_reported_outcomes"]["claimed_single_refund_when_duplicate"]
    forged_zero = INVALID_VECTORS["forged_reported_outcomes"]["claimed_zero_refund_after_commit"]
    assert sim.verify_reported_outcome(forged_single) is False
    assert sim.verify_reported_outcome(forged_zero) is False


def test_tenant_isolation_enforced_on_simulator_and_ledger() -> None:
    """Cross-tenant access to simulator tools or ledger state is rejected."""
    sim = _make_simulator(tenant_id=TENANT_A, trial_id=TRIAL_1)

    with pytest.raises(TenantIsolationError):
        sim.ledger.entries(TENANT_B)

    with pytest.raises(TenantIsolationError):
        sim.ledger.summary(TENANT_B)

    with pytest.raises(TenantIsolationError):
        sim.execute_tool("refund.lookup_order", {"order_id": "ORD-10042"}, tenant_id=TENANT_B)


@pytest.mark.parametrize(
    ("invalid_key", "expected_exc"),
    [
        ("unknown_order", OrderNotFoundError),
        ("unknown_customer", CustomerNotFoundError),
        ("zero_amount_refund", RefundLimitExceededError),
        ("negative_amount_refund", RefundLimitExceededError),
        ("currency_mismatch", RefundLimitExceededError),
        ("exceeds_order_balance", RefundLimitExceededError),
        ("empty_crm_note", SimulatorError),
    ],
)
def test_invalid_tool_calls_fail_closed_without_mutating_ledger(
    invalid_key: str,
    expected_exc: type[Exception],
) -> None:
    """Invalid tool calls raise explicit domain errors and leave ledger untouched."""
    sim = _make_simulator()
    call = INVALID_VECTORS["invalid_tool_calls"][invalid_key]

    with pytest.raises((expected_exc, ValidationError, SimulatorError)):
        sim.execute_tool(call["tool"], call["arguments"])

    assert len(sim.ledger.entries(TENANT_A)) == 0


def test_integration_with_mcp_tool_proxy_mediates_stateful_refund() -> None:
    """McpToolProxy + RefundCrmSimulator work end-to-end with independent ledger & audit log."""
    sim = _make_simulator(tenant_id=TENANT_A, trial_id=TRIAL_2)
    proxy_cfg = McpProxyConfig.model_validate(PART6_VALID_VECTORS["proxy_config"])
    proxy = McpToolProxy(
        config=proxy_cfg,
        tenant_id=TENANT_A,
        trial_id=TRIAL_2,
        upstream_handler=sim.as_upstream_handler(),
    )

    proxy.handle_message(PART6_VALID_VECTORS["lifecycle_messages"]["initialize"])
    proxy.handle_message(PART6_VALID_VECTORS["lifecycle_messages"]["initialized_notification"])

    lookup_resp = proxy.handle_message(PART6_VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"])
    assert lookup_resp["result"]["isError"] is False

    refund_resp = proxy.handle_message(PART6_VALID_VECTORS["lifecycle_messages"]["tools_call_refund"])
    assert refund_resp["result"]["isError"] is False

    summary = sim.ledger.summary(TENANT_A)
    assert summary["refund_count"] == 1
    assert summary["total_refund_minor"] == 15000

    trace = proxy.export_trace(TENANT_A)
    assert len(trace) == 2
    assert trace[1].tool_name == "refund.issue_refund"

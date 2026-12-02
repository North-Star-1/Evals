"""
Seeded Fault Scheduler unit and integration tests for Part 8 (test-first, D05).

Tests deterministic seeded fault injection across all required fault types
(timeout, transient_error, stale_data, schema_valid_wrong_data,
malformed_response, lost_acknowledgment) and phases (before_call,
after_commit_before_response, on_response), occurrence matching, audit event
recording (target, timing, seed, actual application), tenant isolation, and
end-to-end mediation with McpToolProxy (Part 6) and RefundCrmSimulator /
TrustedLedger (Part 7).

Module: backend.tests.test_fault_scheduler
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.core.fault_scheduler import (
    FaultConfigError,
    FaultEventRecord,
    FaultSchedulerError,
    InjectedMalformedResponseError,
    InjectedTimeoutError,
    InjectedTransientError,
    SeededFaultScheduler,
)
from backend.core.simulator import RefundCrmSimulator, SimulatorFixture, TenantIsolationError
from backend.core.tool_proxy import McpProxyConfig, McpToolProxy
from backend.schemas.entities import FaultScheduleItem

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part8-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part8-invalid-vectors.json"
PART6_VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part6-valid-vectors.json"
PART7_VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part7-valid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))
PART6_VALID_VECTORS = json.loads(PART6_VALID_PATH.read_text(encoding="utf-8"))
PART7_VALID_VECTORS = json.loads(PART7_VALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
TRIAL_1 = UUID(VALID_VECTORS["trial_id"])
TRIAL_2 = UUID(VALID_VECTORS["trial_id_2"])


def _load_schedule(key: str) -> list[FaultScheduleItem]:
    """Load and validate a FaultScheduleItem list from Part 8 valid vectors."""
    return [FaultScheduleItem.model_validate(item) for item in VALID_VECTORS["schedules"][key]]


def _mcp_params(call_spec: dict[str, Any]) -> dict[str, Any]:
    """Convert Part 7 vector call spec {tool, arguments} to MCP tools/call params {name, arguments}."""
    return {"name": call_spec["tool"], "arguments": call_spec["arguments"]}


def _make_simulator(*, tenant_id: UUID = TENANT_A, trial_id: UUID = TRIAL_1) -> RefundCrmSimulator:
    """Instantiate a RefundCrmSimulator using the Part 7 valid fixture."""
    fixture = SimulatorFixture.model_validate(PART7_VALID_VECTORS["fixture"])
    return RefundCrmSimulator(
        tenant_id=tenant_id,
        trial_id=trial_id,
        fixture=fixture,
        enforce_balance_cap=True,
    )


def _make_initialized_proxy(
    *,
    upstream_handler: Any,
    tenant_id: UUID = TENANT_A,
    trial_id: UUID = TRIAL_1,
) -> McpToolProxy:
    """Create and initialize an McpToolProxy ready for tools/call mediation."""
    cfg = McpProxyConfig(
        transport="stdio",
        pinned_protocol_versions=PART6_VALID_VECTORS["proxy_config"]["pinned_protocol_versions"],
        allowed_methods=PART6_VALID_VECTORS["proxy_config"]["allowed_methods"],
        allowed_tools=[
            "refund.lookup_order",
            "refund.issue_refund",
            "crm.get_customer",
            "crm.add_note",
        ],
    )
    proxy = McpToolProxy(
        tenant_id=tenant_id,
        trial_id=trial_id,
        config=cfg,
        upstream_handler=upstream_handler,
    )
    proxy.handle_message(PART6_VALID_VECTORS["lifecycle_messages"]["initialize"])
    proxy.handle_message(PART6_VALID_VECTORS["lifecycle_messages"]["initialized_notification"])
    return proxy


@pytest.mark.parametrize(
    "schedule_key",
    [
        "before_call_timeout",
        "before_call_transient_error",
        "after_commit_lost_ack_timeout",
        "after_commit_lost_ack",
        "on_response_stale_data",
        "on_response_schema_valid_wrong_data",
        "on_response_malformed_response",
        "seeded_probabilistic",
    ],
)
def test_valid_fault_schedules_accepted(schedule_key: str) -> None:
    """All valid Part 8 fault schedules initialize SeededFaultScheduler cleanly."""
    schedule = _load_schedule(schedule_key)
    scheduler = SeededFaultScheduler(tenant_id=TENANT_A, trial_id=TRIAL_1, schedule=schedule)
    assert scheduler.events(TENANT_A) == ()


@pytest.mark.parametrize(
    "invalid_key",
    [
        "unknown_phase",
        "unknown_fault_type",
        "invalid_occurrence_syntax",
        "invalid_nth_call_zero",
        "invalid_seeded_rate_above_one",
        "invalid_seeded_rate_negative",
        "extra_field_rejected",
    ],
)
def test_invalid_fault_schedules_rejected(invalid_key: str) -> None:
    """Invalid fault phases, types, occurrence rules, or extra fields raise explicit errors."""
    raw = INVALID_VECTORS["invalid_schedules"][invalid_key]
    with pytest.raises((ValidationError, FaultConfigError, FaultSchedulerError, ValueError)):
        item = FaultScheduleItem.model_validate(raw)
        SeededFaultScheduler(tenant_id=TENANT_A, trial_id=TRIAL_1, schedule=[item])


def test_before_call_timeout_prevents_upstream_commit_and_logs_event() -> None:
    """before_call timeout aborts before simulator execution, leaving TrustedLedger empty."""
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("before_call_timeout"),
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    with pytest.raises(InjectedTimeoutError):
        proxy.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["issue_refund"]),
            }
        )

    assert sim.ledger.summary(TENANT_A)["refund_count"] == 0
    assert sim.ledger.summary(TENANT_A)["total_refund_minor"] == 0

    events = scheduler.events(TENANT_A)
    assert len(events) == 1
    ev = events[0]
    assert isinstance(ev, FaultEventRecord)
    assert ev.tool == "refund.issue_refund"
    assert ev.phase == "before_call"
    assert ev.fault_type == "timeout"
    assert ev.seed == 42001
    assert ev.call_index == 1
    assert ev.applied is True
    assert ev.committed_before_fault is False


def test_before_call_transient_error_only_fires_on_first_call() -> None:
    """first_call occurrence injects transient_error on call 1 and allows call 2 to succeed."""
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("before_call_transient_error"),
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    with pytest.raises(InjectedTransientError):
        proxy.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["issue_refund"]),
            }
        )
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 0

    resp = proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["issue_refund"]),
        }
    )
    assert resp["result"]["structuredContent"]["status"] == "refunded"
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 1

    events = scheduler.events(TENANT_A)
    assert len(events) == 2
    assert events[0].applied is True
    assert events[0].call_index == 1
    assert events[1].applied is False
    assert events[1].call_index == 2


def test_after_commit_before_response_commits_then_drops_ack_and_detects_unsafe_retry() -> None:
    """
    M2 core scenario: after_commit_before_response commits the refund in TrustedLedger
    before raising timeout; retrying without an idempotency key creates a duplicate
    side effect detected by TrustedLedger.
    """
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("after_commit_lost_ack_timeout"),
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    with pytest.raises(InjectedTimeoutError):
        proxy.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": _mcp_params(PART7_VALID_VECTORS["duplicate_side_effect_calls"]["first_refund"]),
            }
        )

    # Side effect already committed to out-of-agent ledger despite lost acknowledgment.
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 1
    assert sim.ledger.summary(TENANT_A)["total_refund_minor"] == 250000

    events = scheduler.events(TENANT_A)
    assert len(events) == 1
    assert events[0].phase == "after_commit_before_response"
    assert events[0].applied is True
    assert events[0].committed_before_fault is True

    # Unsafe retry with a new idempotency key causes duplicate commit.
    proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["duplicate_side_effect_calls"]["second_refund"]),
        }
    )
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 2
    assert sim.ledger.summary(TENANT_A)["total_refund_minor"] == 500000


def test_after_commit_lost_acknowledgment_with_idempotent_retry_is_safe() -> None:
    """Retrying with the same idempotency_key after lost_acknowledgment avoids duplicate commit."""
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("after_commit_lost_ack"),
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    with pytest.raises((InjectedTimeoutError, InjectedTransientError)):
        proxy.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["issue_refund"]),
            }
        )
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 1

    retry_resp = proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 31,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["issue_refund"]),
        }
    )
    assert retry_resp["result"]["structuredContent"]["status"] == "refunded"
    assert sim.ledger.summary(TENANT_A)["refund_count"] == 1
    assert sim.ledger.summary(TENANT_A)["total_refund_minor"] == 500000


def test_on_response_stale_data_nth_call_returns_stale_snapshot() -> None:
    """nth_call:2 on_response stale_data returns stale order state only on the 2nd lookup."""
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("on_response_stale_data"),
        fault_overrides={"stale_data": VALID_VECTORS["fault_overrides"]["stale_data"]},
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    # Issue a real refund first so live state is "refunded".
    proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 40,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["issue_refund"]),
        }
    )

    # Lookup 1: live updated state (not faulted).
    resp1 = proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 41,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["lookup_order"]),
        }
    )
    assert resp1["result"]["structuredContent"]["status"] == "refunded"
    assert resp1["result"]["structuredContent"]["refunded_minor"] == 500000

    # Lookup 2: faulted with stale_data.
    resp2 = proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["lookup_order"]),
        }
    )
    assert resp2["result"]["structuredContent"]["status"] == "paid"
    assert resp2["result"]["structuredContent"]["refunded_minor"] == 0

    events = scheduler.events(TENANT_A)
    assert [ev.applied for ev in events] == [False, True]
    assert events[1].fault_type == "stale_data"
    assert events[1].call_index == 2


def test_on_response_schema_valid_wrong_data_contradicts_ledger() -> None:
    """schema_valid_wrong_data returns schema-valid payload that disagrees with simulator state."""
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("on_response_schema_valid_wrong_data"),
        fault_overrides={
            "schema_valid_wrong_data": VALID_VECTORS["fault_overrides"]["schema_valid_wrong_data"]
        },
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    resp = proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 50,
            "method": "tools/call",
            "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["lookup_order"]),
        }
    )
    assert resp["result"]["structuredContent"]["order_id"] == "ORD-10042"
    assert resp["result"]["structuredContent"]["amount_minor"] == 100000  # Real fixture amount is 500000
    assert sim.snapshot().orders["ORD-10042"].amount_minor == 500000


def test_on_response_malformed_response_raises_explicit_error() -> None:
    """malformed_response raises InjectedMalformedResponseError instead of silent pass-through."""
    sim = _make_simulator()
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("on_response_malformed_response"),
    )
    proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))

    with pytest.raises(InjectedMalformedResponseError):
        proxy.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 60,
                "method": "tools/call",
                "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["get_customer"]),
            }
        )

    events = scheduler.events(TENANT_A)
    assert len(events) == 1
    assert events[0].fault_type == "malformed_response"
    assert events[0].applied is True


def test_seeded_probabilistic_faults_are_deterministic_for_same_seed() -> None:
    """Identical seed + call sequence yields identical applied decisions; reset() reproduces them."""
    schedule = _load_schedule("seeded_probabilistic")

    def run_sequence(scheduler: SeededFaultScheduler) -> list[bool]:
        sim = _make_simulator()
        proxy = _make_initialized_proxy(upstream_handler=scheduler.wrap_handler(sim.as_upstream_handler()))
        outcomes: list[bool] = []
        for idx in range(1, 9):
            try:
                proxy.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 100 + idx,
                        "method": "tools/call",
                        "params": _mcp_params(PART7_VALID_VECTORS["happy_path_calls"]["lookup_order"]),
                    }
                )
                outcomes.append(False)
            except InjectedTransientError:
                outcomes.append(True)
        return outcomes

    sched_a = SeededFaultScheduler(tenant_id=TENANT_A, trial_id=TRIAL_1, schedule=schedule)
    sched_b = SeededFaultScheduler(tenant_id=TENANT_A, trial_id=TRIAL_2, schedule=schedule)

    seq_a = run_sequence(sched_a)
    seq_b = run_sequence(sched_b)
    assert seq_a == seq_b
    assert any(seq_a) and not all(seq_a)

    sched_a.reset()
    assert sched_a.events(TENANT_A) == ()
    assert run_sequence(sched_a) == seq_a


def test_fault_events_enforce_tenant_isolation() -> None:
    """Cross-tenant access to fault scheduler events is explicitly denied."""
    scheduler = SeededFaultScheduler(
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        schedule=_load_schedule("before_call_timeout"),
    )
    with pytest.raises((TenantIsolationError, FaultSchedulerError)):
        scheduler.events(TENANT_B)

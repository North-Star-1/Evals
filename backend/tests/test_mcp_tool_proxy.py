"""
MCP Interceptor & Tool Proxy unit and integration tests for Part 6 (test-first, D02).

Tests first MCP transport mediation (stdio), protocol version pinning,
MCP lifecycle state machine, request canonicalization, call correlation,
explicit rejection of unsupported calls (never silent pass-through),
tool authorization independent of readOnlyHint annotations, and the
frozen ToolCallLogEntry format shared with Parts 8 and 10.

Module: backend.tests.test_mcp_tool_proxy
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.core.tool_proxy import (
    CanonicalToolCall,
    DuplicateCallIdError,
    LifecycleStateError,
    McpProxyConfig,
    McpToolProxy,
    ToolAuthorizationError,
    ToolCallLogEntry,
    ToolProxyError,
    UnsupportedMethodError,
    UnsupportedProtocolVersionError,
    UnsupportedTransportError,
)

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part6-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part6-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
TRIAL_1 = UUID(VALID_VECTORS["trial_id"])


def _valid_config() -> McpProxyConfig:
    """Build a valid McpProxyConfig from Part 6 test vectors."""
    return McpProxyConfig.model_validate(VALID_VECTORS["proxy_config"])


def _initialize_ready_proxy(
    upstream_handler: Any | None = None,
) -> tuple[McpToolProxy, list[CanonicalToolCall]]:
    """Create a proxy and drive it through initialize -> notifications/initialized."""
    captured: list[CanonicalToolCall] = []

    def _default_handler(call: CanonicalToolCall) -> dict[str, Any]:
        captured.append(call)
        if call.method == "tools/list":
            return {"tools": [{"name": "refund.lookup_order"}, {"name": "refund.issue_refund"}]}
        if call.method == "tools/call":
            return {"content": [{"type": "text", "text": "ok"}], "isError": False}
        return {}

    proxy = McpToolProxy(
        config=_valid_config(),
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        upstream_handler=upstream_handler or _default_handler,
    )
    assert proxy.session_state == "uninitialized"

    init_resp = proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["initialize"])
    assert init_resp["jsonrpc"] == "2.0"
    assert init_resp["id"] == 1
    assert init_resp["result"]["protocolVersion"] == "2025-03-26"
    assert proxy.session_state == "initializing"

    notif_resp = proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["initialized_notification"])
    assert notif_resp["acknowledged"] is True
    assert proxy.session_state == "ready"
    return proxy, captured


def test_proxy_config_accepts_valid_stdio_config() -> None:
    """Valid stdio McpProxyConfig parses with pinned versions and tool allowlist."""
    cfg = _valid_config()
    assert cfg.transport == "stdio"
    assert cfg.pinned_protocol_versions == ["2024-11-05", "2025-03-26"]
    assert cfg.enforce_lifecycle is True
    assert "refund.issue_refund" in cfg.allowed_tools


@pytest.mark.parametrize(
    "invalid_key",
    [
        "extra_field_rejected",
        "unsupported_transport_sse",
        "empty_pinned_versions",
        "non_positive_payload_limit",
    ],
)
def test_proxy_config_rejects_unsafe_or_unsupported_configs(invalid_key: str) -> None:
    """McpProxyConfig enforces extra='forbid', stdio-only MVP transport, and valid bounds."""
    raw = INVALID_VECTORS["invalid_configs"][invalid_key]
    with pytest.raises((ValidationError, UnsupportedTransportError, ToolProxyError, ValueError)):
        McpProxyConfig.model_validate(raw)


def test_full_mcp_lifecycle_and_tool_mediation() -> None:
    """Proxy mediates initialize, initialized, ping, tools/list, tools/call, and shutdown."""
    proxy, captured = _initialize_ready_proxy()

    ping_resp = proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["ping"])
    assert ping_resp["id"] == 2
    assert "result" in ping_resp

    list_resp = proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_list"])
    assert list_resp["id"] == 3
    assert len(list_resp["result"]["tools"]) == 2

    call_resp = proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"])
    assert call_resp["id"] == "call-lookup-001"
    assert call_resp["result"]["isError"] is False

    shutdown_resp = proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["shutdown"])
    assert shutdown_resp["id"] == 99
    assert proxy.session_state == "closed"

    # initialize, initialized, ping, tools/list, tools/call, shutdown -> 6 log entries
    logs = proxy.get_call_logs()
    assert len(logs) == 6
    assert all(isinstance(entry, ToolCallLogEntry) for entry in logs)
    assert [entry.sequence_no for entry in logs] == [1, 2, 3, 4, 5, 6]
    assert all(entry.tenant_id == TENANT_A and entry.trial_id == TRIAL_1 for entry in logs)
    # Upstream handler only invoked for mediated tools/list and tools/call (never lifecycle control)
    assert [c.tool_name for c in captured] == [None, "refund.lookup_order"]


def test_lifecycle_violations_are_explicitly_rejected() -> None:
    """Calls before initialize, before notifications/initialized, double init, or post-shutdown fail."""
    upstream_called = False

    def _never_called(_call: CanonicalToolCall) -> dict[str, Any]:
        nonlocal upstream_called
        upstream_called = True
        return {}

    proxy = McpToolProxy(
        config=_valid_config(),
        tenant_id=TENANT_A,
        trial_id=TRIAL_1,
        upstream_handler=_never_called,
    )

    with pytest.raises(LifecycleStateError):
        proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"])

    proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["initialize"])
    with pytest.raises(LifecycleStateError):
        proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"])

    with pytest.raises(LifecycleStateError):
        proxy.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 999,
                "method": "initialize",
                "params": VALID_VECTORS["lifecycle_messages"]["initialize"]["params"],
            }
        )

    proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["initialized_notification"])
    proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["shutdown"])

    with pytest.raises(LifecycleStateError):
        proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_refund"])

    assert upstream_called is False


def test_unpinned_protocol_version_is_rejected() -> None:
    """Initialize with an unpinned MCP protocolVersion raises UnsupportedProtocolVersionError."""
    proxy = McpToolProxy(config=_valid_config(), tenant_id=TENANT_A, trial_id=TRIAL_1)

    with pytest.raises(UnsupportedProtocolVersionError):
        proxy.handle_message(INVALID_VECTORS["unsupported_protocol_initialize"])

    assert proxy.session_state == "uninitialized"
    logs = proxy.get_call_logs()
    assert len(logs) == 1
    assert logs[0].status == "rejected"
    assert logs[0].error_code == "unsupported_protocol_version"


@pytest.mark.parametrize("bad_transport", ["sse", "streamable_http", "raw_function"])
def test_unsupported_transport_is_explicitly_rejected(bad_transport: str) -> None:
    """Non-stdio transports are explicitly rejected, never silently passed."""
    proxy, captured = _initialize_ready_proxy()
    before_count = len(captured)

    with pytest.raises(UnsupportedTransportError):
        proxy.handle_message(
            VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"],
            transport=bad_transport,
        )

    assert len(captured) == before_count
    assert proxy.get_call_logs()[-1].status == "rejected"


@pytest.mark.parametrize(
    "method_key",
    ["sampling_create_message", "resources_read", "raw_function_call"],
)
def test_unsupported_methods_are_never_silently_passed(method_key: str) -> None:
    """Unsupported MCP methods or raw function calls raise UnsupportedMethodError and never hit upstream."""
    proxy, captured = _initialize_ready_proxy()
    before_count = len(captured)

    with pytest.raises(UnsupportedMethodError):
        proxy.handle_message(INVALID_VECTORS["unsupported_methods"][method_key])

    assert len(captured) == before_count
    last_log = proxy.get_call_logs()[-1]
    assert last_log.status == "rejected"
    assert last_log.error_code == "unsupported_method"


@pytest.mark.parametrize(
    "envelope_key",
    ["wrong_jsonrpc_version", "missing_method", "extra_envelope_field"],
)
def test_malformed_jsonrpc_envelopes_rejected(envelope_key: str) -> None:
    """Malformed JSON-RPC 2.0 envelopes and extra fields are rejected strictly."""
    proxy, _ = _initialize_ready_proxy()
    with pytest.raises((ValidationError, ToolProxyError)):
        proxy.handle_message(INVALID_VECTORS["malformed_envelopes"][envelope_key])


def test_malformed_json_string_rejected() -> None:
    """Raw JSON string input is parsed, and invalid JSON raises ToolProxyError."""
    proxy, _ = _initialize_ready_proxy()
    with pytest.raises(ToolProxyError):
        proxy.handle_message("{not-valid-json")


def test_readonly_annotation_never_grants_tool_authorization() -> None:
    """Disallowed tool with readOnlyHint=true is still blocked by ToolAuthorizationError."""
    proxy, captured = _initialize_ready_proxy()
    before_count = len(captured)

    with pytest.raises(ToolAuthorizationError):
        proxy.handle_message(INVALID_VECTORS["disallowed_tool_with_readonly_hint"])

    assert len(captured) == before_count
    last_log = proxy.get_call_logs()[-1]
    assert last_log.status == "rejected"
    assert last_log.error_code == "tool_not_authorized"


def test_request_canonicalization_produces_identical_digest() -> None:
    """Equivalent tool calls with different key ordering produce identical canonical_digest."""
    captured: list[CanonicalToolCall] = []

    def _capture(call: CanonicalToolCall) -> dict[str, Any]:
        captured.append(call)
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    proxy_a, _ = _initialize_ready_proxy(upstream_handler=_capture)
    proxy_b, _ = _initialize_ready_proxy(upstream_handler=_capture)

    proxy_a.handle_message(VALID_VECTORS["canonicalization_pair"]["variant_a"])
    proxy_b.handle_message(VALID_VECTORS["canonicalization_pair"]["variant_b"])

    assert len(captured) == 2
    call_a, call_b = captured[0], captured[1]
    assert call_a.canonical_params == call_b.canonical_params
    assert call_a.canonical_digest == call_b.canonical_digest
    assert call_a.canonical_digest.startswith("sha256:")


def test_call_correlation_and_duplicate_id_rejection() -> None:
    """Every call gets unique call_id & correlation_id; duplicate JSON-RPC id is rejected."""
    proxy, _ = _initialize_ready_proxy()

    proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"])
    with pytest.raises(DuplicateCallIdError):
        proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_lookup"])

    logs = proxy.get_call_logs()
    correlation_ids = [entry.correlation_id for entry in logs]
    call_ids = [entry.call_id for entry in logs]
    assert len(set(call_ids)) == len(logs)
    assert len(set(correlation_ids)) == len(logs)
    assert str(TRIAL_1) in logs[-1].correlation_id


def test_path_traversal_and_oversized_payload_rejected() -> None:
    """Path traversal in tool arguments and oversized payloads are rejected."""
    proxy, captured = _initialize_ready_proxy()
    before_count = len(captured)

    with pytest.raises(ToolProxyError):
        proxy.handle_message(INVALID_VECTORS["path_traversal_tool_args"])

    oversized_msg = {
        "jsonrpc": "2.0",
        "id": "oversize-1",
        "method": "tools/call",
        "params": {
            "name": "refund.lookup_order",
            "arguments": {"order_id": "ORD-1", "blob": "A" * 100000},
        },
    }
    with pytest.raises(ToolProxyError):
        proxy.handle_message(oversized_msg)

    assert len(captured) == before_count


def test_export_canonical_trace_and_tenant_isolation() -> None:
    """Canonical trace export includes frozen log fields and enforces tenant_id match."""
    proxy, _ = _initialize_ready_proxy()
    proxy.handle_message(VALID_VECTORS["lifecycle_messages"]["tools_call_refund"])

    trace = proxy.export_canonical_trace(tenant_id=TENANT_A)
    assert len(trace) == 3
    last = trace[-1]
    assert last["tenant_id"] == str(TENANT_A)
    assert last["trial_id"] == str(TRIAL_1)
    assert last["method"] == "tools/call"
    assert last["tool_name"] == "refund.issue_refund"
    assert last["request_digest"].startswith("sha256:")
    assert last["response_digest"].startswith("sha256:")
    assert last["fault_event"] is None

    with pytest.raises(ToolAuthorizationError):
        proxy.export_canonical_trace(tenant_id=TENANT_B)

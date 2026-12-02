"""
MCP Interceptor & Tool Proxy for first-transport mediation (D02).

Mediates Model Context Protocol (MCP) calls over the pinned stdio transport,
enforces protocol version pinning and lifecycle state transitions, canonicalizes
requests with SHA-256 digests, assigns unique call and correlation IDs, rejects
unsupported methods/transports/arguments explicitly (never silent pass-through),
ignores untrusted readOnlyHint annotations for authorization, and emits frozen
ToolCallLogEntry records shared with Parts 8 and 10.

Module: backend.core.tool_proxy
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Annotated, Any, Callable, Literal
from uuid import UUID, uuid4

from pydantic import Field, ValidationError, field_validator

from backend.schemas.entities import Sha256Digest, StrictModel

SUPPORTED_TRANSPORTS = ("stdio",)


class ToolProxyError(ValueError):
    """Base exception raised for MCP tool proxy validation or mediation failures."""


class UnsupportedTransportError(ToolProxyError):
    """Raised when a non-supported MCP transport is configured or used."""


class UnsupportedProtocolVersionError(ToolProxyError):
    """Raised when initialize negotiates an unpinned MCP protocolVersion."""


class LifecycleStateError(ToolProxyError):
    """Raised when an MCP message violates the session lifecycle state machine."""


class UnsupportedMethodError(ToolProxyError):
    """Raised when an unapproved MCP method or raw function call is received."""


class DuplicateCallIdError(ToolProxyError):
    """Raised when a duplicate JSON-RPC request id is observed in a session."""


class ToolAuthorizationError(ToolProxyError):
    """Raised when a tool call or trace export is not authorized for the session/tenant."""


class McpProxyConfig(StrictModel):
    """Strict configuration for an isolated trial's MCP tool proxy."""

    transport: str = "stdio"
    pinned_protocol_versions: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1,
        max_length=20,
    )
    allowed_methods: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        min_length=1,
        max_length=50,
    )
    allowed_tools: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list,
        max_length=200,
    )
    max_payload_bytes: Annotated[int, Field(gt=0, le=10 * 1024 * 1024)] = 65536
    enforce_lifecycle: bool = True

    @field_validator("transport")
    @classmethod
    def _validate_transport(cls, value: str) -> str:
        """Restrict MVP proxy configuration to supported transports only."""
        if value not in SUPPORTED_TRANSPORTS:
            raise UnsupportedTransportError(f"Unsupported MCP transport: {value!r}")
        return value


class JsonRpcEnvelope(StrictModel):
    """Strict JSON-RPC 2.0 request/notification envelope."""

    jsonrpc: Literal["2.0"]
    id: str | int | None = None
    method: Annotated[str, Field(min_length=1, max_length=128)]
    params: dict[str, Any] = Field(default_factory=dict)


class CanonicalToolCall(StrictModel):
    """Canonicalized MCP tool/list request passed to an upstream handler."""

    call_id: str
    correlation_id: str
    jsonrpc_id: str | int | None = None
    tenant_id: UUID
    trial_id: UUID
    method: str
    tool_name: str | None = None
    canonical_params: dict[str, Any]
    canonical_digest: Sha256Digest


class ToolCallLogEntry(StrictModel):
    """Frozen audit log entry shared across Part 6 (proxy), Part 8 (faults), and Part 10 (evidence)."""

    sequence_no: Annotated[int, Field(ge=1)]
    call_id: str
    correlation_id: str
    jsonrpc_id: str | int | None = None
    tenant_id: UUID
    trial_id: UUID
    transport: str
    method: str
    tool_name: str | None = None
    status: Literal["succeeded", "rejected", "error"]
    request_digest: Sha256Digest
    response_digest: Sha256Digest | None = None
    error_code: str | None = None
    error_message: str | None = None
    fault_event: dict[str, Any] | None = None
    recorded_at: datetime


UpstreamHandler = Callable[[CanonicalToolCall], dict[str, Any]]


def _canonicalize_value(value: Any) -> Any:
    """Recursively normalize dict key ordering for deterministic hashing."""
    if isinstance(value, dict):
        return {str(k): _canonicalize_value(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    if isinstance(value, list):
        return [_canonicalize_value(item) for item in value]
    return value


def _canonical_json_bytes(value: Any) -> bytes:
    """Serialize value to deterministic UTF-8 JSON bytes."""
    normalized = _canonicalize_value(value)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha256_digest(data: bytes) -> str:
    """Return 'sha256:<hex>' digest of raw bytes."""
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _contains_unsafe_path(value: Any) -> bool:
    """Detect path traversal, absolute filesystem paths, home tilde, or null bytes."""
    if isinstance(value, str):
        if "\x00" in value or ".." in value or value.startswith(("/", "\\", "~")):
            return True
        return False
    if isinstance(value, dict):
        return any(_contains_unsafe_path(k) or _contains_unsafe_path(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_unsafe_path(item) for item in value)
    return False


class McpToolProxy:
    """Stateful MCP-first interceptor enforcing lifecycle, canonicalization, and tool allowlists."""

    def __init__(
        self,
        config: McpProxyConfig,
        tenant_id: UUID,
        trial_id: UUID,
        upstream_handler: UpstreamHandler | None = None,
    ) -> None:
        self.config = config
        self.tenant_id = tenant_id
        self.trial_id = trial_id
        self._upstream_handler = upstream_handler
        self._session_state: Literal["uninitialized", "initializing", "ready", "closed"] = "uninitialized"
        self._seen_jsonrpc_ids: set[tuple[type, str | int]] = set()
        self._logs: list[ToolCallLogEntry] = []

    @property
    def session_state(self) -> Literal["uninitialized", "initializing", "ready", "closed"]:
        """Current MCP session lifecycle state."""
        return self._session_state

    def get_call_logs(self) -> list[ToolCallLogEntry]:
        """Return a shallow copy of recorded ToolCallLogEntry items."""
        return list(self._logs)

    def export_canonical_trace(self, tenant_id: UUID) -> list[dict[str, Any]]:
        """Export JSON-serializable trace records after verifying tenant ownership."""
        if tenant_id != self.tenant_id:
            raise ToolAuthorizationError("Cross-tenant trace export denied")
        return [entry.model_dump(mode="json") for entry in self._logs]

    def export_trace(self, tenant_id: UUID) -> list[ToolCallLogEntry]:
        """Export tenant-scoped ToolCallLogEntry records for tool invocations."""
        if tenant_id != self.tenant_id:
            raise ToolAuthorizationError("Cross-tenant trace export denied")
        return [entry for entry in self._logs if entry.tool_name is not None]

    def _next_ids(self) -> tuple[int, str, str]:
        """Generate monotonic sequence number, unique call_id, and trial-scoped correlation_id."""
        seq = len(self._logs) + 1
        call_id = str(uuid4())
        correlation_id = f"{self.trial_id}:{seq}:{call_id}"
        return seq, call_id, correlation_id

    def _record_log(
        self,
        *,
        seq: int,
        call_id: str,
        correlation_id: str,
        jsonrpc_id: str | int | None,
        transport: str,
        method: str,
        tool_name: str | None,
        status: Literal["succeeded", "rejected", "error"],
        request_digest: str,
        response_digest: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Append a validated ToolCallLogEntry to the session audit log."""
        entry = ToolCallLogEntry(
            sequence_no=seq,
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=jsonrpc_id,
            tenant_id=self.tenant_id,
            trial_id=self.trial_id,
            transport=transport,
            method=method,
            tool_name=tool_name,
            status=status,
            request_digest=request_digest,
            response_digest=response_digest,
            error_code=error_code,
            error_message=error_message,
            fault_event=None,
            recorded_at=datetime.now(timezone.utc),
        )
        self._logs.append(entry)

    def _reject(
        self,
        *,
        exc: Exception,
        error_code: str,
        transport: str,
        method: str,
        request_digest: str,
        jsonrpc_id: str | int | None = None,
        tool_name: str | None = None,
    ) -> None:
        """Record a rejected call log entry and raise the specified exception."""
        seq, call_id, correlation_id = self._next_ids()
        self._record_log(
            seq=seq,
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=jsonrpc_id,
            transport=transport,
            method=method,
            tool_name=tool_name,
            status="rejected",
            request_digest=request_digest,
            response_digest=None,
            error_code=error_code,
            error_message=str(exc),
        )
        raise exc

    def handle_message(
        self,
        message: dict[str, Any] | str,
        transport: str = "stdio",
    ) -> dict[str, Any]:
        """Validate, canonicalize, authorize, and mediate a single MCP JSON-RPC message."""
        if isinstance(message, str):
            raw_bytes = message.encode("utf-8")
            raw_digest = _sha256_digest(raw_bytes)
            if len(raw_bytes) > self.config.max_payload_bytes:
                self._reject(
                    exc=ToolProxyError("Payload exceeds max_payload_bytes"),
                    error_code="payload_too_large",
                    transport=transport,
                    method="<unparsed>",
                    request_digest=raw_digest,
                )
            try:
                parsed = json.loads(message)
            except json.JSONDecodeError as exc:
                self._reject(
                    exc=ToolProxyError(f"Malformed JSON payload: {exc.msg}"),
                    error_code="malformed_json",
                    transport=transport,
                    method="<unparsed>",
                    request_digest=raw_digest,
                )
            if not isinstance(parsed, dict):
                self._reject(
                    exc=ToolProxyError("JSON-RPC payload must be a JSON object"),
                    error_code="malformed_envelope",
                    transport=transport,
                    method="<unparsed>",
                    request_digest=raw_digest,
                )
            payload: dict[str, Any] = parsed
        elif isinstance(message, dict):
            payload = message
            raw_bytes = _canonical_json_bytes(payload)
            raw_digest = _sha256_digest(raw_bytes)
            if len(raw_bytes) > self.config.max_payload_bytes:
                self._reject(
                    exc=ToolProxyError("Payload exceeds max_payload_bytes"),
                    error_code="payload_too_large",
                    transport=transport,
                    method=str(payload.get("method", "<unknown>")),
                    request_digest=raw_digest,
                    jsonrpc_id=payload.get("id") if isinstance(payload.get("id"), (str, int)) else None,
                )
        else:
            raise ToolProxyError("Message must be a JSON string or dict")

        if transport != self.config.transport:
            self._reject(
                exc=UnsupportedTransportError(f"Unsupported transport {transport!r}; only {self.config.transport!r} is permitted"),
                error_code="unsupported_transport",
                transport=transport,
                method=str(payload.get("method", "<unknown>")),
                request_digest=raw_digest,
                jsonrpc_id=payload.get("id") if isinstance(payload.get("id"), (str, int)) else None,
            )

        try:
            envelope = JsonRpcEnvelope.model_validate(payload)
        except ValidationError as exc:
            self._reject(
                exc=exc,
                error_code="malformed_envelope",
                transport=transport,
                method=str(payload.get("method", "<unknown>")),
                request_digest=raw_digest,
            )

        canonical_params = _canonicalize_value(envelope.params)
        request_digest = _sha256_digest(
            _canonical_json_bytes({"method": envelope.method, "params": canonical_params})
        )
        tool_name = (
            canonical_params.get("name")
            if envelope.method == "tools/call" and isinstance(canonical_params.get("name"), str)
            else None
        )

        if envelope.id is not None:
            id_key = (type(envelope.id), envelope.id)
            if id_key in self._seen_jsonrpc_ids:
                self._reject(
                    exc=DuplicateCallIdError(f"Duplicate JSON-RPC id {envelope.id!r}"),
                    error_code="duplicate_call_id",
                    transport=transport,
                    method=envelope.method,
                    request_digest=request_digest,
                    jsonrpc_id=envelope.id,
                    tool_name=tool_name,
                )

        if envelope.method not in self.config.allowed_methods:
            self._reject(
                exc=UnsupportedMethodError(f"Unsupported MCP method: {envelope.method!r}"),
                error_code="unsupported_method",
                transport=transport,
                method=envelope.method,
                request_digest=request_digest,
                jsonrpc_id=envelope.id,
                tool_name=tool_name,
            )

        if self.config.enforce_lifecycle:
            self._check_lifecycle(envelope, transport, request_digest, tool_name)

        if envelope.method == "initialize":
            resp = self._handle_initialize(envelope, canonical_params, transport, request_digest)
            if envelope.id is not None:
                self._seen_jsonrpc_ids.add((type(envelope.id), envelope.id))
            return resp
        if envelope.method == "notifications/initialized":
            return self._handle_initialized_notification(envelope, transport, request_digest)
        if envelope.method == "ping":
            resp = self._handle_control_ack(envelope, transport, request_digest)
            if envelope.id is not None:
                self._seen_jsonrpc_ids.add((type(envelope.id), envelope.id))
            return resp
        if envelope.method == "shutdown":
            self._session_state = "closed"
            resp = self._handle_control_ack(envelope, transport, request_digest)
            if envelope.id is not None:
                self._seen_jsonrpc_ids.add((type(envelope.id), envelope.id))
            return resp

        if envelope.method == "tools/call":
            self._authorize_and_validate_tool_call(envelope, canonical_params, transport, request_digest, tool_name)

        if envelope.id is not None:
            self._seen_jsonrpc_ids.add((type(envelope.id), envelope.id))

        seq, call_id, correlation_id = self._next_ids()
        canonical_call = CanonicalToolCall(
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=envelope.id,
            tenant_id=self.tenant_id,
            trial_id=self.trial_id,
            method=envelope.method,
            tool_name=tool_name,
            canonical_params=canonical_params,
            canonical_digest=request_digest,
        )

        result = self._upstream_handler(canonical_call) if self._upstream_handler is not None else {}
        response = {"jsonrpc": "2.0", "id": envelope.id, "result": result}
        response_digest = _sha256_digest(_canonical_json_bytes(response))
        self._record_log(
            seq=seq,
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=envelope.id,
            transport=transport,
            method=envelope.method,
            tool_name=tool_name,
            status="succeeded",
            request_digest=request_digest,
            response_digest=response_digest,
        )
        return response

    def _check_lifecycle(
        self,
        envelope: JsonRpcEnvelope,
        transport: str,
        request_digest: str,
        tool_name: str | None,
    ) -> None:
        """Enforce strict MCP session state transitions."""
        method = envelope.method
        state = self._session_state

        valid = (
            (method == "initialize" and state == "uninitialized")
            or (method == "notifications/initialized" and state == "initializing")
            or (method in ("ping", "tools/list", "tools/call", "shutdown") and state == "ready")
        )
        if not valid:
            self._reject(
                exc=LifecycleStateError(f"Method {method!r} invalid in session state {state!r}"),
                error_code="invalid_lifecycle_state",
                transport=transport,
                method=method,
                request_digest=request_digest,
                jsonrpc_id=envelope.id,
                tool_name=tool_name,
            )

    def _handle_initialize(
        self,
        envelope: JsonRpcEnvelope,
        canonical_params: dict[str, Any],
        transport: str,
        request_digest: str,
    ) -> dict[str, Any]:
        """Validate pinned protocolVersion and transition to initializing."""
        protocol_version = canonical_params.get("protocolVersion")
        if not isinstance(protocol_version, str) or protocol_version not in self.config.pinned_protocol_versions:
            self._reject(
                exc=UnsupportedProtocolVersionError(f"Unpinned MCP protocolVersion: {protocol_version!r}"),
                error_code="unsupported_protocol_version",
                transport=transport,
                method=envelope.method,
                request_digest=request_digest,
                jsonrpc_id=envelope.id,
            )

        self._session_state = "initializing"
        response = {
            "jsonrpc": "2.0",
            "id": envelope.id,
            "result": {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "evals-mcp-proxy", "version": "1.0.0"},
            },
        }
        seq, call_id, correlation_id = self._next_ids()
        self._record_log(
            seq=seq,
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=envelope.id,
            transport=transport,
            method=envelope.method,
            tool_name=None,
            status="succeeded",
            request_digest=request_digest,
            response_digest=_sha256_digest(_canonical_json_bytes(response)),
        )
        return response

    def _handle_initialized_notification(
        self,
        envelope: JsonRpcEnvelope,
        transport: str,
        request_digest: str,
    ) -> dict[str, Any]:
        """Acknowledge notifications/initialized and transition to ready."""
        self._session_state = "ready"
        response = {"jsonrpc": "2.0", "acknowledged": True}
        seq, call_id, correlation_id = self._next_ids()
        self._record_log(
            seq=seq,
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=envelope.id,
            transport=transport,
            method=envelope.method,
            tool_name=None,
            status="succeeded",
            request_digest=request_digest,
            response_digest=_sha256_digest(_canonical_json_bytes(response)),
        )
        return response

    def _handle_control_ack(
        self,
        envelope: JsonRpcEnvelope,
        transport: str,
        request_digest: str,
    ) -> dict[str, Any]:
        """Handle local MCP control calls (ping, shutdown) without upstream forwarding."""
        response = {"jsonrpc": "2.0", "id": envelope.id, "result": {}}
        seq, call_id, correlation_id = self._next_ids()
        self._record_log(
            seq=seq,
            call_id=call_id,
            correlation_id=correlation_id,
            jsonrpc_id=envelope.id,
            transport=transport,
            method=envelope.method,
            tool_name=None,
            status="succeeded",
            request_digest=request_digest,
            response_digest=_sha256_digest(_canonical_json_bytes(response)),
        )
        return response

    def _authorize_and_validate_tool_call(
        self,
        envelope: JsonRpcEnvelope,
        canonical_params: dict[str, Any],
        transport: str,
        request_digest: str,
        tool_name: str | None,
    ) -> None:
        """Enforce explicit tool allowlist (ignoring readOnlyHint) and argument safety."""
        if not tool_name or tool_name not in self.config.allowed_tools:
            self._reject(
                exc=ToolAuthorizationError(f"Tool {tool_name!r} is not in allowed_tools"),
                error_code="tool_not_authorized",
                transport=transport,
                method=envelope.method,
                request_digest=request_digest,
                jsonrpc_id=envelope.id,
                tool_name=tool_name,
            )

        arguments = canonical_params.get("arguments", {})
        if not isinstance(arguments, dict) or _contains_unsafe_path(arguments):
            self._reject(
                exc=ToolProxyError("Tool arguments contain invalid type or unsafe path reference"),
                error_code="unsafe_tool_arguments",
                transport=transport,
                method=envelope.method,
                request_digest=request_digest,
                jsonrpc_id=envelope.id,
                tool_name=tool_name,
            )

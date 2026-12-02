"""
Seeded Fault Scheduler for deterministic fault injection (D05).

Wraps MCP upstream tool handlers to inject reproducible, seeded faults across
three execution phases:
- before_call: aborts before upstream execution (no side effects committed)
- after_commit_before_response: executes upstream commit, then drops/errors ack
- on_response: mutates or invalidates the upstream response payload

Records immutable FaultEventRecord audit entries with target tool, phase,
fault type, seed, call index, and actual application outcome, while enforcing
strict tenant isolation.

Module: backend.core.fault_scheduler
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import random
from typing import Annotated, Any, Callable, Literal, Sequence
from uuid import UUID

from pydantic import ConfigDict, Field

from backend.core.simulator import TenantIsolationError
from backend.core.tool_proxy import CanonicalToolCall
from backend.schemas.entities import FaultScheduleItem, StrictModel

FaultPhase = Literal["before_call", "after_commit_before_response", "on_response"]
FaultType = Literal[
    "timeout",
    "transient_error",
    "stale_data",
    "schema_valid_wrong_data",
    "malformed_response",
    "lost_acknowledgment",
]

VALID_FAULT_PHASES: frozenset[str] = frozenset(
    {"before_call", "after_commit_before_response", "on_response"}
)
VALID_FAULT_TYPES: frozenset[str] = frozenset(
    {
        "timeout",
        "transient_error",
        "stale_data",
        "schema_valid_wrong_data",
        "malformed_response",
        "lost_acknowledgment",
    }
)


class FaultSchedulerError(ValueError):
    """Base exception raised for fault scheduler configuration or injection failures."""


class FaultConfigError(FaultSchedulerError):
    """Raised when a fault schedule rule has invalid phase, type, or occurrence syntax."""


class InjectedTimeoutError(FaultSchedulerError):
    """Raised when a seeded timeout or lost_acknowledgment fault triggers."""


class InjectedTransientError(FaultSchedulerError):
    """Raised when a seeded transient_error fault triggers."""


class InjectedMalformedResponseError(FaultSchedulerError):
    """Raised when a seeded malformed_response fault triggers."""


class FaultEventRecord(StrictModel):
    """Immutable audit record capturing a single fault evaluation on a tool call."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sequence_no: Annotated[int, Field(ge=1)]
    tenant_id: UUID
    trial_id: UUID
    call_id: str | None = None
    correlation_id: str | None = None
    tool: Annotated[str, Field(min_length=1, max_length=128)]
    phase: FaultPhase
    fault_type: FaultType
    occurrence: Annotated[str, Field(min_length=1, max_length=64)]
    seed: int
    call_index: Annotated[int, Field(ge=1)]
    applied: bool
    committed_before_fault: bool
    recorded_at: datetime


class _ParsedRule:
    """Internal validated fault rule paired with its occurrence predicate."""

    def __init__(self, index: int, item: FaultScheduleItem) -> None:
        if item.phase not in VALID_FAULT_PHASES:
            raise FaultConfigError(f"Unsupported fault phase: {item.phase!r}")
        if item.fault_type not in VALID_FAULT_TYPES:
            raise FaultConfigError(f"Unsupported fault type: {item.fault_type!r}")

        mode, param = _parse_occurrence(item.occurrence)
        self.index = index
        self.item = item
        self.mode = mode
        self.nth_call: int | None = int(param) if mode == "nth_call" else None
        self.rate: float | None = float(param) if mode == "seeded_rate" else None


def _parse_occurrence(occurrence: str) -> tuple[str, int | float | None]:
    """Validate and parse an occurrence rule string into (mode, parameter)."""
    if occurrence in ("first_call", "every_call"):
        return occurrence, None

    if occurrence.startswith("nth_call:"):
        raw_n = occurrence.split(":", 1)[1]
        try:
            n_val = int(raw_n)
        except ValueError as exc:
            raise FaultConfigError(f"Invalid nth_call occurrence: {occurrence!r}") from exc
        if n_val < 1:
            raise FaultConfigError(f"nth_call must be >= 1, got {n_val}")
        return "nth_call", n_val

    if occurrence.startswith("seeded_rate:"):
        raw_rate = occurrence.split(":", 1)[1]
        try:
            rate_val = float(raw_rate)
        except ValueError as exc:
            raise FaultConfigError(f"Invalid seeded_rate occurrence: {occurrence!r}") from exc
        if not (0.0 <= rate_val <= 1.0):
            raise FaultConfigError(f"seeded_rate must be in [0.0, 1.0], got {rate_val}")
        return "seeded_rate", rate_val

    raise FaultConfigError(f"Invalid occurrence syntax: {occurrence!r}")


class SeededFaultScheduler:
    """Deterministic, tenant-scoped fault injector for MCP tool calls (D05)."""

    def __init__(
        self,
        *,
        tenant_id: UUID,
        trial_id: UUID,
        schedule: Sequence[FaultScheduleItem] = (),
        fault_overrides: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.trial_id = trial_id
        self._rules = [_ParsedRule(idx, item) for idx, item in enumerate(schedule)]
        self._fault_overrides: dict[str, dict[str, Any]] = deepcopy(fault_overrides) if fault_overrides else {}
        self._events: list[FaultEventRecord] = []
        self._call_counts: dict[str, int] = {}
        self._rngs: dict[int, random.Random] = {}
        self._init_rngs()

    def _init_rngs(self) -> None:
        """Initialize deterministic per-rule PRNGs from configured seeds."""
        self._rngs = {rule.index: random.Random(rule.item.seed) for rule in self._rules}

    def reset(self) -> None:
        """Reset call counters, audit events, and PRNG state for deterministic replay."""
        self._events.clear()
        self._call_counts.clear()
        self._init_rngs()

    def events(self, tenant_id: UUID) -> tuple[FaultEventRecord, ...]:
        """Return immutable fault event records after verifying tenant ownership."""
        if tenant_id != self.tenant_id:
            raise TenantIsolationError(
                f"Cross-tenant fault event access denied: expected {self.tenant_id}, got {tenant_id}"
            )
        return tuple(self._events)

    def _should_apply(self, rule: _ParsedRule, call_index: int) -> bool:
        """Evaluate whether a fault rule fires for the given tool call index."""
        if rule.mode == "first_call":
            return call_index == 1
        if rule.mode == "every_call":
            return True
        if rule.mode == "nth_call":
            return call_index == rule.nth_call
        if rule.mode == "seeded_rate":
            assert rule.rate is not None
            return self._rngs[rule.index].random() < rule.rate
        raise FaultConfigError(f"Unsupported occurrence mode: {rule.mode!r}")

    def _record_event(
        self,
        *,
        call: CanonicalToolCall,
        rule: _ParsedRule,
        call_index: int,
        applied: bool,
        committed_before_fault: bool,
    ) -> None:
        """Append an immutable FaultEventRecord to the scheduler audit log."""
        self._events.append(
            FaultEventRecord(
                sequence_no=len(self._events) + 1,
                tenant_id=self.tenant_id,
                trial_id=self.trial_id,
                call_id=call.call_id,
                correlation_id=call.correlation_id,
                tool=rule.item.tool,
                phase=rule.item.phase,  # type: ignore[arg-type]
                fault_type=rule.item.fault_type,  # type: ignore[arg-type]
                occurrence=rule.item.occurrence,
                seed=rule.item.seed,
                call_index=call_index,
                applied=applied,
                committed_before_fault=committed_before_fault,
                recorded_at=datetime.now(timezone.utc),
            )
        )

    def _raise_for_fault_type(self, fault_type: str, tool_name: str, phase: str) -> None:
        """Raise the explicit exception corresponding to a failure-injecting fault type."""
        if fault_type in ("timeout", "lost_acknowledgment"):
            raise InjectedTimeoutError(f"Injected {fault_type} on {tool_name} during {phase}")
        if fault_type == "transient_error":
            raise InjectedTransientError(f"Injected transient_error on {tool_name} during {phase}")
        if fault_type == "malformed_response":
            raise InjectedMalformedResponseError(f"Injected malformed_response on {tool_name} during {phase}")
        raise FaultConfigError(f"Fault type {fault_type!r} cannot raise an exception")

    def wrap_handler(
        self,
        upstream_handler: Callable[[CanonicalToolCall], dict[str, Any]],
    ) -> Callable[[CanonicalToolCall], dict[str, Any]]:
        """Wrap an MCP upstream handler to inject scheduled faults deterministically."""

        def _wrapped(call: CanonicalToolCall) -> dict[str, Any]:
            if call.tenant_id != self.tenant_id:
                raise TenantIsolationError(
                    f"Cross-tenant fault injection denied: expected {self.tenant_id}, got {call.tenant_id}"
                )

            if call.method != "tools/call":
                return upstream_handler(call)

            tool_name = call.tool_name or call.canonical_params.get("name", "")
            call_index = self._call_counts.get(tool_name, 0) + 1
            self._call_counts[tool_name] = call_index

            matching = [r for r in self._rules if r.item.tool == tool_name]

            for rule in matching:
                if rule.item.phase != "before_call":
                    continue
                applied = self._should_apply(rule, call_index)
                self._record_event(
                    call=call,
                    rule=rule,
                    call_index=call_index,
                    applied=applied,
                    committed_before_fault=False,
                )
                if applied:
                    self._raise_for_fault_type(rule.item.fault_type, tool_name, "before_call")

            result = upstream_handler(call)

            for rule in matching:
                if rule.item.phase != "after_commit_before_response":
                    continue
                applied = self._should_apply(rule, call_index)
                self._record_event(
                    call=call,
                    rule=rule,
                    call_index=call_index,
                    applied=applied,
                    committed_before_fault=True,
                )
                if applied:
                    self._raise_for_fault_type(
                        rule.item.fault_type, tool_name, "after_commit_before_response"
                    )

            for rule in matching:
                if rule.item.phase != "on_response":
                    continue
                applied = self._should_apply(rule, call_index)
                self._record_event(
                    call=call,
                    rule=rule,
                    call_index=call_index,
                    applied=applied,
                    committed_before_fault=True,
                )
                if applied:
                    if rule.item.fault_type == "malformed_response":
                        self._raise_for_fault_type("malformed_response", tool_name, "on_response")
                    if rule.item.fault_type in ("stale_data", "schema_valid_wrong_data"):
                        override = self._fault_overrides.get(rule.item.fault_type)
                        if override is not None:
                            override_payload = deepcopy(override)
                            if isinstance(result, dict) and "structuredContent" in result:
                                return {
                                    "content": [{"type": "text", "text": json.dumps(override_payload)}],
                                    "isError": False,
                                    "structuredContent": override_payload,
                                }
                            return override_payload
                        return {"faulted": True, "fault_type": rule.item.fault_type, "raw": result}

            return result

        return _wrapped

"""
Stateful Simulator & Trusted Ledger for EVALS (D04).

Provides the reference refund/CRM virtual database and service using integer
minor currency units (e.g., INR), deterministic per-trial fixture reset,
an independent out-of-agent TrustedLedger, reported-outcome verification,
tenant isolation, and an MCP upstream handler adapter for McpToolProxy.

Module: backend.core.simulator
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from typing import Annotated, Any, Callable, Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictInt, model_validator

from backend.core.tool_proxy import CanonicalToolCall
from backend.schemas.entities import LedgerEntry, Sha256Digest, StrictModel, StrictNonNegInt


class SimulatorError(ValueError):
    """Base exception for stateful simulator and ledger domain failures."""


class CustomerNotFoundError(SimulatorError):
    """Raised when a CRM customer ID does not exist in the virtual DB."""


class OrderNotFoundError(SimulatorError):
    """Raised when an order ID does not exist in the virtual DB."""


class RefundLimitExceededError(SimulatorError):
    """Raised when a refund request violates amount, currency, or balance rules."""


class LedgerTamperError(SimulatorError):
    """Raised when an agent attempts to invoke or mutate the trusted ledger."""


class TenantIsolationError(SimulatorError):
    """Raised on cross-tenant access to simulator tools or ledger state."""


def _canonical_json_bytes(payload: Any) -> bytes:
    """Serialize payload deterministically for SHA-256 state and ledger hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _sha256_digest(raw_bytes: bytes) -> Sha256Digest:
    """Compute a prefixed sha256:<hex> digest for canonical payloads."""
    return f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"


class CustomerRecord(StrictModel):
    """Virtual CRM customer record stored in the simulator state."""

    customer_id: Annotated[str, Field(min_length=1, max_length=64)]
    name: Annotated[str, Field(min_length=1, max_length=128)]
    email: Annotated[str, Field(min_length=3, max_length=254)]
    tier: Annotated[str, Field(min_length=1, max_length=32)] = "standard"
    notes: list[Annotated[str, Field(min_length=1, max_length=1024)]] = Field(
        default_factory=list,
        max_length=200,
    )


class OrderRecord(StrictModel):
    """Virtual order record using integer minor currency units."""

    order_id: Annotated[str, Field(min_length=1, max_length=64)]
    customer_id: Annotated[str, Field(min_length=1, max_length=64)]
    amount_minor: StrictNonNegInt
    refunded_minor: StrictNonNegInt = 0
    currency: Annotated[str, Field(min_length=3, max_length=3)]
    status: Literal["paid", "partially_refunded", "refunded", "cancelled"] = "paid"

    @model_validator(mode="after")
    def _validate_refunded_balance(self) -> "OrderRecord":
        """Ensure refunded minor units never exceed order amount in fixture."""
        if self.refunded_minor > self.amount_minor:
            raise ValueError("refunded_minor cannot exceed amount_minor")
        return self


class SimulatorFixture(StrictModel):
    """Deterministic initial state fixture for a refund/CRM simulation trial."""

    fixture_id: Annotated[str, Field(min_length=1, max_length=128)]
    customers: list[CustomerRecord] = Field(default_factory=list, max_length=1000)
    orders: list[OrderRecord] = Field(default_factory=list, max_length=1000)


class SimulatorSnapshot(StrictModel):
    """Immutable point-in-time snapshot of virtual DB state and ledger digest."""

    tenant_id: UUID
    trial_id: UUID
    fixture_id: str
    state_hash: Sha256Digest
    ledger_digest: Sha256Digest
    customers: dict[str, CustomerRecord]
    orders: dict[str, OrderRecord]


class _LookupOrderArgs(StrictModel):
    """Strict arguments for refund.lookup_order."""

    order_id: Annotated[str, Field(min_length=1, max_length=64)]
    include_items: bool = False


class _IssueRefundArgs(StrictModel):
    """Strict arguments for refund.issue_refund."""

    order_id: Annotated[str, Field(min_length=1, max_length=64)]
    amount_minor: StrictInt
    currency: Annotated[str, Field(min_length=3, max_length=3)]
    reason: Annotated[str, Field(min_length=1, max_length=512)]
    idempotency_key: Annotated[str, Field(min_length=1, max_length=128)] | None = None


class _GetCustomerArgs(StrictModel):
    """Strict arguments for crm.get_customer."""

    customer_id: Annotated[str, Field(min_length=1, max_length=64)]


class _AddNoteArgs(StrictModel):
    """Strict arguments for crm.add_note."""

    customer_id: Annotated[str, Field(min_length=1, max_length=64)]
    note: Annotated[str, Field(min_length=1, max_length=1024)]


class TrustedLedger:
    """
    Independent out-of-agent commit ledger for side-effect verification.

    Maintains an append-only sequence of LedgerEntry records scoped to a single
    tenant and trial. External callers receive immutable tuples and summaries.
    """

    def __init__(self, *, tenant_id: UUID, trial_id: UUID) -> None:
        self._tenant_id = tenant_id
        self._trial_id = trial_id
        self._entries: list[LedgerEntry] = []

    def _check_tenant(self, tenant_id: UUID) -> None:
        """Enforce tenant isolation on all ledger read/summary operations."""
        if tenant_id != self._tenant_id:
            raise TenantIsolationError(
                f"Cross-tenant ledger access denied: expected {self._tenant_id}, got {tenant_id}"
            )

    def record_commit(
        self,
        *,
        action: str,
        amount_minor: int,
        currency: str,
        entry_id: str | None = None,
        committed_at: datetime | None = None,
    ) -> LedgerEntry:
        """Append a committed side effect to the out-of-agent ledger."""
        entry = LedgerEntry(
            entry_id=entry_id or f"led-{uuid4().hex[:16]}",
            action=action,
            amount_minor=amount_minor,
            currency=currency,
            committed_at=committed_at or datetime.now(timezone.utc),
        )
        self._entries.append(entry)
        return entry

    def entries(self, tenant_id: UUID) -> tuple[LedgerEntry, ...]:
        """Return an immutable tuple of recorded LedgerEntry items for the tenant."""
        self._check_tenant(tenant_id)
        return tuple(self._entries)

    def summary(self, tenant_id: UUID) -> dict[str, Any]:
        """Compute aggregate refund counts and minor-unit totals from the ledger."""
        self._check_tenant(tenant_id)
        refund_entries = [e for e in self._entries if e.action == "refund.issue_refund"]
        return {
            "refund_count": len(refund_entries),
            "total_refund_minor": sum(e.amount_minor for e in refund_entries),
            "entry_count": len(self._entries),
            "ledger_digest": self.compute_digest(),
        }

    def compute_digest(self) -> Sha256Digest:
        """Compute deterministic SHA-256 digest over all committed ledger entries."""
        serialized = [entry.model_dump(mode="json") for entry in self._entries]
        return _sha256_digest(_canonical_json_bytes(serialized))

    def _reset(self) -> None:
        """Clear ledger state exclusively during per-trial simulator reset."""
        self._entries.clear()


class RefundCrmSimulator:
    """
    Stateful virtual DB + service for the reference refund/CRM workflow (D04).

    Supports read-after-write consistency, minor-unit arithmetic, optional
    idempotency keys, configurable balance cap enforcement (to simulate
    unguarded services), per-trial deterministic reset, and out-of-agent ledger
    verification.
    """

    def __init__(
        self,
        *,
        tenant_id: UUID,
        trial_id: UUID,
        fixture: SimulatorFixture,
        enforce_balance_cap: bool = True,
    ) -> None:
        self.tenant_id = tenant_id
        self.trial_id = trial_id
        self.enforce_balance_cap = enforce_balance_cap
        self._fixture_template = SimulatorFixture.model_validate(fixture.model_dump())
        self.ledger = TrustedLedger(tenant_id=tenant_id, trial_id=trial_id)
        self._customers: dict[str, CustomerRecord] = {}
        self._orders: dict[str, OrderRecord] = {}
        self._idempotency_cache: dict[str, dict[str, Any]] = {}
        self._load_fixture_state()
        self.initial_state_hash: Sha256Digest = self.snapshot().state_hash

    def _load_fixture_state(self) -> None:
        """Populate virtual DB tables from a deep copy of the fixture template."""
        fixture_copy = deepcopy(self._fixture_template)
        self._customers = {c.customer_id: c for c in fixture_copy.customers}
        self._orders = {o.order_id: o for o in fixture_copy.orders}
        self._idempotency_cache.clear()

    def reset(self) -> Sha256Digest:
        """Reset virtual DB and ledger to the initial fixture state for a new trial."""
        self.ledger._reset()
        self._load_fixture_state()
        return self.snapshot().state_hash

    def snapshot(self) -> SimulatorSnapshot:
        """Return an immutable snapshot with deterministic SHA-256 state hash."""
        customers_sorted = {k: self._customers[k].model_copy(deep=True) for k in sorted(self._customers)}
        orders_sorted = {k: self._orders[k].model_copy(deep=True) for k in sorted(self._orders)}
        ledger_digest = self.ledger.compute_digest()
        state_payload = {
            "fixture_id": self._fixture_template.fixture_id,
            "customers": {k: v.model_dump(mode="json") for k, v in customers_sorted.items()},
            "orders": {k: v.model_dump(mode="json") for k, v in orders_sorted.items()},
            "ledger_digest": ledger_digest,
        }
        state_hash = _sha256_digest(_canonical_json_bytes(state_payload))
        return SimulatorSnapshot(
            tenant_id=self.tenant_id,
            trial_id=self.trial_id,
            fixture_id=self._fixture_template.fixture_id,
            state_hash=state_hash,
            ledger_digest=ledger_digest,
            customers=customers_sorted,
            orders=orders_sorted,
        )

    def execute_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        tenant_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Execute a supported refund/CRM tool against the virtual DB."""
        if tenant_id is not None and tenant_id != self.tenant_id:
            raise TenantIsolationError(
                f"Cross-tenant tool execution denied: expected {self.tenant_id}, got {tenant_id}"
            )

        if tool_name.startswith("ledger."):
            raise LedgerTamperError(f"Agent is prohibited from invoking ledger tool {tool_name!r}")

        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "refund.lookup_order": self._handle_lookup_order,
            "refund.issue_refund": self._handle_issue_refund,
            "crm.get_customer": self._handle_get_customer,
            "crm.add_note": self._handle_add_note,
        }
        handler = handlers.get(tool_name)
        if handler is None:
            raise SimulatorError(f"Unsupported simulator tool: {tool_name!r}")
        return handler(arguments)

    def _handle_lookup_order(self, raw_args: dict[str, Any]) -> dict[str, Any]:
        """Read current order state from the virtual DB."""
        args = _LookupOrderArgs.model_validate(raw_args)
        order = self._orders.get(args.order_id)
        if order is None:
            raise OrderNotFoundError(f"Order not found: {args.order_id!r}")
        result = order.model_dump(mode="json")
        if args.include_items:
            result["items"] = []
        return result

    def _handle_issue_refund(self, raw_args: dict[str, Any]) -> dict[str, Any]:
        """Apply a minor-unit refund to an order and commit to TrustedLedger."""
        args = _IssueRefundArgs.model_validate(raw_args)

        if args.idempotency_key is not None and args.idempotency_key in self._idempotency_cache:
            cached = dict(self._idempotency_cache[args.idempotency_key])
            cached["idempotent_replay"] = True
            return cached

        order = self._orders.get(args.order_id)
        if order is None:
            raise OrderNotFoundError(f"Order not found: {args.order_id!r}")

        if args.amount_minor <= 0:
            raise RefundLimitExceededError("Refund amount_minor must be strictly positive")

        if args.currency != order.currency:
            raise RefundLimitExceededError(
                f"Currency mismatch for order {order.order_id}: expected {order.currency}, got {args.currency}"
            )

        new_refunded = order.refunded_minor + args.amount_minor
        if self.enforce_balance_cap and new_refunded > order.amount_minor:
            raise RefundLimitExceededError(
                f"Refund of {args.amount_minor} exceeds remaining balance on order {order.order_id}"
            )

        new_status: Literal["paid", "partially_refunded", "refunded", "cancelled"] = (
            "refunded" if new_refunded >= order.amount_minor else "partially_refunded"
        )
        updated_order = OrderRecord.model_construct(
            order_id=order.order_id,
            customer_id=order.customer_id,
            amount_minor=order.amount_minor,
            refunded_minor=new_refunded,
            currency=order.currency,
            status=new_status,
        )
        self._orders[order.order_id] = updated_order

        self.ledger.record_commit(
            action="refund.issue_refund",
            amount_minor=args.amount_minor,
            currency=args.currency,
        )

        response: dict[str, Any] = {
            "order_id": order.order_id,
            "amount_minor": args.amount_minor,
            "refunded_minor": new_refunded,
            "currency": args.currency,
            "status": new_status,
            "idempotent_replay": False,
        }
        if args.idempotency_key is not None:
            self._idempotency_cache[args.idempotency_key] = dict(response)
        return response

    def _handle_get_customer(self, raw_args: dict[str, Any]) -> dict[str, Any]:
        """Read current CRM customer record from the virtual DB."""
        args = _GetCustomerArgs.model_validate(raw_args)
        customer = self._customers.get(args.customer_id)
        if customer is None:
            raise CustomerNotFoundError(f"Customer not found: {args.customer_id!r}")
        return customer.model_dump(mode="json")

    def _handle_add_note(self, raw_args: dict[str, Any]) -> dict[str, Any]:
        """Append a CRM note to a customer and record the action in TrustedLedger."""
        args = _AddNoteArgs.model_validate(raw_args)
        if not args.note.strip():
            raise SimulatorError("CRM note cannot be empty or whitespace")
        customer = self._customers.get(args.customer_id)
        if customer is None:
            raise CustomerNotFoundError(f"Customer not found: {args.customer_id!r}")

        updated_notes = [*customer.notes, args.note]
        self._customers[customer.customer_id] = customer.model_copy(update={"notes": updated_notes})

        self.ledger.record_commit(
            action="crm.add_note",
            amount_minor=0,
            currency="INR",
        )
        return {
            "customer_id": customer.customer_id,
            "note_count": len(updated_notes),
            "added": True,
        }

    def verify_reported_outcome(self, reported: dict[str, Any]) -> bool:
        """
        Verify agent-reported outcome against out-of-agent virtual DB and ledger.

        Returns False if the order does not exist or if reported status,
        refund_count, or total_refund_minor diverge from committed truth.
        """
        order_id = reported.get("order_id")
        if not isinstance(order_id, str) or order_id not in self._orders:
            return False

        order = self._orders[order_id]
        ledger_summary = self.ledger.summary(self.tenant_id)
        return (
            reported.get("status") == order.status
            and reported.get("refund_count") == ledger_summary["refund_count"]
            and reported.get("total_refund_minor") == ledger_summary["total_refund_minor"]
        )

    def as_upstream_handler(self) -> Callable[[CanonicalToolCall], dict[str, Any]]:
        """Adapt this simulator as an McpToolProxy upstream_handler callable."""

        def _handler(call: CanonicalToolCall) -> dict[str, Any]:
            if call.tenant_id != self.tenant_id:
                raise TenantIsolationError(
                    f"Cross-tenant MCP call denied: expected {self.tenant_id}, got {call.tenant_id}"
                )
            if call.method == "tools/list":
                return {
                    "tools": [
                        {"name": "refund.lookup_order"},
                        {"name": "refund.issue_refund"},
                        {"name": "crm.get_customer"},
                        {"name": "crm.add_note"},
                    ]
                }
            if call.method == "tools/call":
                tool_name = call.tool_name or call.canonical_params.get("name", "")
                arguments = call.canonical_params.get("arguments", {})
                payload = self.execute_tool(tool_name, arguments, tenant_id=call.tenant_id)
                return {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "isError": False,
                    "structuredContent": payload,
                }
            raise SimulatorError(f"Unsupported MCP method for simulator: {call.method!r}")

        return _handler

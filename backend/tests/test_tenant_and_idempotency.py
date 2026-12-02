"""
Tenant-scoping and idempotency primitive tests for Part 1.

Module: backend.tests.test_tenant_and_idempotency
"""

from uuid import UUID
import pytest

from backend.core.idempotency import (
    IdempotencyConflictError,
    IdempotencyStore,
    compute_request_hash,
    validate_idempotency_key,
)
from backend.core.tenancy import TenantContext, TenantIsolationError, assert_tenant_scope

TENANT_A = UUID("11111111-1111-4111-8111-111111111111")
TENANT_B = UUID("22222222-2222-4222-8222-222222222222")


def test_assert_tenant_scope_allows_matching_tenant() -> None:
    """Matching tenant context and resource tenant_id must succeed."""
    ctx = TenantContext(tenant_id=TENANT_A, actor_id=UUID("33333333-3333-4333-8333-333333333333"))
    assert_tenant_scope(ctx, TENANT_A)


def test_assert_tenant_scope_blocks_cross_tenant_access() -> None:
    """Mismatched tenant_id must raise TenantIsolationError."""
    ctx = TenantContext(tenant_id=TENANT_A, actor_id=UUID("33333333-3333-4333-8333-333333333333"))
    with pytest.raises(TenantIsolationError):
        assert_tenant_scope(ctx, TENANT_B)


def test_validate_idempotency_key_rejects_empty_or_oversized() -> None:
    """Idempotency keys must be non-empty and <= 128 chars."""
    assert validate_idempotency_key("idem-key-12345") == "idem-key-12345"
    with pytest.raises(ValueError):
        validate_idempotency_key("")
    with pytest.raises(ValueError):
        validate_idempotency_key("x" * 129)


def test_compute_request_hash_is_deterministic_regardless_of_key_order() -> None:
    """Canonical JSON hashing must produce identical digests for reordered keys."""
    h1 = compute_request_hash({"b": 2, "a": 1})
    h2 = compute_request_hash({"a": 1, "b": 2})
    assert h1 == h2
    assert h1.startswith("sha256:")


def test_idempotency_store_replays_same_payload_and_rejects_mismatch() -> None:
    """Reusing a key with identical payload replays cached response; different payload raises conflict."""
    store = IdempotencyStore()
    key = "req-001"
    payload_one = {"name": "refund-agent"}
    payload_two = {"name": "other-agent"}

    cached = store.check_or_reserve(TENANT_A, key, payload_one)
    assert cached is None

    store.save_response(TENANT_A, key, payload_one, status_code=201, body={"id": "proj-1"})
    replayed = store.check_or_reserve(TENANT_A, key, payload_one)
    assert replayed is not None
    assert replayed.status_code == 201
    assert replayed.body == {"id": "proj-1"}

    with pytest.raises(IdempotencyConflictError):
        store.check_or_reserve(TENANT_A, key, payload_two)


def test_idempotency_keys_are_tenant_scoped() -> None:
    """Same idempotency key across two different tenants must not collide."""
    store = IdempotencyStore()
    key = "shared-key-001"
    store.save_response(TENANT_A, key, {"x": 1}, status_code=201, body={"tenant": "A"})

    assert store.check_or_reserve(TENANT_B, key, {"x": 2}) is None

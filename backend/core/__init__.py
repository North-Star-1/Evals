"""
Core cross-cutting primitives for EVALS backend.

Module: backend.core
"""

from backend.core.idempotency import (
    IdempotencyConflictError,
    IdempotencyRecord,
    IdempotencyStore,
    compute_request_hash,
    validate_idempotency_key,
)
from backend.core.tenancy import (
    TenantContext,
    TenantIsolationError,
    assert_tenant_scope,
)

__all__ = [
    "IdempotencyConflictError",
    "IdempotencyRecord",
    "IdempotencyStore",
    "TenantContext",
    "TenantIsolationError",
    "assert_tenant_scope",
    "compute_request_hash",
    "validate_idempotency_key",
]

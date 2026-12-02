"""
Tenant-scoping and isolation enforcement primitives.

Module: backend.core.tenancy
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TenantIsolationError(PermissionError):
    """Raised when an actor attempts to access or mutate another tenant's resource."""


class TenantContext(BaseModel):
    """Authenticated request context bound to a single tenant and actor."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    actor_id: UUID


def assert_tenant_scope(ctx: TenantContext, resource_tenant_id: UUID) -> None:
    """Verify the resource belongs to the authenticated context's tenant."""
    if ctx.tenant_id != resource_tenant_id:
        raise TenantIsolationError("Cross-tenant resource access denied")

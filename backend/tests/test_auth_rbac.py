"""
Authentication, RBAC, and leased worker identity tests for Part 2.

Module: backend.tests.test_auth_rbac
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest

from backend.core.auth import (
    AuthContext,
    AuthenticationError,
    AuthorizationError,
    Permission,
    Role,
    TokenService,
    assert_permission,
    redact_secret,
)
from backend.core.tenancy import TenantIsolationError, assert_tenant_scope

VECTORS_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part2-valid-vectors.json"
VALID_VECTORS = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


def _make_token_service() -> TokenService:
    """Create a TokenService instance configured with an ephemeral test signing secret."""
    return TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")


def test_actor_token_roundtrip_resolves_auth_context() -> None:
    """Issued actor bearer token must verify into an AuthContext with exact tenant, actor, and role."""
    svc = _make_token_service()
    actor = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(
        tenant_id=UUID(actor["tenant_id"]),
        actor_id=UUID(actor["actor_id"]),
        role=Role.DEVELOPER,
        ttl_seconds=300,
    )

    ctx = svc.verify_token(token)
    assert isinstance(ctx, AuthContext)
    assert ctx.tenant_id == UUID(actor["tenant_id"])
    assert ctx.actor_id == UUID(actor["actor_id"])
    assert ctx.role == Role.DEVELOPER
    assert ctx.worker_lease is None


def test_malformed_or_tampered_token_raises_authentication_error() -> None:
    """Missing, malformed, or signature-tampered tokens must fail closed with AuthenticationError."""
    svc = _make_token_service()
    actor = VALID_VECTORS["actors"]["admin"]
    token = svc.issue_actor_token(
        tenant_id=UUID(actor["tenant_id"]),
        actor_id=UUID(actor["actor_id"]),
        role=Role.ADMIN,
    )

    with pytest.raises(AuthenticationError):
        svc.verify_token("")
    with pytest.raises(AuthenticationError):
        svc.verify_token("not-a-valid-token")
    with pytest.raises(AuthenticationError):
        svc.verify_token(token + "tamper")


def test_expired_token_is_rejected() -> None:
    """Expired actor or worker tokens must be rejected with AuthenticationError."""
    svc = _make_token_service()
    actor = VALID_VECTORS["actors"]["admin"]
    expired_token = svc.issue_actor_token(
        tenant_id=UUID(actor["tenant_id"]),
        actor_id=UUID(actor["actor_id"]),
        role=Role.ADMIN,
        ttl_seconds=-10,
    )

    with pytest.raises(AuthenticationError):
        svc.verify_token(expired_token)


def test_rbac_permission_matrix_enforces_role_separation() -> None:
    """Only authorized roles may create projects/candidates; viewers and workers are blocked."""
    tenant_id = UUID(VALID_VECTORS["tenant_a"])
    actor_id = UUID(VALID_VECTORS["actors"]["admin"]["actor_id"])

    admin_ctx = AuthContext(tenant_id=tenant_id, actor_id=actor_id, role=Role.ADMIN)
    dev_ctx = AuthContext(tenant_id=tenant_id, actor_id=actor_id, role=Role.DEVELOPER)
    reviewer_ctx = AuthContext(tenant_id=tenant_id, actor_id=actor_id, role=Role.REVIEWER)
    viewer_ctx = AuthContext(tenant_id=tenant_id, actor_id=actor_id, role=Role.VIEWER)
    worker_ctx = AuthContext(tenant_id=tenant_id, actor_id=actor_id, role=Role.WORKER)

    assert_permission(admin_ctx, Permission.PROJECT_WRITE)
    assert_permission(dev_ctx, Permission.PROJECT_WRITE)
    assert_permission(dev_ctx, Permission.CANDIDATE_WRITE)
    assert_permission(reviewer_ctx, Permission.CONTRACT_APPROVE)
    assert_permission(viewer_ctx, Permission.PROJECT_READ)

    for forbidden_ctx in (viewer_ctx, worker_ctx, reviewer_ctx):
        with pytest.raises(AuthorizationError):
            assert_permission(forbidden_ctx, Permission.PROJECT_WRITE)
        with pytest.raises(AuthorizationError):
            assert_permission(forbidden_ctx, Permission.CANDIDATE_WRITE)


def test_leased_worker_identity_token_is_scoped_and_revocable() -> None:
    """Worker lease tokens bind to tenant/campaign/trial and become invalid once revoked."""
    svc = _make_token_service()
    lease = VALID_VECTORS["worker_lease"]

    token = svc.issue_worker_lease_token(
        tenant_id=UUID(lease["tenant_id"]),
        worker_id=lease["worker_id"],
        campaign_id=UUID(lease["campaign_id"]),
        trial_id=UUID(lease["trial_id"]),
        ttl_seconds=lease["ttl_seconds"],
    )

    ctx = svc.verify_token(token)
    assert ctx.role == Role.WORKER
    assert ctx.tenant_id == UUID(lease["tenant_id"])
    assert ctx.worker_lease is not None
    assert ctx.worker_lease.worker_id == lease["worker_id"]
    assert ctx.worker_lease.campaign_id == UUID(lease["campaign_id"])
    assert ctx.worker_lease.trial_id == UUID(lease["trial_id"])

    # Cross-tenant access using a worker lease must fail tenant isolation.
    with pytest.raises(TenantIsolationError):
        assert_tenant_scope(ctx.to_tenant_context(), UUID(VALID_VECTORS["tenant_b"]))

    # Revoking the lease immediately invalidates the token.
    svc.revoke_worker_lease(ctx.worker_lease.lease_id)
    with pytest.raises(AuthenticationError):
        svc.verify_token(token)


def test_redact_secret_masks_raw_tokens() -> None:
    """Secret redaction helper must never expose raw bearer tokens in logs or error payloads."""
    raw = "evals_tok_super_secret_value_123456"
    redacted = redact_secret(raw)
    assert raw not in redacted
    assert "[REDACTED" in redacted

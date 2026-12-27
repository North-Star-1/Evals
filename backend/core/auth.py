"""
Authentication, RBAC, leased worker identity tokens, and secret redaction.

Module: backend.core.auth
"""

from __future__ import annotations

import base64
from enum import Enum
import hashlib
import hmac
import json
import os
import time
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict

from backend.core.tenancy import TenantContext


class AuthenticationError(Exception):
    """Raised when a bearer token is missing, malformed, expired, or revoked."""


class AuthorizationError(PermissionError):
    """Raised when an authenticated actor lacks a required RBAC permission."""


class Role(str, Enum):
    """Control plane and execution RBAC roles."""

    ADMIN = "admin"
    DEVELOPER = "developer"
    REVIEWER = "reviewer"
    VIEWER = "viewer"
    WORKER = "worker"
    CI = "ci"


class Permission(str, Enum):
    """Fine-grained permissions enforced on control plane endpoints."""

    PROJECT_READ = "project:read"
    PROJECT_WRITE = "project:write"
    CANDIDATE_READ = "candidate:read"
    CANDIDATE_WRITE = "candidate:write"
    CONTRACT_READ = "contract:read"
    CONTRACT_WRITE = "contract:write"
    CONTRACT_APPROVE = "contract:approve"
    CAMPAIGN_READ = "campaign:read"
    CAMPAIGN_WRITE = "campaign:write"
    TENSOR_EXPORT = "tensor:export"
    TRIAL_REPORT = "trial:report"
    CI_VERIFY = "ci:verify"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.DEVELOPER: frozenset(
        {
            Permission.PROJECT_READ,
            Permission.PROJECT_WRITE,
            Permission.CANDIDATE_READ,
            Permission.CANDIDATE_WRITE,
            Permission.CONTRACT_READ,
            Permission.CONTRACT_WRITE,
            Permission.CAMPAIGN_READ,
            Permission.CAMPAIGN_WRITE,
            Permission.TENSOR_EXPORT,
        }
    ),
    Role.REVIEWER: frozenset(
        {
            Permission.PROJECT_READ,
            Permission.CANDIDATE_READ,
            Permission.CONTRACT_READ,
            Permission.CONTRACT_APPROVE,
            Permission.CAMPAIGN_READ,
        }
    ),
    Role.VIEWER: frozenset(
        {
            Permission.PROJECT_READ,
            Permission.CANDIDATE_READ,
            Permission.CONTRACT_READ,
            Permission.CAMPAIGN_READ,
        }
    ),
    Role.WORKER: frozenset({Permission.TRIAL_REPORT}),
    Role.CI: frozenset({Permission.CI_VERIFY}),
}


class WorkerLease(BaseModel):
    """Scoped, revocable identity lease bound to a single trial execution."""

    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    worker_id: str
    campaign_id: UUID
    trial_id: UUID
    expires_at: float


class AuthContext(BaseModel):
    """Verified authentication and authorization context for a request."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    actor_id: UUID
    role: Role
    worker_lease: WorkerLease | None = None

    def to_tenant_context(self) -> TenantContext:
        """Convert to a TenantContext for tenant-isolation checks."""
        return TenantContext(tenant_id=self.tenant_id, actor_id=self.actor_id)


def assert_permission(ctx: AuthContext, permission: Permission) -> None:
    """Verify the authenticated actor's role grants the required permission."""
    allowed = ROLE_PERMISSIONS.get(ctx.role, frozenset())
    if permission not in allowed:
        raise AuthorizationError(
            f"Role '{ctx.role.value}' lacks required permission '{permission.value}'"
        )


def redact_secret(value: str) -> str:
    """Return a non-reversible redacted marker for secrets/tokens in logs."""
    if not value:
        return "[REDACTED:empty]"
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return f"[REDACTED:{digest}]"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


class TokenService:
    """HMAC-SHA256 bearer token issuer and verifier for actors and worker leases."""

    def __init__(self, signing_secret: str | None = None) -> None:
        secret = signing_secret or os.environ.get("EVALS_TOKEN_SIGNING_SECRET", "")
        if not secret or len(secret) < 16:
            raise ValueError(
                "TokenService requires a signing_secret (>= 16 chars) or EVALS_TOKEN_SIGNING_SECRET"
            )
        self._secret = secret.encode("utf-8")
        self._revoked_leases: set[UUID] = set()

    def _sign(self, payload: dict[str, Any]) -> str:
        raw_payload = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        payload_b64 = _b64url_encode(raw_payload)
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = _b64url_encode(sig)
        return f"{payload_b64}.{sig_b64}"

    def issue_actor_token(
        self,
        tenant_id: UUID,
        actor_id: UUID,
        role: Role,
        ttl_seconds: int = 3600,
    ) -> str:
        """Issue a signed bearer token for a human/service actor."""
        if role == Role.WORKER:
            raise ValueError("Use issue_worker_lease_token for worker identities")
        now = time.time()
        payload = {
            "typ": "actor",
            "tenant_id": str(tenant_id),
            "actor_id": str(actor_id),
            "role": role.value,
            "iat": now,
            "exp": now + ttl_seconds,
        }
        return self._sign(payload)

    def issue_worker_lease_token(
        self,
        tenant_id: UUID,
        worker_id: str,
        campaign_id: UUID,
        trial_id: UUID,
        ttl_seconds: int = 300,
    ) -> str:
        """Issue a scoped, revocable leased identity token for a sandbox worker."""
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")
        now = time.time()
        lease_id = uuid4()
        actor_id = uuid5(NAMESPACE_URL, f"evals-worker:{tenant_id}:{worker_id}")
        payload = {
            "typ": "worker_lease",
            "tenant_id": str(tenant_id),
            "actor_id": str(actor_id),
            "role": Role.WORKER.value,
            "lease_id": str(lease_id),
            "worker_id": worker_id,
            "campaign_id": str(campaign_id),
            "trial_id": str(trial_id),
            "iat": now,
            "exp": now + ttl_seconds,
        }
        return self._sign(payload)

    def revoke_worker_lease(self, lease_id: UUID) -> None:
        """Immediately revoke a worker lease so future verification fails."""
        self._revoked_leases.add(lease_id)

    def verify_token(self, token: str) -> AuthContext:
        """Verify token signature, expiry, and revocation status."""
        if not isinstance(token, str) or "." not in token:
            raise AuthenticationError("Invalid or missing bearer token")

        parts = token.split(".")
        if len(parts) != 2:
            raise AuthenticationError("Malformed bearer token")

        payload_b64, sig_b64 = parts
        expected_sig = hmac.new(
            self._secret, payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        try:
            provided_sig = _b64url_decode(sig_b64)
        except Exception as exc:
            raise AuthenticationError("Malformed token signature") from exc

        if not hmac.compare_digest(expected_sig, provided_sig):
            raise AuthenticationError("Invalid token signature")

        try:
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception as exc:
            raise AuthenticationError("Malformed token payload") from exc

        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or time.time() >= exp:
            raise AuthenticationError("Bearer token has expired")

        try:
            tenant_id = UUID(payload["tenant_id"])
            actor_id = UUID(payload["actor_id"])
            role = Role(payload["role"])
        except Exception as exc:
            raise AuthenticationError("Invalid token claims") from exc

        worker_lease: WorkerLease | None = None
        if payload.get("typ") == "worker_lease":
            try:
                lease_id = UUID(payload["lease_id"])
                campaign_id = UUID(payload["campaign_id"])
                trial_id = UUID(payload["trial_id"])
                worker_id = str(payload["worker_id"])
            except Exception as exc:
                raise AuthenticationError("Invalid worker lease claims") from exc

            if lease_id in self._revoked_leases:
                raise AuthenticationError("Worker lease has been revoked")

            worker_lease = WorkerLease(
                lease_id=lease_id,
                worker_id=worker_id,
                campaign_id=campaign_id,
                trial_id=trial_id,
                expires_at=float(exp),
            )

        return AuthContext(
            tenant_id=tenant_id,
            actor_id=actor_id,
            role=role,
            worker_lease=worker_lease,
        )

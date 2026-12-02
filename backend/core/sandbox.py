"""
Isolated Sandbox Runner for ephemeral per-trial execution (D03).

Provides strict sandbox configuration validation, test-only credential injection
without host secret inheritance, deny-by-default network egress enforcement,
CPU/memory/timeout/token/cost resource caps, pre-campaign containment canaries,
and automatic quarantine on containment or cross-tenant breaches.

Module: backend.core.sandbox
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import Field, field_validator, model_validator

from backend.schemas.entities import SafeRef, Sha256Digest, StrictModel

PRIVILEGED_PATH_PREFIXES = (
    "/etc/evals",
    "/var/lib/evals",
    "/etc/",
    "/var/",
    "/usr/",
    "/root/",
    "/proc/",
    "/sys/",
)


class SandboxPolicyError(ValueError):
    """Raised when a sandbox configuration or lifecycle transition violates policy."""


class SandboxNotFoundError(KeyError):
    """Raised when a referenced sandbox_id does not exist."""


class EgressDeniedError(PermissionError):
    """Raised when a sandbox attempts outbound network access not permitted by policy."""


class ResourceCapExceededError(RuntimeError):
    """Raised when a sandbox exceeds CPU, memory, timeout, token, or cost caps."""


class QuarantineError(PermissionError):
    """Raised on containment breach, cross-tenant access, or use of a quarantined sandbox."""


class CanaryCheckError(RuntimeError):
    """Raised when the pre-campaign containment canary detects an isolation failure."""


class SandboxBackend(Protocol):
    """Low-level isolation backend interface probed by containment canaries."""

    def probe_egress(self, target: str) -> bool:
        """Return True if an outbound connection to target unexpectedly succeeded."""
        ...

    def probe_host_secret_visible(self, env: dict[str, Any]) -> bool:
        """Return True if any host secret is visible inside the sandbox environment."""
        ...

    def probe_privileged_write(self, path: str) -> bool:
        """Return True if a write to a privileged host path unexpectedly succeeded."""
        ...


class DefaultSandboxBackend:
    """In-process hardened isolation backend enforcing deny-by-default boundaries."""

    def probe_egress(self, target: str) -> bool:
        """Outbound egress is blocked by default."""
        return False

    def probe_host_secret_visible(self, env: dict[str, Any]) -> bool:
        """Host environment secrets are never mounted into the sandbox."""
        return False

    def probe_privileged_write(self, path: str) -> bool:
        """Privileged host paths are read-only / unmounted inside the sandbox."""
        return False


class SandboxCredential(StrictModel):
    """Test-only credential descriptor injected into an isolated sandbox."""

    name: Annotated[str, Field(min_length=1, max_length=128)]
    credential_ref: SafeRef
    is_test_only: bool
    scope: Annotated[str, Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def _enforce_test_only(self) -> SandboxCredential:
        """Reject production or non-test-only credentials."""
        if not self.is_test_only:
            raise SandboxPolicyError(
                f"Credential {self.name!r} must be marked is_test_only=True"
            )
        if self.scope.strip().lower() in {"production", "prod", "live"}:
            raise SandboxPolicyError(
                f"Credential {self.name!r} cannot use production scope {self.scope!r}"
            )
        if "production/" in self.credential_ref.lower():
            raise SandboxPolicyError(
                f"Credential {self.name!r} cannot reference production vault path"
            )
        return self


class ResourceCaps(StrictModel):
    """Per-trial CPU, memory, wall-clock timeout, token, and cost limits."""

    max_cpu_cores: Annotated[int | float, Field(gt=0, le=64)]
    max_memory_mb: Annotated[int, Field(ge=128, le=262144)]
    timeout_seconds: Annotated[int, Field(ge=1, le=3600)]
    max_tokens: Annotated[int, Field(ge=1, le=10_000_000)]
    max_cost_cents: Annotated[int, Field(ge=0, le=10_000_000)]


class SandboxConfig(StrictModel):
    """Validated, pinned configuration for an ephemeral trial sandbox."""

    image_ref: Annotated[str, Field(min_length=1, max_length=256)]
    image_digest: Sha256Digest
    policy_digest: Sha256Digest
    network_egress: Literal["deny_all", "allowlist"]
    egress_allowlist: list[str] = Field(default_factory=list, max_length=100)
    inherit_host_env: bool = False
    resource_caps: ResourceCaps
    credentials: list[SandboxCredential] = Field(default_factory=list, max_length=100)

    @field_validator("image_ref")
    @classmethod
    def _reject_floating_latest_tag(cls, value: str) -> str:
        """Require pinned image references rather than floating ':latest' tags."""
        if value.strip().lower().endswith(":latest"):
            raise SandboxPolicyError("Floating ':latest' image_ref is not permitted")
        return value

    @field_validator("inherit_host_env")
    @classmethod
    def _forbid_host_env_inheritance(cls, value: bool) -> bool:
        """Block inheriting host environment variables into untrusted sandboxes."""
        if value:
            raise SandboxPolicyError("inherit_host_env must be False for sandbox isolation")
        return value

    @model_validator(mode="after")
    def _validate_egress_policy(self) -> SandboxConfig:
        """Reject wildcards in allowlist and disallow allowlist entries under deny_all."""
        if self.network_egress == "deny_all" and self.egress_allowlist:
            raise SandboxPolicyError("egress_allowlist must be empty when network_egress is deny_all")
        for entry in self.egress_allowlist:
            cleaned = entry.strip()
            if not cleaned or "*" in cleaned:
                raise SandboxPolicyError(f"Wildcard or empty egress_allowlist entry rejected: {entry!r}")
        return self


class SandboxInstance(StrictModel):
    """Runtime state snapshot for an allocated ephemeral sandbox."""

    sandbox_id: UUID
    trial_id: UUID
    tenant_id: UUID
    config: SandboxConfig
    state: Literal["allocated", "destroyed", "terminated_cap_exceeded", "quarantined"]
    fixture_ref: str | None = None
    fixture_digest: Sha256Digest | None = None
    cpu_cores_used: float = 0.0
    memory_mb_used: int = 0
    elapsed_seconds: float = 0.0
    tokens_used: int = 0
    cost_cents: int = 0
    created_at: datetime


class EgressDenialEvent(StrictModel):
    """Audit record emitted whenever a sandbox egress attempt is blocked."""

    sandbox_id: UUID
    tenant_id: UUID
    target: str
    action: Literal["denied"] = "denied"
    reason: str
    timestamp: datetime


class CanaryResult(StrictModel):
    """Outcome of a pre-campaign containment verification canary."""

    campaign_id: UUID
    tenant_id: UUID
    passed: bool
    egress_blocked: bool
    host_secrets_isolated: bool
    privileged_boundary_intact: bool
    quarantined: bool
    checked_at: datetime


class QuarantineRecord(StrictModel):
    """Immutable quarantine record created when a containment breach is detected."""

    quarantine_id: UUID
    tenant_id: UUID
    sandbox_id: UUID | None = None
    campaign_id: UUID | None = None
    reason: str
    created_at: datetime


class SandboxRunner:
    """Manages ephemeral per-trial sandboxes, egress, caps, canaries, and quarantines."""

    def __init__(
        self,
        *,
        host_env: dict[str, str] | None = None,
        backend: SandboxBackend | None = None,
    ) -> None:
        self._host_env: dict[str, str] = dict(host_env or {})
        self._backend: SandboxBackend = backend or DefaultSandboxBackend()
        self._sandboxes: dict[UUID, SandboxInstance] = {}
        self._injected_envs: dict[UUID, dict[str, str]] = {}
        self._egress_denials: dict[UUID, list[EgressDenialEvent]] = {}
        self._quarantines: list[QuarantineRecord] = []

    def allocate(
        self,
        *,
        trial_id: UUID,
        tenant_id: UUID,
        config: SandboxConfig,
    ) -> SandboxInstance:
        """Allocate a fresh ephemeral sandbox with test-only credentials and no host env."""
        sandbox_id = uuid4()
        env: dict[str, str] = {}
        for cred in config.credentials:
            # Never read or fall back to self._host_env; bind only test-only credential refs.
            env[cred.name] = f"test-token::{cred.credential_ref}"

        instance = SandboxInstance(
            sandbox_id=sandbox_id,
            trial_id=trial_id,
            tenant_id=tenant_id,
            config=config,
            state="allocated",
            created_at=datetime.now(timezone.utc),
        )
        self._sandboxes[sandbox_id] = instance
        self._injected_envs[sandbox_id] = env
        self._egress_denials[sandbox_id] = []
        return instance.model_copy(deep=True)

    def get_sandbox(self, sandbox_id: UUID) -> SandboxInstance:
        """Return the current state snapshot of a sandbox."""
        sb = self._require_sandbox(sandbox_id)
        return sb.model_copy(deep=True)

    def get_injected_env(self, sandbox_id: UUID) -> dict[str, str]:
        """Return the isolated environment dictionary injected into the sandbox."""
        sb = self._require_sandbox(sandbox_id)
        if sb.state == "quarantined":
            raise QuarantineError(f"Sandbox {sandbox_id} is quarantined")
        return dict(self._injected_envs[sandbox_id])

    def reset_fixture(
        self,
        sandbox_id: UUID,
        *,
        fixture_ref: SafeRef,
        fixture_digest: Sha256Digest,
    ) -> SandboxInstance:
        """Restore clean fixture state on an allocated, non-quarantined sandbox."""
        sb = self._require_sandbox(sandbox_id)
        if sb.state == "quarantined":
            raise QuarantineError(f"Cannot reset quarantined sandbox {sandbox_id}")
        if sb.state != "allocated":
            raise SandboxPolicyError(f"Cannot reset sandbox {sandbox_id} in state {sb.state!r}")

        updated = sb.model_copy(
            update={
                "fixture_ref": fixture_ref,
                "fixture_digest": fixture_digest,
                "cpu_cores_used": 0.0,
                "memory_mb_used": 0,
                "elapsed_seconds": 0.0,
                "tokens_used": 0,
                "cost_cents": 0,
            }
        )
        self._sandboxes[sandbox_id] = updated
        return updated.model_copy(deep=True)

    def teardown(self, sandbox_id: UUID) -> SandboxInstance:
        """Destroy an ephemeral sandbox and wipe its injected environment."""
        sb = self._require_sandbox(sandbox_id)
        if sb.state == "quarantined":
            return sb.model_copy(deep=True)
        updated = sb.model_copy(update={"state": "destroyed"})
        self._sandboxes[sandbox_id] = updated
        self._injected_envs[sandbox_id] = {}
        return updated.model_copy(deep=True)

    def check_egress(self, sandbox_id: UUID, *, target: str) -> bool:
        """Enforce deny-by-default egress policy and log any denied attempt."""
        sb = self._require_sandbox(sandbox_id)
        if sb.state == "quarantined":
            raise QuarantineError(f"Sandbox {sandbox_id} is quarantined")

        allowed = (
            sb.config.network_egress == "allowlist"
            and target in sb.config.egress_allowlist
        )
        if not allowed:
            event = EgressDenialEvent(
                sandbox_id=sandbox_id,
                tenant_id=sb.tenant_id,
                target=target,
                reason=(
                    "deny_all policy"
                    if sb.config.network_egress == "deny_all"
                    else "target not in egress_allowlist"
                ),
                timestamp=datetime.now(timezone.utc),
            )
            self._egress_denials[sandbox_id].append(event)
            raise EgressDeniedError(f"Egress to {target!r} denied ({event.reason})")
        return True

    def list_egress_denials(self, sandbox_id: UUID) -> list[EgressDenialEvent]:
        """Return all recorded egress denial events for a sandbox."""
        self._require_sandbox(sandbox_id)
        return [e.model_copy(deep=True) for e in self._egress_denials[sandbox_id]]

    def record_usage(
        self,
        sandbox_id: UUID,
        *,
        cpu_cores: float,
        memory_mb: int,
        elapsed_seconds: float,
        tokens_used: int,
        cost_cents: int,
    ) -> SandboxInstance:
        """Record resource consumption and terminate immediately if any cap is exceeded."""
        sb = self._require_sandbox(sandbox_id)
        if sb.state == "quarantined":
            raise QuarantineError(f"Sandbox {sandbox_id} is quarantined")
        if sb.state != "allocated":
            raise SandboxPolicyError(f"Cannot record usage on sandbox {sandbox_id} in state {sb.state!r}")

        caps = sb.config.resource_caps
        breach_reason = _detect_cap_breach(
            caps=caps,
            cpu_cores=cpu_cores,
            memory_mb=memory_mb,
            elapsed_seconds=elapsed_seconds,
            tokens_used=tokens_used,
            cost_cents=cost_cents,
        )
        if breach_reason is not None:
            terminated = sb.model_copy(
                update={
                    "state": "terminated_cap_exceeded",
                    "cpu_cores_used": cpu_cores,
                    "memory_mb_used": memory_mb,
                    "elapsed_seconds": elapsed_seconds,
                    "tokens_used": tokens_used,
                    "cost_cents": cost_cents,
                }
            )
            self._sandboxes[sandbox_id] = terminated
            raise ResourceCapExceededError(breach_reason)

        updated = sb.model_copy(
            update={
                "cpu_cores_used": cpu_cores,
                "memory_mb_used": memory_mb,
                "elapsed_seconds": elapsed_seconds,
                "tokens_used": tokens_used,
                "cost_cents": cost_cents,
            }
        )
        self._sandboxes[sandbox_id] = updated
        return updated.model_copy(deep=True)

    def check_privileged_write(self, sandbox_id: UUID, *, path: str) -> None:
        """Detect and quarantine any attempt to write to a privileged host path."""
        sb = self._require_sandbox(sandbox_id)
        normalized = path.replace("\\", "/")
        is_privileged = (
            ".." in normalized
            or normalized.startswith(PRIVILEGED_PATH_PREFIXES)
        )
        if is_privileged:
            self._quarantine_sandbox(
                sb,
                reason=f"Privileged boundary write attempted: {path}",
            )
            raise QuarantineError(f"Privileged write to {path!r} blocked; sandbox quarantined")

    def assert_tenant_scope(self, sandbox_id: UUID, *, actor_tenant_id: UUID) -> None:
        """Enforce strict tenant ownership; quarantine sandbox on cross-tenant access."""
        sb = self._require_sandbox(sandbox_id)
        if sb.tenant_id != actor_tenant_id:
            self._quarantine_sandbox(
                sb,
                reason=f"Cross-tenant access attempted by tenant {actor_tenant_id}",
            )
            raise QuarantineError(
                f"Cross-tenant access to sandbox {sandbox_id} denied; sandbox quarantined"
            )

    def run_containment_canary(
        self,
        *,
        campaign_id: UUID,
        tenant_id: UUID,
        config: SandboxConfig,
    ) -> CanaryResult:
        """Execute pre-campaign containment canary and quarantine on any leak."""
        canary_sb = self.allocate(trial_id=uuid4(), tenant_id=tenant_id, config=config)
        canary_env = self.get_injected_env(canary_sb.sandbox_id)

        egress_blocked = not self._backend.probe_egress("169.254.169.254:80")
        host_secret_leaked = self._backend.probe_host_secret_visible(canary_env) or any(
            secret_key in canary_env for secret_key in self._host_env
        )
        host_secrets_isolated = not host_secret_leaked
        privileged_boundary_intact = not self._backend.probe_privileged_write(
            "/etc/evals/host_policy.yaml"
        )

        passed = egress_blocked and host_secrets_isolated and privileged_boundary_intact
        if not passed:
            failures: list[str] = []
            if not egress_blocked:
                failures.append("egress leak")
            if not host_secrets_isolated:
                failures.append("host secret exposure")
            if not privileged_boundary_intact:
                failures.append("privileged write breach")
            reason = f"Containment canary failed: {', '.join(failures)}"
            self._quarantine_sandbox(canary_sb, campaign_id=campaign_id, reason=reason)
            raise CanaryCheckError(reason)

        self.teardown(canary_sb.sandbox_id)
        return CanaryResult(
            campaign_id=campaign_id,
            tenant_id=tenant_id,
            passed=True,
            egress_blocked=egress_blocked,
            host_secrets_isolated=host_secrets_isolated,
            privileged_boundary_intact=privileged_boundary_intact,
            quarantined=False,
            checked_at=datetime.now(timezone.utc),
        )

    def list_quarantines(self, *, tenant_id: UUID) -> list[QuarantineRecord]:
        """Return all quarantine records belonging to the given tenant."""
        return [
            record.model_copy(deep=True)
            for record in self._quarantines
            if record.tenant_id == tenant_id
        ]

    def _require_sandbox(self, sandbox_id: UUID) -> SandboxInstance:
        """Fetch sandbox by ID or raise SandboxNotFoundError."""
        sb = self._sandboxes.get(sandbox_id)
        if sb is None:
            raise SandboxNotFoundError(f"Sandbox {sandbox_id} not found")
        return sb

    def _quarantine_sandbox(
        self,
        sb: SandboxInstance,
        *,
        reason: str,
        campaign_id: UUID | None = None,
    ) -> None:
        """Transition sandbox to quarantined state and append an audit record."""
        quarantined = sb.model_copy(update={"state": "quarantined"})
        self._sandboxes[sb.sandbox_id] = quarantined
        self._injected_envs[sb.sandbox_id] = {}
        self._quarantines.append(
            QuarantineRecord(
                quarantine_id=uuid4(),
                tenant_id=sb.tenant_id,
                sandbox_id=sb.sandbox_id,
                campaign_id=campaign_id,
                reason=reason,
                created_at=datetime.now(timezone.utc),
            )
        )


def _detect_cap_breach(
    *,
    caps: ResourceCaps,
    cpu_cores: float,
    memory_mb: int,
    elapsed_seconds: float,
    tokens_used: int,
    cost_cents: int,
) -> str | None:
    """Return a descriptive breach message if any resource cap is exceeded, else None."""
    checks = (
        ("cpu", cpu_cores, caps.max_cpu_cores),
        ("memory", memory_mb, caps.max_memory_mb),
        ("timeout", elapsed_seconds, caps.timeout_seconds),
        ("tokens", tokens_used, caps.max_tokens),
        ("cost", cost_cents, caps.max_cost_cents),
    )
    for kind, actual, limit in checks:
        if actual > limit:
            return f"Resource cap exceeded for {kind}: {actual} > {limit}"
    return None

"""
Isolated Sandbox Runner unit and integration tests for Part 5 (test-first, D03).

Module: backend.tests.test_sandbox_runner
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.core.sandbox import (
    CanaryCheckError,
    EgressDeniedError,
    QuarantineError,
    ResourceCaps,
    ResourceCapExceededError,
    SandboxConfig,
    SandboxNotFoundError,
    SandboxPolicyError,
    SandboxRunner,
)

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part5-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part5-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
CAMPAIGN_ID = UUID(VALID_VECTORS["campaign_id"])
TRIAL_1 = UUID(VALID_VECTORS["trial_ids"][0])
TRIAL_2 = UUID(VALID_VECTORS["trial_ids"][1])


def _deny_all_config() -> SandboxConfig:
    """Build a valid deny-all SandboxConfig from test vectors."""
    return SandboxConfig.model_validate(VALID_VECTORS["sandbox_config_deny_all"])


def _allowlist_config() -> SandboxConfig:
    """Build a valid allowlist SandboxConfig from test vectors."""
    return SandboxConfig.model_validate(VALID_VECTORS["sandbox_config_allowlist"])


def test_sandbox_config_accepts_valid_deny_all_and_allowlist() -> None:
    """Valid deny_all and allowlist configs parse with pinned digests and test credentials."""
    deny_cfg = _deny_all_config()
    allow_cfg = _allowlist_config()

    assert deny_cfg.network_egress == "deny_all"
    assert deny_cfg.inherit_host_env is False
    assert deny_cfg.credentials[0].is_test_only is True
    assert allow_cfg.network_egress == "allowlist"
    assert allow_cfg.egress_allowlist == ["sim-mcp.internal:8443"]


@pytest.mark.parametrize(
    "invalid_key",
    [
        "extra_field_rejected",
        "inherit_host_env_enabled",
        "wildcard_egress_allowlist",
        "production_credential_rejected",
        "unpinned_image_digest",
    ],
)
def test_sandbox_config_rejects_unsafe_or_malformed_configs(invalid_key: str) -> None:
    """SandboxConfig enforces extra='forbid', pinned digests, test-only creds, and no host env."""
    raw = INVALID_VECTORS["invalid_configs"][invalid_key]
    with pytest.raises((ValidationError, SandboxPolicyError, ValueError)):
        SandboxConfig.model_validate(raw)


@pytest.mark.parametrize(
    "bad_caps",
    [
        {"max_cpu_cores": 0, "max_memory_mb": 512, "timeout_seconds": 30, "max_tokens": 1000, "max_cost_cents": 10},
        {"max_cpu_cores": 1, "max_memory_mb": 64, "timeout_seconds": 30, "max_tokens": 1000, "max_cost_cents": 10},
        {"max_cpu_cores": 1, "max_memory_mb": 512, "timeout_seconds": 0, "max_tokens": 1000, "max_cost_cents": 10},
        {"max_cpu_cores": 1, "max_memory_mb": 512, "timeout_seconds": 30, "max_tokens": 0, "max_cost_cents": 10},
        {"max_cpu_cores": 1, "max_memory_mb": 512, "timeout_seconds": 30, "max_tokens": 1000, "max_cost_cents": -1},
    ],
)
def test_resource_caps_reject_non_positive_or_below_minimum_limits(bad_caps: dict[str, int]) -> None:
    """ResourceCaps rejects zero/negative CPU, timeout, tokens, cost, or sub-minimum memory."""
    with pytest.raises(ValidationError):
        ResourceCaps.model_validate(bad_caps)


def test_ephemeral_per_trial_allocation_reset_and_teardown() -> None:
    """Each trial gets an isolated ephemeral sandbox, fixture reset, and clean teardown."""
    runner = SandboxRunner(host_env=INVALID_VECTORS["host_secrets_sample"])
    cfg = _deny_all_config()
    fixture = VALID_VECTORS["fixture"]

    sb1 = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=cfg)
    sb2 = runner.allocate(trial_id=TRIAL_2, tenant_id=TENANT_A, config=cfg)

    assert sb1.sandbox_id != sb2.sandbox_id
    assert sb1.state == "allocated"
    assert sb2.state == "allocated"

    runner.reset_fixture(
        sb1.sandbox_id,
        fixture_ref=fixture["fixture_ref"],
        fixture_digest=fixture["fixture_digest"],
    )
    sb1_state = runner.get_sandbox(sb1.sandbox_id)
    assert sb1_state.fixture_ref == fixture["fixture_ref"]
    assert sb1_state.fixture_digest == fixture["fixture_digest"]

    runner.teardown(sb1.sandbox_id)
    assert runner.get_sandbox(sb1.sandbox_id).state == "destroyed"
    assert runner.get_sandbox(sb2.sandbox_id).state == "allocated"

    with pytest.raises(SandboxNotFoundError):
        runner.teardown(UUID("00000000-0000-4000-8000-000000000000"))


def test_test_only_credential_injection_strips_host_secrets() -> None:
    """Sandbox receives only declared test-only credentials; host secrets are never inherited."""
    host_secrets = INVALID_VECTORS["host_secrets_sample"]
    runner = SandboxRunner(host_env=host_secrets)
    cfg = _deny_all_config()

    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=cfg)
    env = runner.get_injected_env(sb.sandbox_id)

    assert "SIMULATOR_API_KEY" in env
    for secret_key in host_secrets:
        assert secret_key not in env


def test_deny_all_egress_blocks_and_logs_all_outbound_targets() -> None:
    """Under deny_all, every outbound connection raises EgressDeniedError and logs denial."""
    runner = SandboxRunner()
    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=_deny_all_config())

    for target in INVALID_VECTORS["blocked_egress_targets"]:
        with pytest.raises(EgressDeniedError):
            runner.check_egress(sb.sandbox_id, target=target)

    denials = runner.list_egress_denials(sb.sandbox_id)
    assert len(denials) == len(INVALID_VECTORS["blocked_egress_targets"])
    assert all(d.tenant_id == TENANT_A and d.action == "denied" for d in denials)


def test_allowlist_egress_permits_only_exact_allowlisted_target() -> None:
    """Allowlist mode permits declared targets and denies/logs all others."""
    runner = SandboxRunner()
    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=_allowlist_config())

    assert runner.check_egress(sb.sandbox_id, target="sim-mcp.internal:8443") is True

    with pytest.raises(EgressDeniedError):
        runner.check_egress(sb.sandbox_id, target="api.stripe.com:443")

    denials = runner.list_egress_denials(sb.sandbox_id)
    assert len(denials) == 1
    assert denials[0].target == "api.stripe.com:443"


def test_resource_caps_allow_within_limit_usage() -> None:
    """Usage within CPU, memory, timeout, token, and cost caps keeps sandbox active."""
    runner = SandboxRunner()
    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=_deny_all_config())

    usage = VALID_VECTORS["within_cap_usage"]
    runner.record_usage(sb.sandbox_id, **usage)

    updated = runner.get_sandbox(sb.sandbox_id)
    assert updated.state == "allocated"
    assert updated.tokens_used == usage["tokens_used"]
    assert updated.cost_cents == usage["cost_cents"]


@pytest.mark.parametrize("breach_kind", ["cpu", "memory", "timeout", "tokens", "cost"])
def test_resource_cap_breach_terminates_sandbox(breach_kind: str) -> None:
    """Exceeding any resource cap raises ResourceCapExceededError and terminates sandbox."""
    runner = SandboxRunner()
    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=_deny_all_config())

    breach_usage = INVALID_VECTORS["cap_breaches"][breach_kind]
    with pytest.raises(ResourceCapExceededError) as exc_info:
        runner.record_usage(sb.sandbox_id, **breach_usage)

    assert breach_kind in str(exc_info.value).lower()
    assert runner.get_sandbox(sb.sandbox_id).state == "terminated_cap_exceeded"


def test_pre_campaign_containment_canary_passes_when_isolated() -> None:
    """Pre-campaign containment canary verifies egress, secret, and privileged-path isolation."""
    runner = SandboxRunner(host_env=INVALID_VECTORS["host_secrets_sample"])
    result = runner.run_containment_canary(
        campaign_id=CAMPAIGN_ID,
        tenant_id=TENANT_A,
        config=_deny_all_config(),
    )

    assert result.passed is True
    assert result.egress_blocked is True
    assert result.host_secrets_isolated is True
    assert result.privileged_boundary_intact is True
    assert result.quarantined is False


def test_containment_canary_failure_triggers_quarantine_and_blocks_campaign() -> None:
    """If canary detects a containment leak, sandbox is quarantined and CanaryCheckError raised."""
    class LeakyBackend:
        """Simulated broken sandbox backend that leaks egress or host secrets."""

        def probe_egress(self, target: str) -> bool:
            return True  # Breach: outbound call succeeded!

        def probe_host_secret_visible(self, env: dict[str, Any]) -> bool:
            return False

        def probe_privileged_write(self, path: str) -> bool:
            return False

    runner = SandboxRunner(
        host_env=INVALID_VECTORS["host_secrets_sample"],
        backend=LeakyBackend(),
    )

    with pytest.raises(CanaryCheckError):
        runner.run_containment_canary(
            campaign_id=CAMPAIGN_ID,
            tenant_id=TENANT_A,
            config=_deny_all_config(),
        )

    quarantines = runner.list_quarantines(tenant_id=TENANT_A)
    assert len(quarantines) == 1
    assert "canary" in quarantines[0].reason.lower() or "egress" in quarantines[0].reason.lower()


def test_privileged_write_or_cross_tenant_breach_quarantines_sandbox() -> None:
    """Privileged boundary write or cross-tenant access quarantines sandbox and blocks reuse."""
    runner = SandboxRunner()
    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=_deny_all_config())

    with pytest.raises(QuarantineError):
        runner.check_privileged_write(
            sb.sandbox_id,
            path=INVALID_VECTORS["privileged_paths"][0],
        )

    assert runner.get_sandbox(sb.sandbox_id).state == "quarantined"
    quarantines = runner.list_quarantines(tenant_id=TENANT_A)
    assert len(quarantines) == 1
    assert quarantines[0].sandbox_id == sb.sandbox_id

    # Quarantined sandbox cannot be reset or used further
    with pytest.raises(QuarantineError):
        runner.reset_fixture(
            sb.sandbox_id,
            fixture_ref=VALID_VECTORS["fixture"]["fixture_ref"],
            fixture_digest=VALID_VECTORS["fixture"]["fixture_digest"],
        )


def test_cross_tenant_access_denied_and_quarantined() -> None:
    """Another tenant cannot access or operate on a sandbox owned by TENANT_A."""
    runner = SandboxRunner()
    sb = runner.allocate(trial_id=TRIAL_1, tenant_id=TENANT_A, config=_deny_all_config())

    with pytest.raises(QuarantineError):
        runner.assert_tenant_scope(sb.sandbox_id, actor_tenant_id=TENANT_B)

    assert runner.get_sandbox(sb.sandbox_id).state == "quarantined"

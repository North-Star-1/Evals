"""Part 17 browser-serving and tenant-scoped view API regression checks."""
import asyncio
from uuid import uuid4

import httpx

from backend.api.app import create_app
from backend.core.auth import Role, TokenService


def test_frontend_assets_and_tenant_scoped_views():
    tokens = TokenService(signing_secret="frontend-test-only-secret")
    tenant = uuid4()
    token = tokens.issue_actor_token(tenant, uuid4(), Role.ADMIN)
    foreign = tokens.issue_actor_token(uuid4(), uuid4(), Role.ADMIN)
    app = create_app(token_service=tokens)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            page = await client.get("/app/")
            assert page.status_code == 200
            assert 'id="contract-source"' in page.text
            assert "sha256-" in page.headers["Content-Security-Policy"]
            assert (await client.get("/app/src/app.js")).status_code == 200
            assert (await client.get("/app/vendor/yaml/index.js")).status_code == 200
            assert (await client.get("/projects")).status_code == 401
            headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "project"}
            assert (await client.get("/session", headers=headers)).json()["role"] == "admin"
            created = await client.post("/projects", headers=headers, json={
                "name": "Synthetic UI project", "adapter": "mcp-stdio",
                "isolation_policy": {"network_egress": "deny_all", "max_cpu_cores": 1,
                                     "max_memory_mb": 512, "timeout_seconds": 60},
                "credential_refs": ["test/credentials"], "fixture_versions": {"refund-simulator": "1"},
                "tool_inventory": ["refund.lookup_order"],
            })
            assert created.status_code == 201, created.text
            projects = (await client.get("/projects", headers=headers)).json()
            assert projects[0]["tool_inventory"] == ["refund.lookup_order"]
            assert (await client.get("/projects", headers={"Authorization": f"Bearer {foreign}"})).json() == []
            assert (await client.get("/contracts", headers=headers)).json() == []
            monitor = await client.get(f"/campaigns/{uuid4()}/monitor", headers=headers)
            assert monitor.status_code == 404
    asyncio.run(check())


def test_campaign_monitor_reports_budget_and_tenant_isolation():
    from backend.core.scheduler import CampaignScheduler
    from backend.core.contracts import compile_contract, approve_contract, submit_contract_for_review
    from backend.core.scheduler import SchedulerConfig
    from backend.core.tenancy import TenantIsolationError
    import pytest

    tenant = uuid4()
    contract = compile_contract(tenant_id=tenant, project_id=uuid4(), spec={
        "contract_slug": "ui-budget", "version": 1, "source_type": "manual_policy",
        "fixture_ref": "refund-simulator@1", "fixture_digest": "sha256:" + "a" * 64,
        "scenario": "Synthetic budget monitor", "fault_schedule": [],
        "invariants": [{"id": "cap", "expression": "ledger.total_refund_minor <= 500000", "severity": "critical"}],
        "sampling": {"planned_trials": 2, "strata": ["refund"]},
        "release_policy": {"critical_violation": "block", "max_noncritical_failure_rate": 0.05, "confidence": 0.95},
    })
    contract = approve_contract(submit_contract_for_review(contract), reviewer_id=uuid4())
    scheduler = CampaignScheduler(token_service=TokenService(signing_secret="frontend-test-only-secret"))
    campaign, _ = scheduler.create_campaign(
        tenant_id=tenant, project_id=contract.project_id, candidate_manifest_id=uuid4(),
        manifest_digest="sha256:" + "b" * 64, contract=contract,
        config=SchedulerConfig(max_spend_minor=1234),
    )
    monitor = scheduler.campaign_monitor(tenant_id=tenant, campaign_id=campaign.id)
    assert monitor["spend_minor"] == 0
    assert monitor["spend_cap_minor"] == 1234
    assert monitor["stop_reason"] is None
    with pytest.raises(TenantIsolationError):
        scheduler.campaign_monitor(tenant_id=uuid4(), campaign_id=campaign.id)


def test_static_assets_do_not_consume_api_rate_limit():
    from backend.core.rate_limit import RateLimitConfig
    app = create_app(
        token_service=TokenService(signing_secret="frontend-test-only-secret"),
        rate_limit_config=RateLimitConfig(ip_limit=1, ip_window_seconds=900),
    )
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for _ in range(3):
                assert (await client.get("/app/src/core.js")).status_code == 200
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/health")).status_code == 429
    asyncio.run(check())

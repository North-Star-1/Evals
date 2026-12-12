"""Dedicated-pool execution and API scope tests using a synthetic adapter."""
import asyncio
from dataclasses import replace
from threading import Event
from uuid import uuid4

import httpx
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.forensics import CapturePlan
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.tenancy import TenantIsolationError


class Adapter:
    model_id = "synthetic-model"
    revision = "a" * 40

    def __init__(self, **kwargs):
        pass

    def capture(self, *, layers, token_indices):
        return {"layer.0": [[1.0, 3.0]]}

    def clear_hooks(self):
        pass


@pytest.fixture
def configured():
    tenant = uuid4()
    service = ForensicsService({"synthetic": ForensicsTarget(
        tenant_id=tenant, model_id=Adapter.model_id, revision=Adapter.revision,
        rights=("observe", "instrument"), available_signals=("text", "activations"),
        adapter_factory=Adapter,
    )})
    plan = CapturePlan(
        tenant_id=tenant, model_id=Adapter.model_id, model_revision=Adapter.revision,
        approved=False, layers=[0], token_indices=[0], max_elements=2,
        retain_raw_tensors=False, retention_seconds=3600,
    )
    yield tenant, service, plan
    service.close()


def test_forensics_pool_runs_authorized_capture_and_expires_results(configured, monkeypatch):
    tenant, service, plan = configured
    job = service.submit(tenant_id=tenant, target_id="synthetic", mode="white_box",
                         kind="capture", plan=plan, prompt="Synthetic prompt")
    service._pool.submit(lambda: None).result(timeout=3)
    result = service.get(tenant, job)
    assert result["status"] == "completed"
    assert result["capture"]["summaries"]["layer.0"]["mean"] == 2
    assert result["capture"]["raw_tensors"] is None
    with pytest.raises(TenantIsolationError):
        service.get(uuid4(), job)
    import backend.core.forensics_service as module
    monkeypatch.setattr(module.time, "time", lambda: result["expires_at"] + 1)
    with pytest.raises(KeyError):
        service.get(tenant, job)
    assert job not in service._jobs


def test_forensics_api_enforces_identity_permission_and_idempotency(configured):
    tenant, service, plan = configured
    tokens = TokenService(signing_secret="forensics-api-test-only-secret")
    app = create_app(token_service=tokens, forensics_service=service)
    developer = tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    viewer = tokens.issue_actor_token(tenant, uuid4(), Role.VIEWER)
    foreign = tokens.issue_actor_token(uuid4(), uuid4(), Role.DEVELOPER)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/forensics/targets")).status_code == 401
            headers = {"Authorization": f"Bearer {developer}", "Idempotency-Key": "capture"}
            assert len((await client.get("/forensics/targets", headers=headers)).json()) == 1
            assert (await client.get("/forensics/targets", headers={"Authorization": f"Bearer {foreign}"})).json() == []
            capability = await client.post("/forensics/capabilities", headers=headers,
                                           json={"target_id": "synthetic", "mode": "black_box"})
            assert capability.json()["allowed_signals"] == []
            assert capability.json()["unavailable_signals"]["text"] == (
                "The approved adapter cannot collect this signal."
            )
            body = {"target_id": "synthetic", "mode": "white_box", "kind": "capture",
                    "plan": plan.model_dump(mode="json"), "prompt": "Synthetic prompt"}
            denied = await client.post("/forensics/jobs", json=body,
                                       headers={**headers, "Authorization": f"Bearer {viewer}"})
            assert denied.status_code == 403
            first = await client.post("/forensics/jobs", json=body, headers=headers)
            retry = await client.post("/forensics/jobs", json=body, headers=headers)
            assert first.status_code == 202, first.text
            assert retry.json() == first.json()
            job_id = first.json()["job_id"]
            service._pool.submit(lambda: None).result(timeout=3)
            completed = await client.get(f"/forensics/jobs/{job_id}", headers=headers)
            assert completed.json()["status"] == "completed"
            assert (await client.get(f"/forensics/jobs/{job_id}", headers={"Authorization": f"Bearer {foreign}"})).status_code == 403
            denied = await client.post("/forensics/jobs", json={**body, "mode": "black_box"},
                                       headers={**headers, "Idempotency-Key": "black-capture"})
            assert denied.status_code == 403
    asyncio.run(check())


def test_queued_capture_rechecks_approval_before_adapter_execution(configured):
    tenant, service, plan = configured
    started, release = Event(), Event()

    def occupy_pool():
        started.set()
        release.wait(timeout=3)

    blocker = service._pool.submit(occupy_pool)
    assert started.wait(timeout=3)
    try:
        job_id = service.submit(
            tenant_id=tenant, target_id="synthetic", mode="white_box", kind="capture",
            plan=plan, prompt="Synthetic prompt",
        )
        service.targets["synthetic"] = replace(service.targets["synthetic"], approved=False)
    finally:
        release.set()
    blocker.result(timeout=3)
    service._pool.submit(lambda: None).result(timeout=3)
    assert service.get(tenant, job_id)["status"] == "failed"

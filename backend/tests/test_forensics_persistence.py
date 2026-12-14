"""Phase 0 tests for SQLite-backed standalone forensics job persistence."""
from __future__ import annotations

import time
from uuid import uuid4

import pytest

from backend.core.forensics import CapturePlan
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.storage import ControlPlaneStore
from backend.core.tenancy import TenantIsolationError


class _StubAdapter:
    model_id = "stub-model"
    adapter_version = "stub-1"
    generation_settings = {"strategy": "greedy"}

    def __init__(self, *, revision: str, prompt: str, patch_prompt: str | None = None):
        self.revision = revision
        self.prompt = prompt
        self.patch_prompt = patch_prompt

    def clear_hooks(self):
        return None

    def capture(self, *, layers, token_indices):
        return {f"layer.{layer}": [[float(layer), 1.0] for _ in token_indices] for layer in layers}

    def generate(self, *, seed: int):
        return {"text": "ok", "usage": {"input_tokens": 1, "output_tokens": 1}}

    def executor(self, *, target_token: str):
        def execute(*, seed: int, intervention: dict | None):
            return {"score": 0.75 if intervention else 0.25}
        return execute


def _make_target(tenant_id, revision: str = "a" * 40) -> ForensicsTarget:
    return ForensicsTarget(
        tenant_id=tenant_id,
        model_id="stub-model",
        revision=revision,
        rights=("observe", "instrument", "intervene", "export_tensors"),
        available_signals=("text", "activations"),
        adapter_type=_StubAdapter,
        adapter_factory=lambda *, prompt, patch_prompt=None: _StubAdapter(
            revision=revision, prompt=prompt, patch_prompt=patch_prompt
        ),
    )


def _wait_for_completion(service: ForensicsService, tenant_id, job_id: str, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = service.get(tenant_id, job_id)
        if result["status"] in {"completed", "failed"}:
            return result
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not complete within {timeout}s")


def test_forensics_job_persists_across_service_restart(tmp_path):
    db_path = tmp_path / "forensics.db"
    tenant_id = uuid4()
    target = _make_target(tenant_id)

    store1 = ControlPlaneStore(db_path)
    service1 = ForensicsService({"stub": target}, store=store1)
    plan = CapturePlan(
        tenant_id=tenant_id,
        model_id="stub-model",
        model_revision="a" * 40,
        layers=[0],
        token_indices=[0],
        max_elements=1024,
        retention_seconds=60,
        approved=True,
    )
    job_id = service1.submit(
        tenant_id=tenant_id,
        target_id="stub",
        mode="white_box",
        kind="capture",
        plan=plan,
        prompt="hello",
    )
    completed = _wait_for_completion(service1, tenant_id, job_id)
    assert completed["status"] == "completed"
    service1.close()
    store1.close()

    # Simulate API/worker restart with a fresh ControlPlaneStore and ForensicsService.
    store2 = ControlPlaneStore(db_path)
    service2 = ForensicsService({"stub": target}, store=store2)
    try:
        reloaded = service2.get(tenant_id, job_id)
        assert reloaded["status"] == "completed"
        assert reloaded["capture"]["model_id"] == "stub-model"
        assert reloaded["capture"]["model_revision"] == "a" * 40
        assert reloaded["capture"]["summaries"]
    finally:
        service2.close()
        store2.close()


def test_forensics_job_ttl_expiry_and_tenant_isolation(tmp_path):
    db_path = tmp_path / "forensics_ttl.db"
    tenant_a = uuid4()
    tenant_b = uuid4()
    target = _make_target(tenant_a)

    store = ControlPlaneStore(db_path)
    service = ForensicsService({"stub": target}, store=store)
    try:
        plan = CapturePlan(
            tenant_id=tenant_a,
            model_id="stub-model",
            model_revision="a" * 40,
            layers=[0],
            token_indices=[0],
            max_elements=1024,
            retention_seconds=1,
            approved=True,
        )
        job_id = service.submit(
            tenant_id=tenant_a,
            target_id="stub",
            mode="white_box",
            kind="capture",
            plan=plan,
            prompt="hello",
        )
        _wait_for_completion(service, tenant_a, job_id)

        with pytest.raises(TenantIsolationError):
            service.get(tenant_b, job_id)

        time.sleep(1.15)
        with pytest.raises(KeyError):
            service.get(tenant_a, job_id)
        assert store.get_forensics_job(job_id) is None
    finally:
        service.close()
        store.close()

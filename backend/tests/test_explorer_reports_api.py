"""Part 18 artifact integrity, tenant access, and report snapshot regression tests."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.contracts import approve_contract, compile_contract, submit_contract_for_review
from backend.core.evidence import ArtifactStore
from backend.core.scheduler import CampaignScheduler
from backend.core.storage import ControlPlaneStore
from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import Evidence


@pytest.mark.parametrize("mode", ["valid", "tampered-digest", "wrong-trial", "wrong-evidence", "cross-tenant"])
def test_explorer_checks_artifacts_and_tenant(monkeypatch, mode):
    tenant, trial = uuid4(), uuid4()
    tokens = TokenService(signing_secret="test-explorer-signing-secret")
    artifacts = ArtifactStore()
    stored = artifacts.put_artifact(tenant, "synthetic/trace.json", {
        "trial_id": str(uuid4() if mode == "wrong-trial" else trial),
        "tenant_id": str(tenant),
        "tool_trace": [], "fault_events": [], "verification": {},
        "password": "synthetic-secret",
        "tool_arguments": [{"arguments": {"note": "private-note"}}],
        "recorded_tool_exchanges": [{"response": {"text": "private-result"}}],
    }, redact=False)
    evidence = Evidence(
        id=uuid4(), tenant_id=tenant, trial_id=uuid4() if mode == "wrong-evidence" else trial, trace_ref=stored.ref,
        initial_state_hash=stored.digest, final_state_hash=stored.digest,
        ledger_entries=[], verification_passed=False,
        artifact_digest="sha256:" + "0" * 64 if mode == "tampered-digest" else stored.digest,
        created_at=datetime.now(timezone.utc),
    )

    def get_evidence(self, *, tenant_id, trial_id):
        if tenant_id != tenant:
            raise TenantIsolationError("Cross-tenant read denied")
        assert trial_id == trial
        return evidence

    monkeypatch.setattr(CampaignScheduler, "get_trial_evidence", get_evidence)
    app = create_app(token_service=tokens, artifact_store=artifacts)
    actor_tenant = uuid4() if mode == "cross-tenant" else tenant
    token = tokens.issue_actor_token(actor_tenant, uuid4(), Role.VIEWER)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = f"/trials/{trial}/explorer"
            assert (await client.get(path)).status_code == 401
            result = await client.get(path, headers={"Authorization": f"Bearer {token}"})
            expected = {"valid": 200, "tampered-digest": 422, "wrong-trial": 422, "wrong-evidence": 422, "cross-tenant": 403}[mode]
            assert result.status_code == expected, result.text
            if mode == "valid":
                assert result.json()["trace"]["password"] == "[REDACTED]"
                assert "private-note" not in result.text and "private-result" not in result.text
                for field in ("tool_arguments", "recorded_tool_exchanges"):
                    summary = result.json()["trace"][field]
                    assert summary["count"] == 1 and summary["omission_reason"]
                assert result.json()["stateComparison"] is None
                assert result.json()["evidence"]["artifact_digest"] == stored.digest
    asyncio.run(check())


@pytest.mark.parametrize("retention_state", ["missing", "expired"])
def test_release_report_uses_decision_time_snapshot_and_tenant_scope(monkeypatch, retention_state):
    tenant, campaign_id = uuid4(), uuid4()
    tokens = TokenService(signing_secret="test-reports-signing-secret")
    contract = compile_contract(tenant_id=tenant, project_id=uuid4(), spec={
        "contract_slug": "report-snapshot", "version": 1, "source_type": "manual_policy",
        "fixture_ref": "refund-simulator@1", "fixture_digest": "sha256:" + "a" * 64,
        "scenario": "Synthetic release report", "fault_schedule": [],
        "invariants": [{"id": "cap", "expression": "ledger.total_refund_minor <= 500000", "severity": "critical"}],
        "sampling": {"planned_trials": 60, "strata": ["refund"]},
        "release_policy": {"critical_violation": "block", "max_noncritical_failure_rate": 0.05, "confidence": 0.95},
    })
    contract = approve_contract(submit_contract_for_review(contract), reviewer_id=uuid4())
    candidate = {"tenant_id": str(tenant), "commit_sha": "a" * 40, "model_revision": "synthetic@1"}
    digest = "sha256:" + hashlib.sha256(json.dumps(candidate, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    campaign = SimpleNamespace(
        contract_id=contract.id, candidate_manifest_id=uuid4(), manifest_digest=digest,
    )
    trials = [SimpleNamespace(id=uuid4(), stratum="refund", job_status="completed", result="pass") for _ in range(60)]
    monkeypatch.setattr(CampaignScheduler, "get_campaign", lambda self, **kwargs: campaign)
    monkeypatch.setattr(CampaignScheduler, "list_trials", lambda self, **kwargs: trials)
    monkeypatch.setattr(CampaignScheduler, "get_trial_evidence", lambda self, **kwargs: None)
    monkeypatch.setattr(ControlPlaneStore, "get_contract", lambda self, key: contract)
    monkeypatch.setattr(ControlPlaneStore, "get_candidate", lambda self, key: candidate)
    artifacts = ArtifactStore()
    if retention_state == "expired":
        import backend.core.evidence as evidence_module
        old = datetime.now(timezone.utc) - timedelta(days=31)
        class OldClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return old
        with monkeypatch.context() as clock:
            clock.setattr(evidence_module, "datetime", OldClock)
            stored = artifacts.put_artifact(tenant, "synthetic/expired.json", {"trial": "expired"})
        retained = {
            trial.id: Evidence(
                id=uuid4(), tenant_id=tenant, trial_id=trial.id, trace_ref=stored.ref,
                initial_state_hash=stored.digest, final_state_hash=stored.digest,
                artifact_digest=stored.digest, ledger_entries=[], verification_passed=True,
                created_at=old,
            ) for trial in trials
        }
        monkeypatch.setattr(CampaignScheduler, "get_trial_evidence", lambda self, **kwargs: retained[kwargs["trial_id"]])
    app = create_app(token_service=tokens, artifact_store=artifacts)
    token = tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    foreign = tokens.issue_actor_token(uuid4(), uuid4(), Role.VIEWER)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "report-decision"}
            created = await client.post(f"/campaigns/{campaign_id}/decision", headers=headers)
            assert created.status_code == 201, created.text
            decision = created.json()
            assert decision["status"] == "INSUFFICIENT EVIDENCE"
            path = f"/decisions/{decision['id']}/report"
            first = await client.get(path, headers=headers)
            assert first.status_code == 200, first.text
            report = first.json()
            assert report["decision"] == decision
            assert report["strata"][0]["valid_trials"] == 60
            assert report["strata"][0]["upper_bound_95"] == pytest.approx(1 - 0.05 ** (1 / 60))
            assert report["approvals"][0]["contract_digest"] == contract.contract_digest
            assert report["waivers"] is None
            trials.clear()
            assert (await client.get(path, headers=headers)).json() == report
            assert (await client.get(path)).status_code == 401
            assert (await client.get(path, headers={"Authorization": f"Bearer {foreign}"})).status_code == 403
            assert (await client.get(f"/decisions/{uuid4()}/report", headers=headers)).status_code == 404
            from backend.core.release_gate import ReleaseGateEvaluator
            monkeypatch.setattr(ReleaseGateEvaluator, "verify_signature", lambda self, value: False)
            assert (await client.get(path, headers=headers)).status_code == 422
    asyncio.run(check())

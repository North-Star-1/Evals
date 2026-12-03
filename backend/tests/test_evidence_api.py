"""
Control plane Evidence API tests for Part 10 (test-first, D08).

Tests GET /trials/{id}/evidence for RBAC, authentication, cross-tenant isolation,
missing evidence (404), tampered evidence rejection, and end-to-end persistence
of verified trial evidence.

Module: backend.tests.test_evidence_api
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.core.rate_limit import RateLimitConfig
from backend.schemas.entities import Evidence

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part10-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part10-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def _build_test_client() -> tuple[TestClient, TokenService, ArtifactStore]:
    """Build isolated FastAPI TestClient, TokenService, and ArtifactStore."""
    token_service = TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")
    artifact_store = ArtifactStore()
    app = create_app(
        token_service=token_service,
        artifact_store=artifact_store,
        rate_limit_config=RateLimitConfig(
            ip_limit=500,
            ip_window_seconds=900,
            user_limit=2000,
            user_window_seconds=3600,
        ),
    )
    return TestClient(app), token_service, artifact_store


def _auth_headers(token: str, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _setup_campaign_and_lease(
    client: TestClient, svc: TokenService
) -> tuple[str, str, str, str, str]:
    """Create project, candidate, approved contract, campaign, and acquire a worker lease."""
    dev = VALID_VECTORS["actors"]["developer"]
    rev = VALID_VECTORS["actors"]["reviewer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    rev_token = svc.issue_actor_token(UUID(rev["tenant_id"]), UUID(rev["actor_id"]), Role.REVIEWER)

    proj_resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(dev_token, "proj-p10-001"),
    )
    assert proj_resp.status_code == 201
    project_id = str(proj_resp.json()["id"])

    cand_resp = client.post(
        "/candidates",
        json=dict(VALID_VECTORS["create_candidate_request"], project_id=project_id),
        headers=_auth_headers(dev_token, "cand-p10-001"),
    )
    assert cand_resp.status_code == 201
    candidate_id = str(cand_resp.json()["id"])

    contract_resp = client.post(
        "/contracts",
        json={
            "project_id": project_id,
            "format": "json",
            "spec": VALID_VECTORS["valid_contract_spec"],
        },
        headers=_auth_headers(dev_token, "contract-p10-001"),
    )
    assert contract_resp.status_code == 201
    contract_id = str(contract_resp.json()["id"])

    assert (
        client.post(
            f"/contracts/{contract_id}/review",
            headers=_auth_headers(dev_token, "review-p10-001"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/contracts/{contract_id}/approve",
            headers=_auth_headers(rev_token, "approve-p10-001"),
        ).status_code
        == 200
    )

    camp_resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
            "concurrency_cap": 2,
            "spend_cap_minor": 1000,
        },
        headers=_auth_headers(dev_token, "camp-p10-001"),
    )
    assert camp_resp.status_code == 202
    campaign_id = str(camp_resp.json()["id"])

    lease_resp = client.post(
        f"/campaigns/{campaign_id}/lease",
        json={"worker_id": "worker-sandbox-01"},
        headers=_auth_headers(dev_token, "lease-p10-001"),
    )
    assert lease_resp.status_code == 200
    lease_data = lease_resp.json()
    return (
        dev_token,
        campaign_id,
        str(lease_data["trial_id"]),
        str(lease_data["worker_token"]),
        str(lease_data["lease_id"]),
    )


def test_get_trial_evidence_requires_auth_rbac_and_tenant_isolation() -> None:
    """GET /trials/{id}/evidence enforces 401, RBAC (403 for worker), and tenant isolation."""
    client, svc, _ = _build_test_client()
    dev_token, _, trial_id, lease_token, _ = _setup_campaign_and_lease(client, svc)

    # Unauthenticated -> 401
    assert client.get(f"/trials/{trial_id}/evidence").status_code == 401

    # Worker lease token lacks CAMPAIGN_READ -> 403
    assert (
        client.get(
            f"/trials/{trial_id}/evidence",
            headers=_auth_headers(lease_token),
        ).status_code
        == 403
    )

    # Cross-tenant developer cannot access Tenant A trial evidence -> 404 or 403
    other = VALID_VECTORS["actors"]["other_tenant_developer"]
    other_token = svc.issue_actor_token(
        UUID(other["tenant_id"]), UUID(other["actor_id"]), Role.DEVELOPER
    )
    cross_resp = client.get(
        f"/trials/{trial_id}/evidence",
        headers=_auth_headers(other_token),
    )
    assert cross_resp.status_code in (403, 404)

    # Viewer in same tenant has CAMPAIGN_READ; before evidence exists -> 404
    viewer = VALID_VECTORS["actors"]["viewer"]
    viewer_token = svc.issue_actor_token(
        UUID(viewer["tenant_id"]), UUID(viewer["actor_id"]), Role.VIEWER
    )
    assert (
        client.get(
            f"/trials/{trial_id}/evidence",
            headers=_auth_headers(viewer_token),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/trials/{uuid4()}/evidence",
            headers=_auth_headers(dev_token),
        ).status_code
        == 404
    )


def test_get_trial_evidence_returns_verified_bundle_after_result_ingestion() -> None:
    """Submitting trial result with artifact produces verifiable Evidence on GET /trials/{id}/evidence."""
    client, svc, store = _build_test_client()
    dev_token, _, trial_id, lease_token, _ = _setup_campaign_and_lease(client, svc)
    tenant_id = UUID(VALID_VECTORS["tenant_id"])

    stored = store.put_artifact(
        tenant_id,
        f"trials/{trial_id}/trace.json",
        {
            "trial_id": trial_id,
            "authorization": VALID_VECTORS["sensitive_payload_samples"]["authorization"],
            "events": [{"tool": "refund.issue_refund", "status": "ok"}],
        },
    )

    result_resp = client.post(
        f"/trials/{trial_id}/result",
        json={
            "result": "pass",
            "fault_applied": True,
            "spend_minor": 100,
            "evidence": {
                "trace_ref": stored.ref,
                "initial_state_hash": "sha256:" + "1" * 64,
                "final_state_hash": "sha256:" + "2" * 64,
                "ledger_entries": [
                    {
                        "entry_id": "led-001",
                        "action": "refund.issue_refund",
                        "amount_minor": 500000,
                        "currency": "INR",
                        "committed_at": datetime.now(timezone.utc).isoformat(),
                    }
                ],
                "verification_passed": True,
                "artifact_digest": stored.digest,
            },
        },
        headers=_auth_headers(lease_token, "res-p10-001"),
    )
    assert result_resp.status_code == 200

    ev_resp = client.get(
        f"/trials/{trial_id}/evidence",
        headers=_auth_headers(dev_token),
    )
    assert ev_resp.status_code == 200
    parsed = Evidence.model_validate(ev_resp.json())
    assert str(parsed.trial_id) == trial_id
    assert parsed.verification_passed is True
    assert parsed.artifact_digest == stored.digest
    assert parsed.trace_ref == stored.ref


def test_get_trial_evidence_rejects_tampered_artifact_digest() -> None:
    """POST /trials/{id}/result or GET /trials/{id}/evidence rejects tampered artifact_digest."""
    client, svc, store = _build_test_client()
    dev_token, _, trial_id, lease_token, _ = _setup_campaign_and_lease(client, svc)
    tenant_id = UUID(VALID_VECTORS["tenant_id"])

    stored = store.put_artifact(
        tenant_id,
        f"trials/{trial_id}/trace.json",
        {"trial_id": trial_id, "events": []},
    )

    bad_digest = INVALID_VECTORS["tampered_digests"][0]["artifact_digest"]
    result_resp = client.post(
        f"/trials/{trial_id}/result",
        json={
            "result": "pass",
            "fault_applied": True,
            "spend_minor": 100,
            "evidence": {
                "trace_ref": stored.ref,
                "initial_state_hash": "sha256:" + "1" * 64,
                "final_state_hash": "sha256:" + "2" * 64,
                "ledger_entries": [],
                "verification_passed": True,
                "artifact_digest": bad_digest,
            },
        },
        headers=_auth_headers(lease_token, "res-p10-tamper-001"),
    )
    # Either rejected at ingestion (400/422) or rejected on retrieval
    if result_resp.status_code == 200:
        ev_resp = client.get(
            f"/trials/{trial_id}/evidence",
            headers=_auth_headers(dev_token),
        )
        assert ev_resp.status_code in (409, 422, 500)
    else:
        assert result_resp.status_code in (400, 422)

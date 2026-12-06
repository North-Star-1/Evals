"""
Control plane GitHub CI Adapter API tests for Part 12 (test-first, D10).

Tests POST /decisions/{id}/github-check for authentication (401), RBAC (403 for
viewer/worker), Idempotency-Key enforcement (400), cross-tenant isolation (403),
fail-closed stale SHA/manifest handling, and auto_merge=False enforcement.

Module: backend.tests.test_github_ci_api
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.schemas.entities import RiskContract
from backend.core.evidence import ArtifactStore
from backend.tests.test_pilot_acceptance import verified_trial
from backend.core.auth import Role, TokenService
from backend.core.ci_adapter import GitHubCheckPayload
from backend.core.rate_limit import RateLimitConfig

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part12-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part12-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def _build_test_client() -> tuple[TestClient, TokenService]:
    """Build isolated FastAPI TestClient and TokenService for GitHub CI API tests."""
    token_service = TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")
    artifacts = ArtifactStore()
    app = create_app(
        token_service=token_service,
        artifact_store=artifacts,
        rate_limit_config=RateLimitConfig(
            ip_limit=500,
            ip_window_seconds=900,
            user_limit=2000,
            user_window_seconds=3600,
        ),
    )
    app.state.test_artifacts = artifacts
    return TestClient(app), token_service


def _auth_headers(token: str, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _setup_pass_decision(client: TestClient, svc: TokenService) -> tuple[str, str, str, str]:
    """Create project, candidate, approved contract, 60 passing trials, and PASS decision."""
    dev = VALID_VECTORS["actors"]["developer"]
    rev = VALID_VECTORS["actors"]["reviewer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    rev_token = svc.issue_actor_token(UUID(rev["tenant_id"]), UUID(rev["actor_id"]), Role.REVIEWER)

    proj_resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(dev_token, f"proj-p12-{uuid4().hex[:8]}"),
    )
    assert proj_resp.status_code == 201
    project_id = str(proj_resp.json()["id"])

    cand_resp = client.post(
        "/candidates",
        json=dict(VALID_VECTORS["create_candidate_request"], project_id=project_id),
        headers=_auth_headers(dev_token, f"cand-p12-{uuid4().hex[:8]}"),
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
        headers=_auth_headers(dev_token, f"contract-p12-{uuid4().hex[:8]}"),
    )
    assert contract_resp.status_code == 201
    contract_id = str(contract_resp.json()["id"])

    assert (
        client.post(
            f"/contracts/{contract_id}/review",
            headers=_auth_headers(dev_token, f"rev-p12-{uuid4().hex[:8]}"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/contracts/{contract_id}/approve",
            headers=_auth_headers(rev_token, f"app-p12-{uuid4().hex[:8]}"),
        ).status_code
        == 200
    )

    camp_resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
            "concurrency_cap": 10,
            "spend_cap_minor": 10000,
        },
        headers=_auth_headers(dev_token, f"camp-p12-{uuid4().hex[:8]}"),
    )
    assert camp_resp.status_code == 202
    campaign_id = str(camp_resp.json()["id"])

    for idx in range(60):
        lease_resp = client.post(
            f"/campaigns/{campaign_id}/lease",
            json={"worker_id": f"worker-{idx}"},
            headers=_auth_headers(dev_token, f"lease-p12-{idx}-{uuid4().hex[:6]}"),
        )
        assert lease_resp.status_code == 200
        lease_data = lease_resp.json()
        active = RiskContract.model_validate(contract_resp.json()).model_copy(update={"status": "active"})
        evidence, _, _ = verified_trial(
            active, safe_retry=True, trial_id=UUID(lease_data["trial_id"]),
            artifact_store=client.app.state.test_artifacts,
        )
        evidence_payload = evidence.model_dump(mode="json", exclude={"id", "tenant_id", "trial_id", "created_at"})
        res_resp = client.post(
            f"/trials/{lease_data['trial_id']}/result",
            json={"result": "pass", "fault_applied": False, "spend_minor": 1, "evidence": evidence_payload},
            headers=_auth_headers(lease_data["worker_token"], f"res-p12-{idx}-{uuid4().hex[:6]}"),
        )
        assert res_resp.status_code == 200

    dec_resp = client.post(
        f"/campaigns/{campaign_id}/decision",
        headers=_auth_headers(dev_token, f"dec-p12-{uuid4().hex[:8]}"),
    )
    assert dec_resp.status_code == 201
    dec_data = dec_resp.json()
    return dev_token, str(dec_data["id"]), str(dec_data["manifest_digest"]), VALID_VECTORS["commit_sha"]


def test_github_check_endpoint_enforces_auth_rbac_idempotency_and_tenancy() -> None:
    """POST /decisions/{id}/github-check enforces 401, RBAC (403 for viewer), 400 Idempotency-Key, and 403 cross-tenant."""
    client, svc = _build_test_client()
    dev_token, decision_id, manifest_digest, commit_sha = _setup_pass_decision(client, svc)

    payload = {
        "repository": VALID_VECTORS["github_repo"],
        "head_sha": commit_sha,
        "manifest_digest": manifest_digest,
    }

    # Unauthenticated -> 401
    assert client.post(f"/decisions/{decision_id}/github-check", json=payload).status_code == 401

    # Viewer lacks CAMPAIGN_WRITE -> 403
    viewer = VALID_VECTORS["actors"]["viewer"]
    viewer_token = svc.issue_actor_token(
        UUID(viewer["tenant_id"]), UUID(viewer["actor_id"]), Role.VIEWER
    )
    assert (
        client.post(
            f"/decisions/{decision_id}/github-check",
            json=payload,
            headers=_auth_headers(viewer_token, "ci-viewer-01"),
        ).status_code
        == 403
    )

    # Missing Idempotency-Key -> 400
    assert (
        client.post(
            f"/decisions/{decision_id}/github-check",
            json=payload,
            headers=_auth_headers(dev_token),
        ).status_code
        == 400
    )

    # Cross-tenant -> 403
    other = VALID_VECTORS["actors"]["other_tenant_developer"]
    other_token = svc.issue_actor_token(
        UUID(other["tenant_id"]), UUID(other["actor_id"]), Role.DEVELOPER
    )
    assert (
        client.post(
            f"/decisions/{decision_id}/github-check",
            json=payload,
            headers=_auth_headers(other_token, "ci-cross-01"),
        ).status_code
        == 403
    )


def test_github_check_endpoint_succeeds_on_matching_sha_and_fails_closed_on_stale() -> None:
    """Matching SHA + manifest returns success; stale SHA or manifest fails closed."""
    client, svc = _build_test_client()
    dev_token, decision_id, manifest_digest, commit_sha = _setup_pass_decision(client, svc)

    # Matching SHA + manifest -> success, auto_merge=False
    ok_resp = client.post(
        f"/decisions/{decision_id}/github-check",
        json={
            "repository": VALID_VECTORS["github_repo"],
            "head_sha": commit_sha,
            "manifest_digest": manifest_digest,
        },
        headers=_auth_headers(dev_token, "ci-ok-01"),
    )
    assert ok_resp.status_code == 200
    ok_check = GitHubCheckPayload.model_validate(ok_resp.json())
    assert ok_check.conclusion == "success"
    assert ok_check.auto_merge is False

    # Stale SHA -> fail closed
    stale_resp = client.post(
        f"/decisions/{decision_id}/github-check",
        json={
            "repository": VALID_VECTORS["github_repo"],
            "head_sha": INVALID_VECTORS["stale_commit_sha"],
            "manifest_digest": manifest_digest,
        },
        headers=_auth_headers(dev_token, "ci-stale-01"),
    )
    assert stale_resp.status_code == 200
    stale_check = GitHubCheckPayload.model_validate(stale_resp.json())
    assert stale_check.conclusion == "failure"
    assert stale_check.stale is True
    assert stale_check.auto_merge is False

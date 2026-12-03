"""
Control plane Campaign Orchestrator API tests for Part 9 (test-first, D07).

Tests POST /campaigns (returning 202 + campaign ID), GET /campaigns/{id},
POST /campaigns/{id}/cancel, and worker trial result ingestion with RBAC,
leased worker identity verification, idempotency, unapproved contract rejection,
and cross-tenant isolation.

Module: backend.tests.test_campaign_orchestrator_api
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.rate_limit import RateLimitConfig

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part9-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part9-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def _build_test_client() -> tuple[TestClient, TokenService]:
    """Build isolated FastAPI TestClient and TokenService for campaign API tests."""
    token_service = TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")
    app = create_app(
        token_service=token_service,
        rate_limit_config=RateLimitConfig(
            ip_limit=500,
            ip_window_seconds=900,
            user_limit=2000,
            user_window_seconds=3600,
        ),
    )
    return TestClient(app), token_service


def _auth_headers(token: str, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _setup_project_candidate_contract(
    client: TestClient,
    svc: TokenService,
    *,
    approve: bool = True,
) -> tuple[str, str, str, str, str]:
    """Create project, candidate, and contract (optionally approved); return tokens and IDs."""
    dev = VALID_VECTORS["actors"]["developer"]
    rev = VALID_VECTORS["actors"]["reviewer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    rev_token = svc.issue_actor_token(UUID(rev["tenant_id"]), UUID(rev["actor_id"]), Role.REVIEWER)

    proj_resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(dev_token, "proj-p9-001"),
    )
    assert proj_resp.status_code == 201
    project_id = str(proj_resp.json()["id"])

    cand_payload = dict(VALID_VECTORS["create_candidate_request"], project_id=project_id)
    cand_resp = client.post(
        "/candidates",
        json=cand_payload,
        headers=_auth_headers(dev_token, "cand-p9-001"),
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
        headers=_auth_headers(dev_token, "contract-p9-001"),
    )
    assert contract_resp.status_code == 201
    contract_id = str(contract_resp.json()["id"])

    if approve:
        rev_resp = client.post(
            f"/contracts/{contract_id}/review",
            headers=_auth_headers(dev_token, "review-p9-001"),
        )
        assert rev_resp.status_code == 200
        app_resp = client.post(
            f"/contracts/{contract_id}/approve",
            headers=_auth_headers(rev_token, "approve-p9-001"),
        )
        assert app_resp.status_code == 200

    return dev_token, rev_token, project_id, candidate_id, contract_id


def test_post_campaigns_requires_auth_rbac_and_idempotency() -> None:
    """POST /campaigns enforces 401, RBAC CAMPAIGN_WRITE (403), and Idempotency-Key (400)."""
    client, svc = _build_test_client()
    dev_token, _, project_id, candidate_id, contract_id = _setup_project_candidate_contract(client, svc)
    viewer = VALID_VECTORS["actors"]["viewer"]
    viewer_token = svc.issue_actor_token(
        UUID(viewer["tenant_id"]), UUID(viewer["actor_id"]), Role.VIEWER
    )

    payload = {
        "project_id": project_id,
        "candidate_manifest_id": candidate_id,
        "contract_id": contract_id,
    }

    unauth = client.post("/campaigns", json=payload)
    assert unauth.status_code == 401

    forbidden = client.post(
        "/campaigns",
        json=payload,
        headers=_auth_headers(viewer_token, "camp-forbidden-001"),
    )
    assert forbidden.status_code == 403

    no_idem = client.post("/campaigns", json=payload, headers=_auth_headers(dev_token))
    assert no_idem.status_code == 400
    assert no_idem.json()["error"] == "invalid_idempotency_key"


def test_post_campaigns_returns_202_pins_digests_and_replays_idempotently() -> None:
    """POST /campaigns returns 202 + campaign ID, pins digests, and replays idempotently."""
    client, svc = _build_test_client()
    dev_token, _, project_id, candidate_id, contract_id = _setup_project_candidate_contract(client, svc)

    payload = {
        "project_id": project_id,
        "candidate_manifest_id": candidate_id,
        "contract_id": contract_id,
    }

    resp = client.post("/campaigns", json=payload, headers=_auth_headers(dev_token, "camp-create-001"))
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] in {"queued", "running"}
    assert body["planned_trials"] == VALID_VECTORS["valid_contract_spec"]["sampling"]["planned_trials"]
    assert body["completed_trials"] == 0
    assert body["invalid_trials"] == 0
    assert body["manifest_digest"].startswith("sha256:")
    assert body["contract_digest"].startswith("sha256:")

    replay = client.post("/campaigns", json=payload, headers=_auth_headers(dev_token, "camp-create-001"))
    assert replay.status_code == 202
    assert replay.json()["id"] == body["id"]

    get_resp = client.get(f"/campaigns/{body['id']}", headers=_auth_headers(dev_token))
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == body["id"]
    assert get_resp.json()["planned_trials"] == body["planned_trials"]


def test_post_campaigns_rejects_unapproved_contract() -> None:
    """POST /campaigns refuses to start a campaign against a draft/unapproved contract."""
    client, svc = _build_test_client()
    dev_token, _, project_id, candidate_id, contract_id = _setup_project_candidate_contract(
        client, svc, approve=False
    )

    resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
        },
        headers=_auth_headers(dev_token, "camp-unapproved-001"),
    )
    assert resp.status_code in {400, 409}


@pytest.mark.parametrize(
    "bad_cap", INVALID_VECTORS["invalid_campaign_requests"], ids=lambda x: x["name"]
)
def test_post_campaigns_rejects_invalid_caps(bad_cap: dict[str, object]) -> None:
    """POST /campaigns rejects non-positive concurrency_cap or negative spend_cap_minor."""
    client, svc = _build_test_client()
    dev_token, _, project_id, candidate_id, contract_id = _setup_project_candidate_contract(client, svc)
    cap_fields = {k: v for k, v in bad_cap.items() if k != "name"}
    resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
            **cap_fields,
        },
        headers=_auth_headers(dev_token, f"camp-badcap-{bad_cap['name']}"),
    )
    assert resp.status_code in {400, 422}


def test_cross_tenant_campaign_access_and_cancel_enforced() -> None:
    """Cross-tenant GET /campaigns/{id} and POST /campaigns/{id}/cancel return 403."""
    client, svc = _build_test_client()
    dev_token, _, project_id, candidate_id, contract_id = _setup_project_candidate_contract(client, svc)

    other = VALID_VECTORS["actors"]["other_tenant_developer"]
    other_token = svc.issue_actor_token(
        UUID(other["tenant_id"]), UUID(other["actor_id"]), Role.DEVELOPER
    )

    create_resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
        },
        headers=_auth_headers(dev_token, "camp-tenant-001"),
    )
    assert create_resp.status_code == 202
    campaign_id = create_resp.json()["id"]

    assert client.get(f"/campaigns/{campaign_id}", headers=_auth_headers(other_token)).status_code == 403
    assert (
        client.post(
            f"/campaigns/{campaign_id}/cancel",
            headers=_auth_headers(other_token, "cancel-xtenant-001"),
        ).status_code
        == 403
    )

    cancel_resp = client.post(
        f"/campaigns/{campaign_id}/cancel",
        headers=_auth_headers(dev_token, "cancel-own-001"),
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"


def test_worker_result_ingestion_requires_leased_worker_token_and_is_idempotent() -> None:
    """POST /trials/{id}/result accepts leased worker token once and rejects actor/mismatched tokens."""
    client, svc = _build_test_client()
    dev_token, _, project_id, candidate_id, contract_id = _setup_project_candidate_contract(client, svc)

    create_resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
        },
        headers=_auth_headers(dev_token, "camp-worker-001"),
    )
    assert create_resp.status_code == 202
    campaign_id = UUID(create_resp.json()["id"])

    lease_resp = client.post(
        f"/campaigns/{campaign_id}/lease",
        json={"worker_id": "worker-sandbox-01"},
        headers=_auth_headers(dev_token, "lease-001"),
    )
    assert lease_resp.status_code == 200
    lease_data = lease_resp.json()
    trial_id = lease_data["trial_id"]
    worker_token = lease_data["worker_token"]

    result_payload = {"result": "pass", "fault_applied": True, "spend_minor": 100}

    # Developer token lacks TRIAL_REPORT / worker lease
    dev_reject = client.post(
        f"/trials/{trial_id}/result",
        json=result_payload,
        headers=_auth_headers(dev_token, "res-dev-reject"),
    )
    assert dev_reject.status_code == 403

    # Mismatched trial_id on worker lease rejected
    wrong_trial_reject = client.post(
        f"/trials/{uuid4()}/result",
        json=result_payload,
        headers=_auth_headers(worker_token, "res-wrong-trial"),
    )
    assert wrong_trial_reject.status_code in {403, 404}

    ok = client.post(
        f"/trials/{trial_id}/result",
        json=result_payload,
        headers=_auth_headers(worker_token, "res-worker-001"),
    )
    assert ok.status_code == 200
    assert ok.json()["result"] == "pass"

    replay = client.post(
        f"/trials/{trial_id}/result",
        json=result_payload,
        headers=_auth_headers(worker_token, "res-worker-001"),
    )
    assert replay.status_code == 200

    camp_after = client.get(f"/campaigns/{campaign_id}", headers=_auth_headers(dev_token))
    assert camp_after.status_code == 200
    assert camp_after.json()["completed_trials"] == 1

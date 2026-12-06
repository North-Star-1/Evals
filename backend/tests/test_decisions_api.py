"""
Control plane Release Decisions API tests for Part 11 (test-first, D09, D10).

Tests GET /decisions/{id} and campaign gate evaluation for authentication (401),
RBAC (403 for worker), cross-tenant isolation, 404 on unknown decision, and
end-to-end signed ReleaseDecision retrieval.

Module: backend.tests.test_decisions_api
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.rate_limit import RateLimitConfig
from backend.schemas.entities import ReleaseDecision
from backend.schemas.entities import RiskContract
from backend.core.evidence import ArtifactStore
from backend.tests.test_pilot_acceptance import verified_trial

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part11-valid-vectors.json"
VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))


def _build_test_client() -> tuple[TestClient, TokenService]:
    """Build isolated FastAPI TestClient and TokenService for decision API tests."""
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


def _setup_completed_campaign(
    client: TestClient,
    svc: TokenService,
    *,
    planned_trials: int = 3,
    fail_first_trial: bool = False,
) -> tuple[str, str, str]:
    """Create project, candidate, approved contract, campaign, and complete all trials."""
    dev = VALID_VECTORS["actors"]["developer"]
    rev = VALID_VECTORS["actors"]["reviewer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    rev_token = svc.issue_actor_token(UUID(rev["tenant_id"]), UUID(rev["actor_id"]), Role.REVIEWER)

    proj_resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(dev_token, f"proj-p11-{uuid4().hex[:8]}"),
    )
    assert proj_resp.status_code == 201
    project_id = str(proj_resp.json()["id"])

    cand_resp = client.post(
        "/candidates",
        json=dict(VALID_VECTORS["create_candidate_request"], project_id=project_id),
        headers=_auth_headers(dev_token, f"cand-p11-{uuid4().hex[:8]}"),
    )
    assert cand_resp.status_code == 201
    candidate_id = str(cand_resp.json()["id"])

    spec = dict(VALID_VECTORS["valid_contract_spec"])
    spec["sampling"] = {
        "planned_trials": planned_trials,
        "strata": ["low_value", "high_value", "retry_timeout"],
    }
    contract_resp = client.post(
        "/contracts",
        json={"project_id": project_id, "format": "json", "spec": spec},
        headers=_auth_headers(dev_token, f"contract-p11-{uuid4().hex[:8]}"),
    )
    assert contract_resp.status_code == 201
    contract_id = str(contract_resp.json()["id"])

    assert (
        client.post(
            f"/contracts/{contract_id}/review",
            headers=_auth_headers(dev_token, f"rev-p11-{uuid4().hex[:8]}"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/contracts/{contract_id}/approve",
            headers=_auth_headers(rev_token, f"app-p11-{uuid4().hex[:8]}"),
        ).status_code
        == 200
    )

    camp_resp = client.post(
        "/campaigns",
        json={
            "project_id": project_id,
            "candidate_manifest_id": candidate_id,
            "contract_id": contract_id,
            "concurrency_cap": 3,
            "spend_cap_minor": 10000,
        },
        headers=_auth_headers(dev_token, f"camp-p11-{uuid4().hex[:8]}"),
    )
    assert camp_resp.status_code == 202
    campaign_id = str(camp_resp.json()["id"])

    last_worker_token = ""
    for idx in range(planned_trials):
        lease_resp = client.post(
            f"/campaigns/{campaign_id}/lease",
            json={"worker_id": f"worker-{idx}"},
            headers=_auth_headers(dev_token, f"lease-p11-{idx}-{uuid4().hex[:6]}"),
        )
        assert lease_resp.status_code == 200
        lease_data = lease_resp.json()
        trial_id = lease_data["trial_id"]
        last_worker_token = lease_data["worker_token"]
        outcome = "fail" if (fail_first_trial and idx == 0) else "pass"
        active = RiskContract.model_validate(contract_resp.json()).model_copy(update={"status": "active"})
        evidence, _, _ = verified_trial(
            active, safe_retry=outcome == "pass", trial_id=UUID(trial_id),
            artifact_store=client.app.state.test_artifacts,
        )
        evidence_payload = evidence.model_dump(mode="json", exclude={"id", "tenant_id", "trial_id", "created_at"})
        res_resp = client.post(
            f"/trials/{trial_id}/result",
            json={"result": outcome, "fault_applied": True, "spend_minor": 10, "evidence": evidence_payload},
            headers=_auth_headers(last_worker_token, f"res-p11-{idx}-{uuid4().hex[:6]}"),
        )
        assert res_resp.status_code == 200

    return dev_token, campaign_id, last_worker_token


def test_get_decision_requires_auth_rbac_and_tenant_isolation() -> None:
    """GET /decisions/{id} enforces 401, RBAC (403 for worker), 404, and cross-tenant isolation."""
    client, svc = _build_test_client()
    dev_token, campaign_id, worker_token = _setup_completed_campaign(client, svc)

    # Evaluate campaign decision
    eval_resp = client.post(
        f"/campaigns/{campaign_id}/decision",
        headers=_auth_headers(dev_token, "dec-eval-001"),
    )
    assert eval_resp.status_code in (200, 201)
    decision_id = eval_resp.json()["id"]

    # Unauthenticated -> 401
    assert client.get(f"/decisions/{decision_id}").status_code == 401

    # Worker lacks CAMPAIGN_READ -> 403
    assert (
        client.get(
            f"/decisions/{decision_id}",
            headers=_auth_headers(worker_token),
        ).status_code
        == 403
    )

    # Cross-tenant -> 403 or 404
    other = VALID_VECTORS["actors"]["other_tenant_developer"]
    other_token = svc.issue_actor_token(
        UUID(other["tenant_id"]), UUID(other["actor_id"]), Role.DEVELOPER
    )
    assert (
        client.get(
            f"/decisions/{decision_id}",
            headers=_auth_headers(other_token),
        ).status_code
        in (403, 404)
    )

    # Unknown ID -> 404
    assert (
        client.get(
            f"/decisions/{uuid4()}",
            headers=_auth_headers(dev_token),
        ).status_code
        == 404
    )

    # Viewer in same tenant -> 200 with valid ReleaseDecision
    viewer = VALID_VECTORS["actors"]["viewer"]
    viewer_token = svc.issue_actor_token(
        UUID(viewer["tenant_id"]), UUID(viewer["actor_id"]), Role.VIEWER
    )
    get_resp = client.get(
        f"/decisions/{decision_id}",
        headers=_auth_headers(viewer_token),
    )
    assert get_resp.status_code == 200
    parsed = ReleaseDecision.model_validate(get_resp.json())
    assert str(parsed.id) == decision_id
    assert parsed.status in ("PASS", "BLOCK", "INSUFFICIENT EVIDENCE")


def test_campaign_decision_pass_on_60_clean_trials_and_block_on_failure() -> None:
    """60 passing trials yield PASS; any critical failure yields BLOCK on GET /decisions/{id}."""
    client, svc = _build_test_client()

    # 60 passing trials -> PASS
    dev_token, pass_campaign_id, _ = _setup_completed_campaign(
        client, svc, planned_trials=60, fail_first_trial=False
    )
    pass_resp = client.post(
        f"/campaigns/{pass_campaign_id}/decision",
        headers=_auth_headers(dev_token, "dec-pass-60"),
    )
    assert pass_resp.status_code in (200, 201)
    pass_dec = ReleaseDecision.model_validate(pass_resp.json())
    assert pass_dec.status == "PASS"
    assert pass_dec.counts_and_bounds.upper_bound_95 < 0.05

    # 60 trials with 1 failure -> BLOCK
    dev_token_2, block_campaign_id, _ = _setup_completed_campaign(
        client, svc, planned_trials=60, fail_first_trial=True
    )
    block_resp = client.post(
        f"/campaigns/{block_campaign_id}/decision",
        headers=_auth_headers(dev_token_2, "dec-block-60"),
    )
    assert block_resp.status_code in (200, 201)
    block_dec = ReleaseDecision.model_validate(block_resp.json())
    assert block_dec.status == "BLOCK"

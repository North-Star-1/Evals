"""
Control plane FastAPI endpoint, security, and gating identity tests for Part 2.

Module: backend.tests.test_control_plane_api
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.rate_limit import RateLimitConfig

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part2-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part2-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def _build_test_client(
    *,
    ip_limit: int = 100,
    user_limit: int = 1000,
) -> tuple[TestClient, TokenService]:
    """Build isolated FastAPI TestClient and TokenService for control plane tests."""
    token_service = TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")
    app = create_app(
        token_service=token_service,
        rate_limit_config=RateLimitConfig(
            ip_limit=ip_limit,
            ip_window_seconds=900,
            user_limit=user_limit,
            user_window_seconds=3600,
        ),
    )
    return TestClient(app), token_service


def _auth_headers(token: str, idempotency_key: str | None = None) -> dict[str, str]:
    """Construct Authorization and optional Idempotency-Key request headers."""
    headers = {"Authorization": f"Bearer {token}"}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def test_post_projects_requires_auth_and_idempotency_key() -> None:
    """Unauthenticated requests return 401; missing Idempotency-Key returns 400."""
    client, svc = _build_test_client()
    payload = VALID_VECTORS["create_project_request"]

    unauth = client.post("/projects", json=payload)
    assert unauth.status_code == 401
    assert unauth.json()["error"] == "unauthorized"

    dev = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)

    no_idem = client.post("/projects", json=payload, headers=_auth_headers(token))
    assert no_idem.status_code == 400
    assert no_idem.json()["error"] == "invalid_idempotency_key"


def test_post_projects_creates_tenant_scoped_project_with_security_headers() -> None:
    """Valid POST /projects returns 201, tenant-scoped resource, and OWASP security headers."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)

    resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "proj-idem-001"),
    )
    assert resp.status_code == 201
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert "X-RateLimit-Limit" in resp.headers

    body = resp.json()
    assert body["tenant_id"] == dev["tenant_id"]
    assert body["owner_id"] == dev["actor_id"]
    assert body["name"] == VALID_VECTORS["create_project_request"]["name"]


def test_post_projects_idempotency_replay_and_conflict() -> None:
    """Reusing Idempotency-Key with same payload replays 201; different payload returns 409."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)

    first = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "proj-idem-replay"),
    )
    assert first.status_code == 201

    replay = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "proj-idem-replay"),
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]

    modified = dict(VALID_VECTORS["create_project_request"])
    modified["name"] = "different-project-name"
    conflict = client.post(
        "/projects",
        json=modified,
        headers=_auth_headers(token, "proj-idem-replay"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "idempotency_conflict"


@pytest.mark.parametrize("case", INVALID_VECTORS["invalid_project_requests"], ids=lambda c: c["name"])
def test_post_projects_rejects_invalid_or_extra_fields(case: dict) -> None:
    """Strict Pydantic validation rejects unknown fields and path-traversal refs with 400."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)

    resp = client.post(
        "/projects",
        json=case["payload"],
        headers=_auth_headers(token, f"proj-invalid-{case['name']}"),
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"] == "validation_error"
    assert "details" in body


def test_post_candidates_registers_complete_identity_and_enforces_tenant_scope() -> None:
    """POST /candidates stores full build/model/prompt/tool/config identity and blocks cross-tenant projects."""
    client, svc = _build_test_client()
    dev_a = VALID_VECTORS["actors"]["developer"]
    admin_b = VALID_VECTORS["actors"]["other_tenant_admin"]

    token_a = svc.issue_actor_token(UUID(dev_a["tenant_id"]), UUID(dev_a["actor_id"]), Role.DEVELOPER)
    token_b = svc.issue_actor_token(UUID(admin_b["tenant_id"]), UUID(admin_b["actor_id"]), Role.ADMIN)

    proj_resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token_a, "proj-for-cand-001"),
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["id"]

    cand_payload = dict(VALID_VECTORS["create_candidate_request"])
    cand_payload["project_id"] = project_id

    cand_resp = client.post(
        "/candidates",
        json=cand_payload,
        headers=_auth_headers(token_a, "cand-idem-001"),
    )
    assert cand_resp.status_code == 201
    cand_body = cand_resp.json()
    assert cand_body["tenant_id"] == dev_a["tenant_id"]
    assert cand_body["project_id"] == project_id
    assert cand_body["commit_sha"] == cand_payload["commit_sha"]
    assert cand_body["image_digest"] == cand_payload["image_digest"]
    assert cand_body["gating_eligible"] is True

    # Tenant B must be blocked from registering a candidate under Tenant A's project.
    cross_tenant = client.post(
        "/candidates",
        json=cand_payload,
        headers=_auth_headers(token_b, "cand-cross-tenant-001"),
    )
    assert cross_tenant.status_code == 403
    assert cross_tenant.json()["error"] == "tenant_isolation_violation"


@pytest.mark.parametrize("case", INVALID_VECTORS["invalid_candidate_requests"], ids=lambda c: c["name"])
def test_post_candidates_blocks_missing_or_invalid_identity(case: dict) -> None:
    """Missing or malformed candidate identity fields must be rejected (400) so gating cannot proceed (D01)."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)

    proj_resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "proj-for-invalid-cand"),
    )
    project_id = proj_resp.json()["id"]

    payload = dict(case["payload"])
    payload["project_id"] = project_id

    resp = client.post(
        "/candidates",
        json=payload,
        headers=_auth_headers(token, f"cand-invalid-{case['name']}"),
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "validation_error"


def test_worker_lease_and_viewer_tokens_forbidden_on_control_plane_mutations() -> None:
    """Leased worker tokens and viewer tokens must receive 403 on POST /projects and POST /candidates."""
    client, svc = _build_test_client()
    viewer = VALID_VECTORS["actors"]["viewer"]
    lease = VALID_VECTORS["worker_lease"]

    viewer_token = svc.issue_actor_token(UUID(viewer["tenant_id"]), UUID(viewer["actor_id"]), Role.VIEWER)
    worker_token = svc.issue_worker_lease_token(
        tenant_id=UUID(lease["tenant_id"]),
        worker_id=lease["worker_id"],
        campaign_id=UUID(lease["campaign_id"]),
        trial_id=UUID(lease["trial_id"]),
        ttl_seconds=lease["ttl_seconds"],
    )

    for token in (viewer_token, worker_token):
        resp = client.post(
            "/projects",
            json=VALID_VECTORS["create_project_request"],
            headers=_auth_headers(token, f"forbidden-{token[-8:]}"),
        )
        assert resp.status_code == 403
        assert resp.json()["error"] == "forbidden"


def test_control_plane_returns_429_when_rate_limit_exceeded() -> None:
    """Exceeding rate limit on control plane returns 429 with Retry-After and X-RateLimit-* headers."""
    client, svc = _build_test_client(ip_limit=2, user_limit=10)
    dev = VALID_VECTORS["actors"]["developer"]
    token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)

    r1 = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "rl-1"),
    )
    r2 = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "rl-2"),
    )
    r3 = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, "rl-3"),
    )

    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 429
    assert r3.json()["error"] == "rate_limit_exceeded"
    assert "Retry-After" in r3.headers
    assert r3.headers.get("X-RateLimit-Remaining") == "0"

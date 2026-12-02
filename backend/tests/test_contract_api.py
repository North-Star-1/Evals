"""
Control plane Contract Registry & Approval API tests for Part 3.

Module: backend.tests.test_contract_api
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.rate_limit import RateLimitConfig

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part3-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part3-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def _build_test_client() -> tuple[TestClient, TokenService]:
    """Build isolated FastAPI TestClient and TokenService for contract API tests."""
    token_service = TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")
    app = create_app(
        token_service=token_service,
        rate_limit_config=RateLimitConfig(
            ip_limit=200,
            ip_window_seconds=900,
            user_limit=1000,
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


def _create_project(client: TestClient, token: str, idem_key: str = "proj-p3-001") -> str:
    """Create a project and return its project_id string."""
    resp = client.post(
        "/projects",
        json=VALID_VECTORS["create_project_request"],
        headers=_auth_headers(token, idem_key),
    )
    assert resp.status_code == 201
    return str(resp.json()["id"])


def test_post_contracts_requires_auth_rbac_and_idempotency() -> None:
    """POST /contracts enforces 401, RBAC CONTRACT_WRITE (403), and Idempotency-Key (400)."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    reviewer = VALID_VECTORS["actors"]["reviewer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    rev_token = svc.issue_actor_token(
        UUID(reviewer["tenant_id"]), UUID(reviewer["actor_id"]), Role.REVIEWER
    )

    project_id = _create_project(client, dev_token)
    payload = {
        "project_id": project_id,
        "format": "json",
        "spec": VALID_VECTORS["valid_json_contract"],
    }

    unauth = client.post("/contracts", json=payload)
    assert unauth.status_code == 401
    assert unauth.json()["error"] == "unauthorized"

    forbidden = client.post(
        "/contracts",
        json=payload,
        headers=_auth_headers(rev_token, "contract-idem-forbidden"),
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"] == "forbidden"

    no_idem = client.post("/contracts", json=payload, headers=_auth_headers(dev_token))
    assert no_idem.status_code == 400
    assert no_idem.json()["error"] == "invalid_idempotency_key"


def test_post_contracts_creates_draft_from_yaml_and_json_with_idempotency() -> None:
    """POST /contracts compiles YAML and JSON specs into draft contracts and replays idempotently."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    project_id = _create_project(client, dev_token)

    yaml_payload = {
        "project_id": project_id,
        "format": "yaml",
        "spec": VALID_VECTORS["valid_yaml_contract"],
    }
    created = client.post(
        "/contracts",
        json=yaml_payload,
        headers=_auth_headers(dev_token, "contract-yaml-001"),
    )
    assert created.status_code == 201
    assert created.headers.get("X-Content-Type-Options") == "nosniff"
    body = created.json()
    assert body["status"] == "draft"
    assert body["approval"] is None
    assert body["contract_digest"].startswith("sha256:")
    assert body["tenant_id"] == dev["tenant_id"]
    assert body["contract_slug"] == "refund-retry-safety"

    # Idempotent replay returns same contract ID
    replay = client.post(
        "/contracts",
        json=yaml_payload,
        headers=_auth_headers(dev_token, "contract-yaml-001"),
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == body["id"]

    # Conflict on different payload with same key
    json_payload = {
        "project_id": project_id,
        "format": "json",
        "spec": VALID_VECTORS["valid_json_contract"],
    }
    conflict = client.post(
        "/contracts",
        json=json_payload,
        headers=_auth_headers(dev_token, "contract-yaml-001"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "idempotency_conflict"


def test_post_contracts_rejects_unsafe_invariant_and_extra_fields() -> None:
    """Unsafe invariant expressions and extra fields return 400 validation_error."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    project_id = _create_project(client, dev_token)

    unsafe_spec = dict(VALID_VECTORS["valid_json_contract"])
    unsafe_spec["invariants"] = [
        {
            "id": "inv-unsafe",
            "expression": INVALID_VECTORS["unsafe_expressions"][0],
            "severity": "critical",
        }
    ]
    bad_expr = client.post(
        "/contracts",
        json={"project_id": project_id, "format": "json", "spec": unsafe_spec},
        headers=_auth_headers(dev_token, "contract-unsafe-001"),
    )
    assert bad_expr.status_code == 400
    assert bad_expr.json()["error"] == "validation_error"

    extra_field = client.post(
        "/contracts",
        json={
            "project_id": project_id,
            "format": "json",
            "spec": INVALID_VECTORS["invalid_contract_extra_field"],
        },
        headers=_auth_headers(dev_token, "contract-extra-001"),
    )
    assert extra_field.status_code == 400
    assert extra_field.json()["error"] == "validation_error"


def test_post_contracts_enforces_tenant_isolation_and_missing_project() -> None:
    """Creating a contract for another tenant's project returns 403; missing project returns 404."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    other = VALID_VECTORS["actors"]["other_tenant_reviewer"]
    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    other_dev_token = svc.issue_actor_token(
        UUID(other["tenant_id"]), UUID(other["actor_id"]), Role.DEVELOPER
    )

    project_id = _create_project(client, dev_token)

    cross_tenant = client.post(
        "/contracts",
        json={
            "project_id": project_id,
            "format": "json",
            "spec": VALID_VECTORS["valid_json_contract"],
        },
        headers=_auth_headers(other_dev_token, "contract-cross-001"),
    )
    assert cross_tenant.status_code == 403
    assert cross_tenant.json()["error"] == "tenant_isolation_violation"

    missing_proj = client.post(
        "/contracts",
        json={
            "project_id": str(uuid4()),
            "format": "json",
            "spec": VALID_VECTORS["valid_json_contract"],
        },
        headers=_auth_headers(dev_token, "contract-missing-proj"),
    )
    assert missing_proj.status_code == 404
    assert missing_proj.json()["error"] == "not_found"


def test_contract_review_and_approve_lifecycle_and_rbac() -> None:
    """D12: Reviewer approves reviewed contract; developer cannot approve; draft cannot skip review."""
    client, svc = _build_test_client()
    dev = VALID_VECTORS["actors"]["developer"]
    reviewer = VALID_VECTORS["actors"]["reviewer"]
    other_rev = VALID_VECTORS["actors"]["other_tenant_reviewer"]

    dev_token = svc.issue_actor_token(UUID(dev["tenant_id"]), UUID(dev["actor_id"]), Role.DEVELOPER)
    rev_token = svc.issue_actor_token(
        UUID(reviewer["tenant_id"]), UUID(reviewer["actor_id"]), Role.REVIEWER
    )
    other_rev_token = svc.issue_actor_token(
        UUID(other_rev["tenant_id"]), UUID(other_rev["actor_id"]), Role.REVIEWER
    )

    project_id = _create_project(client, dev_token)
    created = client.post(
        "/contracts",
        json={
            "project_id": project_id,
            "format": "json",
            "spec": VALID_VECTORS["valid_json_contract"],
        },
        headers=_auth_headers(dev_token, "contract-lifecycle-create"),
    )
    assert created.status_code == 201
    contract_id = created.json()["id"]

    # Developer lacks CONTRACT_APPROVE permission
    dev_approve = client.post(
        f"/contracts/{contract_id}/approve",
        headers=_auth_headers(dev_token, "contract-approve-dev"),
    )
    assert dev_approve.status_code == 403
    assert dev_approve.json()["error"] == "forbidden"

    # Cannot approve directly while still in draft
    early_approve = client.post(
        f"/contracts/{contract_id}/approve",
        headers=_auth_headers(rev_token, "contract-approve-early"),
    )
    assert early_approve.status_code == 409

    # Submit for review
    reviewed = client.post(
        f"/contracts/{contract_id}/review",
        headers=_auth_headers(dev_token, "contract-submit-review"),
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "review"

    # Cross-tenant reviewer is blocked
    cross_approve = client.post(
        f"/contracts/{contract_id}/approve",
        headers=_auth_headers(other_rev_token, "contract-approve-cross"),
    )
    assert cross_approve.status_code == 403
    assert cross_approve.json()["error"] == "tenant_isolation_violation"

    # Authorized reviewer approves
    approved = client.post(
        f"/contracts/{contract_id}/approve",
        headers=_auth_headers(rev_token, "contract-approve-ok"),
    )
    assert approved.status_code == 200
    approved_body = approved.json()
    assert approved_body["status"] == "active"
    assert approved_body["approval"]["approved_by"] == reviewer["actor_id"]
    assert approved_body["approval"]["approved_at"] is not None

    # Approved contract is immutable: re-approving returns 409
    re_approve = client.post(
        f"/contracts/{contract_id}/approve",
        headers=_auth_headers(rev_token, "contract-approve-again"),
    )
    assert re_approve.status_code == 409

    # Missing contract returns 404
    missing_approve = client.post(
        f"/contracts/{uuid4()}/approve",
        headers=_auth_headers(rev_token, "contract-approve-missing"),
    )
    assert missing_approve.status_code == 404

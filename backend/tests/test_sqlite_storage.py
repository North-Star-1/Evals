"""
SQLite persistence and server-restart durability tests for ControlPlaneStore.

Module: backend.tests.test_sqlite_storage
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService

PART2_VALID = json.loads(
    (Path(__file__).resolve().parents[2] / "data" / "tests" / "part2-valid-vectors.json").read_text(
        encoding="utf-8"
    )
)
PART3_VALID = json.loads(
    (Path(__file__).resolve().parents[2] / "data" / "tests" / "part3-valid-vectors.json").read_text(
        encoding="utf-8"
    )
)


def test_sqlite_persistence_survives_app_restart(tmp_path: Path) -> None:
    """Projects, candidates, contracts, and idempotency keys persist across app restarts."""
    db_file = tmp_path / "evals.db"
    secret = "test-only-sqlite-restart-secret"
    admin = PART2_VALID["actors"]["admin"]
    reviewer = PART2_VALID["actors"]["reviewer"]

    ts1 = TokenService(signing_secret=secret)
    app1 = create_app(token_service=ts1, db_path=db_file)
    client1 = TestClient(app1)

    health = client1.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "storage": "sqlite"}

    admin_token = ts1.issue_actor_token(
        tenant_id=UUID(admin["tenant_id"]),
        actor_id=UUID(admin["actor_id"]),
        role=Role.ADMIN,
    )
    proj_idem = str(uuid4())
    r_proj = client1.post(
        "/projects",
        json=PART2_VALID["create_project_request"],
        headers={"Authorization": f"Bearer {admin_token}", "Idempotency-Key": proj_idem},
    )
    assert r_proj.status_code == 201
    project_id = r_proj.json()["id"]

    r_contract = client1.post(
        "/contracts",
        json={
            "project_id": project_id,
            "format": "yaml",
            "spec": PART3_VALID["valid_yaml_contract"],
        },
        headers={"Authorization": f"Bearer {admin_token}", "Idempotency-Key": str(uuid4())},
    )
    assert r_contract.status_code == 201
    contract_id = r_contract.json()["id"]

    # Simulate full process restart with a brand new app instance pointing at same SQLite file.
    ts2 = TokenService(signing_secret=secret)
    app2 = create_app(token_service=ts2, db_path=db_file)
    client2 = TestClient(app2)

    # Idempotency replay against restarted server returns original project without duplicate insert.
    r_proj_replay = client2.post(
        "/projects",
        json=PART2_VALID["create_project_request"],
        headers={"Authorization": f"Bearer {admin_token}", "Idempotency-Key": proj_idem},
    )
    assert r_proj_replay.status_code == 201
    assert r_proj_replay.json()["id"] == project_id

    # Candidate & contract review/approval succeed against persisted project & contract.
    r_cand = client2.post(
        "/candidates",
        json={**PART2_VALID["create_candidate_request"], "project_id": project_id},
        headers={"Authorization": f"Bearer {admin_token}", "Idempotency-Key": str(uuid4())},
    )
    assert r_cand.status_code == 201
    assert r_cand.json()["gating_eligible"] is True

    r_rev = client2.post(
        f"/contracts/{contract_id}/review",
        headers={"Authorization": f"Bearer {admin_token}", "Idempotency-Key": str(uuid4())},
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["status"] == "review"

    reviewer_token = ts2.issue_actor_token(
        tenant_id=UUID(reviewer["tenant_id"]),
        actor_id=UUID(reviewer["actor_id"]),
        role=Role.REVIEWER,
    )
    r_app = client2.post(
        f"/contracts/{contract_id}/approve",
        headers={"Authorization": f"Bearer {reviewer_token}", "Idempotency-Key": str(uuid4())},
    )
    assert r_app.status_code == 200
    assert r_app.json()["status"] == "active"

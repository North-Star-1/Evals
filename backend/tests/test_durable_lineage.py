"""Part 09 contracts for durable lineage and historical SQLite evidence.

The legacy fixture deliberately uses the pre-investigation schema and JSON,
without constructing a current Finding first. Database edits model historical
data loss while the API is stopped; they are not supported write operations.
"""

from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import (
    body, post, review, start_finding, workspace,
)
from backend.tests.test_investigations_api import save_plan, submit_run, wait_for_run


@pytest.fixture
def legacy_database(tmp_path):
    tenant, author = uuid4(), uuid4()
    finding = {
        "id": str(uuid4()), "tenant_id": str(tenant), "project_id": str(uuid4()),
        "revision": 1, "access_mode": "black_box", "target_version": "legacy-model@1",
        "hypothesis": "Retry wording changes the refund action.", "severity": "high",
        "evidence_refs": ["artifacts/old-control.json", "artifacts/old-changed.json"],
        "validation_status": "validated", "reviewer_id": str(uuid4()),
        "scope": "refund", "created_at": datetime.now(timezone.utc).isoformat(),
    }
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as database, database:
        database.execute(
            "CREATE TABLE finding_revisions "
            "(id TEXT, revision INTEGER, tenant TEXT, data TEXT, PRIMARY KEY(id, revision))"
        )
        database.execute(
            "INSERT INTO finding_revisions VALUES (?, ?, ?, ?)",
            (finding["id"], 1, str(tenant), json.dumps(finding)),
        )
    tokens = TokenService(signing_secret="part-nine-legacy-test-only-secret")
    headers = {"Authorization": "Bearer " + tokens.issue_actor_token(tenant, author, Role.REVIEWER)}
    return path, finding, tokens, headers


def test_old_sqlite_finding_remains_readable_after_repeated_schema_initialization(legacy_database):
    path, original, tokens, headers = legacy_database
    for _ in range(2):
        with TestClient(create_app(db_path=path, token_service=tokens), headers=headers) as client:
            saved = body(client.get(f"/findings/{original['id']}"), 200)["revisions"]
            assert len(saved) == 1
            assert {key: saved[0][key] for key in original if key != "created_at"} == {
                key: value for key, value in original.items() if key != "created_at"
            }
            assert datetime.fromisoformat(saved[0]["created_at"].replace("Z", "+00:00")) == (
                datetime.fromisoformat(original["created_at"])
            )
            foreign_token = tokens.issue_actor_token(uuid4(), uuid4(), Role.REVIEWER)
            denied = client.get(
                f"/findings/{original['id']}",
                headers={"Authorization": "Bearer " + foreign_token},
            )
            assert denied.status_code in {403, 404}, denied.text

    with closing(sqlite3.connect(path)) as database:
        raw = database.execute("SELECT data FROM finding_revisions").fetchone()[0]
    assert json.loads(raw) == original, "Migration must not rewrite historical findings"


def test_legacy_finding_identifies_each_lost_process_memory_dependency(legacy_database):
    """Historical inspection identifies both lost objects without inventing lineage."""
    path, original, tokens, headers = legacy_database
    with TestClient(create_app(db_path=path, token_service=tokens), headers=headers) as client:
        history = body(client.get(f"/findings/{original['id']}"), 200)
        revision = history["revisions"][0]
        assert revision["evidence_refs"] == original["evidence_refs"]
        assert revision["reviews"] == []
        evidence = client.get(revision["evidence_url"])
        assert evidence.status_code == 200, (
            "Part 09 requires historical evidence inspection to identify every missing dependency: "
            + evidence.text
        )
        retained = evidence.json()
        assert retained["finding_id"] == original["id"]
        assert retained["revision"] == 1
        assert retained["claims"] == []
        assert [item["ref"] for item in retained["legacy_evidence"]] == original["evidence_refs"]
        for item in retained["legacy_evidence"]:
            assert item["availability"] == "unavailable"
            assert item["output"] is None
            assert "no durable artifact manifest" in item["missing_reason"]
        foreign = tokens.issue_actor_token(uuid4(), uuid4(), Role.REVIEWER)
        assert client.get(revision["evidence_url"], headers={
            "Authorization": "Bearer " + foreign,
        }).status_code in {403, 404}
        assert client.get(f"/findings/{original['id']}/revisions/2/evidence").status_code == 404

    with TestClient(create_app(db_path=path, token_service=tokens), headers=headers) as client:
        assert body(client.get(revision["evidence_url"]), 200) == retained


def test_reopened_citations_join_the_original_plan_attempt_span_and_manifest(workspace):
    with workspace() as work:
        original, first = start_finding(work)
        revision = body(post(work.client, "/findings", original), 201)
        agreement = body(review(work, original["id"]), 201)
        newer = save_plan(work.client, first["investigation_id"], {
            **{key: value for key, value in first["plan"].items()
               if key in {"input_set_version", "inputs", "metric", "expected_direction",
                          "repetitions", "seeds", "resource_limit"}},
            "seeds": [13],
        })
        accepted = body(submit_run(
            work.client, first["investigation_id"], first["plan_version"],
            key="part-nine-rerun", source_run_id=first["run_id"],
        ), 202)
        rerun = wait_for_run(work.client, accepted["status_url"])

    with workspace() as work:
        saved = body(work.client.get(first["status_url"]), 200)
        repeated = body(work.client.get(rerun["status_url"]), 200)
        assert saved["plan"] == repeated["plan"] == first["plan"]
        assert saved["target"] == first["target"]
        assert newer["version"] > repeated["plan_version"] == first["plan_version"]
        assert repeated["source_run_id"] == first["run_id"]
        assert repeated["attempts"][0]["attempt_id"] != saved["attempts"][0]["attempt_id"]
        assert saved["attempts"] == first["attempts"]
        attempt = saved["attempts"][0]
        assert datetime.fromisoformat(attempt["lease_expires_at"]) > datetime.fromisoformat(attempt["started_at"])
        trace = body(work.client.get(saved["trace_url"]), 200)
        spans = {span["span_id"]: span for span in trace["spans"]}
        manifests = {item["id"]: item for item in saved["artifacts"]}
        for observation in saved["observations"]:
            assert observation["attempt_id"] == attempt["attempt_id"]
            span = spans[observation["span_id"]]
            assert span["trace_id"] == saved["trace_id"]
            assert span["attempt_id"] == attempt["attempt_id"]
            assert (span["input_id"], span["condition"]) == (observation["input_id"], observation["condition"])
            manifest = manifests[observation["artifact_id"]]
            assert manifest["content_type"] == "application/json"
            assert manifest["redaction_class"] == "model_text"
            assert manifest["availability"] == "available"
            assert datetime.fromisoformat(manifest["retention_until"]) > datetime.fromisoformat(saved["created_at"])
        evidence = body(work.client.get(revision["evidence_url"]), 200)
        assert evidence["claims"][0]["run_id"] == first["run_id"]
        assert evidence["claims"][0]["plan_version"] == first["plan_version"]
        history = body(work.client.get(f"/findings/{original['id']}"), 200)
        assert history["revisions"][0]["reviews"] == [agreement]


@pytest.mark.parametrize("dependency", ["run", "observation", "manifest", "object"])
def test_historical_finding_preserves_all_citations_when_one_dependency_disappears(
    workspace, tmp_path, dependency,
):
    with workspace() as work:
        original, run = start_finding(work)
        revision = body(post(work.client, "/findings", original), 201)
        agreement = body(review(work, original["id"]), 201)
        tenant = work.tenant

    with closing(sqlite3.connect(tmp_path / "findings.db")) as database, database:
        scope = (tenant, run["investigation_id"], run["run_id"])
        where = " WHERE tenant_id=? AND investigation_id=? AND id=?"
        raw = database.execute("SELECT data_json FROM investigation_runs" + where, scope).fetchone()[0]
        record = json.loads(raw)
        lost = record["observations"][0]
        if dependency == "run":
            database.execute("DELETE FROM investigation_runs" + where, scope)
        elif dependency in {"observation", "manifest"}:
            if dependency == "observation":
                record["observations"] = record["observations"][1:]
            else:
                record["artifacts"] = [item for item in record["artifacts"] if item["id"] != lost["artifact_id"]]
            database.execute("UPDATE investigation_runs SET data_json=?" + where, (json.dumps(record), *scope))
        else:
            reference = next(item["_ref"] for item in record["artifacts"] if item["id"] == lost["artifact_id"])
            with closing(sqlite3.connect(tmp_path / "evidence.db")) as objects, objects:
                assert objects.execute("DELETE FROM evidence_objects WHERE ref=?", (reference,)).rowcount == 1

    with workspace() as work:
        history = body(work.client.get(f"/findings/{original['id']}"), 200)["revisions"][0]
        assert history["claims"] == original["claims"]
        assert history["reviews"] == [agreement]
        evidence = body(work.client.get(revision["evidence_url"], headers=work.reviewer), 200)
        measurements = evidence["claims"][0]["measurements"]
        assert len(measurements) == 2
        for citation, measurement in zip(original["claims"][0]["observations"], measurements):
            assert {key: measurement[key] for key in citation} == citation
            missing = dependency == "run" or citation["condition"] == lost["condition"]
            assert measurement["availability"] == ("missing" if missing else "available")
            assert (measurement["output"] is None) == missing
            if missing:
                expected_reason = {
                    "run": "run or its frozen plan", "observation": "observation is no longer retained",
                    "manifest": "artifact manifest", "object": "artifact object",
                }[dependency]
                assert expected_reason in measurement["missing_reason"]
        assert work.client.get(revision["evidence_url"], headers=work.foreign).status_code in {403, 404}


@pytest.mark.parametrize("resource", ["investigation", "run", "trace", "artifact", "finding", "review"])
def test_restarted_lineage_endpoints_reject_foreign_tenant(workspace, resource):
    with workspace() as work:
        original, run = start_finding(work)
        revision = body(post(work.client, "/findings", original), 201)
    with workspace() as work:
        urls = {
            "investigation": f"/investigations/{run['investigation_id']}",
            "run": run["status_url"], "trace": run["trace_url"],
            "artifact": run["artifacts"][0]["export_url"],
            "finding": revision["evidence_url"],
        }
        if resource == "review":
            response = review(work, original["id"], headers=work.foreign)
            assert body(work.client.get(f"/findings/{original['id']}"), 200)["revisions"][0]["reviews"] == []
        else:
            response = work.client.get(urls[resource], headers=work.foreign)
        assert response.status_code in {403, 404}, response.text


def test_storage_joins_use_tenant_even_when_investigation_and_run_ids_collide(tmp_path):
    """UUID uniqueness must not substitute for tenant-qualified joins."""
    path = tmp_path / "collisions.db"
    investigation, run_id = str(uuid4()), str(uuid4())
    tenants = [str(uuid4()), str(uuid4())]
    with closing(ControlPlaneStore(path)):
        pass
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("PRAGMA foreign_keys=ON")
        for number, tenant in enumerate(tenants):
            investigation_data = {"id": investigation, "tenant_id": tenant, "question": f"Tenant {number}"}
            plan = {"input_set_version": f"tenant-{number}"}
            run = {"run_id": run_id, "tenant_id": tenant, "outcome": f"tenant-{number}"}
            database.execute(
                "INSERT INTO investigations VALUES (?, ?, ?)",
                (tenant, investigation, json.dumps(investigation_data)),
            )
            database.execute(
                "INSERT INTO investigation_plans VALUES (?, ?, 1, ?)",
                (tenant, investigation, json.dumps(plan)),
            )
            database.execute(
                "INSERT INTO investigation_runs VALUES (?, ?, ?, 1, NULL, ?, 'succeeded', ?)",
                (tenant, investigation, run_id, f"2026-12-0{number + 1}T00:00:00+00:00", json.dumps(run)),
            )
    with closing(ControlPlaneStore(path)) as store:
        for number, tenant in enumerate(tenants):
            saved = store.get_investigation_run(tenant, investigation, run_id)
            assert saved["tenant_id"] == tenant
            assert saved["plan"]["input_set_version"] == saved["outcome"] == f"tenant-{number}"
            history = store.list_investigations(tenant)
            assert len(history) == 1
            assert history[0]["question"] == f"Tenant {number}"
            assert history[0]["last_run_outcome"] == f"tenant-{number}"
        assert store.get_investigation_run(str(uuid4()), investigation, run_id) is None

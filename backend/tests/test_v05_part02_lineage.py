"""A02 model version storage and API behavior on both control databases."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.control_database import connect_control_database
from backend.core.evidence import ArtifactStore
from backend.core.idempotency import compute_request_hash
from backend.core.registration_dispatch import ModelVersion, RegistrationEvent
from backend.core.storage import ControlPlaneStore
from backend.schemas.entities import Project
from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres


VERSIONS = "/v1/model-versions"
PROJECT_VECTOR = VALID_VECTORS["create_project_request"]
NOW = datetime(2020, 1, 1, tzinfo=timezone.utc)
LEGACY_ROWS = {
    "projects": "id, tenant_id, data_json",
    "model_versions": "tenant_id, project_id, id, registration_digest, data_json",
    "verification_outbox": "tenant_id, id, model_version_id, status, subscription_ids_json, data_json",
    "idempotency_records": "tenant_id, idempotency_key, request_hash, status_code, body_json",
}
GRAPH_ROWS = {
    **LEGACY_ROWS,
    "model_families": "tenant_id, project_id, id",
    "version_edges": "tenant_id, project_id, child_id, position, parent_id, relationship",
}


@pytest.fixture(params=["sqlite", "postgres"])
def database(request, tmp_path):
    return tmp_path / "lineage.sqlite" if request.param == "sqlite" else request.getfixturevalue("postgres").database


def snapshot(database, tables):
    with closing(connect_control_database(database)) as conn:
        return {name: sorted(tuple(row) for row in conn.execute(f"SELECT {columns} FROM {name}").fetchall())
                for name, columns in tables.items()}


def parent(version, relationship="derived_from"):
    return {"version_id": version["id"], "relationship": relationship}


@pytest.fixture
def registry(database, tmp_path, monkeypatch):
    entries = []
    path = tmp_path / "registry.json"
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(path))
    tokens = TokenService(signing_secret="a02-model-lineage-test-only-key")

    def project(tenant):
        return Project(**PROJECT_VECTOR, id=uuid4(), tenant_id=tenant, owner_id=uuid4(), created_at=NOW)

    tenant, foreign_tenant, family = uuid4(), uuid4(), uuid4()
    primary, secondary, foreign = project(tenant), project(tenant), project(foreign_tenant)
    with closing(ControlPlaneStore(database)) as store:
        for record in (primary, secondary, foreign):
            store.save_project(record)

    def add(target, owner=primary, *, content="weights"):
        entries.append({
            "target_id": target, "tenant_id": str(owner.tenant_id), "family_id": str(family),
            "model_id": "example/model", "revision": "a" * 40, "tokenizer_revision": "b" * 40,
            "operations": ["behavioral"], "rights": ["observe"],
            "files": {
                "model.safetensors": compute_request_hash(content),
                "config.json": compute_request_hash("config"), "tokenizer.json": compute_request_hash("tokenizer"),
            },
        })
        path.write_text(json.dumps(entries), encoding="utf-8")

    def auth(owner, role=Role.DEVELOPER):
        return {"Authorization": f"Bearer {tokens.issue_actor_token(owner.tenant_id, owner.owner_id, role)}"}

    def client():
        return TestClient(create_app(
            db_path=database, token_service=tokens, artifact_store=ArtifactStore(), inline_investigation_worker=False,
            automatic_registration_dispatch=False,
        ), headers=auth(primary))

    return primary, secondary, foreign, family, add, auth, client


def register(client, target, project, parents=None, *, headers=None, key=None):
    payload = {"project_id": str(project.id), "target_id": target}
    if parents is not None:
        payload["parents"] = parents
    return post(client, VERSIONS, payload, headers=headers, key=key or str(uuid4()))


def test_a02_upgrades_populated_previous_schema_twice(database, monkeypatch, tmp_path):
    tenant, actor, family = uuid4(), uuid4(), uuid4()
    project = Project(**PROJECT_VECTOR, id=uuid4(), tenant_id=tenant, owner_id=actor, created_at=NOW)
    previous = ModelVersion(
        id=uuid4(), tenant_id=tenant, project_id=project.id, family_id=family, target_id="legacy",
        model_id="example/model", revision="a" * 40, tokenizer_revision="a" * 40,
        registration_digest=compute_request_hash("legacy registration"), artifact_digest=compute_request_hash("legacy bytes"),
        registered_by=actor, registered_at=NOW,
    )
    event = RegistrationEvent(id=uuid4(), model_version_id=previous.id, status="completed")
    previous_json = previous.model_dump(mode="json")
    receipt = {
        "model_version": previous_json, "event_id": str(event.id), "status_url": f"/v1/registration-events/{event.id}",
    }
    payload = {"project_id": str(project.id), "target_id": previous.target_id}
    old_hash = compute_request_hash({"operation": "register_model_version", "actor_id": str(actor), **payload})
    with monkeypatch.context() as before_upgrade:
        # The existing schema initializer creates the same original tables with this migration disabled.
        before_upgrade.setattr(ControlPlaneStore, "_migrate_model_lineage", lambda _: None)
        with closing(ControlPlaneStore(database)) as old:
            old.save_project(project)
    with closing(connect_control_database(database)) as connection, connection:
        connection.execute(
            "INSERT INTO model_versions (tenant_id, project_id, id, target_id, registration_digest, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(tenant), str(project.id), str(previous.id), previous.target_id, previous.registration_digest,
             json.dumps(previous_json, indent=2)),
        )
        connection.execute(
            "INSERT INTO verification_outbox (tenant_id, id, model_version_id, status, subscription_ids_json, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(tenant), str(event.id), str(previous.id), event.status, "[]", event.model_dump_json(indent=2)),
        )
        connection.execute(
            "INSERT INTO idempotency_records (tenant_id, idempotency_key, request_hash, status_code, body_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(tenant), "pre-upgrade", old_hash, 202, json.dumps(receipt, indent=2)),
        )
    legacy = snapshot(database, LEGACY_ROWS)
    family_path = f"/v1/projects/{project.id}/model-families/{family}"
    tokens = TokenService(signing_secret="a02-legacy-registry-test-key")
    auth = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, actor, Role.DEVELOPER)}"}
    manifest = tmp_path / "migration-registry.json"
    manifest.write_text(json.dumps([{
        "target_id": "child", "tenant_id": str(tenant), "family_id": str(family),
        "model_id": previous.model_id, "revision": "b" * 40, "tokenizer_revision": "b" * 40,
        "operations": ["behavioral"], "rights": ["observe"],
        "files": {name: compute_request_hash(name) for name in ("model.safetensors", "config.json", "tokenizer.json")},
    }]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))

    for upgrade in (1, 2):
        with TestClient(create_app(
            db_path=database, token_service=tokens, artifact_store=ArtifactStore(),
            inline_investigation_worker=False, automatic_registration_dispatch=False,
        ), headers=auth) as client:
            assert body(post(client, VERSIONS, payload, key="pre-upgrade"), 202) == receipt
            assert body(client.get(receipt["status_url"]), 200) == event.model_dump(mode="json")
            assert body(client.get(f"{VERSIONS}/{previous.id}"), 200) == {**previous_json, "parents": []}
            family_view = body(client.get(family_path), 200)
            if upgrade == 1:
                assert snapshot(database, LEGACY_ROWS) == legacy
                assert family_view["versions"] == [{**previous_json, "parents": []}]
                child = body(register(client, "child", project, [parent(previous_json)]), 202)["model_version"]
                upgraded = snapshot(database, GRAPH_ROWS)
            else:
                assert family_view["versions"] == [
                    {**previous_json, "parents": []}, {**child, "parents": [parent(previous_json)]},
                ]
        assert snapshot(database, GRAPH_ROWS) == upgraded
        assert all(set(records) <= set(upgraded[table]) for table, records in legacy.items())


def test_a02_reopens_ordered_lineage_and_identical_byte_alias(database, registry):
    primary, _, foreign, family, add, auth, open_client = registry
    for target in ("root", "second", "alias"):
        add(target)
    family_path = f"/v1/projects/{primary.id}/model-families/{family}"
    with open_client() as client:
        root = body(register(client, "root", primary), 202)["model_version"]
        second = body(register(client, "second", primary, [parent(root)]), 202)["model_version"]
        parents = [parent(second, "alias_of"), parent(root)]
        result = body(register(client, "alias", primary, parents, key="ordered-alias"), 202)
        alias = result["model_version"]
        assert alias["id"] != second["id"] and alias["artifact_digest"] == second["artifact_digest"]
        assert body(register(client, "alias", primary, parents, key="ordered-alias"), 202) == result
        assert body(register(client, "alias", primary, parents), 202) == result
        assert body(register(client, "alias", primary, list(reversed(parents))), 409)["error"] == "model_lineage_immutable"
        assert body(register(client, "alias", primary, list(reversed(parents)), key="ordered-alias"), 409)["error"] == (
            "idempotency_conflict"
        )
    before = snapshot(database, GRAPH_ROWS)
    for _ in range(2):
        with open_client() as client:
            assert body(client.get(f"{VERSIONS}/{alias['id']}"), 200) == {**alias, "parents": parents}
            family_view = body(client.get(family_path), 200)
            assert family_view["id"] == str(family)
            assert {row["id"]: row["parents"] for row in family_view["versions"]} == {
                root["id"]: [], second["id"]: [parent(root)], alias["id"]: parents,
            }
            assert client.get(family_path, headers=auth(foreign)).status_code == 404
            assert client.get(f"{VERSIONS}/{alias['id']}", headers=auth(foreign)).status_code == 404
        assert snapshot(database, GRAPH_ROWS) == before


def test_a02_rejects_invalid_edges_without_writes(database, registry):
    primary, secondary, foreign, _, add, auth, open_client = registry
    for target in ("root", "mid", "tip"):
        add(target)
    add("new", content="different")
    add("foreign", foreign)
    with open_client() as client:
        root = body(register(client, "root", primary), 202)["model_version"]
        mid = body(register(client, "mid", primary, [parent(root)]), 202)["model_version"]
        tip = body(register(client, "tip", primary, [parent(mid)]), 202)["model_version"]
        other_project = body(register(client, "root", secondary), 202)["model_version"]
        other_tenant = body(register(client, "foreign", foreign, headers=auth(foreign)), 202)["model_version"]
        before = snapshot(database, GRAPH_ROWS)
        for invalid in (other_project["id"], other_tenant["id"], str(uuid4())):
            response = register(client, "new", primary, [parent(root), parent({"id": invalid})])
            assert body(response, 404)["error"] == "model_parent_not_found"
            assert snapshot(database, GRAPH_ROWS) == before
        for cycle in (root, tip):
            assert body(register(client, "root", primary, [parent(cycle)]), 409)["error"] == "model_lineage_cycle"
            assert snapshot(database, GRAPH_ROWS) == before
        assert body(register(client, "new", primary, [parent(root, "alias_of")]), 409)["error"] == "model_alias_mismatch"
        assert register(client, "new", primary, [parent(root), parent(root)]).status_code == 400
        assert snapshot(database, GRAPH_ROWS) == before


def test_a02_concurrent_registration_freezes_one_parent_order(database, registry):
    primary, _, _, _, add, _, open_client = registry
    for target in ("one", "two", "child"):
        add(target)
    with open_client() as client, open_client() as other_client:
        one = body(register(client, "one", primary), 202)["model_version"]
        two = body(register(client, "two", primary), 202)["model_version"]
        barrier = Barrier(2)

        def submit(args):
            worker, parents = args
            barrier.wait(timeout=10)
            return register(worker, "child", primary, parents)

        with ThreadPoolExecutor(max_workers=2) as pool:
            order = [parent(one), parent(two)]
            responses = list(pool.map(submit, [(client, order), (other_client, order[::-1])]))
        assert sorted(res.status_code for res in responses) == [202, 409]
        winner = next(i for i, response in enumerate(responses) if response.status_code == 202)
        result = responses[winner].json()
        version = body(client.get(f"{VERSIONS}/{result['model_version']['id']}"), 200)
        assert version["parents"] == (order if winner == 0 else order[::-1])
    stored = snapshot(database, GRAPH_ROWS)
    assert len(stored["model_versions"]) == len(stored["verification_outbox"]) == len(stored["idempotency_records"]) == 3
    assert len(stored["version_edges"]) == 2

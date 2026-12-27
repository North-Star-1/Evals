"""A20 rehearses recovery from populated databases with v0.5 producers paused."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import perf_counter
from types import SimpleNamespace
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.core.mechanistic_bundle import verify_bundle
from backend.core.mechanistic_contracts import load_tenant_trust
from backend.core.mechanistic_decisions import SignedMechanisticDecision, verify_release_signature
from backend.core.model_registry import file_digest
from backend.core.release_rehearsal import RehearsalRecord, seal_no_go, verify_no_go
from backend.schemas.entities import Project
from backend.tests.test_decisions_api import VALID_VECTORS, _auth_headers, _setup_completed_campaign
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_baseline import V041, assert_golden, v041_goldens
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_part13_decisions import active_contract, calibrated_policy, configured, publish, run_contract
from backend.tests.test_v05_registration_dispatch import checkpoint


def sqlite_backup(source, destination):
    with closing(sqlite3.connect(source)) as incoming, closing(sqlite3.connect(destination)) as outgoing:
        incoming.backup(outgoing)
        assert outgoing.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert outgoing.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.fixture
def rehearsal_sqlite(v041_goldens, tmp_path):
    database = tmp_path / "migrated.sqlite"
    sqlite_backup(v041_goldens / "history.db", database)
    return SimpleNamespace(database=database)


def retain_report(name, report, record_property):
    record_property(name, json.dumps(report, sort_keys=True))
    path = os.environ.get("EVALS_A20_EVIDENCE_DIR")
    if path:
        root = Path(path)
        root.mkdir(parents=True, exist_ok=True)
        (root / f"{name}.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def test_a20_no_go_requires_blocker_and_verifies_separate_key_and_evidence(tmp_path):
    artifact = tmp_path / "profile-matrix.md"
    artifact.write_text("Test profile only\n", encoding="utf-8")
    record = RehearsalRecord(candidate_head="a" * 40, candidate_inventory_digest=file_digest(artifact),
                             recorded_at=datetime.now(timezone.utc), artifacts={artifact.name: file_digest(artifact)},
                             checks=[{"id": "independent-review", "status": "blocked", "result": "Awaiting assigned reviewer"}])
    key = Ed25519PrivateKey.generate()
    signed = seal_no_go(record, key)
    assert verify_no_go(signed, key.public_key(), directory=tmp_path) == record
    with pytest.raises(ValueError, match="signature"):
        verify_no_go(signed, Ed25519PrivateKey.generate().public_key())
    artifact.write_text("Different bytes\n", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact digest mismatch"):
        verify_no_go(signed, key.public_key(), directory=tmp_path)
    with pytest.raises(ValueError, match="requires a recorded blocker"):
        RehearsalRecord.model_validate({**record.model_dump(), "checks": [{**record.checks[0].model_dump(), "status": "passed"}]})


@pytest.mark.parametrize("compiler_source", [(True, "rehearsal_sqlite")], indirect=True)
def test_a20_sqlite_upgrade_pause_restore_history_and_old_reader(configured, v041_goldens, tmp_path, record_property):
    case, study, candidate, trust, _ = configured
    beginning = perf_counter()
    legacy = json.loads((v041_goldens / "goldens.json").read_bytes())
    routes = legacy["routes"]
    old_actor = VALID_VECTORS["actors"]["developer"]
    old_headers = _auth_headers(case.tokens.issue_actor_token(UUID(old_actor["tenant_id"]), UUID(old_actor["actor_id"]), Role.ADMIN))
    old_names = ("decision", "finding_history")
    for name in old_names:
        assert_golden(v041_goldens, legacy, name, case.client.get(routes[name], headers=old_headers).content)
    original_plan = json.loads((v041_goldens / "frozen_run.golden").read_bytes())["plan"]
    assert body(case.client.get(routes["frozen_run"], headers=old_headers), 200)["plan"] == original_plan

    calibrated_policy(case, study)
    contract = active_contract(case, "a20-restore")
    manifest, selection = run_contract(case, contract, candidate, "exact")
    signed = publish(case, {**manifest, "required": [selection]})
    assert signed["report"]["decision"] == "PASS"
    decision_id = signed["report"]["id"]
    release_path = f"/v1/release-decisions/{decision_id}"
    original = body(case.client.get(release_path), 200)
    assert original["current"] and original["reliance_allowed"]
    bundle = case.client.get(release_path + "/bundle")
    assert bundle.status_code == 200
    approval_trust = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", case.tenant)

    pair = {"project_id": str(case.finding.project_id), "reference_version_id": candidate["id"],
            "candidate_version_id": candidate["id"], "metrics": [{"name": "decoded_text"}], "seeds": [1],
            "examples": [{"id": "rollback-sentinel", "group_id": "sentinel", "prompt": "A rollback fixture"}]}
    queued = body(post(case.client, "/v1/checkpoint-comparisons", pair), 202)
    pending = body(case.client.get(queued["status_url"]), 200)
    assert pending["status"] == "queued"
    assert pending["preflight"]["metrics"][0]["reasons"] == ["reference:tokenizer_unavailable", "candidate:tokenizer_unavailable"]

    backup = tmp_path / "populated-backup.sqlite"
    restored = tmp_path / "restored.sqlite"
    sqlite_backup(case.database, backup)
    sqlite_backup(backup, restored)
    pause = create_app(db_path=restored, token_service=case.tokens, inline_investigation_worker=False,
                       inline_checkpoint_comparison_worker=True, automatic_registration_dispatch=True,
                       pause_v05_producers=True)
    with TestClient(pause, headers=case.client.headers) as reader:
        for name in old_names:
            assert_golden(v041_goldens, legacy, name, reader.get(routes[name], headers=old_headers).content)
        assert body(reader.get(routes["frozen_run"], headers=old_headers), 200)["plan"] == original_plan
        published = body(reader.get(release_path), 200)
        assert published == {"signed": signed, "current": False, "reliance_allowed": False,
                             "current_reasons": ["v05_producers_paused"]}
        linked = body(reader.get(f"/v1/verifications/{selection['run_id']}/release"), 200)
        assert linked == published
        drift = body(reader.get(release_path + "/drift"), 200)
        assert drift["decision"] == "PASS" and drift["current"] is False
        assert all(row["state"] == "historical" for row in drift["comparisons"][0]["groups"])
        assert body(reader.get(queued["status_url"]), 200)["status"] == "queued"
        for route, payload, headers in (
            ("/v1/checkpoint-comparisons", pair, None),
            ("/v1/model-versions", {"project_id": str(case.finding.project_id), "target_id": "paused"}, None),
            ("/v1/verifications", {**contract, "candidate_version_id": candidate["id"]}, None),
            ("/v1/release-decisions", {**manifest, "required": [selection]}, case.reviewer_auth),
            (f"/v1/verification-trigger-events/{uuid4()}/dispatch", None, None),
            (f"/v1/subscriptions/{uuid4()}/schedule/dispatch", None, None),
        ):
            assert body(post(reader, route, payload, headers=headers), 503)["error"] == "v05_producers_paused"
        assert reader.get(release_path, headers=case.foreign).status_code == 404
        assert reader.get(queued["status_url"], headers=case.foreign).status_code == 404
        assert body(reader.get(release_path + "/bundle"), 503)["error"] == "v05_producers_paused"
    offline = verify_bundle(bundle.content, trust, approval_trust, expected_tenant=case.tenant,
                            expected_decision=UUID(decision_id), now=case.clock.now(timezone.utc))
    assert offline.decision == "PASS" and offline.recomputed_components == 1 and not offline.evidence_expired

    # The archived reader gets its own copy, never the only modern backup.
    legacy_copy = tmp_path / "legacy-reader"
    legacy_copy.mkdir()
    sqlite_backup(backup, legacy_copy / "history.db")
    archived = v041_goldens.parent / "source"
    driver = """
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
helpers = runpy.run_path(sys.argv[1])
with helpers['historical_api'](Path(sys.argv[2])) as work:
    response = work.client.get(sys.argv[3])
    assert response.status_code == 200
    sys.stdout.buffer.write(response.content)
"""
    from backend.tests import test_v05_part01_baseline as baseline

    old = subprocess.run([sys.executable, "-I", "-B", "-c", driver, str(Path(baseline.__file__).resolve()),
                          str(legacy_copy), routes["decision"]], cwd=archived, capture_output=True, check=True, timeout=90)
    assert_golden(v041_goldens, legacy, "decision", old.stdout)
    retain_report("sqlite-rollback", {
        "status": "passed", "legacy_source_commit": V041, "legacy_records_byte_exact": list(old_names),
        "archived_reader_decision_byte_exact": True, "backup_sha256": file_digest(backup), "backup_bytes": backup.stat().st_size,
        "signed_decision": decision_id, "signed_report_digest": signed["signature"]["report_digest"],
        "paused_reliance_denied": True, "blocked_producers": 6, "pending_job_preserved": True,
        "legacy_frozen_plan_equal": True, "fresh_bundle_signing_paused": True,
        "cross_tenant_denied": True, "offline_recomputed_components": offline.recomputed_components,
        "elapsed_seconds": round(perf_counter() - beginning, 3), "evidence_scope": "synthetic_rehearsal",
    }, record_property)


def test_a20_postgres_template_backup_preserves_legacy_and_modern_history(tmp_path, monkeypatch, record_property):
    dsn = os.environ.get("EVALS_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set EVALS_TEST_POSTGRES_DSN to the disposable PostgreSQL cluster")
    psycopg = pytest.importorskip("psycopg")
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict
    from urllib.parse import urlsplit, urlunsplit

    if conninfo_to_dict(dsn).get("host") not in {"localhost", "127.0.0.1", "::1"}:
        pytest.skip("The physical clone test requires the disposable loopback cluster")
    suffix = uuid4().hex[:16]
    names = [f"a20_{lane}_{suffix}" for lane in ("source", "backup", "restored")]

    def db_url(name):
        base = urlsplit(dsn)
        return urlunsplit(base._replace(path=f"/{name}"))

    def clone(admin, destination, template=None):
        statement = sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(destination), sql.Identifier(template or "template0"))
        admin.execute(statement)
        created.append(destination)

    beginning = perf_counter()
    created = []
    source, backup, restored = names
    legacy_scope = VALID_VECTORS["actors"]["developer"]
    tenant, author = UUID(legacy_scope["tenant_id"]), UUID(legacy_scope["actor_id"])
    tokens = TokenService(signing_secret="a20-postgres-isolated-test-secret")
    reviewer = _auth_headers(tokens.issue_actor_token(tenant, uuid4(), Role.REVIEWER))
    key = Ed25519PrivateKey.generate()
    keys, trust = tmp_path / "operator-test-private.json", tmp_path / "operator-test-trust.json"
    keys.write_text(json.dumps({str(tenant): {"key_id": "a20-fixture", "private_key": key.private_bytes_raw().hex()}}), encoding="utf-8")
    trust.write_text(json.dumps({str(tenant): {"public_keys": {"a20-fixture": key.public_key().public_bytes_raw().hex()}}}), encoding="utf-8")
    monkeypatch.setenv("EVALS_MECHANISTIC_DECISION_KEYS_FILE", str(keys))
    monkeypatch.setenv("EVALS_MECHANISTIC_DECISION_TRUST_FILE", str(trust))
    project = Project(**VALID_VECTORS["create_project_request"], id=uuid4(), tenant_id=tenant, owner_id=author,
                      created_at=datetime.now(timezone.utc))
    artifacts = ArtifactStore()
    with psycopg.connect(dsn, autocommit=True) as admin:
        try:
            clone(admin, source)
            with psycopg.connect(db_url(source), autocommit=True) as legacy:
                legacy.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, data_json TEXT NOT NULL, rowid BIGSERIAL UNIQUE)")
                legacy.execute("INSERT INTO projects (id, tenant_id, data_json) VALUES (%s, %s, %s)",
                               (str(project.id), str(tenant), project.model_dump_json()))
            source_app = create_app(db_path=db_url(source), token_service=tokens, artifact_store=artifacts,
                                    inline_investigation_worker=False)
            source_app.state.test_artifacts = artifacts
            with TestClient(source_app) as client:
                developer, campaign, _ = _setup_completed_campaign(client, tokens)
                legacy_report = body(client.post(f"/campaigns/{campaign}/decision", headers=_auth_headers(developer, "a20-old")), 201)
                modern_report = body(post(client, "/v1/release-decisions", {"project_id": str(project.id)}, headers=reviewer), 201)
                assert modern_report["report"]["decision"] == "INSUFFICIENT EVIDENCE"
            clone(admin, backup, source)
            clone(admin, restored, backup)
            with TestClient(create_app(db_path=db_url(restored), token_service=tokens, artifact_store=artifacts, inline_investigation_worker=False,
                                       pause_v05_producers=True)) as reader:
                assert body(reader.get(f"/decisions/{legacy_report['id']}", headers=_auth_headers(developer)), 200) == legacy_report
                view = body(reader.get(f"/v1/release-decisions/{modern_report['report']['id']}", headers=reviewer), 200)
                assert view["signed"] == modern_report and not view["current"] and view["current_reasons"] == ["v05_producers_paused"]
                loaded = load_tenant_trust("EVALS_MECHANISTIC_DECISION_TRUST_FILE", tenant)
                verify_release_signature(SignedMechanisticDecision.model_validate(view["signed"]), loaded)
                assert body(post(reader, "/v1/release-decisions", {"project_id": str(project.id)}, headers=reviewer), 503)["error"] == "v05_producers_paused"
            with psycopg.connect(db_url(restored)) as database:
                assert database.execute("SELECT data_json FROM projects WHERE id=%s", (str(project.id),)).fetchone() == (project.model_dump_json(),)
                size, = database.execute("SELECT pg_database_size(current_database())").fetchone()
            retain_report("postgres-rollback", {
                "status": "passed", "version": admin.info.server_version, "clone_method": "CREATE DATABASE TEMPLATE",
                "legacy_project_byte_exact": True, "legacy_decision_equal": True, "modern_signature_valid": True,
                "modern_report_digest": modern_report["signature"]["report_digest"], "restored_database_bytes": size,
                "paused_publication_denied": True, "evidence_scope": "synthetic_rehearsal",
                "elapsed_seconds": round(perf_counter() - beginning, 3),
            }, record_property)
        finally:
            for database in reversed(created):
                admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))

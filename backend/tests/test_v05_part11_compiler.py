"""Part 11 source-verifier integration and the A01-10 API assertion."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.diagnostic_experiments import DiagnosticPlan, planned_sweep_cells
from backend.core.evidence import _sha256_digest
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import resolve_verified_source
from backend.core.storage import ControlPlaneStore
from backend.schemas.entities import Finding, Project
from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import NOW, fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan


def write_state(database):
    with closing(sqlite3.connect(database)) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND lower(name) LIKE '%subscription%'",
            )
        }
        rows = {}
        for table in ("contracts", "mechanistic_contract_versions", "idempotency_records", *sorted(tables)):
            quoted = table.replace('"', '""')
            rows[table] = connection.execute(f'SELECT * FROM "{quoted}" ORDER BY rowid').fetchall()
        return rows


@pytest.fixture
def compiler_source(tmp_path, monkeypatch, signed_source):
    documents, package, public_keys, _ = signed_source
    source = documents["source_eligibility.json"]
    binding = source["binding"]
    tenant, project_id, finding_id = (UUID(binding[field]) for field in ("tenant_id", "project_id", "finding_id"))
    author, reviewer = UUID(source["author_id"]), UUID(source["review"]["reviewer_id"])
    reference, rerun = UUID(documents["run.json"]["run_id"]), UUID(documents["rerun.json"]["run_id"])

    class Clock(datetime):
        current = NOW - timedelta(hours=1)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)

    monkeypatch.setattr("backend.core.findings.datetime", Clock)
    monkeypatch.setattr("backend.api.app.datetime", Clock)
    root = tmp_path / "operator-sources"
    trust_file = tmp_path / "operator-trust.json"
    monkeypatch.setenv("EVALS_CAPITAL_SOURCE_DIR", str(root))
    monkeypatch.setenv("EVALS_CAPITAL_SOURCE_TRUST_FILE", str(trust_file))
    trust_file.write_text(json.dumps({
        str(tenant): {"public_keys": {key: value.hex() for key, value in public_keys.items()}},
    }), encoding="utf-8")

    database = tmp_path / "control.db"
    with closing(ControlPlaneStore(database)) as store:
        store.save_project(Project(
            **VALID_VECTORS["create_project_request"], id=project_id, tenant_id=tenant,
            owner_id=author, created_at=Clock.now(timezone.utc),
        ))
    cell, = planned_sweep_cells(DiagnosticPlan.model_validate(documents["plan.json"]))
    finding = Finding(
        id=finding_id, tenant_id=tenant, project_id=project_id, revision=1, access_mode="white_box",
        target_version="fixture-checkpoint", hypothesis="Synthetic capital source hypothesis",
        claim_kind="mechanism_hypothesis", interpretation="supported", severity="medium",
        evidence_refs=[], validation_status="draft", investigation_id=UUID(fixture_id(11)),
        author_id=author, scope="capital-fixture", created_at=Clock.now(timezone.utc),
        claims=[{
            "id": "capital-test", "statement": "Synthetic intervention claim", "run_id": reference, "plan_version": 1,
            "diagnostic_cells": [{"cell_id": cell["cell_id"], "artifact_digest": _sha256_digest(b"fixture evidence")}],
        }],
    )
    with closing(FindingsRegistry(database)) as registry:
        registry.append(tenant_id=tenant, finding=finding)
        review = registry.review(
            finding=finding, reviewer_id=reviewer,
            payload=FindingReviewRequest(disposition="agree", rationale="Fixture review", expires_at=NOW),
            key="compiler-review", comparison_run_ids=[rerun],
        )
    source["review"] = review.model_dump(mode="json")
    binding["review_id"] = str(review.id)
    Clock.current = NOW - timedelta(seconds=1)

    def install_package(*, reviewed=False, corrupt_signature=False):
        # Only the isolated test key can simulate a reviewed operator attestation.
        source["evidence_scope"] = "reviewed" if reviewed else "synthetic"
        archive, signature = package(documents)
        if corrupt_signature:
            first = "1" if signature.signature[0] == "0" else "0"
            signature = signature.model_copy(update={"signature": first + signature.signature[1:]})
        directory = root / str(tenant) / str(project_id) / str(finding_id) / "1" / str(review.id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "bundle.zip").write_bytes(archive)
        (directory / "signature.json").write_text(signature.model_dump_json(), encoding="utf-8")
        return signature

    tokens = TokenService(signing_secret="compiler-isolated-test-signing-key")
    auth = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, author, Role.DEVELOPER)}"}
    reviewer_auth = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, reviewer, Role.REVIEWER)}"}
    foreign = {"Authorization": f"Bearer {tokens.issue_actor_token(UUID(int=99), author, Role.DEVELOPER)}"}
    request = {
        "contract_slug": "capital-source",
        "policy": {
            "F_ref": 0.5, "F_candidate": 0.4, "D": 0.25, "planned_looks": 1,
            "evaluation_horizon": (NOW + timedelta(days=30)).isoformat(),
            "calibration_digest": _sha256_digest(b"fixture calibration"),
        },
    }
    server = create_app(token_service=tokens, db_path=database, inline_investigation_worker=False)
    with TestClient(server, headers=auth) as client:
        yield SimpleNamespace(
            client=client, url=f"/v1/findings/{finding_id}/revisions/1/mechanistic-contracts",
            request=request, database=database, install_package=install_package, foreign=foreign,
            finding=finding, reviewer=reviewer, reviewer_auth=reviewer_auth,
        )


def test_a01_10_missing_source_creates_no_contract_or_subscription(compiler_source):
    case = compiler_source
    before = write_state(case.database)
    assert not before["contracts"] and not before["mechanistic_contract_versions"]
    assert post(case.client, case.url, case.request, headers=case.foreign).status_code == 403
    key = "a01-10-compile"
    for _ in range(2):
        denied = body(post(case.client, case.url, case.request, key=key), 409)
        assert denied["error"] == "missing_source_evidence"
        assert write_state(case.database) == before
    assert body(case.client.get("/contracts"), 200) == []

    # The very same authorized request can compile once its operator source is available.
    signature = case.install_package(reviewed=True)
    draft = body(post(case.client, case.url, case.request, key=key), 201)
    assert draft["status"] == "draft"
    assert draft["schema_version"] == "mechanistic.v1"
    assert draft["source"]["manifest_digest"] == signature.manifest_digest
    assert draft["policy"] == {**case.request["policy"], "evaluation_horizon": draft["policy"]["evaluation_horizon"]}
    assert datetime.fromisoformat(draft["policy"]["evaluation_horizon"].replace("Z", "+00:00")) == (
        NOW + timedelta(days=30)
    )
    assert draft["contract_digest"] == compute_request_hash({
        key: value for key, value in draft.items() if key != "contract_digest"
    })

    resource = f"/v1/mechanistic-contracts/{draft['id']}/versions/1"
    assert body(case.client.get(resource), 200) == draft
    assert case.client.get(resource, headers=case.foreign).status_code == 404
    assert body(post(case.client, case.url, case.request, key=key), 201) == draft
    after = write_state(case.database)
    assert len(after["mechanistic_contract_versions"]) == 1
    assert after["contracts"] == before["contracts"]
    assert {name: rows for name, rows in after.items() if "subscription" in name} == {
        name: rows for name, rows in before.items() if "subscription" in name
    }
    denied_legacy_approval = post(case.client, f"/contracts/{draft['id']}/approve", headers=case.reviewer_auth)
    assert denied_legacy_approval.status_code == 404


def test_a11_compiler_appends_a_successor_without_mutating_the_original(compiler_source):
    case = compiler_source
    case.install_package(reviewed=True)
    first = body(post(case.client, case.url, case.request, key="first-draft"), 201)
    changed = {**case.request, "policy": {**case.request["policy"], "D": 0.4}}
    denied = body(post(case.client, case.url, changed, key="first-draft"), 409)
    assert denied["error"] == "idempotency_conflict"

    second = body(post(case.client, case.url, changed, key="successor-draft"), 201)
    assert second["id"] == first["id"] and second["version"] == 2
    assert second["status"] == "draft" and second["contract_digest"] != first["contract_digest"]
    assert body(case.client.get(f"/v1/mechanistic-contracts/{first['id']}/versions/1"), 200) == first


@pytest.mark.parametrize(
    ("reviewed", "corrupt_signature", "expected_error"),
    [(False, False, "synthetic_source"), (True, True, "invalid_signature")],
)
def test_a11_compiler_verifies_operator_source_before_writing(compiler_source, reviewed, corrupt_signature, expected_error):
    case = compiler_source
    case.install_package(reviewed=reviewed, corrupt_signature=corrupt_signature)
    before = write_state(case.database)
    denied = body(post(case.client, case.url, case.request), 409)
    assert denied["error"] == expected_error
    assert write_state(case.database) == before


def test_a11_compiler_refuses_agreement_superseded_during_verification(compiler_source, monkeypatch):
    case = compiler_source
    case.install_package(reviewed=True)
    def supersede_after_verification(binding, *, now):
        verified = resolve_verified_source(binding, now=now)
        with closing(FindingsRegistry(case.database)) as registry:
            registry.review(
                finding=case.finding, reviewer_id=case.reviewer,
                payload=FindingReviewRequest(disposition="disagree", rationale="Newer fixture review"),
                key="superseding-review",
            )
        return verified

    monkeypatch.setattr("backend.api.app.resolve_verified_source", supersede_after_verification)
    denied = body(post(case.client, case.url, case.request), 409)
    assert denied["error"] == "source_review_changed"
    after = write_state(case.database)
    assert not after["contracts"] and not after["mechanistic_contract_versions"]

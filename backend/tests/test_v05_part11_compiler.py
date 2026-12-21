"""Part 11 source-verifier integration and the A01-10 API assertion."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.control_database import connect_control_database
from backend.core.diagnostic_experiments import DiagnosticPlan, planned_sweep_cells
from backend.core.evidence import ArtifactStore, _canonical_json_bytes, _sha256_digest
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import resolve_verified_source
from backend.core.mechanistic_lifecycle import MechanisticApproval, approval_message
from backend.core.storage import ControlPlaneStore
from backend.schemas.entities import Finding, Project
from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import NOW, SCORES, fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_postgres_queue import postgres


def write_state(database):
    with closing(connect_control_database(database)) as connection:
        rows = {}
        for table in ("contracts", "mechanistic_contract_versions", "mechanistic_contract_events",
                      "idempotency_records", "verification_subscriptions"):
            rows[table] = [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()]
        return rows


@pytest.fixture
def compiler_source(tmp_path, monkeypatch, signed_source, request):
    automatic_registration_dispatch = getattr(request, "param", True)
    database = tmp_path / "control.db"
    artifacts = None
    lookback = timedelta()
    if isinstance(automatic_registration_dispatch, tuple):
        automatic_registration_dispatch, database_fixture, *options = automatic_registration_dispatch
        if database_fixture is not None:
            database = request.getfixturevalue(database_fixture).database
            artifacts = ArtifactStore()
        if options:
            lookback = timedelta(days=options[0])
    documents, package, public_keys, _ = signed_source
    if lookback:
        for name in ("run.json", "rerun.json"):
            documents[name]["completed_at"] = (datetime.fromisoformat(documents[name]["completed_at"]) - lookback).isoformat()
    source = documents["source_eligibility.json"]
    binding = source["binding"]
    tenant, project_id, finding_id = (UUID(binding[field]) for field in ("tenant_id", "project_id", "finding_id"))
    author, reviewer = UUID(source["author_id"]), UUID(source["review"]["reviewer_id"])
    reference, rerun = UUID(documents["run.json"]["run_id"]), UUID(documents["rerun.json"]["run_id"])

    class Clock(datetime):
        current = NOW - timedelta(hours=1) - lookback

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
    approval_key_file = tmp_path / "operator-approval-keys.json"
    approval_trust_file = tmp_path / "operator-approval-trust.json"
    approval_key = Ed25519PrivateKey.generate()
    approval_public_key = approval_key.public_key()
    approval_key_file.write_text(json.dumps({str(tenant): {
        "key_id": "approval-test", "private_key": approval_key.private_bytes_raw().hex(),
    }}), encoding="utf-8")
    approval_trust_file.write_text(json.dumps({str(tenant): {
        "public_keys": {"approval-test": approval_public_key.public_bytes_raw().hex()},
    }}), encoding="utf-8")
    monkeypatch.setenv("EVALS_MECHANISTIC_APPROVAL_KEYS_FILE", str(approval_key_file))
    monkeypatch.setenv("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", str(approval_trust_file))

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

    directory = root / str(tenant) / str(project_id) / str(finding_id) / "1" / str(review.id)

    def install_package(*, reviewed=False, corrupt_signature=False, evidence_expires_at=None, edit_records=None):
        # Only the isolated test key can simulate a reviewed operator attestation.
        records = deepcopy(documents)
        records["source_eligibility.json"]["evidence_scope"] = "reviewed" if reviewed else "synthetic"
        if evidence_expires_at is not None:
            records["source_eligibility.json"]["evidence_expires_at"] = evidence_expires_at.isoformat()
        if edit_records is not None:
            edit_records(records)
        archive, signature = package(records)
        if corrupt_signature:
            first = "1" if signature.signature[0] == "0" else "0"
            signature = signature.model_copy(update={"signature": first + signature.signature[1:]})
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "bundle.zip").write_bytes(archive)
        (directory / "signature.json").write_text(signature.model_dump_json(), encoding="utf-8")
        return signature

    tokens = TokenService(signing_secret="compiler-isolated-test-signing-key")
    auth = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, author, Role.DEVELOPER)}"}
    author_admin = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, author, Role.ADMIN)}"}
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
    server = create_app(
        token_service=tokens, db_path=database, inline_investigation_worker=False,
        automatic_registration_dispatch=automatic_registration_dispatch, artifact_store=artifacts,
    )
    with TestClient(server, headers=auth) as client:
        yield SimpleNamespace(
            client=client, tokens=tokens, artifacts=artifacts, url=f"/v1/findings/{finding_id}/revisions/1/mechanistic-contracts",
            request=request, database=database, install_package=install_package, foreign=foreign,
            finding=finding, reviewer=reviewer, reviewer_auth=reviewer_auth, author_admin=author_admin,
            clock=Clock, archive_path=directory / "bundle.zip", source_trust_file=trust_file,
            approval_public_key=approval_public_key, approval_trust_file=approval_trust_file, tenant=tenant,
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

    # An available fixture-only package cannot substitute for the missing reviewed evidence.
    case.install_package()
    denied = body(post(case.client, case.url, case.request, key=key), 409)
    assert denied["error"] == "synthetic_source"
    assert write_state(case.database) == before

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



def submit_mechanistic_review(case, *, evidence_expires_at=None):
    case.install_package(reviewed=True, evidence_expires_at=evidence_expires_at)
    draft = body(post(case.client, case.url, case.request), 201)
    target = f"/v1/mechanistic-contracts/{draft['id']}/versions/{draft['version']}"
    expected = {"expected_digest": draft["contract_digest"]}
    reviewed = body(post(case.client, f"{target}/review", expected), 200)
    assert reviewed["status"] == "review"
    return draft, target, expected


def approve_mechanistic_review(case, target, expected):
    approved = body(post(case.client, f"{target}/approve", expected, headers=case.reviewer_auth), 200)
    assert approved["status"] == "approved"
    return approved


def assert_no_subscriptions(state):
    assert all(not rows for name, rows in state.items() if "subscription" in name)


def test_a11_distinct_approver_signs_frozen_version_before_activation(compiler_source):
    case = compiler_source
    draft, target, expected = submit_mechanistic_review(case)
    before = write_state(case.database)
    denied = post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth)
    assert body(denied, 409)["error"] == "mechanistic_state_conflict"
    self_approval = post(case.client, f"{target}/approve", expected, headers=case.author_admin)
    assert body(self_approval, 409)["error"] == "mechanistic_self_approval"
    changed_digest = {"expected_digest": _sha256_digest(b"different draft")}
    denied = post(case.client, f"{target}/approve", changed_digest, headers=case.reviewer_auth)
    assert body(denied, 409)["error"] == "mechanistic_digest_mismatch"
    assert write_state(case.database) == before

    approved = approve_mechanistic_review(case, target, expected)
    assert [event["status"] for event in approved["events"]] == ["review", "approved"]
    approval = MechanisticApproval.model_validate(approved["events"][-1]["approval"])
    assert approval.approved_by == case.reviewer
    assert approval.contract_digest == draft["contract_digest"]
    case.approval_public_key.verify(bytes.fromhex(approval.signature), approval_message(approval))

    active = body(post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth, key="activate"), 200)
    assert active["status"] == "active"
    assert active["contract_digest"] == draft["contract_digest"]
    assert active["events"][:2] == approved["events"]
    assert body(case.client.get(target), 200) == active
    assert body(post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth, key="activate"), 200) == active
    state = write_state(case.database)
    assert len(state["mechanistic_contract_events"]) == 3
    original = json.loads(state["mechanistic_contract_versions"][0][-1])
    assert original == draft
    assert not state["contracts"]
    assert_no_subscriptions(state)

    retired = body(post(case.client, f"{target}/retire", expected, headers=case.reviewer_auth), 200)
    assert retired["status"] == "retired"
    assert retired["events"][:3] == active["events"]


@pytest.mark.parametrize(("variant", "reason"), [
    ("missing", "missing_source_evidence"),
    ("expired-review", "review_expired"),
    ("expired-artifact", "source_evidence_expired"),
    ("superseded-review", "source_review_changed"),
    ("replacement", "source_manifest_changed"),
    ("revoked-source-key", "untrusted_signer"),
    ("revoked-approval-key", "untrusted_approval_signer"),
])
def test_a11_activation_with_ineligible_evidence_writes_nothing(compiler_source, variant, reason):
    case = compiler_source
    artifact_expiry = NOW - timedelta(milliseconds=500) if variant == "expired-artifact" else None
    _, target, expected = submit_mechanistic_review(case, evidence_expires_at=artifact_expiry)
    approved = approve_mechanistic_review(case, target, expected)

    if variant == "missing":
        case.archive_path.unlink()
    elif variant == "expired-review":
        case.clock.current = NOW
    elif variant == "expired-artifact":
        case.clock.current = artifact_expiry
    elif variant == "superseded-review":
        with closing(FindingsRegistry(case.database)) as registry:
            registry.review(
                finding=case.finding, reviewer_id=case.reviewer,
                payload=FindingReviewRequest(disposition="disagree", rationale="Superseding fixture review"),
                key="withdraw-independent-agreement",
            )
    elif variant == "replacement":
        case.install_package(reviewed=True, evidence_expires_at=NOW + timedelta(days=2))
    else:
        trust_path = case.source_trust_file if variant == "revoked-source-key" else case.approval_trust_file
        trust = json.loads(trust_path.read_text(encoding="utf-8"))
        tenant_config = trust[str(case.tenant)]
        tenant_config["revoked_key_ids"] = list(tenant_config["public_keys"])
        trust_path.write_text(json.dumps(trust), encoding="utf-8")

    before = write_state(case.database)
    denied = post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth, key="try-activation")
    assert body(denied, 409)["error"] == reason
    assert body(case.client.get(target), 200) == approved
    assert write_state(case.database) == before
    assert len(before["mechanistic_contract_events"]) == 2
    assert_no_subscriptions(before)

    if variant == "missing":
        case.install_package(reviewed=True)
        active = post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth, key="try-activation")
        assert body(active, 200)["status"] == "active"


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a11_mutated_signed_policy_cannot_activate(compiler_source):
    case = compiler_source
    draft, target, expected = submit_mechanistic_review(case)
    approve_mechanistic_review(case, target, expected)
    modified = deepcopy(draft)
    modified["policy"]["D"] = 0.75
    modified["contract_digest"] = compute_request_hash({
        name: value for name, value in modified.items() if name != "contract_digest"
    })
    with closing(connect_control_database(case.database)) as connection, connection:
        connection.execute("UPDATE mechanistic_contract_versions SET data_json=?", (json.dumps(modified),))

    before = write_state(case.database)
    denied = post(case.client, f"{target}/activate", {"expected_digest": modified["contract_digest"]},
                  headers=case.reviewer_auth)
    assert body(denied, 409)["error"] == "approval_integrity_error"
    assert write_state(case.database) == before
    assert_no_subscriptions(before)


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a11_superseded_source_cannot_be_signed_for_approval(compiler_source):
    case = compiler_source
    original, target, expected = submit_mechanistic_review(case)
    approved = approve_mechanistic_review(case, target, expected)
    successor, successor_target, successor_digest = submit_mechanistic_review(case)
    assert successor["id"] == original["id"] and successor["version"] == original["version"] + 1
    assert successor["source"]["review_digest"] == original["source"]["review_digest"]
    with closing(FindingsRegistry(case.database)) as registry:
        registry.review(
            finding=case.finding, reviewer_id=case.reviewer,
            payload=FindingReviewRequest(disposition="disagree", rationale="Source agreement withdrawn"),
            key="disagreement-before-approval",
        )
    before = write_state(case.database)
    denied = post(case.client, f"{successor_target}/approve", successor_digest, headers=case.reviewer_auth)
    assert body(denied, 409)["error"] == "source_review_changed"
    denied = post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth)
    assert body(denied, 409)["error"] == "source_review_changed"
    assert body(case.client.get(target), 200) == approved
    record = body(case.client.get(successor_target), 200)
    assert [event["status"] for event in record["events"]] == ["review"]
    assert write_state(case.database) == before


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a11_draft_freezes_the_signed_protocol_and_review_separately_from_policy(compiler_source, v041_plan):
    case = compiler_source
    draft, target, expected = submit_mechanistic_review(case)
    protocol = draft["experiment"]["protocol"]
    original = v041_plan.model_dump(mode="json")
    assert protocol["controls"] == original["controls"]
    assert protocol["resource_limit"] == original["resource_limit"]
    assert protocol["inputs"][0]["input_digest"] == compute_request_hash(original["inputs"][0])
    assert protocol["inputs"][0]["token_role"] == original["inputs"][0]["token_role"]
    assert protocol["required_arms"] == [
        "clean", "changed", "patched", "clean_sham", "changed_sham", "matched_control", "reverse", "half_strength",
    ]
    assert draft["source"]["claim_scope"] == case.finding.scope
    assert draft["decision"]["effect"] == "signed_patch_minus_matched_control"
    assert draft["decision"]["independent_unit"] == "group"
    assert draft["decision"]["minimum_eligible_groups"] == v041_plan.frozen_hypothesis.planned_groups
    approved = approve_mechanistic_review(case, target, expected)
    assert approved["events"][-1]["approval"]["source_review_digest"] == draft["source"]["review_digest"]


def test_a11_does_not_compile_a_finding_from_a_different_signed_investigation(compiler_source):
    case = compiler_source
    case.install_package(reviewed=True, edit_records=lambda records: records["investigation.json"].update(id=fixture_id(999)))
    before = write_state(case.database)
    assert body(post(case.client, case.url, case.request), 409)["error"] == "source_lineage_mismatch"
    assert write_state(case.database) == before


def test_a11_claim_citations_must_match_retained_reference_artifacts(compiler_source, v041_plan):
    case = compiler_source
    cell, = planned_sweep_cells(v041_plan)

    def retain_artifacts(records):
        source = records["source_eligibility.json"]
        for member, artifact_id in (("run.json", fixture_id(40)), ("rerun.json", fixture_id(41))):
            run_id = records[member]["run_id"]
            path = f"artifacts/{run_id}/{artifact_id}.json"
            # The fixture finding cites a different digest for this same cell.
            artifact = {**cell, "scores": SCORES, "control_mapping": source["controls"][cell["input_id"]]}
            records[path] = artifact
            records["artifact_manifests.json"].append({
                "run_id": run_id, "artifact_id": artifact_id, "path": path,
                "sha256": _sha256_digest(_canonical_json_bytes(artifact)),
                "retention_until": source["evidence_expires_at"],
            })

    case.install_package(reviewed=True, edit_records=retain_artifacts)
    before = write_state(case.database)
    assert body(post(case.client, case.url, case.request), 409)["error"] == "source_lineage_mismatch"
    assert write_state(case.database) == before


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a11_concurrent_drafts_get_distinct_frozen_versions_and_replay(compiler_source):
    case = compiler_source
    case.install_package(reviewed=True)
    other_app = create_app(
        db_path=case.database, token_service=case.tokens, artifact_store=case.artifacts,
        inline_investigation_worker=False, automatic_registration_dispatch=False,
    )
    barrier = Barrier(2, timeout=10)

    def compile_version(client, key, margin):
        payload = {**case.request, "policy": {**case.request["policy"], "D": margin}}
        barrier.wait()
        version = body(post(client, case.url, payload, key=key), 201)
        assert body(post(client, case.url, payload, key=key), 201) == version
        return version

    with TestClient(other_app, headers=case.client.headers) as other, ThreadPoolExecutor(2) as pool:
        first = pool.submit(compile_version, case.client, "compile-a11-first", 0.25)
        second = pool.submit(compile_version, other, "compile-a11-second", 0.5)
        versions = [first.result(timeout=30), second.result(timeout=30)]
    assert versions[0]["id"] == versions[1]["id"]
    assert {item["version"] for item in versions} == {1, 2}
    assert len({item["contract_digest"] for item in versions}) == 2
    assert len(write_state(case.database)["mechanistic_contract_versions"]) == 2


def test_a11_legacy_version_and_approval_keep_original_bytes(compiler_source):
    case = compiler_source
    case.install_package(reviewed=True)
    draft = body(post(case.client, case.url, case.request), 201)
    del draft["decision"], draft["experiment"]["protocol"]
    for name in ("review_digest", "finding_digest", "claim_scope"):
        del draft["source"][name]
    draft["contract_digest"] = compute_request_hash({key: value for key, value in draft.items() if key != "contract_digest"})
    encoded = json.dumps(draft)
    with closing(connect_control_database(case.database)) as connection, connection:
        connection.execute("UPDATE mechanistic_contract_versions SET data_json=? WHERE contract_id=?", (encoded, draft["id"]))
    target = f"/v1/mechanistic-contracts/{draft['id']}/versions/1"
    assert body(case.client.get(target), 200) == draft
    expected = {"expected_digest": draft["contract_digest"]}
    body(post(case.client, target + "/review", expected), 200)
    approved = approve_mechanistic_review(case, target, expected)
    approval = approved["events"][-1]["approval"]
    assert "source_review_digest" not in approval
    case.approval_public_key.verify(bytes.fromhex(approval["signature"]), approval_message(MechanisticApproval.model_validate(approval)))
    activated = body(post(case.client, target + "/activate", expected, headers=case.reviewer_auth), 200)
    assert activated["events"][:2] == approved["events"]
    assert write_state(case.database)["mechanistic_contract_versions"][0][-1] == encoded

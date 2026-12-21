"""Part 01 compatibility checks against the pinned v0.4 and v0.4.1 readers."""

from contextlib import closing, contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core import bundles
from backend.core.bundles import verify_bundle_archive
from backend.core.diagnostic_experiments import DiagnosticPlan, validation_plan
from backend.core.evidence import SqliteArtifactStore
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.release_gate import ReleaseGateEvaluator
from backend.schemas.entities import ReleaseDecision
from backend.tests.test_decisions_api import VALID_VECTORS, _auth_headers, _setup_completed_campaign
from backend.tests.test_investigation_findings import (
    REVISION, TARGET, RetryDecisionAdapter, body, post, review, start_finding,
)
from backend.tests.test_intervention_reproduction import reproduce
from backend.tests.test_investigation_interventions import ControlledAdapter, internal_plan, open_workspace
from backend.tests.test_investigations_api import save_plan, wait_for_run


ROOT = Path(__file__).resolve().parents[2]
V04 = "af7c8cc3a4608f396ad64ed7d5d33e2701b8d010"
V041 = "56225d316ab079a0664d3afcf99c6279cae5e25d"
RERUN_KEY = "a01-historical-rerun"
HISTORICAL_BUNDLE_KEY = "a01-historical-bundle-test-key"
RECORD_QUERIES = {
    "plans": "SELECT data_json FROM investigation_plans ORDER BY investigation_id, version",
    "contracts": "SELECT data_json FROM contracts ORDER BY id",
    "reviews": "SELECT data FROM finding_reviews ORDER BY id",
    "rerun_receipt": "SELECT body_json FROM idempotency_records WHERE idempotency_key = 'a01-historical-rerun'",
    "decisions": "SELECT data_json FROM release_reports ORDER BY decision_id",
}


def git(*args, check=True):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=check)


def digest(raw):
    return "sha256:" + sha256(raw).hexdigest()


def stored_records(directory):
    with closing(sqlite3.connect(directory / "history.db")) as db:
        return {
            name: [row[0].encode("utf-8") for row in db.execute(query)]
            for name, query in RECORD_QUERIES.items()
        }


@contextmanager
def historical_api(directory, *, execute=False):
    actors = VALID_VECTORS["actors"]
    tenant = UUID(actors["developer"]["tenant_id"])
    author = UUID(actors["developer"]["actor_id"])
    reviewer = UUID(actors["reviewer"]["actor_id"])
    tokens = TokenService(signing_secret="a01-synthetic-test-secret")

    def headers(actor, role):
        return _auth_headers(tokens.issue_actor_token(tenant, actor, role))

    target = ForensicsTarget(
        tenant_id=tenant, model_id=RetryDecisionAdapter.model_id, revision=REVISION,
        rights=("observe",), available_signals=("text",), adapter_factory=RetryDecisionAdapter,
    )
    artifacts = SqliteArtifactStore(directory / "artifacts.db")
    try:
        app = create_app(
            token_service=tokens, db_path=directory / "history.db", artifact_store=artifacts,
            forensics_service=ForensicsService({TARGET: target}), inline_investigation_worker=execute,
        )
        app.state.test_artifacts = artifacts
        with TestClient(app, headers=headers(author, Role.ADMIN)) as client:
            yield SimpleNamespace(
                client=client, tokens=tokens, tenant=str(tenant), author_id=str(author),
                reviewer_id=str(reviewer), reviewer=headers(reviewer, Role.REVIEWER),
            )
    finally:
        # create_app owns the control database, while the caller owns this artifact store.
        artifacts._db.close()


def capture_historical_records(directory, source_commit):
    """Run in the archived checkout to create synthetic records and raw goldens."""
    directory.mkdir()
    with historical_api(directory, execute=True) as work:
        client = work.client
        finding, source = start_finding(work)
        body(post(client, "/findings", finding), 201)
        body(review(work, finding["id"]), 201)
        finding_url = f"/findings/{finding['id']}"
        rerun_url = f"{finding_url}/revisions/1/reruns"
        rerun_request = {"run_id": source["run_id"]}
        receipt = post(client, rerun_url, rerun_request, headers=work.reviewer, key=RERUN_KEY)
        rerun = wait_for_run(client, body(receipt, 202)["status_url"])
        assert rerun["source_run_id"] == source["run_id"]
        assert rerun["plan_version"] == source["plan_version"]

        investigation = source["investigation_id"]
        later = save_plan(client, investigation, {**source["plan"], "seeds": [17]})
        assert later["version"] > rerun["plan_version"]
        body(post(client, "/findings", {**finding, "revision": 2, "interpretation": "inconclusive"}), 201)

        developer, campaign, _ = _setup_completed_campaign(client, work.tokens)
        decision = body(client.post(
            f"/campaigns/{campaign}/decision", headers=_auth_headers(developer, "a01-decision"),
        ), 201)
        export = f"/investigations/{investigation}/bundle?run_id={source['run_id']}"
        if source_commit == V041:
            os.environ["EVALS_BUNDLE_SIGNING_SECRET"] = HISTORICAL_BUNDLE_KEY
            export += "&include_epistemic_status=true"
        else:
            os.environ.pop("EVALS_BUNDLE_SIGNING_SECRET", None)
        routes = {
            "frozen_run": source["status_url"],
            "contracts": "/contracts",
            "finding_history": finding_url,
            "rerun": rerun["status_url"],
            "decision": f"/decisions/{decision['id']}",
            "json_export": export,
            "zip_export": export + "&format=zip",
        }
        responses = {name: client.get(url) for name, url in routes.items()}
        assert all(response.status_code == 200 for response in responses.values())
        responses["rerun_receipt"] = receipt
        for name, response in responses.items():
            (directory / f"{name}.golden").write_bytes(response.content)
        metadata = {
            "source_commit": source_commit,
            "routes": routes, "rerun_url": rerun_url, "rerun_request": rerun_request,
            "manifest_digest": responses["zip_export"].headers["X-Evals-Manifest-Digest"],
            "sha256": {name: digest(response.content) for name, response in responses.items()},
            "byte_lengths": {name: len(response.content) for name, response in responses.items()},
        }
    diagnostic = validation_plan(
        {"run_id": source["run_id"], "plan_version": 1, "plan": {
            "inputs": [{"group_id": "discovery", "prompt": "Discovery prompt"}],
            "metric": {"name": "candidate_margin", "units": "nats", "target_token": " A", "foil_token": " B"},
            "expected_direction": "increase", "absolute_tolerance": 0.001,
            "resource_limit": {"max_runtime_seconds": 5, "max_activation_elements": 32},
            "seeds": [7], "repetitions": 1,
        }},
        {"cell_id": digest(b"discovery"), "artifact_digest": digest(b"score"), "layer": 1,
         "component": "mlp", "token_index": 1, "donor_token_index": 1},
        "subject",
        {"dataset_id": "a01-fixture", "version": 1, "content_digest": digest(b"sample"), "seed": 7, "items": [{
            "item_id": "held-out", "group_id": "held-out", "split": "validation", "token_role": "subject",
            "prompt": "Test subject B", "patch_prompt": "Test subject A", "target_token": " A",
            "foil_token": " B", "expected_output": "A", "recipient_token_index": 1, "donor_token_index": 1,
        }]},
    ).model_dump_json().encode("utf-8")
    (directory / "diagnostic_plan.golden").write_bytes(diagnostic)
    metadata["sha256"]["diagnostic_plan"] = digest(diagnostic)
    metadata["byte_lengths"]["diagnostic_plan"] = len(diagnostic)
    records = stored_records(directory)
    assert all(records.values())
    metadata["stored_sha256"] = {name: [digest(raw) for raw in values] for name, values in records.items()}
    (directory / "goldens.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")


def archived_goldens(tmp_path_factory, record_testsuite_property, source_commit, label):
    if git("cat-file", "-e", f"{source_commit}^{{commit}}", check=False).returncode:
        pytest.skip(f"Historical commit {source_commit} is unavailable. A01 compatibility remains open.")
    root = tmp_path_factory.mktemp(f"v05-a01-{label}")
    archive = root / "source.zip"
    git("archive", "--format=zip", f"--output={archive}", source_commit, "backend", "data/tests")
    historical = root / "source"
    with ZipFile(archive) as snapshot:
        snapshot.extractall(historical)
    goldens = root / "goldens"
    # Isolated mode drops PYTHONPATH. Explicitly import the application from the archived source.
    command = (
        "import runpy, sys; from pathlib import Path; "
        "sys.path.insert(0, str(Path.cwd())); runpy.run_path(sys.argv[1], run_name='__main__')"
    )
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", command, str(Path(__file__).resolve()), str(goldens), source_commit],
        cwd=historical, timeout=120, check=True,
    )
    record_testsuite_property(f"A01_{label}_candidate_commit", git("rev-parse", "HEAD").stdout.strip())
    record_testsuite_property(f"A01_{label}_candidate_status", git("status", "--porcelain").stdout.strip())
    record_testsuite_property(f"A01_{label}_profile", f"{sys.platform}, Python {sys.version.split()[0]}, SQLite, synthetic offline")
    record_testsuite_property(f"A01_{label}_golden_manifest", (goldens / "goldens.json").read_text(encoding="utf-8"))
    return goldens


@pytest.fixture(scope="module")
def v04_goldens(tmp_path_factory, record_testsuite_property):
    return archived_goldens(tmp_path_factory, record_testsuite_property, V04, "v04")


@pytest.fixture(scope="module")
def v041_goldens(tmp_path_factory, record_testsuite_property):
    return archived_goldens(tmp_path_factory, record_testsuite_property, V041, "v041")


@pytest.fixture
def baseline(v04_goldens, tmp_path):
    directory = tmp_path / "history"
    shutil.copytree(v04_goldens, directory)
    metadata = json.loads((v04_goldens / "goldens.json").read_text(encoding="utf-8"))
    return directory, metadata


def assert_golden(directory, metadata, name, actual):
    expected = (directory / f"{name}.golden").read_bytes()
    assert len(expected) == metadata["byte_lengths"][name]
    assert digest(expected) == metadata["sha256"][name]
    assert actual == expected, f"{name}: expected {digest(expected)}, got {digest(actual)}"


def test_a01_01_v041_source_is_integrated(record_property):
    record_property("commit", git("rev-parse", "HEAD").stdout.strip())
    record_property("working_tree", git("status", "--porcelain").stdout.strip())
    if git("cat-file", "-e", f"{V041}^{{commit}}", check=False).returncode:
        pytest.skip(f"A01-01 open: v0.4.1 commit {V041} is unavailable locally.")
    assert git("merge-base", "--is-ancestor", V041, V04, check=False).returncode == 1
    assert git("merge-base", "--is-ancestor", V041, "HEAD", check=False).returncode == 0, (
        f"A01-01 open: v0.4.1 commit {V041} is present but absent from HEAD ancestry."
    )
    record_property("intervening_commits", git("log", "--oneline", f"{V041}..HEAD").stdout.strip())


def test_a01_02_v04_validation_schema_round_trips(baseline):
    directory, metadata = baseline
    raw = (directory / "diagnostic_plan.golden").read_bytes()
    plan = DiagnosticPlan.model_validate_json(raw)
    assert plan.protocol_version == "diagnostic-v2"
    assert plan.mode == "validation"
    assert plan.discovery.plan_version == 1
    assert plan.dataset.sample_ids == ["held-out"]
    assert plan.inputs[0].token_role == "subject"
    assert plan.controls.random_component == "mlp"
    assert_golden(directory, metadata, "diagnostic_plan", plan.model_dump_json().encode("utf-8"))
    saved = json.loads(raw)
    with pytest.raises(ValidationError, match="protocol_version"):
        DiagnosticPlan.model_validate({**saved, "protocol_version": "unsupported"})
    del saved["controls"]
    with pytest.raises(ValidationError, match="matched control"):
        DiagnosticPlan.model_validate(saved)


@pytest.mark.parametrize("name", ["frozen_run", "contracts", "finding_history", "rerun", "decision", "rerun_receipt"])
def test_a01_03_reopens_byte_exact_records(baseline, name):
    directory, metadata = baseline

    def check_stored_records():
        for name, values in stored_records(directory).items():
            assert [digest(raw) for raw in values] == metadata["stored_sha256"][name]

    check_stored_records()
    for _ in range(2):
        with historical_api(directory) as work:
            if name == "rerun_receipt":
                response = post(work.client, metadata["rerun_url"], metadata["rerun_request"],
                                headers=work.reviewer, key=RERUN_KEY)
                assert response.status_code == 202, response.text
            else:
                response = work.client.get(metadata["routes"][name])
                assert response.status_code == 200, response.text
            assert_golden(directory, metadata, name, response.content)
            if name in {"frozen_run", "rerun"}:
                expanded = work.client.get(metadata["routes"][name], params={"include_epistemic_status": True})
                assert expanded.status_code == 200, expanded.text
                view = expanded.json()
                status = view["evidence_assessment"].pop("epistemic_status")
                assert set(status) == {"intervention_support", "statistical_replication",
                                       "independent_reproduction", "reviewer_approval"}
                assert view == response.json()
        check_stored_records()


@pytest.mark.parametrize("export_format", ["json", "zip"])
def test_a01_04_reopens_unsigned_export(baseline, export_format):
    directory, metadata = baseline
    archive = (directory / "zip_export.golden").read_bytes()
    assert digest(archive) == metadata["sha256"]["zip_export"]
    manifest = verify_bundle_archive(BytesIO(archive), expected_manifest_digest=metadata["manifest_digest"])
    assert "signature" not in manifest
    with historical_api(directory) as work:
        response = work.client.get(metadata["routes"][f"{export_format}_export"])
        assert response.status_code == 200, response.text

    if export_format == "json":
        assert_golden(directory, metadata, "json_export", response.content)
        assert response.json()["manifest"] == manifest
    else:
        with ZipFile(BytesIO(archive)) as old, ZipFile(BytesIO(response.content)) as new:
            assert new.namelist() == old.namelist()
            for name in old.namelist():
                assert new.read(name) == old.read(name), name
        assert response.headers["X-Evals-Manifest-Digest"] == metadata["manifest_digest"]
        with pytest.raises(ValueError, match="manifest digest mismatch"):
            verify_bundle_archive(BytesIO(archive), expected_manifest_digest="sha256:" + "0" * 64)


def test_a01_04_09_legacy_hmac_decision_rejects_wrong_key_and_changed_signature(baseline):
    directory, _ = baseline
    decision = ReleaseDecision.model_validate_json((directory / "decision.golden").read_bytes())
    legacy = ReleaseGateEvaluator()
    assert decision.signature.startswith("hmac-sha256:")
    assert legacy.verify_signature(decision)
    assert not ReleaseGateEvaluator(signing_secret="a01-different-test-key").verify_signature(decision)
    changed = ("0" if decision.signature[-1] != "0" else "1")
    assert not legacy.verify_signature(decision.model_copy(update={"signature": decision.signature[:-1] + changed}))


def test_a01_04_reopens_pinned_v041_hmac_exports(v041_goldens, tmp_path, monkeypatch):
    directory = tmp_path / "history"
    shutil.copytree(v041_goldens, directory)
    metadata = json.loads((directory / "goldens.json").read_text(encoding="utf-8"))
    assert metadata["source_commit"] == V041
    archive = (directory / "zip_export.golden").read_bytes()
    assert_golden(directory, metadata, "zip_export", archive)
    saved_json = (directory / "json_export.golden").read_bytes()
    anchored = metadata["manifest_digest"]
    manifest = verify_bundle_archive(BytesIO(archive), expected_manifest_digest=anchored,
                                     signing_secret=HISTORICAL_BUNDLE_KEY)
    assert json.loads(saved_json)["manifest"] == manifest
    assert bundles.verify_manifest_signature(manifest, HISTORICAL_BUNDLE_KEY)
    assert not bundles.verify_manifest_signature(manifest, "different-historical-test-key")
    with pytest.raises(ValueError, match="signature invalid"):
        verify_bundle_archive(BytesIO(archive), expected_manifest_digest=anchored,
                              signing_secret="different-historical-test-key")

    monkeypatch.setenv("EVALS_BUNDLE_SIGNING_SECRET", HISTORICAL_BUNDLE_KEY)
    with historical_api(directory) as work:
        response = work.client.get(metadata["routes"]["json_export"])
        assert response.status_code == 200, response.text
        assert_golden(directory, metadata, "json_export", response.content)
        signed_zip = work.client.get(metadata["routes"]["zip_export"])
        assert signed_zip.status_code == 200, signed_zip.text
    assert signed_zip.headers["X-Evals-Manifest-Digest"] == anchored
    with ZipFile(BytesIO(archive)) as old, ZipFile(BytesIO(signed_zip.content)) as new:
        assert new.namelist() == old.namelist()
        for name in old.namelist():
            assert new.read(name) == old.read(name), name
    assert digest((directory / "zip_export.golden").read_bytes()) == metadata["sha256"]["zip_export"]


@pytest.mark.parametrize("omitted", [None, "baseline", "sham", "patch"],
                         ids=["complete", "missing-baseline", "missing-sham", "missing-patch"])
def test_a01_05_06_v04_reproduction_checks_each_measured_arm(open_workspace, internal_plan, omitted):
    class Versioned(ControlledAdapter):
        adapter_version = "a01-adapter"
        tokenizer_version = "a01-tokenizer"
        model_config_version = "a01-config"

    class Repeated(Versioned):
        def executor(self, *, target_token):
            scorer = super().executor(target_token=target_token)

            def measure(*, seed, intervention):
                kind = intervention["kind"] if intervention else "baseline"
                if kind == omitted and self.prompt == internal_plan["inputs"][1]["prompt"] and seed == 17:
                    raise ValueError("Fixture measurement unavailable")
                return scorer(seed=seed, intervention=intervention)

            return measure

    source, rerun = reproduce(open_workspace, internal_plan, Repeated, original=Versioned)
    comparison = rerun["reproduction"]
    assert rerun["plan"] == source["plan"]
    assert comparison["independent_reproduction"] is (omitted is None)
    if omitted is None:
        assert len(comparison["measurements"]) == comparison["planned_measurements"]
        assert not comparison["missing_measurements"]
    else:
        missing, = comparison["missing_measurements"]
        assert (missing["input_id"], missing["seed"]) == ("held-out", 17)
        assert missing["condition"] == ("intervention" if omitted == "patch" else omitted)
        assert missing["rerun_score"] is None


def test_a01_08_legacy_expired_review_refuses_new_contract(baseline):
    directory, metadata = baseline
    finding_url = metadata["routes"]["finding_history"]
    with historical_api(directory) as work:
        history = body(work.client.get(finding_url), 200)["revisions"]
        original_review, = history[0]["reviews"]
        request = {
            "project_id": history[0]["project_id"], "finding_revision": 1,
            "format": "json", "spec": VALID_VECTORS["valid_contract_spec"],
        }
        draft = body(post(work.client, f"{finding_url}/contracts", request), 201)
        assert draft["finding_source"]["review_id"] == original_review["id"]

        expired = body(review(work, history[0]["id"], disposition="expired"), 201)
        denied = body(post(work.client, f"{finding_url}/contracts", request), 409)
        assert denied["error"] == "finding_unvalidated"
        reopened = body(work.client.get(finding_url), 200)["revisions"]
        assert reopened[0]["reviews"] == [original_review, expired]


def test_a01_10_legacy_source_cannot_create_mechanistic_contract(baseline):
    directory, metadata = baseline
    finding_url = metadata["routes"]["finding_history"]
    with historical_api(directory) as work:
        payload = {
            "contract_slug": "legacy-source", "policy": {
                "F_ref": 0.5, "F_candidate": 0.4, "D": 0.25, "planned_looks": 1,
                "evaluation_horizon": "2099-01-01T00:00:00Z", "calibration_digest": digest(b"fixture calibration"),
            },
        }
        denied = body(post(work.client, f"/v1{finding_url}/revisions/1/mechanistic-contracts", payload), 409)
        assert denied["error"] == "ineligible_finding"
        response = work.client.get(finding_url)
        assert response.status_code == 200, response.text
        assert_golden(directory, metadata, "finding_history", response.content)


if __name__ == "__main__":
    capture_historical_records(Path(sys.argv[2]), sys.argv[3])

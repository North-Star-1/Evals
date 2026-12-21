"""Authenticated collection, review and signed export with inference stubbed."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core import capital_reference, paired_inference
from backend.core.auth import Role, TokenService
from backend.core.diagnostic_experiments import planned_sweep_cells
from backend.core.evidence import SqliteArtifactStore
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.investigation_worker import InvestigationWorker
from backend.core.model_registry import ApprovedCheckpoint, checkpoint_runtime_fingerprint
from backend.core.paired_inference_results import CapitalArmScores, PairedCell
from backend.core.source_eligibility import SourceBinding, SourceSignature, verify_capital_source
from backend.core.storage import ControlPlaneStore
from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigation_findings import body, post


@pytest.fixture
def freeze_root():
    default = Path(__file__).resolve().parents[3] / "gpt2-controlled-derivative-review"
    root = Path(os.environ.get("EVALS_TEST_GPT2_FREEZE_DIR", default))
    if not (root / "review-freeze.json").is_file():
        pytest.skip("The frozen GPT-2 reference inputs are unavailable")
    return root


class TestReferenceAdapter:
    __test__ = False

    def executor(self):
        raise AssertionError("This authenticated workflow test must not load model weights")


def test_authenticated_capital_reference_rerun_and_export(tmp_path, monkeypatch, freeze_root):
    tenant, author, reviewer, operator = (uuid4() for _ in range(4))
    tokens = TokenService(signing_secret="capital-reference-test-only")

    def headers(actor, role):
        return {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, actor, role)}"}

    author_headers = headers(author, Role.ADMIN)
    reviewer_headers = headers(reviewer, Role.REVIEWER)
    operator_headers = headers(operator, Role.ADMIN)
    plan = json.loads((freeze_root / "plan.review.json").read_bytes())
    entry = next(row for row in json.loads((freeze_root / "checkpoint-registry.review.json").read_bytes())
                 if row["model_id"] == capital_reference.REFERENCE_MODEL)
    entry["tenant_id"] = str(tenant)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps([entry]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(registry))
    monkeypatch.setenv("EVALS_GPT2_CAPITAL_FREEZE_DIR", str(freeze_root))
    monkeypatch.setenv("EVALS_GPT2_CAPITAL_REFERENCE_TENANT", str(tenant))
    with ZipFile(freeze_root / "reference-evidence" / "reference-review-evidence.zip") as reference_archive:
        profile = json.loads(reference_archive.read("run.json"))["runtime_profile"]
    assert profile["fingerprint"] == plan["runtime_fingerprint"]
    scoped = ApprovedCheckpoint.model_validate(entry)
    profile["fingerprint"] = checkpoint_runtime_fingerprint(profile, scoped)
    assert profile["fingerprint"] != plan["runtime_fingerprint"]
    target = ForensicsTarget(
        tenant, entry["model_id"], entry["revision"], tuple(entry["rights"]), ("activations",),
        TestReferenceAdapter, runtime_profile=profile, resource_preflight=lambda _: {"forward_passes": 70},
    )
    monkeypatch.setattr(capital_reference, "resolve_operator_checkpoint", lambda _: (tmp_path, tmp_path, profile))
    monkeypatch.setattr(paired_inference, "_preflight", lambda *args: None)
    called_targets = []

    def collect(checkpoint, plan, controls, donors):
        called_targets.append(checkpoint.entry.target_id)
        assert set(controls) == set(donors) == set(plan.dataset.sample_ids)
        return [PairedCell(
            cell_id=row["cell_id"], group_id=row["group_id"], input_id=row["input_id"],
            repetition=row["repetition"], seed=row["seed"],
            scores=CapitalArmScores(clean=4, changed=-4, patched=3, clean_sham=4, changed_sham=-4,
                                    matched_control=-3, reverse=-2, half_strength=1),
        ) for row in planned_sweep_cells(plan)]

    monkeypatch.setattr(paired_inference, "collect_capital_cells", collect)
    signer = Ed25519PrivateKey.generate()
    key_file = tmp_path / "source-keys.json"
    key_file.write_text(json.dumps({str(tenant): {
        "key_id": "source-test", "private_key": signer.private_bytes_raw().hex(),
    }}), encoding="utf-8")
    trust_file = tmp_path / "source-trust.json"
    public_key = signer.public_key().public_bytes_raw()
    trust_file.write_text(json.dumps({str(tenant): {"public_keys": {"source-test": public_key.hex()}}}), encoding="utf-8")
    monkeypatch.setenv("EVALS_CAPITAL_SOURCE_SIGNING_KEYS_FILE", str(key_file))
    monkeypatch.setenv("EVALS_CAPITAL_SOURCE_TRUST_FILE", str(trust_file))

    db = tmp_path / "control.db"
    artifacts = SqliteArtifactStore(tmp_path / "artifacts.db")
    forensics = ForensicsService({entry["target_id"]: target})
    app = create_app(token_service=tokens, db_path=db, artifact_store=artifacts, forensics_service=forensics,
                     inline_investigation_worker=False, automatic_registration_dispatch=False)
    with TestClient(app, headers=author_headers) as client, closing(ControlPlaneStore(db)) as store:
        worker = InvestigationWorker(store, artifacts, forensics, expires_in_days=30)
        project = body(post(client, "/projects", VALID_VECTORS["create_project_request"]), 201)["id"]
        monkeypatch.setenv("EVALS_GPT2_CAPITAL_REFERENCE_PROJECT", project)
        investigation = body(post(client, "/investigations", {
            "target_id": entry["target_id"], "project_id": project, "question": plan["question"],
        }), 201)
        root = f"/investigations/{investigation['id']}"
        plan_path = root + "/capital-reference/plans"
        altered = tmp_path / "altered-freeze"
        altered.mkdir()
        (altered / "review-freeze.json").write_bytes((freeze_root / "review-freeze.json").read_bytes() + b" ")
        with monkeypatch.context() as patch:
            patch.setenv("EVALS_GPT2_CAPITAL_FREEZE_DIR", str(altered))
            mismatch = post(client, plan_path)
        assert mismatch.status_code == 409
        assert mismatch.json()["error"] == "capital_freeze_mismatch"
        frozen = body(post(client, plan_path, key="capital-plan"), 201)
        assert frozen["plan"]["dataset"]["sample_ids"] == plan["dataset"]["sample_ids"]
        assert frozen["plan"]["discovery"] == plan["discovery"]
        assert post(client, plan_path, headers=operator_headers, key="capital-plan").status_code == 403
        payload = {"plan_version": frozen["version"]}
        assert post(client, root + "/runs", payload).status_code == 409  # A normal run cannot use the fixture registration.
        pinned_profile = profile.copy()
        profile["dependencies"] = {**profile["dependencies"], "torch": "changed-runtime"}
        profile["fingerprint"] = checkpoint_runtime_fingerprint(profile, scoped)
        rejected = post(client, root + "/capital-reference/runs", payload)
        profile.update(pinned_profile)
        assert rejected.status_code == 409
        assert rejected.json()["error"] == "capital_reference_unavailable"
        queued = body(post(client, root + "/capital-reference/runs", payload, key="capital-run"), 202)
        assert queued["resource_estimate"]["forward_passes"] == 120
        assert body(post(client, root + "/capital-reference/runs", payload, key="capital-run"), 202) == queued
        assert worker.run_once()
        reference = body(client.get(queued["status_url"]), 200)
        assert reference["status"] == "succeeded"
        assert reference["submitted_by"] == str(author)
        cells = reference["diagnostic"]["cells"]
        assert len(cells) == 10
        summary_rows = reference["collector_reports"][0]["measurements"]["measurements"]
        assert all(set(row["scores"]) == set(CapitalArmScores.model_fields) for row in summary_rows)
        finding = body(post(client, "/findings", {
            "id": str(uuid4()), "tenant_id": str(tenant), "project_id": project, "revision": 1,
            "access_mode": "white_box", "target_version": entry["revision"], "investigation_id": investigation["id"],
            "hypothesis": "The measured internal site supports the capital margin.", "severity": "medium",
            "evidence_refs": [], "validation_status": "draft", "scope": "capital-reference",
            "created_at": datetime.now(timezone.utc).isoformat(), "interpretation": "supported",
            "confidence_rationale": "All ten test cells passed both sham checks.",
            "claim_kind": "mechanism_hypothesis", "claims": [{
                "id": "capital", "statement": "The frozen site supports the matched margin.",
                "run_id": reference["run_id"], "plan_version": frozen["version"],
                "diagnostic_cells": [{"cell_id": row["cell_id"], "artifact_digest": row["artifact_digest"]}
                                     for row in cells],
            }],
        }), 201)
        revision = f"/findings/{finding['id']}/revisions/1"
        export_path = "/v1" + revision + "/capital-source"
        assert client.get(export_path, headers=operator_headers).status_code == 409
        assert post(client, revision + "/reruns", {"run_id": reference["run_id"]}).status_code == 403
        expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        agreement = {"disposition": "agree", "rationale": "Reproduced every retained arm.", "expires_at": expiry}
        assert post(client, revision + "/reviews", agreement, headers=reviewer_headers).status_code == 409
        rerun = body(post(client, revision + "/reruns", {"run_id": reference["run_id"]}, headers=reviewer_headers), 202)
        assert worker.run_once()
        repeat = body(client.get(rerun["status_url"]), 200)
        assert repeat["status"] == "succeeded"
        assert repeat["submitted_by"] == str(reviewer)
        review = body(post(client, revision + "/reviews", agreement, headers=reviewer_headers), 201)
        assert review["comparison_run_ids"] == [rerun["run_id"]]
        finding_evidence = body(client.get(revision + "/evidence"), 200)
        discovery = finding_evidence["claims"][0]["discovery"]
        assert discovery["origin"] == "retained_local_development_search"
        assert discovery["run_url"] is None
        assert discovery["artifact_digest"] == plan["discovery"]["artifact_digest"]
        assert client.get(export_path).status_code == 403
        assert client.get(export_path, headers=reviewer_headers).status_code == 403
        response = client.get(export_path, headers=operator_headers)
        assert response.status_code == 200, response.text
        with ZipFile(BytesIO(response.content)) as zipped:
            archive = zipped.read("bundle.zip")
            signature = SourceSignature.model_validate_json(zipped.read("signature.json"))
        verified = verify_capital_source(
            archive, signature, trusted_public_keys={"source-test": public_key}, now=datetime.now(timezone.utc),
            expected=SourceBinding(tenant_id=tenant, project_id=project, finding_id=finding["id"],
                                   finding_revision=1, review_id=review["id"]),
        )
        assert len(verified.reference.measurements) == len(verified.rerun.measurements) == 80
        assert verified.reference.submitted_by == author
        assert verified.rerun.submitted_by == reviewer
        assert verified.reference.worker_receipt_id != verified.rerun.worker_receipt_id
        assert verified.reference.plan_digest == capital_reference.PLAN_DIGEST
        with ZipFile(BytesIO(archive)) as inner:
            assert inner.read("discovery/development-search.json") == (freeze_root / "development-search.json").read_bytes()
            assert json.loads(inner.read("manifest.json"))["source_signer_actor_id"] == str(operator)
        source_dir = tmp_path / "source"
        monkeypatch.setenv("EVALS_CAPITAL_SOURCE_DIR", str(source_dir))
        source_path = source_dir.joinpath(str(tenant), project, finding["id"], "1", review["id"])
        source_path.mkdir(parents=True)
        (source_path / "bundle.zip").write_bytes(archive)
        (source_path / "signature.json").write_text(signature.model_dump_json(), encoding="utf-8")
        draft = body(post(client, "/v1" + revision + "/mechanistic-contracts", {
            "contract_slug": "capital-test", "policy": {
                "F_ref": 0.5, "F_candidate": 0.4, "D": 0.25, "planned_looks": 1,
                "evaluation_horizon": expiry, "calibration_digest": "sha256:" + "0" * 64,
            },
        }, headers=operator_headers), 201)
        contract = f"/v1/mechanistic-contracts/{draft['id']}/versions/{draft['version']}"
        transition = {"expected_digest": draft["contract_digest"]}
        body(post(client, contract + "/review", transition, headers=operator_headers), 200)
        for headers_ in (author_headers, reviewer_headers):
            self_approval = post(client, contract + "/approve", transition, headers=headers_)
            assert self_approval.status_code == 409
            assert self_approval.json()["error"] == "mechanistic_self_approval"
        body(post(client, revision + "/reviews", {"disposition": "expired", "rationale": "Review withdrawn."},
                  headers=reviewer_headers), 201)
        assert client.get(export_path, headers=operator_headers).status_code == 409
    assert called_targets == ["gpt2-reference", "gpt2-reference"]

"""A13 scientific boundaries and common release identity."""

from contextlib import closing
from functools import partial
import json
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from backend.core.control_database import connect_control_database
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import TenantSourceTrust
from backend.core.mechanistic_decisions import DecisionError, SignedMechanisticDecision, verify_release_signature
from backend.core.paired_inference import _summarize
from backend.core.storage import ControlPlaneStore
from backend.core.verification_triggers import CiTrigger
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import approve_mechanistic_review, compiler_source, submit_mechanistic_review
from backend.tests.test_v05_part12_paired import result_arguments, score
from backend.tests.test_v05_paired_verification_worker import worker_for
from backend.tests.test_v05_production_paired_inference import set_operator_inputs
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_verification_holdout import queue


RELEASE = "/v1/release-decisions"
CALIBRATION = "/v1/mechanistic-calibrations"


@pytest.mark.parametrize(("loss", "candidate", "outcome"), [
    ((0.04, 0.50), (0.10, 0.90), "PASS"),
    ((0.51, 0.80), (0.10, 0.90), "BLOCK"),
    ((0.50, 0.80), (0.10, 0.90), "INSUFFICIENT EVIDENCE"),
    ((0.40, 0.70), (0.10, 0.90), "INSUFFICIENT EVIDENCE"),
    ((0.04, 0.50), (0.0, 0.90), "INSUFFICIENT EVIDENCE"),
])
def test_a13_interval_boundaries(loss, candidate, outcome):
    from backend.core.decision_calibration import interval_verdict

    assert interval_verdict(loss, candidate, 0.5) == outcome


@pytest.mark.parametrize(("identity", "required", "decision"), [
    (False, ["BLOCK", "PASS"], "INSUFFICIENT EVIDENCE"),
    (True, [], "INSUFFICIENT EVIDENCE"),
    (True, ["BLOCK", "INSUFFICIENT EVIDENCE"], "BLOCK"),
    (True, ["PASS", "INSUFFICIENT EVIDENCE"], "INSUFFICIENT EVIDENCE"),
    (True, ["PASS", "PASS"], "PASS"),
])
def test_a13_common_identity_controls_aggregation(identity, required, decision):
    from backend.core.mechanistic_decisions import combine_decisions

    assert combine_decisions(identity, required) == decision


@pytest.fixture
def configured(compiler_source, checkpoint, tmp_path, monkeypatch):
    case = compiler_source
    reference, _, _ = checkpoint
    candidate = {**reference, "target_id": "a13-candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    key = Ed25519PrivateKey.generate()
    keys = tmp_path / "decision-key.json"
    trust = tmp_path / "decision-trust.json"
    public_keys = {"a13-test": key.public_key().public_bytes_raw().hex()}
    keys.write_text(json.dumps({str(case.tenant): {"key_id": "a13-test", "private_key": key.private_bytes_raw().hex()}}),
                    encoding="utf-8")
    trust.write_text(json.dumps({str(case.tenant): {"public_keys": public_keys}}), encoding="utf-8")
    monkeypatch.setenv("EVALS_MECHANISTIC_DECISION_KEYS_FILE", str(keys))
    monkeypatch.setenv("EVALS_MECHANISTIC_DECISION_TRUST_FILE", str(trust))
    artifact = compute_request_hash(reference["files"])
    install = case.install_package

    def extend(records):
        plan = records["plan.json"]
        original, = plan["inputs"]
        control = records["source_eligibility.json"]["controls"][original["id"]]
        for index in range(1, 10):
            item_id = f"test-group-{index}"
            plan["inputs"].append({**original, "id": item_id, "group_id": item_id, "prompt": f"Validation prompt {index}"})
            plan["dataset"]["sample_ids"].append(item_id)
            records["source_eligibility.json"]["controls"][item_id] = control.copy()
        plan["frozen_hypothesis"]["planned_groups"] = 10
        plan["dataset"]["dataset_digest"] = compute_request_hash("a13 holdout")
        for name in ("model_identity.json", "source_eligibility.json", "run.json", "rerun.json"):
            records[name]["checkpoint_digest"] = artifact
        records["source_eligibility.json"]["num_layers"] = 2

    case.install_package = partial(install, edit_records=extend)
    case.request["reference_version_id"] = queue(case, reference)["model_version"]["id"]
    development = []
    for index in range(20):
        effect = 0.9 + (index - 9.5) * 0.008
        baseline = effect + (index % 5 - 2) * 0.01
        development.append({
            "group_id": f"development-{index}", "reference": baseline,
            "reference_repeat": baseline + 0.005, "candidate": effect,
        })
    study = {
        "development_dataset_digest": compute_request_hash("a13 development"), "units": "nats",
        "groups": development, "planned_groups": 10, "impact_limit": 0.4, "allow_exact_fixture_agreement": True,
    }
    calibration = {**{name: case.request["policy"][name] for name in ("D", "F_ref", "F_candidate")}, "study": study}
    candidate_registration = queue(case, candidate)["model_version"]
    return case, calibration, candidate_registration, TenantSourceTrust(public_keys=public_keys), trust


def active_contract(case, slug):
    case.request["contract_slug"] = slug
    draft, target, expected = submit_mechanistic_review(case)
    approve_mechanistic_review(case, target, expected)
    body(post(case.client, target + "/activate", expected, headers=case.reviewer_auth), 200)
    return {"contract_id": draft["id"], "contract_version": draft["version"], "contract_digest": draft["contract_digest"]}


def calibrated_policy(case, study):
    measured = body(post(case.client, CALIBRATION, study), 200)
    case.request["policy"].update(study=study["study"], calibration_digest=measured["digest"])
    return measured


def run_contract(case, contract, candidate, variant):
    receipt = body(post(case.client, "/v1/verifications", {**contract, "candidate_version_id": candidate["id"]}), 202)
    return execute_scored(case, contract, candidate, variant, receipt["run_id"])


def execute_scored(case, contract, candidate, variant, run_id):
    def evaluate(claim):
        positions = {group.id: index for index, group in enumerate(claim.frozen_plan.groups)}

        def values(role, cell):
            index = positions[cell.group_id]
            baseline = 0.85 + index * 0.04
            if variant == "low-baseline":
                return score(0.1)
            if role != "candidate" or variant == "exact":
                return score(baseline)
            if variant == "block":
                return score(baseline - 0.36 - index * 0.01)
            return score(baseline - 0.01 * index)

        return _summarize(claim, *result_arguments(claim, values))

    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, evaluate).execute(case.tenant, UUID(run_id))
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "succeeded", run.get("reason")
    manifest = {
        "project_id": str(case.finding.project_id),
        "candidate_version_id": candidate["id"], "artifact_digest": candidate["artifact_digest"],
        "runtime_fingerprint": run["runtime_fingerprint"],
    }
    return manifest, {**contract, "run_id": run_id, "plan_digest": run["plan_digest"]}


def publish(case, manifest, *, key=None):
    return body(post(case.client, RELEASE, manifest, headers=case.reviewer_auth, key=key), 201)


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a14_signed_ci_decision_requires_matching_event_and_live_binding(configured, tmp_path, monkeypatch):
    case, study, candidate, trust, _ = configured
    calibrated_policy(case, study)
    contract = active_contract(case, "ci-measured")
    trigger = CiTrigger(
        project_id=case.finding.project_id, repository="example/repo", head_sha="3" * 40, workflow_run_id="20",
        candidate_version_id=candidate["id"], candidate_artifact_digest=candidate["artifact_digest"],
        required=[contract],
    )
    payload = trigger.model_dump(mode="json")
    binding = {field: value for field, value in payload.items() if field not in {"workflow_run_id", "required"}}
    binding.update(tenant_id=str(case.tenant), actor_id=str(case.finding.author_id),
                   required_digest=trigger.required_digest)
    path = tmp_path / "ci-bindings.json"
    path.write_text(json.dumps([binding]), encoding="utf-8")
    monkeypatch.setenv("EVALS_VERIFICATION_CI_BINDINGS_FILE", str(path))

    receipt = body(post(case.client, "/v1/ci-verifications", payload), 202)
    event = body(case.client.post(receipt["status_url"] + "/dispatch"), 200)
    run_id, = event["runs"]
    manifest, measured = execute_scored(case, contract, candidate, "block", run_id)
    manifest["required"] = [measured]
    for selection in (manifest, {**manifest, "ci_trigger_id": str(uuid4())}):
        invalid = publish(case, selection)["report"]
        assert invalid["decision"] == "INSUFFICIENT EVIDENCE" and not invalid["common_identity_valid"]

    signed = publish(case, {**manifest, "ci_trigger_id": event["id"]})
    report = signed["report"]
    assert report["decision"] == "BLOCK" and report["common_identity_valid"]
    assert report["ci"] == payload
    verify_release_signature(SignedMechanisticDecision.model_validate(signed), trust)
    url = RELEASE + "/" + report["id"]
    assert body(case.client.get(url), 200)["reliance_allowed"]
    path.write_text("[]", encoding="utf-8")
    stale = body(case.client.get(url), 200)
    assert stale["signed"] == signed and not stale["reliance_allowed"]


def test_a13_calibration_is_reproducible_and_cannot_use_holdout_groups(configured):
    case, study, _, _, _ = configured
    report = calibrated_policy(case, study)
    assert report == body(post(case.client, CALIBRATION, study), 200)
    assert report["ordinary_qualified"] and report["exact_fixture_qualified"], report
    assert report["null_pass_rate"] >= 0.8 and report["boundary_block_rate"] <= 0.1
    assert report["reversed_pass_rate"] <= 0.1 and report["missing_inconclusive_rate"] == 1
    case.install_package(reviewed=True)
    bad = {**case.request, "policy": {**case.request["policy"], "calibration_digest": compute_request_hash("forged")}}
    assert body(post(case.client, case.url, bad), 409)["error"] == "calibration_digest_mismatch"
    overlapping = {**study["study"], "groups": [
        {**study["study"]["groups"][0], "group_id": "italy-france"}, *study["study"]["groups"][1:],
    ]}
    bad["policy"]["study"] = overlapping
    assert body(post(case.client, case.url, bad), 409)["error"] == "calibration_holdout_overlap"
    bad = {**study, "study": {**study["study"], "impact_limit": 0.01}}
    rejected = calibrated_policy(case, bad)
    assert not rejected["ordinary_qualified"] and not rejected["exact_fixture_qualified"]
    assert body(post(case.client, case.url, case.request), 409)["error"] == "calibration_unqualified"


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a13_signed_block_depends_on_common_identity_and_preserves_history(configured):
    case, study, candidate, trust, trust_path = configured
    calibrated_policy(case, study)
    blocked = active_contract(case, "measured")
    unresolved = active_contract(case, "unresolved")
    manifest, measured = run_contract(case, blocked, candidate, "block")
    payload = {**manifest, "required": [measured, unresolved]}
    assert post(case.client, RELEASE, payload).status_code == 403
    first = publish(case, payload, key="a13-signed-release")
    assert first == publish(case, payload, key="a13-signed-release")
    report = first["report"]
    assert report["decision"] == "BLOCK" and report["common_identity_valid"]
    assert [item["decision"] for item in report["required"]] == ["BLOCK", "INSUFFICIENT EVIDENCE"]
    assert report["required"][0]["loss_interval"][0] > study["D"]
    verify_release_signature(SignedMechanisticDecision.model_validate(first), trust)
    forged = {**first, "signature": {**first["signature"], "signature": "0" * 128}}
    with pytest.raises(DecisionError, match="invalid_decision_signature"):
        verify_release_signature(SignedMechanisticDecision.model_validate(forged), trust)
    signed = SignedMechanisticDecision.model_validate(first)
    with pytest.raises(DecisionError, match="common_manifest_mismatch"):
        verify_release_signature(signed, trust, expected_manifest=signed.report.manifest.model_copy(update={"candidate_version_id": uuid4()}))
    unknown = publish(case, {**payload, "artifact_digest": None})["report"]
    assert not unknown["common_identity_valid"] and unknown["decision"] == "INSUFFICIENT EVIDENCE"
    assert unknown["required"][0]["decision"] == "BLOCK"
    swapped = publish(case, {**payload, "required": [measured, {
        **unresolved, "run_id": measured["run_id"], "plan_digest": measured["plan_digest"],
    }]})["report"]
    assert swapped["decision"] == "INSUFFICIENT EVIDENCE" and not swapped["common_identity_valid"]
    optional = publish(case, {**manifest, "required": [], "diagnostics": [measured]})["report"]
    assert optional["decision"] == "INSUFFICIENT EVIDENCE" and optional["diagnostics"][0]["decision"] == "BLOCK"
    duplicate = publish(case, {**manifest, "required": [measured, measured]})["report"]
    assert duplicate["decision"] == "INSUFFICIENT EVIDENCE" and "duplicate_required_contract" in duplicate["reasons"]
    url = RELEASE + "/" + report["id"]
    assert body(case.client.get(url), 200)["reliance_allowed"]
    assert case.client.get(url, headers=case.foreign).status_code == 404
    with closing(connect_control_database(case.database)) as db:
        assert db.execute("SELECT COUNT(*) FROM verification_decision_publications").fetchone()[0] == 5
    record = json.loads(trust_path.read_text(encoding="utf-8"))
    record[str(case.tenant)]["revoked_key_ids"] = ["a13-test"]
    trust_path.write_text(json.dumps(record), encoding="utf-8")
    stale = body(case.client.get(url), 200)
    assert stale["signed"] == first and not stale["reliance_allowed"]
    assert stale["current_reasons"] == ["untrusted_decision_signer"]


@pytest.mark.parametrize(("variant", "method"), [("null", "fixed_group_percentile"), ("exact", "exact_fixture_agreement")])
def test_a13_pass_modes_and_superseded_approval(configured, variant, method):
    case, study, candidate, _, _ = configured
    calibrated_policy(case, study)
    active = active_contract(case, "pass")
    manifest, measured = run_contract(case, active, candidate, variant)
    published = publish(case, {**manifest, "required": [measured], "ad3_diagnostic_runs": [str(uuid4())]})
    report = published["report"]
    assert report["decision"] == "PASS", report
    assert report["ad3_diagnostics"][0]["reason"] == "ad3_diagnostic_unavailable"
    component, = report["required"]
    assert component["method"] == method
    if variant == "exact":
        assert component["loss_interval"] is None and component["mean_loss"] == 0
    else:
        assert component["loss_interval"][1] <= study["D"] and component["candidate_effect_interval"][0] > 0
    with closing(FindingsRegistry(case.database)) as registry:
        registry.review(finding=case.finding, reviewer_id=case.reviewer,
                        payload=FindingReviewRequest(disposition="disagree", rationale="Withdraw evidence"),
                        key="a13-withdraw")
    stale = body(case.client.get(RELEASE + "/" + report["id"]), 200)
    assert stale["signed"] == published and not stale["reliance_allowed"]
    assert "source_review_changed" in stale["current_reasons"]
    newer = publish(case, {**manifest, "required": [measured]})["report"]
    assert newer["decision"] == "INSUFFICIENT EVIDENCE"


@pytest.mark.parametrize(("variant", "reason"), [
    ("exact", "degenerate_group_distribution"),
    ("low-baseline", "baseline_effect_below_floor"),
])
def test_a13_matching_hashes_need_preapproved_equality_and_positive_baseline(configured, variant, reason):
    case, study, candidate, _, _ = configured
    study["study"]["allow_exact_fixture_agreement"] = variant == "low-baseline"
    calibrated_policy(case, study)
    manifest, measured = run_contract(case, active_contract(case, "degenerate"), candidate, variant)
    report = publish(case, {**manifest, "required": [measured]})["report"]
    assert report["decision"] == "INSUFFICIENT EVIDENCE"
    assert report["required"][0]["reasons"] == [reason]


def test_a13_revalidates_retained_arms_and_the_independent_approval(configured):
    case, study, candidate, _, _ = configured
    calibrated_policy(case, study)
    contract = active_contract(case, "verify-evidence")
    manifest, measured = run_contract(case, contract, candidate, "block")
    payload = {**manifest, "required": [measured]}
    assert publish(case, payload)["report"]["decision"] == "BLOCK"
    with closing(connect_control_database(case.database)) as db:
        original = db.execute("SELECT data_json FROM verification_runs WHERE id=?", (measured["run_id"],)).fetchone()[0]
        damaged = json.loads(original)
        del damaged["paired_result"]["branches"][0]["cells"][0]["scores"]["matched_control"]
        with db:
            db.execute("UPDATE verification_runs SET data_json=? WHERE id=?", (json.dumps(damaged), measured["run_id"]))
        report = publish(case, payload)["report"]
        assert report["common_identity_valid"] and report["decision"] == "INSUFFICIENT EVIDENCE"
        assert report["required"][0]["reasons"] == ["verification_result_invalid"]
        update = "UPDATE mechanistic_contract_events SET data_json=? WHERE contract_id=? AND status='approved'"
        with db:
            db.execute("UPDATE verification_runs SET data_json=? WHERE id=?", (original, measured["run_id"]))
            row = db.execute("SELECT data_json FROM mechanistic_contract_events WHERE contract_id=? AND status='approved'",
                             (contract["contract_id"],)).fetchone()
            approval = json.loads(row[0])
            approval["approval"]["signature"] = "0" * 128
            db.execute(update, (json.dumps(approval), contract["contract_id"]))
        report = publish(case, payload)["report"]
        assert report["common_identity_valid"] and report["decision"] == "INSUFFICIENT EVIDENCE"
        assert report["required"][0]["reasons"] == ["invalid_approval_signature"]

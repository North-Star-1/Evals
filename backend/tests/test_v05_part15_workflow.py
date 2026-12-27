"""A15 portable evidence and reference workflow."""

from contextlib import closing, contextmanager
from functools import partial
import json
from pathlib import Path
import socket
from threading import Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
import uvicorn

from backend.api.app import create_app
from backend.core.auth import Role
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_bundle import SignedBundle, SignedRerun, compare_independent_rerun, main, verify_bundle
from backend.core.mechanistic_contracts import load_tenant_trust
from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
from backend.core.model_registry import file_digest
from backend.core.rate_limit import RateLimitConfig
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_browser_contract import launch_browser, playwright_api
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part13_decisions import (
    RELEASE, active_contract, calibrated_policy, configured, execute_scored, publish, run_contract,
)
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_production_paired_inference import pinned_target, set_operator_inputs
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_verification_holdout import queue


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
@pytest.mark.parametrize(("variant", "expected"), [("block", "BLOCK"), ("exact", "PASS")])
def test_a15_signed_download_recomputes_and_rejects_altered_arms(configured, variant, expected):
    case, study, candidate, trust, _ = configured
    calibrated_policy(case, study)
    contract = active_contract(case, "portable-" + variant)
    manifest, selection = run_contract(case, contract, candidate, variant)
    signed = publish(case, {**manifest, "required": [selection]})
    assert signed["report"]["decision"] == expected
    url = f"{RELEASE}/{signed['report']['id']}/bundle"
    bundle = body(case.client.get(url, headers=case.reviewer_auth), 200)
    assert case.client.get(url, headers=case.foreign).status_code == 404

    approvals = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", case.tenant)
    checked = verify_bundle(json.dumps(bundle).encode(), trust, approvals, expected_tenant=case.tenant)
    assert checked.decision == expected and checked.recomputed_components == 1
    with pytest.raises(MechanisticLifecycleError) as revoked:
        verify_bundle(json.dumps(bundle).encode(), trust, None, expected_tenant=case.tenant)
    assert revoked.value.code == "untrusted_approval_signer"
    row = bundle["payload"]["required"][0]["result"]["branches"][0]["cells"][0]
    row["scores"]["patched"] += 0.125
    with pytest.raises(ValueError, match="bundle_digest_mismatch"):
        verify_bundle(json.dumps(bundle).encode(), trust, approvals, expected_tenant=case.tenant)


def test_a15_offline_verifier_compares_independent_worker_receipts_before_verdict(configured, tmp_path, capsys):
    case, study, candidate, trust, trust_path = configured
    calibrated_policy(case, study)
    contract = active_contract(case, "independent-replay")
    manifest, selection = run_contract(case, contract, candidate, "block")
    report = publish(case, {**manifest, "required": [selection]})["report"]
    raw = case.client.get(f"{RELEASE}/{report['id']}/bundle").content
    bundle = SignedBundle.model_validate_json(raw)
    tenant = case.tenant
    approvals = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", tenant)
    assert verify_bundle(raw, trust, approvals, expected_tenant=tenant, expected_decision=UUID(report["id"])).decision == "BLOCK"
    with pytest.raises(ValueError, match="bundle_decision_mismatch"):
        verify_bundle(raw, trust, approvals, expected_tenant=tenant, expected_decision=uuid4())
    reviewer = {"Authorization": f"Bearer {case.tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)}"}
    rerun_endpoint = f"/v1/verifications/{selection['run_id']}/rerun"
    good = body(post(case.client, rerun_endpoint, headers=reviewer), 202)
    execute_scored(case, contract, candidate, "block", good["run_id"])
    run = body(case.client.get(good["status_url"] + "/receipt"), 200)
    bundle_file = tmp_path / "release.json"
    rerun_file = tmp_path / "rerun.json"
    bundle_file.write_bytes(raw)
    rerun_file.write_text(json.dumps(run), encoding="utf-8")
    assert main([str(bundle_file), "--tenant", str(tenant), "--decision-trust", str(trust_path),
                 "--approval-trust", str(case.approval_trust_file), "--rerun", str(rerun_file)]) == 0
    _, agreement = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert agreement == {"run_id": good["run_id"], "compared_arms": 240,
                         "maximum_absolute_difference": 0.0, "decision": "BLOCK"}
    run["run"]["paired_result"]["branches"][0]["cells"][0]["scores"]["clean"] += 1
    with pytest.raises(ValueError, match="bundle_rerun_digest_mismatch"):
        compare_independent_rerun(bundle, SignedRerun.model_validate(run), trust)
    altered = body(post(case.client, rerun_endpoint, headers=reviewer), 202)
    execute_scored(case, contract, candidate, "null", altered["run_id"])
    with pytest.raises(ValueError, match="bundle_rerun_arm_disagreement"):
        compare_independent_rerun(bundle, SignedRerun.model_validate(body(case.client.get(altered["status_url"] + "/receipt"), 200)), trust)

def distinct_targets(checkpoint):
    reference, _, weights = checkpoint
    cache = weights.parents[3]
    registry = weights.parents[4] / "paired-checkpoints.json"
    entries = json.loads(registry.read_bytes())
    for target, change_architecture in (("changed", False), ("incompatible", True)):
        model = {**reference, "target_id": target, "model_id": f"example/{target}"}
        snapshot = cache / f"models--example--{target}" / "snapshots" / model["revision"]
        snapshot.mkdir(parents=True)
        kind = json.loads((weights.parent / "config.json").read_bytes())
        if change_architecture:
            kind.update(num_hidden_layers=3, hidden_size=16)
            model["family_id"] = fixture_id(25)
        (snapshot / "config.json").write_text(json.dumps(kind), encoding="utf-8")
        (snapshot / "tokenizer.json").write_bytes(b'{"different":true}' if change_architecture else b"{}")
        (snapshot / "model.safetensors").write_bytes(target.encode())
        model["files"] = {path.name: file_digest(path) for path in snapshot.iterdir()}
        entries.append(model)
    entries.append({**reference, "target_id": "unchanged"})
    registry.write_text(json.dumps(entries), encoding="utf-8")
    return {entry["target_id"]: entry for entry in entries}


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a15_incompatible_challenge_never_claims_holdout(configured, checkpoint):
    case, study, _, trust, _ = configured
    targets = distinct_targets(checkpoint)
    calibrated_policy(case, study)
    contract = active_contract(case, "compatibility")
    candidate = queue(case, targets["incompatible"])["model_version"]
    selection = {**contract, "candidate_version_id": candidate["id"]}
    assert body(post(case.client, "/v1/verifications", selection), 409)["error"] == "candidate_family_mismatch"
    payload = {**selection, "compatibility_challenge": True}
    receipt = body(post(case.client, "/v1/verifications", payload, key="incompatible"), 202)
    assert receipt == body(post(case.client, "/v1/verifications", payload, key="incompatible"), 202)
    run = body(case.client.get(receipt["status_url"]), 200)
    assert run["status"] == "rejected" and "execution" not in run and "paired_result" not in run
    assert run["compatibility_reasons"] == ["candidate_family_mismatch", "architecture_mismatch", "tokenizer_mismatch"]
    with closing(ControlPlaneStore(case.database)) as store:
        assert store.next_queued_verification() is None
        assert store._conn.execute("SELECT COUNT(*) FROM verification_holdout_reservations").fetchone()[0] == 0
    report = publish(case, {
        "project_id": candidate["project_id"], "candidate_version_id": candidate["id"],
        "artifact_digest": candidate["artifact_digest"], "runtime_fingerprint": run["runtime_fingerprint"],
        "required": [{**contract, "run_id": run["id"], "plan_digest": run["plan_digest"]}],
    })["report"]
    assert report["common_identity_valid"] and report["decision"] == "INSUFFICIENT EVIDENCE"
    assert report["required"][0]["reasons"] == ["incompatible_checkpoint_pair", *run["compatibility_reasons"]]
    raw = case.client.get(f"{RELEASE}/{report['id']}/bundle").content
    approvals = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", case.tenant)
    assert verify_bundle(raw, trust, approvals, expected_tenant=case.tenant).unavailable_components == 1


def test_a15_pinned_qwen_challenge_stops_before_holdout(compiler_source, tmp_path, monkeypatch):
    case = compiler_source
    reference, layers = pinned_target(case, "gpt2", "reference")
    candidate, _ = pinned_target(case, "qwen", "incompatible")
    candidate["family_id"] = fixture_id(25)
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    case.request["reference_version_id"] = queue(case, reference)["model_version"]["id"]

    def pin_source(records):
        records["source_eligibility.json"]["num_layers"] = layers
        for member in ("model_identity.json", "source_eligibility.json", "run.json", "rerun.json"):
            records[member]["checkpoint_digest"] = compute_request_hash(reference["files"])

    case.install_package = partial(case.install_package, edit_records=pin_source)
    selection = active_contract(case, "pinned-qwen-compatibility")
    model = queue(case, candidate)["model_version"]
    receipt = body(post(case.client, "/v1/verifications", {
        **selection, "candidate_version_id": model["id"], "compatibility_challenge": True,
    }), 202)
    run = body(case.client.get(receipt["status_url"]), 200)
    assert run["status"] == "rejected" and "execution" not in run
    assert run["compatibility_reasons"] == ["candidate_family_mismatch", "architecture_mismatch", "tokenizer_mismatch"]
    with closing(ControlPlaneStore(case.database)) as store:
        assert store._conn.execute("SELECT COUNT(*) FROM verification_holdout_reservations").fetchone()[0] == 0


@contextmanager
def browser_api(case):
    if not (Path(__file__).resolve().parents[2] / "node_modules/yaml/browser/index.js").is_file():
        pytest.skip("Install the frontend YAML dependency in the repository root")
    app = create_app(db_path=case.database, token_service=case.tokens, inline_investigation_worker=False,
                     rate_limit_config=RateLimitConfig(ip_limit=1000))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.025)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def test_a15_browser_connects_finding_to_all_three_signed_outcomes(configured, checkpoint, playwright_api):
    case, calibration, _, trust, _ = configured
    distinct_targets(checkpoint)
    case.install_package(reviewed=True)
    policy = {**case.request["policy"], "study": calibration["study"]}
    policy.pop("calibration_digest")
    approvals = load_tenant_trust("EVALS_MECHANISTIC_APPROVAL_TRUST_FILE", case.tenant)
    expect = playwright_api.expect
    with browser_api(case) as server, playwright_api.sync_playwright() as runtime, closing(launch_browser(runtime)) as browser:
        page = browser.new_page(accept_downloads=True)
        page.goto(f"{server}/app/?finding={case.finding.id}&revision=1#reference")

        def connect(headers):
            switching = page.locator("#disconnect").is_visible()
            if switching:
                selected_run = page.locator("#reference-run-id").input_value()
                page.locator("#disconnect").click()
            page.locator("#token").fill(headers["Authorization"].split(" ", 1)[1])
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.locator("#notice")).to_have_text("Workspace connected.")
            if switching:
                page.locator("#reference-contract-id").fill(contract_id)
                page.locator("#reference-contract-version").fill(str(contract_version))
                click("Open contract version")
                expect(page.locator("#reference-status")).to_contain_text("Contract version opened")
                if selected_run and headers == case.reviewer_auth:
                    page.locator("#reference-run-id").fill(selected_run)
                    click("Open verification run")
                    expect(page.locator("#reference-status")).to_contain_text("Verification opened")

        def click(text):
            page.get_by_role("button", name=text, exact=True).click()

        connect(case.client.headers)
        expect(page.locator("#reference-finding-summary")).to_contain_text("Review: agree")
        page.locator("#reference-slug").fill("browser-reference")
        page.locator("#reference-model").fill(case.request["reference_version_id"])
        page.locator("#reference-policy").fill(json.dumps(policy))
        click("Compile contract")
        expect(page.locator("#reference-contract-summary")).to_contain_text("draft", timeout=15000)
        click("Submit for review")
        expect(page.locator("#reference-contract-summary")).to_contain_text("· review")
        contract_id = page.locator("#reference-contract-id").input_value()
        contract_version = int(page.locator("#reference-contract-version").input_value())
        connect(case.reviewer_auth)
        click("Approve contract")
        click("Activate contract")
        expect(page.locator("#reference-contract-summary")).to_contain_text("active")
        persisted = body(case.client.get(f"/v1/mechanistic-contracts/{contract_id}/versions/{contract_version}"), 200)
        contract = {"contract_id": contract_id, "contract_version": contract_version,
                    "contract_digest": persisted["contract_digest"]}
        connect(case.client.headers)
        click("Subscribe for fixture surveillance")
        expect(page.locator("#reference-status")).to_contain_text("Fixture subscription created")
        for target, expected, variant in (("changed", "BLOCK", "block"), ("unchanged", "PASS", "exact"),
                                          ("incompatible", "INSUFFICIENT EVIDENCE", None)):
            page.locator("#reference-target").fill(target)
            page.locator("#reference-lineage").select_option({"changed": "derived_from", "unchanged": "alias_of"}.get(target, ""))
            click("Register candidate")
            expect(page.locator("#reference-status")).to_contain_text("Registration:")
            event_id = page.locator("#reference-event-id").input_value()
            registration = body(case.client.post(f"/v1/registration-events/{event_id}/dispatch"), 200)
            candidate = body(case.client.get("/v1/model-versions/" + registration["model_version_id"]), 200)
            if variant:
                run_id, = registration["runs"]
                execute_scored(case, contract, candidate, variant, run_id)
                click("Check registration")
                expect(page.locator("#reference-run-summary")).to_contain_text("Verification succeeded")
                expect(page.locator("#reference-arms tbody tr")).to_have_count(3)
                expect(page.get_by_role("columnheader", name="matched control")).to_be_visible()
            else:
                assert not registration["runs"]
                click("Challenge compatibility")
                expect(page.locator("#reference-run-summary")).to_contain_text("architecture mismatch")
                expect(page.locator("#reference-run-summary")).to_contain_text("tokenizer mismatch")
            connect(case.reviewer_auth)
            click("Publish signed decision")
            expect(page.locator("#reference-decision-summary")).to_contain_text(expected)
            with page.expect_download() as completed:
                click("Download signed bundle")
            checked = verify_bundle(completed.value.path().read_bytes(), trust, approvals, expected_tenant=case.tenant)
            assert checked.decision == expected
            connect(case.client.headers)

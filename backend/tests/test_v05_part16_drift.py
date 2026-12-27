"""A16 dashboard history, durable locators, and live raw evidence authorization."""

from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import pytest

from backend.core.auth import Role
from backend.core.verification_triggers import CiTrigger
from backend.tests.test_investigation_browser_contract import launch_browser, playwright_api
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_part13_decisions import active_contract, calibrated_policy, configured, execute_scored, publish, run_contract
from backend.tests.test_v05_part15_workflow import browser_api
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_verification_holdout import queue


@pytest.fixture
def drift_decision(configured):
    case, study, candidate, _, _ = configured
    calibrated_policy(case, study)
    contract = active_contract(case, "drift-evidence")
    manifest, component = run_contract(case, contract, candidate, "block")
    report = publish(case, {**manifest, "required": [component]})["report"]
    viewer = case.tokens.issue_actor_token(case.tenant, uuid4(), Role.VIEWER)
    return case, report, viewer


def test_a16_aggregate_scope_and_expiry(drift_decision):
    case, report, viewer = drift_decision
    headers = {"Authorization": f"Bearer {viewer}"}
    endpoint = f"/v1/release-decisions/{report['id']}/drift"
    assert case.client.get(endpoint, headers=case.foreign).status_code == 404
    data = body(case.client.get(endpoint, headers=headers), 200)
    component, = data["comparisons"]
    assert data["decision"] == "BLOCK" and data["current"]
    assert any(row["id"] == report["manifest"]["candidate_version_id"] for row in data["lineage"])
    assert len(component["groups"]) == component["planned_groups"] == 10
    assert all(set(row) == {"id", "state", "reference", "reference_repeat", "candidate", "loss"}
               and row["state"] == "measured" and row["loss"] > 0 for row in component["groups"])
    case.clock.current = datetime.fromisoformat(report["expires_at"].replace("Z", "+00:00")) + timedelta(seconds=1)
    expired = body(case.client.get(endpoint, headers=headers), 200)
    assert expired["decision"] == "BLOCK" and not expired["current"]
    assert [row["id"] for row in expired["comparisons"][0]["groups"]] == [row["id"] for row in component["groups"]]
    assert all(row["state"] == "expired" and row["loss"] is None for row in expired["comparisons"][0]["groups"])


def test_a16_pending_run_has_unavailable_groups(configured):
    case, study, candidate, _, _ = configured
    calibrated_policy(case, study)
    contract = active_contract(case, "drift-pending")
    receipt = body(post(case.client, "/v1/verifications", {
        **contract, "candidate_version_id": candidate["id"],
    }), 202)
    run = body(case.client.get(receipt["status_url"]), 200)
    report = publish(case, {
        "project_id": candidate["project_id"], "candidate_version_id": candidate["id"],
        "artifact_digest": candidate["artifact_digest"], "runtime_fingerprint": run["runtime_fingerprint"],
        "required": [{**contract, "run_id": receipt["run_id"], "plan_digest": receipt["plan_digest"]}],
    })["report"]
    data = body(case.client.get(f"/v1/release-decisions/{report['id']}/drift"), 200)
    comparison, = data["comparisons"]
    assert comparison["planned_groups"] == len(comparison["groups"]) == 10
    assert comparison["eligible_groups"] == 0
    assert all(row["state"] == "unavailable" and row["loss"] is None for row in comparison["groups"])


def test_a16_browser_reopens_exact_group_after_server_restart(drift_decision, playwright_api):
    case, report, viewer = drift_decision
    component, = report["required"]
    group = component["groups"][0]["group_id"]
    params = urlencode({"decision": report["id"], "run": component["selection"]["run_id"], "group": group})
    expect = playwright_api.expect
    with playwright_api.sync_playwright() as runtime, closing(launch_browser(runtime)) as browser:
        page = browser.new_page()
        for expired in (False, True):
            if expired:
                case.clock.current = datetime.fromisoformat(report["expires_at"].replace("Z", "+00:00")) + timedelta(seconds=1)
            with browser_api(case) as server:
                page.goto(f"{server}/app/?{params}#drift")
                page.locator("#token").fill(viewer)
                page.locator("#token").press("Enter")
                expect(page.get_by_role("heading", name="Model lineage")).to_be_visible()
                expect(page.locator("#drift-results p").filter(has_text=f"{group} · Loss")).to_contain_text(
                    "Expired" if expired else "+"
                )
                link = page.get_by_role("link", name=group, exact=True)
                link.focus()
                link.press("Enter")
                expect(page.locator("#drift-status")).to_contain_text("BLOCK")


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
def test_a16_history_reopens_distinct_runs_and_counts_publication_once(drift_decision):
    case, original, viewer = drift_decision
    selection, = original["manifest"]["required"]
    rerun = body(post(case.client, f"/v1/verifications/{selection['run_id']}/rerun"), 202)
    candidate = body(case.client.get(f"/v1/model-versions/{original['manifest']['candidate_version_id']}"), 200)
    contract = {key: selection[key] for key in ("contract_id", "contract_version", "contract_digest")}
    manifest, measured = execute_scored(case, contract, candidate, "block", rerun["run_id"])
    first = publish(case, {**manifest, "required": [measured]})["report"]
    duplicate = publish(case, {**manifest, "required": [measured]})["report"]
    assert first["id"] != duplicate["id"]
    data = body(case.client.get(f"/v1/release-decisions/{first['id']}/drift",
                                headers={"Authorization": f"Bearer {viewer}"}), 200)
    assert {row["decision_id"] for row in data["history"]} == {first["id"], original["id"]}
    assert {row["comparisons"][0]["run_id"] for row in data["history"]} == {rerun["run_id"], selection["run_id"]}
    assert sum(row["selected"] for row in data["history"]) == 1
    assert not any(row["series_break"] for row in data["history"])
    selected = next(row for row in data["history"] if row["selected"])
    assert selected["comparisons"][0]["rerun_of"] == selection["run_id"]


def test_a16_ci_group_rechecks_live_raw_rights_on_reload(configured, tmp_path, monkeypatch, playwright_api):
    case, study, _, _, _ = configured
    registry = Path(os.environ["EVALS_MODEL_REGISTRY_PATH"])
    original = json.loads(registry.read_bytes())
    reference = {**original[0], "target_id": "drift-ci-reference", "rights": [*original[0]["rights"], "export_tensors"]}
    candidate_entry = {**reference, "target_id": "drift-ci-candidate"}
    registry.write_text(json.dumps([*original, reference, candidate_entry]), encoding="utf-8")
    case.request["reference_version_id"] = queue(case, reference)["model_version"]["id"]
    candidate = queue(case, candidate_entry)["model_version"]
    calibrated_policy(case, study)
    contract = active_contract(case, "drift-ci")
    trigger = CiTrigger(
        project_id=case.finding.project_id, repository="example/repo", head_sha="3" * 40, workflow_run_id="20",
        candidate_version_id=candidate["id"], candidate_artifact_digest=candidate["artifact_digest"], required=[contract],
    )
    payload = trigger.model_dump(mode="json")
    binding = {field: value for field, value in payload.items() if field not in {"workflow_run_id", "required"}}
    binding.update(tenant_id=str(case.tenant), actor_id=str(case.finding.author_id), required_digest=trigger.required_digest)
    path = tmp_path / "drift-ci-bindings.json"
    path.write_text(json.dumps([binding]), encoding="utf-8")
    monkeypatch.setenv("EVALS_VERIFICATION_CI_BINDINGS_FILE", str(path))
    receipt = body(post(case.client, "/v1/ci-verifications", payload), 202)
    event = body(case.client.post(receipt["status_url"] + "/dispatch"), 200)
    run_id, = event["runs"]
    manifest, measured = execute_scored(case, contract, candidate, "block", run_id)
    publication = post(case.client, "/v1/release-decisions", {
        **manifest, "required": [measured], "ci_trigger_id": event["id"],
    }, headers=case.reviewer_auth)
    report = body(publication, 201)["report"]
    assert report["decision"] == "BLOCK"
    url = publication.headers["Link"].split(">", 1)[0][1:]
    group = next(row["group_id"] for row in report["required"][0]["groups"] if row["loss"] > study["D"])
    endpoint = f"/v1/release-decisions/{report['id']}/drift/raw"
    params = {"run_id": run_id, "group_id": group}
    assert case.client.get(endpoint, params=params, headers=case.reviewer_auth).status_code == 403
    raw = body(case.client.get(endpoint, params=params), 200)
    assert len(raw["branches"]) == 3 and all(len(branch["cells"]) == 1 for branch in raw["branches"])
    expect = playwright_api.expect
    with browser_api(case) as server, playwright_api.sync_playwright() as runtime, closing(launch_browser(runtime)) as browser:
        page = browser.new_page()
        page.goto(server + url)

        def connect():
            page.locator("#token").fill(case.client.headers["Authorization"].split(" ", 1)[1])
            page.locator("#token").press("Enter")

        connect()
        expect(page.locator("#drift-results")).to_contain_text("example/repo")
        link = page.get_by_role("link", name=group, exact=True)
        link.focus()
        link.press("Enter")
        button = page.get_by_role("button", name="Open raw group measurements")
        button.focus()
        button.press("Enter")
        expect(page.get_by_role("heading", name="Raw group measurements")).to_be_visible()

        # Revoke only export on the candidate. Keep the same authenticated developer session.
        candidate_entry["rights"].remove("export_tensors")
        registry.write_text(json.dumps([*original, reference, candidate_entry]), encoding="utf-8")
        assert case.client.get(endpoint, params=params).status_code == 403
        run_url = f"/v1/verifications/{run_id}"
        assert "paired_result" not in body(case.client.get(run_url), 200)
        assert body(case.client.get(run_url + "/progress"), 200)["measurements"] == []
        assert case.client.get(f"/v1/release-decisions/{report['id']}/bundle").status_code == 403
        page.reload()
        connect()
        expect(page.get_by_text("Raw group evidence is unavailable.", exact=True)).to_be_visible()
        expect(page.get_by_role("heading", name="Raw group measurements")).to_have_count(0)
        expect(page.locator("#drift-results p").filter(has_text=f"{group} · Loss")).to_contain_text("+")
        expect(page.get_by_role("heading", name="Decision history")).to_be_visible()
        page.locator('#drift-results a[aria-current="page"]').press("Enter")
        expect(page.get_by_role("button", name="Open raw group measurements")).to_have_count(0)
        page.get_by_role("link", name=group, exact=True).press("Enter")
        expect(page.locator("#drift-results p").filter(has_text=f"{group} · Loss")).to_contain_text("+")
        expect(page.get_by_role("heading", name="Raw group measurements")).to_have_count(0)

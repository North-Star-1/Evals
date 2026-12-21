"""Sections 07 and 08 browser contracts for navigation and paired evidence.

The Chromium case uses the optional Playwright Python package, its Chromium
installation, and the frontend YAML dependency served at /app/vendor/yaml.
"""

import os
from pathlib import Path
import socket
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

import pytest
import uvicorn

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.tests.test_investigations_api import (
    BASELINE_PROMPT, CHANGED_PROMPT, MODEL_ID, QUESTION, REVISION, TARGET_ID,
    BehavioralAdapter, comparison, create_investigation, save_plan, submit_run,
    wait_for_run, workspace,
)


def test_section_07_submission_receipt_validation_and_source_ownership(workspace, comparison):
    client, foreign = workspace
    first = create_investigation(client)["id"]
    second = create_investigation(client)["id"]
    invalid = client.post(
        f"/investigations/{first}/plans",
        json={**comparison, "repetitions": 2},
        headers={"Idempotency-Key": "invalid-part-07-plan"},
    )
    assert invalid.status_code in {400, 422}
    assert invalid.json()["details"]["errors"]
    saved = save_plan(client, first, comparison)
    other_plan = save_plan(client, second, comparison)

    key = "part-07-run"
    receipts = [submit_run(client, first, saved["version"], key=key) for _ in range(2)]
    assert [response.status_code for response in receipts] == [202, 202]
    accepted = receipts[0].json()
    assert receipts[1].json() == accepted
    run_id = accepted["run_id"]
    status_url = f"/investigations/{first}/runs/{run_id}"
    assert accepted["status_url"] == status_url
    assert accepted["plan_version"] == saved["version"]
    assert [run["run_id"] for run in client.get(f"/investigations/{first}").json()["runs"]] == [run_id]
    conflict = submit_run(client, first, saved["version"], key=key, source_run_id=run_id)
    assert conflict.status_code == 409

    wrong_parent = submit_run(
        client, second, other_plan["version"], key="wrong-parent", source_run_id=run_id,
    )
    assert wrong_parent.status_code == 404
    assert client.get(f"/investigations/{second}/runs/{run_id}").status_code == 404
    assert client.get(status_url, headers=foreign).status_code in {403, 404}
    assert client.get(status_url, headers={"Authorization": ""}).status_code == 401
    other_tenant = client.post(
        "/investigations", json={"target_id": "other-tenant", "question": QUESTION},
        headers={**foreign, "Idempotency-Key": "part-07-foreign-investigation"},
    )
    assert other_tenant.status_code == 201
    foreign_path = f"/investigations/{other_tenant.json()['id']}"
    foreign_plan = client.post(
        foreign_path + "/plans", json=comparison,
        headers={**foreign, "Idempotency-Key": "part-07-foreign-plan"},
    )
    assert foreign_plan.status_code == 201
    independent = client.post(
        foreign_path + "/runs", json={"plan_version": foreign_plan.json()["version"]},
        headers={**foreign, "Idempotency-Key": key},
    )
    assert independent.status_code == 202
    assert independent.json()["run_id"] != run_id

    result = wait_for_run(client, status_url)
    assert result["trace_url"] == status_url + "/trace"
    assert result["trace_availability"] == "available"
    assert {arm["condition"] for arm in result["observations"]} == {"baseline", "changed"}
    assert {artifact["availability"] for artifact in result["artifacts"]} == {"available"}
    assert result["artifacts"]


@pytest.fixture
def playwright_api():
    return pytest.importorskip("playwright.sync_api")


class Part08BrowserAdapter(BehavioralAdapter):
    adapter_version = "synthetic-v1"

    def generate(self, *, seed):
        if self.prompt == CHANGED_PROMPT and seed == 11:
            raise RuntimeError("Provider response unavailable for this seed")
        return super().generate(seed=seed)


@pytest.fixture
def review_server(tmp_path, playwright_api):
    yaml_module = Path(__file__).resolve().parents[2] / "node_modules/yaml/browser/index.js"
    if not yaml_module.is_file():
        pytest.skip("Install the frontend YAML dependency at the repository root")
    tenant = uuid4()
    tokens = TokenService(signing_secret="part-07-browser-fixture")
    token = tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    viewer_token = tokens.issue_actor_token(tenant, uuid4(), Role.VIEWER)
    reviewer_token = tokens.issue_actor_token(tenant, uuid4(), Role.REVIEWER)
    target = ForensicsTarget(
        tenant_id=tenant, model_id=MODEL_ID, revision=REVISION, rights=("observe",),
        available_signals=("text",), adapter_factory=Part08BrowserAdapter,
    )
    app = create_app(
        token_service=tokens, db_path=tmp_path / "browser.db",
        forensics_service=ForensicsService({TARGET_ID: target}),
    )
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
            assert server.started, "Browser test server did not start"
            yield f"http://127.0.0.1:{port}", token, viewer_token, reviewer_token
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.fixture
def browser_server(review_server):
    return review_server[:3]


def launch_browser(runtime):
    path = os.getenv("EVALS_TEST_CHROMIUM", runtime.chromium.executable_path)
    if not Path(path).is_file():
        pytest.skip("Install Chromium or set EVALS_TEST_CHROMIUM")
    return runtime.chromium.launch(executable_path=path)


def test_section_07_browser_recovers_lost_receipt_and_reopens_history(browser_server, playwright_api):
    playwright = playwright_api
    base, token, _ = browser_server
    with playwright.sync_playwright() as runtime:
        browser = launch_browser(runtime)
        try:
            page = browser.new_page()

            def connect():
                page.goto(base + "/app/")
                page.locator("#token").fill(token)
                page.get_by_role("button", name="Connect", exact=True).click()
                playwright.expect(page.locator(f'#investigation-target option[value="{TARGET_ID}"]')).to_have_count(1)

            connect()
            page.locator("#investigation-target").select_option(TARGET_ID)
            page.locator("#investigation-question").fill(QUESTION)
            page.locator("#baseline-prompt").fill(BASELINE_PROMPT)
            page.locator("#changed-prompt").fill(CHANGED_PROMPT)
            page.locator("#expected-output").fill("4")
            submissions = []

            def lose_first_receipt(route):
                request = route.request
                if request.method != "POST":
                    route.continue_()
                    return
                response = route.fetch(max_retries=0)
                assert response.status == 202, response.text()
                submissions.append((request.headers["idempotency-key"], request.post_data_json, response.json()))
                if len(submissions) == 1:
                    route.abort()
                else:
                    route.fulfill(response=response)

            page.route("**/investigations/*/runs", lose_first_receipt)
            page.locator("#investigation-form").evaluate("(form) => { form.requestSubmit(); form.requestSubmit(); }")
            playwright.expect(page.locator("#compare")).to_be_enabled()
            assert len(submissions) == 1

            page.locator("#compare").click()
            playwright.expect(page.locator("#comparison-status")).to_contain_text("measured effect")
            assert len(submissions) == 2
            assert submissions[0] == submissions[1]
            key, request, receipt = submissions[0]
            headers = {"Authorization": f"Bearer {token}"}
            detail = page.request.get(base + f"/investigations/{receipt['investigation_id']}", headers=headers)
            assert [row["run_id"] for row in detail.json()["runs"]] == [receipt["run_id"]]

            connect()
            page.locator("#investigation-history").get_by_role("button", name=QUESTION, exact=True).click()
            playwright.expect(page.locator("#comparison-run")).to_have_value(receipt["run_id"])
            playwright.expect(page.locator("#comparison-status")).to_contain_text("measured effect")
            playwright.expect(page.locator("#comparison-evidence .comparison-columns pre")).to_have_text([
                BASELINE_PROMPT, "4", CHANGED_PROMPT, "5",
            ])

            page.locator("#rerun-comparison").click()
            playwright.expect(page.locator("#comparison-run option")).to_have_count(2)
            rerun_key, rerun_request, rerun_receipt = submissions[2]
            assert rerun_key != key
            assert rerun_request == {**request, "source_run_id": receipt["run_id"]}
            assert rerun_receipt["run_id"] != receipt["run_id"]

            page.go_back()
            playwright.expect(page.locator("#comparison-run")).to_have_value(receipt["run_id"])
            playwright.expect(page.locator("#comparison-status")).to_contain_text("measured effect")
            page.go_forward()
            playwright.expect(page.locator("#comparison-run")).to_have_value(rerun_receipt["run_id"])
            assert len(submissions) == 3
        finally:
            browser.close()


def test_section_08_new_viewer_reopens_paired_evidence(browser_server, playwright_api):
    base, author_token, viewer_token = browser_server

    with playwright_api.sync_playwright() as runtime:
        browser = launch_browser(runtime)
        try:
            author = browser.new_page()
            author.goto(base + "/app/")
            author.locator("#token").fill(author_token)
            author.get_by_role("button", name="Connect", exact=True).click()
            author.locator("#investigation-target").select_option(TARGET_ID)
            author.locator("#investigation-question").fill(QUESTION)
            author.locator("#baseline-prompt").fill(BASELINE_PROMPT)
            author.locator("#changed-prompt").fill(CHANGED_PROMPT)
            author.locator("#expected-output").fill("4")
            author.get_by_text("Comparison settings", exact=True).click()
            author.locator("#expected-direction").select_option("increase")
            author.locator("#comparison-seeds").fill("7, 11")
            author.locator("#compare").click()
            playwright_api.expect(author.locator("#comparison-status")).to_have_text("inconclusive.")
            saved_run_id = author.locator("#comparison-run").input_value()
            author.close()

            reader = browser.new_page()
            reader.goto(base + "/app/")
            reader.locator("#token").fill(viewer_token)
            reader.get_by_role("button", name="Connect", exact=True).click()
            reader.locator("#investigation-history").get_by_role("button", name=QUESTION, exact=True).click()
            playwright_api.expect(reader.locator("#comparison-run")).to_have_value(saved_run_id)

            evidence = reader.locator("#comparison-evidence")
            playwright_api.expect(evidence.get_by_text(f"{MODEL_ID} · {REVISION}", exact=True)).to_be_visible()
            playwright_api.expect(evidence.get_by_text("Exact match, fraction · Expected increase")).to_be_visible()
            playwright_api.expect(evidence.get_by_text("1 of 2", exact=True)).to_be_visible()
            playwright_api.expect(evidence.get_by_text("-1", exact=True)).to_be_visible()
            playwright_api.expect(evidence.get_by_text(
                "Activations are unavailable in behavioral comparisons.", exact=True,
            )).to_be_visible()

            panels = evidence.locator(".comparison-pair")
            playwright_api.expect(panels).to_have_count(2)
            complete = panels.filter(has_text="Repetition 1 · Seed 7")
            playwright_api.expect(complete.get_by_role("heading", level=4)).to_have_text(["Baseline", "Changed"])
            playwright_api.expect(complete.locator(".comparison-columns pre")).to_have_text([
                BASELINE_PROMPT, "4", CHANGED_PROMPT, "5",
            ])
            playwright_api.expect(complete.get_by_text(f"Score 1 · Revision {REVISION} (matched)")).to_be_visible()
            playwright_api.expect(complete.get_by_text(f"Score 0 · Revision {REVISION} (matched)")).to_be_visible()
            playwright_api.expect(complete.get_by_text("Effect -1 · Counterexample")).to_be_visible()

            incomplete = panels.filter(has_text="Repetition 2 · Seed 11")
            playwright_api.expect(incomplete.locator(".comparison-columns pre")).to_have_text([
                BASELINE_PROMPT, "4", CHANGED_PROMPT, "The approved adapter could not collect text.",
            ])
            playwright_api.expect(incomplete.get_by_text("Score unavailable", exact=False)).to_be_visible()
            playwright_api.expect(incomplete.get_by_text("Effect unavailable.", exact=True)).to_be_visible()

            def interrupted_run(route):
                response = route.fetch()
                run = response.json()
                for field in ("pairs", "scored_pairs", "planned_pairs", "mean_effect"):
                    run.pop(field)
                run.update(status="interrupted", observations=run["observations"][:1])
                route.fulfill(response=response, json=run)

            reader.route(f"**/investigations/*/runs/{saved_run_id}?include_epistemic_status=true", interrupted_run)
            reader.locator("#investigation-history").get_by_role("button", name=QUESTION, exact=True).click()
            missing = "No observation was recorded before the run ended."
            playwright_api.expect(complete.locator(".comparison-columns pre")).to_have_text([
                BASELINE_PROMPT, "4", CHANGED_PROMPT, missing,
            ])
            playwright_api.expect(incomplete.locator(".comparison-columns pre")).to_have_text([
                BASELINE_PROMPT, missing, CHANGED_PROMPT, missing,
            ])
            playwright_api.expect(evidence.get_by_text("Scored pairs", exact=True)).to_have_count(0)
        finally:
            browser.close()

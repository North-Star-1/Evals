"""Parts 17–20 through the served workspace, using isolated browser contexts."""

import json
from uuid import uuid4

from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigation_browser_contract import (
    BASELINE_PROMPT, CHANGED_PROMPT, QUESTION, TARGET_ID, launch_browser, playwright_api, review_server,
)


def test_findings_contract_benchmark_and_pilot_in_browser(review_server, playwright_api):
    base, token, _, reviewer_token = review_server
    expect = playwright_api.expect
    errors = []
    with playwright_api.sync_playwright() as runtime:
        browser = launch_browser(runtime)

        def connect(actor, url):
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(url)
            page.fill("#token", actor)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.locator("#notice")).to_have_text("Workspace connected.")
            return page

        try:
            author = connect(token, base + "/app/")
            project = author.request.post(base + "/projects", data=VALID_VECTORS["create_project_request"],
                                          headers={"Authorization": "Bearer " + token, "Idempotency-Key": str(uuid4())})
            assert project.status == 201
            project_id = project.json()["id"]
            author.select_option("#investigation-target", TARGET_ID)
            for key, value in {
                "investigation-question": QUESTION, "baseline-prompt": BASELINE_PROMPT,
                "changed-prompt": CHANGED_PROMPT, "expected-output": "4", "pilot-cohort": "browser-test",
            }.items():
                author.fill("#" + key, value)
            author.click("#compare")
            with author.expect_response(lambda r: r.url.endswith("/pilot") and r.status == 200):
                author.locator("[data-scored]").first.scroll_into_view_if_needed()
            author.click("#new-finding")
            author.select_option("#finding-interpretation", "supported")
            for key, value in {"hypothesis": "The cue changes the answer.", "claim": "Four becomes five.",
                               "confidence": "One matched pair.", "limitations": "One prompt only."}.items():
                author.fill("#finding-" + key, value)
            author.click("#finding-form button.primary")
            expect(author.locator("#finding-evidence")).to_contain_text("Four becomes five.")
            link = author.locator("#share-finding").get_attribute("href")
            assert "revision=1" in link
            reviewer = connect(reviewer_token, link)
            expect(reviewer.locator("#finding-evidence pre")).to_have_text(["4", "5"])
            expect(reviewer.locator("#finding-evidence")).to_contain_text("L0 — Observed")
            reviewer.fill("#finding-review-rationale", "Confirmed both scores.")
            reviewer.click("#finding-review button")
            expect(reviewer.locator("#finding-evidence")).to_contain_text("Confirmed both scores.")
            reviewer.click("#revise-finding")
            reviewer.select_option("#finding-interpretation", "inconclusive")
            reviewer.fill("#finding-hypothesis", "More prompts required.")
            reviewer.click("#finding-form button.primary")
            expect(reviewer.locator("#finding-revision")).to_have_value("2")

            author.close()
            author = connect(token, link)
            expect(author.locator("#finding-revision")).to_have_value("1")
            author.click("#finding-regression summary")
            author.select_option("#finding-contract-project", project_id)
            author.fill("#finding-contract-spec", json.dumps(VALID_VECTORS["valid_contract_spec"]))
            author.click("#finding-contract-form button")
            author.click("#finding-contract-status a")
            expect(author.locator("#contract-state")).to_contain_text("draft")
            assert author.locator("#contract-provenance a").get_attribute("href").endswith("revision=1#investigations")
            author.click("#review")
            expect(author.locator("#contract-state")).to_contain_text("review")
            expect(author.locator("#approve")).to_be_disabled()

            author.locator("aside nav a[href='#investigations']").click()
            expect(author.locator("#finding-revision")).to_have_value("1")
            author.click("#diagnostics > summary")
            author.click("#benchmark-register summary")
            author.click("#benchmark-template")
            expect(author.locator("#benchmark-json")).not_to_have_value("")
            author.click("#benchmark-draft button")
            expect(author.locator("#benchmark-version option")).to_have_count(1)
            author.click("#benchmark-run")
            expect(author.locator("#comparison-evidence")).to_contain_text("measured failure")
            author.get_by_text("Method support and prerequisites", exact=True).click()
            author.click("#reference-checks")
            expect(author.locator("#reference-results")).to_contain_text("16/16 reference checks passed")
            author.fill("#pilot-reason", "Insufficient controls.")
            with author.expect_response(lambda response: "/pilot/" in response.url) as pending:
                author.click("#pilot-close button")
            report = pending.value
            assert report.status == 200, report.text()
            assert report.json()["inconclusive"] == 1, report.json()
            assert not errors, errors
            expect(author.locator("#pilot-results")).to_contain_text("Insufficient controls.")
            expect(author.locator("#pilot-results")).to_contain_text("Complete traces 2/2")
            expect(author.locator("#pilot-results")).not_to_contain_text("not viewed")
            assert errors == []
        finally:
            browser.close()

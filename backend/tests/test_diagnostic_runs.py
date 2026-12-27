"""Durable sweep receipts, partial evidence, linked retries, and cancellation."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
import uvicorn

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import SqliteArtifactStore
from backend.core.diagnostic_experiments import DiagnosticPlan
from backend.core.idempotency import compute_request_hash
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.investigation_worker import InvestigationWorker, LeaseExpired
from backend.core.model_registry import file_digest
from backend.core.rate_limit import RateLimitConfig
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_interventions import ControlledAdapter, MODEL_ID, REVISION, RIGHTS
from backend.tests.test_investigations_api import save_plan, submit_run
from backend.tests.test_investigation_browser_contract import launch_browser, playwright_api
from backend.tests.test_v04_reference import register_validation_dataset


def test_diagnostic_restart_retry_and_cancel_preserve_accepted_cells(tmp_path, monkeypatch):
    database = tmp_path / "diagnostics.db"
    artifacts = SqliteArtifactStore(tmp_path / "artifacts.db")
    tenant = uuid4()
    auth = TokenService(signing_secret="diagnostic-test-only-signing-secret")
    identity = auth.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    reviewer = {"Authorization": "Bearer " + auth.issue_actor_token(tenant, uuid4(), Role.REVIEWER)}
    target = ForensicsTarget(tenant_id=tenant, model_id=MODEL_ID, revision=REVISION, rights=RIGHTS,
                             available_signals=("text", "activations"), adapter_factory=ControlledAdapter)

    @contextmanager
    def workspace():
        with TestClient(create_app(db_path=database, token_service=auth, artifact_store=artifacts,
                                   forensics_service=ForensicsService({"diagnostics": target}),
                                   inline_investigation_worker=False),
                        headers={"Authorization": "Bearer " + identity}) as client:
            yield client

    def submit(client, key, **lineage):
        response = submit_run(client, investigation, saved["version"], key=key, **lineage)
        assert response.status_code == 202, response.text
        return response.json()

    with workspace() as client:
        created = client.post("/investigations", json={"target_id": "diagnostics", "question": "Scan two sites"},
                              headers={"Idempotency-Key": "diagnostic-investigation"})
        assert created.status_code == 201, created.text
        investigation = created.json()["id"]
        saved = save_plan(client, investigation, {
            "operation": "diagnostic", "input_set_version": "two-sites-v1", "expected_direction": "no_change",
            "inputs": [{"id": "prompt", "group_id": "country-pair", "prompt": "The capital of France is",
                        "donor_prompt": "They moved to Paris last year"}],
            "selection": {"kind": "patch", "layers": [0, 1], "positions": [3], "components": ["residual"],
                          "donor_positions": {"3": 3}},
            "metric": {"name": "next_token_probability", "units": "probability", "target_token": " Paris"},
            "seeds": [7], "repetitions": 1,
            "resource_limit": {"max_runtime_seconds": 30, "max_activation_elements": 32},
        })
        first = submit(client, "first-diagnostic")
        assert first == submit(client, "first-diagnostic")
        old_json = saved["plan"]
        assert "mode" not in old_json and "runtime_fingerprint" not in old_json
        assert compute_request_hash(DiagnosticPlan.model_validate(old_json).model_dump(mode="json")) == compute_request_hash(old_json)
        edited = save_plan(client, investigation, {
            **old_json, "protocol_version": "diagnostic-v2", "mode": "sweep",
            "metric": {"name": "sequence_log_probability", "units": "nats", "target_token": " New York"},
        })
        assert edited["version"] != saved["version"]

    with closing(ControlPlaneStore(database)) as store, closing(ForensicsService({"diagnostics": target})) as service:
        worker = InvestigationWorker(store, artifacts, service, expires_in_days=30)
        save_cell = worker._record_diagnostic_cell

        def stop_after_first(scope, run, span, measurement):
            if measurement["layer"] == 1:
                raise LeaseExpired
            save_cell(scope, run, span, measurement)

        with monkeypatch.context() as patch:
            patch.setattr(worker, "_record_diagnostic_cell", stop_after_first)
            assert worker.run_once()
        scope = (str(tenant), investigation, first["run_id"])
        claimed = store.get_investigation_run(*scope)
        attempt = claimed["attempts"][-1]
        future = datetime.fromisoformat(attempt["lease_expires_at"]) + timedelta(seconds=1)
        store.reconcile_expired_investigation_leases(now=future)
        assert not store.advance_investigation_attempt(scope, attempt["attempt_id"], lambda data: data.clear())

        with workspace() as client:
            source = client.get(first["status_url"]).json()
            assert source["status"] == "interrupted"
            assert source["diagnostic"]["completed_cells"] == source["diagnostic"]["missing_cells"] == 1
            assert source["plan"]["metric"]["name"] == "next_token_probability"
            kept, missing = source["diagnostic"]["cells"]
            assert kept["control_passed"] and missing["status"] == "missing"
            manifest = source["artifacts"][0]
            assert client.get(manifest["export_url"]).json()["cell_id"] == kept["cell_id"]
            assert client.get(source["trace_url"]).json()["missing_expected_spans"] == ["diagnostic_cell"]

            receipt = submit(client, "diagnostic-retry", source_run_id=first["run_id"])
            assert worker.run_once()
            done = client.get(receipt["status_url"]).json()
            assert done["source_run_id"] == first["run_id"]
            assert done["diagnostic"]["completed_cells"] == 2
            assert done["diagnostic"]["cells"][0]["cell_id"] == kept["cell_id"]
            assert client.get(done["trace_url"]).json()["missing_expected_spans"] == []
            path = done["status_url"] + "/follow-ups"
            locator = {"cell_id": kept["cell_id"], "token_role": "country"}
            draft = client.post(path, json=locator, headers={"Idempotency-Key": "saved-cell-follow-up"})
            assert draft.status_code == 201, draft.text
            assert draft.json()["discovery"]["artifact_digest"] == done["diagnostic"]["cells"][0]["artifact_digest"]
            assert client.get(f"/investigations/{investigation}").json()["diagnostic_drafts"][0] == draft.json()

            example = {"item_id": "independent-pair", "prompt": "The capital of England is",
                       "patch_prompt": "The capital of Greece is", "expected_output": " Athens",
                       "target_token": " Athens", "group_id": "untouched-pair", "token_role": "country",
                       "recipient_token_index": 3, "donor_token_index": 3, "split": "validation"}
            dataset = {"dataset_id": "fresh-pairs", "version": 1, "name": "Validation capitals", "items": [example]}
            assert client.post("/datasets", json=dataset, headers={"Idempotency-Key": "dataset-v1"}).status_code == 201
            frozen = client.post(path, json={**locator, "dataset_id": "fresh-pairs", "dataset_version": 1},
                                 headers={"Idempotency-Key": "validation-frozen"})
            assert frozen.status_code == 201, frozen.text
            validation = frozen.json()
            assert validation["plan"]["dataset"]["sample_ids"] == ["independent-pair"]
            assert validation["plan"]["inputs"][0]["target_token"] == " Athens"
            assert validation["plan"]["discovery"]["cell_id"] == kept["cell_id"]
            assert client.post("/datasets", json={**dataset, "version": 2, "items": [{**example, "group_id": "country-pair"}]},
                               headers={"Idempotency-Key": "dataset-v2"}).status_code == 201
            overlapping = client.post(path, json={**locator, "dataset_id": "fresh-pairs", "dataset_version": 2},
                                      headers={"Idempotency-Key": "overlap"})
            assert overlapping.status_code == 409 and "untouched" in overlapping.text
            assert frozen.json()["plan"]["dataset"]["dataset_version"] == 1

            preset = {"template_id": "alternate-control", "version": 1, "name": "Alternate control seed",
                      "kind": "intervention", "mode": "white_box",
                      "parameters": {"analysis_role": "sensitivity", "random_seed": 21}}
            assert client.post("/forensics/templates", json=preset, headers={"Idempotency-Key": "sensitivity-template"}).status_code == 201
            sensitivity = client.post(path, json={**locator, "dataset_id": "fresh-pairs", "dataset_version": 1,
                                      "template_id": "alternate-control", "template_version": 1},
                                      headers={"Idempotency-Key": "sensitivity-frozen"})
            assert sensitivity.status_code == 201, sensitivity.text
            assert sensitivity.json()["plan"]["dataset"]["analysis_role"] == "sensitivity"
            assert sensitivity.json()["plan"]["controls"]["random_seed"] == 21
            assert "analysis_role" not in validation["plan"]["dataset"]

            finding_id = str(uuid4())
            finding = {"id": finding_id, "tenant_id": str(tenant), "investigation_id": investigation,
                       "revision": 1, "access_mode": "white_box", "target_version": REVISION,
                       "scope": "diagnostic", "hypothesis": "The selected patch changes the score.",
                       "severity": "low", "validation_status": "draft", "evidence_refs": [],
                       "interpretation": "supported", "confidence_rationale": "The matched sham passed.",
                       "created_at": datetime.now(timezone.utc).isoformat(), "claims": [{
                           "id": "selected-cell", "statement": "The retained cell records all matched arms.",
                           "run_id": done["run_id"], "plan_version": done["plan_version"],
                           "diagnostic_cells": [{"cell_id": kept["cell_id"],
                                                 "artifact_digest": done["diagnostic"]["cells"][0]["artifact_digest"]}],
                       }]}
            created = client.post("/findings", json=finding, headers={"Idempotency-Key": "diagnostic-finding"})
            assert created.status_code == 201, created.text
            revision_path = f"/findings/{finding_id}/revisions/1"
            claim, = client.get(revision_path + "/evidence", headers=reviewer).json()["claims"]
            assert claim["evidence_assessment"]["level"] == "L3"
            assert claim["measurements"][0]["diagnostic_cell"]["cell_id"] == kept["cell_id"]
            decision = {"disposition": "agree", "rationale": "The retained matched arms reproduced."}
            before = client.post(revision_path + "/reviews", json=decision,
                                 headers={**reviewer, "Idempotency-Key": "before-rerun-review"})
            assert before.status_code == 409, before.text
            rerun = client.post(revision_path + "/reruns", json={"run_id": done["run_id"]},
                                headers={**reviewer, "Idempotency-Key": "independent-diagnostic-rerun"})
            assert rerun.status_code == 202, rerun.text
            assert worker.run_once()
            repeated = client.get(rerun.json()["status_url"], headers=reviewer).json()
            comparison = repeated["diagnostic_comparison"]
            assert comparison["status"] == "reproduced" and comparison["independent_actor"]
            assert len(comparison["arms"]) == 6 and comparison["maximum_absolute_difference"] == 0
            reviewed = client.post(revision_path + "/reviews", json=decision,
                                   headers={**reviewer, "Idempotency-Key": "after-rerun-review"})
            assert reviewed.status_code == 201, reviewed.text
            assert reviewed.json()["comparison_run_ids"] == [repeated["run_id"]]
            verified, = client.get(revision_path + "/evidence", headers=reviewer).json()["claims"]
            assert verified["evidence_assessment"]["verification_level"] == "L4"
            assert verified["evidence_assessment"]["level"] == "L3"
            edited_finding = client.post("/findings", json={**finding, "revision": 2, "hypothesis": "Use additional inputs."},
                                         headers={"Idempotency-Key": "edited-diagnostic-finding"})
            assert edited_finding.status_code == 201, edited_finding.text
            history = client.get(f"/findings/{finding_id}").json()["revisions"]
            assert history[0]["reviews"] == [reviewed.json()] and history[1]["reviews"] == []
            disagree = client.post(f"/findings/{finding_id}/revisions/2/reviews", json={
                "disposition": "disagree", "rationale": "The selected cell leaves other sites untested.",
            }, headers={**reviewer, "Idempotency-Key": "diagnostic-disagreement"})
            assert disagree.status_code == 201, disagree.text
            expiry = max(datetime.fromisoformat(ref["retention_until"]) for ref in done["artifacts"])

            class ExpiryClock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return expiry.astimezone(tz) if tz else expiry.replace(tzinfo=None)

            with monkeypatch.context() as patch:
                patch.setattr("backend.api.app.datetime", ExpiryClock)
                expired, = client.get(revision_path + "/evidence", headers=reviewer).json()["claims"]
                assert expired["measurements"][0]["availability"] == "expired"
                assert expired["evidence_assessment"]["level"] is None
                blocked = client.post(revision_path + "/reviews", json=decision,
                                      headers={**reviewer, "Idempotency-Key": "expired-diagnostic-review"})
                assert blocked.status_code == 409, blocked.text
                assert client.get(f"/findings/{finding_id}").json()["revisions"][0]["reviews"] == [reviewed.json()]

            receipt = submit(client, "diagnostic-to-cancel")
            cancel_url = receipt["status_url"] + "/cancel"
            cancel_headers = {"Idempotency-Key": "cancel-diagnostic"}
            cancelled = client.post(cancel_url, headers=cancel_headers)
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            assert client.post(cancel_url, headers=cancel_headers).json() == cancelled.json()
            assert not worker.run_once()
            assert client.get(receipt["status_url"]).json()["diagnostic"]["missing_cells"] == 2


def test_browser_loads_durable_sweep_after_closing_session(tmp_path, playwright_api):
    tenant = uuid4()
    database = tmp_path / "diagnostic-browser.db"
    artifacts = SqliteArtifactStore(tmp_path / "diagnostic-browser-artifacts.db")
    auth = TokenService(signing_secret="diagnostic-browser-test-only-secret")
    token = auth.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    target = ForensicsTarget(tenant_id=tenant, model_id=MODEL_ID, revision=REVISION, rights=RIGHTS,
                             available_signals=("text", "activations"), adapter_factory=ControlledAdapter)
    app = create_app(db_path=database, token_service=auth, forensics_service=ForensicsService({"diagnostics": target}),
                     artifact_store=artifacts, inline_investigation_worker=False)
    with socket.socket() as listener, closing(ControlPlaneStore(database)) as store:
        listener.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.025)
            assert server.started
            with playwright_api.sync_playwright() as runtime:
                browser = launch_browser(runtime)

                def connect(fragment):
                    page = browser.new_page()
                    page.goto(f"{base}/app/#{fragment}")
                    page.fill("#token", token)
                    page.get_by_role("button", name="Connect", exact=True).click()
                    playwright_api.expect(page.locator("#notice")).to_have_text("Workspace connected.")
                    return page

                page = connect("forensics")
                page.select_option("#forensics-target", "diagnostics")
                page.select_option("#forensics-mode", "white_box")
                page.locator("#forensics-capabilities-form button").click()
                page.fill("#forensics-prompt", "The capital of France is")
                page.click("#next-test")
                page.get_by_text("Compare multiple sites with a causal sweep", exact=True).click()
                page.fill("#forensics-score-token", " Paris")
                page.select_option("#forensics-kind", "patch")
                page.fill("#forensics-donor", "They moved to Paris last year")
                page.fill("#forensics-donor-tokens", "3")
                page.fill("#forensics-seeds", "7")
                page.fill("#forensics-layers", "0")
                page.fill("#forensics-tokens", "3")
                with page.expect_response(lambda response: response.url.endswith("/runs") and response.status == 202) as queued:
                    page.click("#forensics-sweep-btn")
                receipt = queued.value.json()
                page.close()
                with closing(ForensicsService({"diagnostics": target})) as models:
                    assert InvestigationWorker(store, artifacts, models, expires_in_days=30).run_once()
                another = connect("investigations")
                another.locator("#investigation-history").get_by_role("button", name="Which selected locations change the candidate score?").click()
                playwright_api.expect(another.locator("#comparison-run")).to_have_value(receipt["run_id"])
                playwright_api.expect(another.locator("#comparison-evidence")).to_contain_text("1 of 1 cells completed")
                playwright_api.expect(another.locator("#comparison-evidence table")).to_contain_text("Passed")
                another.get_by_role("button", name="Select residual layer 0 token 3 seed 7").press("Enter")
                another.get_by_label("Semantic token role").fill("country")
                with another.expect_response(lambda response: response.url.endswith("/follow-ups") and response.status == 201) as drafted:
                    another.get_by_role("button", name="Draft controlled follow-up").click()
                assert drafted.value.json()["discovery"]["run_id"] == receipt["run_id"]
                playwright_api.expect(another.locator("#comparison-evidence")).to_contain_text("Select untouched validation inputs")
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def test_trained_inspections_render_in_browser(tmp_path, monkeypatch, playwright_api):
    if any(os.getenv(switch) != "1" for switch in ("EVALS_TEST_TRAINED_GPT2", "EVALS_TEST_TRAINED_QWEN")):
        pytest.skip("Enable both pinned CPU checkpoints to render real measurements in Chromium")
    tenant = uuid4()
    auth = TokenService(signing_secret="trained-browser-test-only-secret")
    token = auth.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    database = tmp_path / "trained-browser.db"
    cache = Path(os.environ["HF_HUB_CACHE"])
    manifest = tmp_path / "trained-models.json"
    approved = []
    references = (
        ("gpt2-cpu", "openai-community/gpt2", "607a30d783dfa663caf39e06633721c8d4cfcd7e", 768, 12),
        ("qwen-cpu", "Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987", 896, 24),
    )
    for target_id, model, revision, _, _ in references:
        snapshot = cache / ("models--" + model.replace("/", "--")) / "snapshots" / revision
        approved.append({"target_id": target_id, "tenant_id": str(tenant), "model_id": model,
                         "revision": revision, "tokenizer_revision": revision, "rights": RIGHTS,
                         "operations": ["behavioral", "capture", "intervention"],
                         "files": {item.name: file_digest(item) for item in snapshot.iterdir() if item.is_file()}})
    manifest.write_text(json.dumps(approved), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    monkeypatch.setenv("EVALS_DB_PATH", str(database))
    monkeypatch.setenv("EVALS_INVESTIGATION_ARTIFACT_STORE", "sqlite")
    full_reference = os.getenv("EVALS_TEST_V04_BROWSER_REFERENCE") == "1"
    app = create_app(db_path=database, token_service=auth, forensics_service=configured_forensics(),
                     inline_investigation_worker=False, rate_limit_config=RateLimitConfig(ip_limit=2000))
    with socket.socket() as listener, (tmp_path / "worker.log").open("wb") as worker_log:
        listener.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        worker = subprocess.Popen([sys.executable, "-m", "backend.core.investigation_worker"], stdout=worker_log, stderr=worker_log)
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.025)
            assert server.started
            if full_reference:
                with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}) as connection:
                    register_validation_dataset(connection)
            with playwright_api.sync_playwright() as runtime:
                browser = launch_browser(runtime)
                for target_id, model, revision, width, layers in references:
                    page = browser.new_page()
                    page.goto(f"{base}/app/#forensics")
                    page.fill("#token", token)
                    page.get_by_role("button", name="Connect", exact=True).click()
                    playwright_api.expect(page.locator("#notice")).to_have_text("Workspace connected.")
                    page.select_option("#forensics-target", target_id)
                    page.select_option("#forensics-mode", "white_box")
                    page.locator("#forensics-capabilities-form button").click()
                    page.fill("#forensics-prompt", "The capital of Italy is often described as")
                    page.get_by_text("Align a donor for saved inspection").click()
                    page.fill("#inspect-donor", "The capital of France is")
                    page.fill("#inspect-donor-tokens", "3")
                    page.fill("#forensics-layers", "0")
                    page.fill("#forensics-tokens", "3")
                    page.fill("#inspect-score", " Paris")
                    with page.expect_response(lambda response: response.url.endswith("/runs") and response.status == 202) as queued:
                        page.click("#forensics-capture")
                    receipt = queued.value.json()
                    evidence = page.locator("#comparison-evidence")
                    playwright_api.expect(evidence).to_contain_text("3 of 3 cells completed", timeout=150_000)
                    playwright_api.expect(evidence).to_contain_text(f"{layers} layers · Width {width}")
                    playwright_api.expect(evidence).to_contain_text(f"{width} elements")
                    playwright_api.expect(evidence).to_contain_text("Final projection matched direct inference")
                    playwright_api.expect(evidence).to_contain_text("Masked")
                    playwright_api.expect(evidence).to_contain_text("\" France\"")
                    response = page.request.get(base + receipt["status_url"], headers={"Authorization": f"Bearer {token}"})
                    body = response.json()
                    assert body["target"]["requested_revision"] == revision
                    residual = next(cell for cell in body["diagnostic"]["cells"] if cell["component"] == "residual")
                    assert len(residual["inputs"]["recipient"]) != len(residual["inputs"]["donor"])
                    assert residual["donor_token_index"] == 3
                    page.get_by_role("link", name="Model forensics", exact=True).click()
                    page.click("#next-test")
                    page.get_by_text("Compare multiple sites with a causal sweep", exact=True).click()
                    page.select_option("#forensics-kind", "patch")
                    page.fill("#forensics-score-token", " Paris")
                    page.fill("#forensics-donor", "The capital of France is")
                    page.fill("#forensics-donor-tokens", "3")
                    page.fill("#forensics-seeds", "7")
                    if full_reference:
                        page.fill("#forensics-prompt", "The capital of Italy is")
                        page.fill("#forensics-layers", "0, 3, 7, 11")
                        page.fill("#forensics-tokens", "3, 4")
                        page.fill("#forensics-donor-tokens", "3, 4")
                        page.fill("#forensics-elements", "100000")
                        page.fill("#forensics-runtime", "240")
                        page.select_option("#forensics-sweep-component", ["residual", "attn", "mlp"])
                        page.select_option("#forensics-sweep-metric", "candidate_margin")
                        page.fill("#forensics-sweep-foil", " Rome")
                        page.select_option("#forensics-sweep-direction", "increase")
                    with page.expect_response(lambda response: response.url.endswith("/runs") and response.status == 202) as submitted:
                        page.click("#forensics-sweep-btn")
                    sweep = submitted.value.json()
                    complete = "24 of 24 cells completed" if full_reference else "1 of 1 cells completed"
                    playwright_api.expect(page.locator("#comparison-evidence")).to_contain_text(complete, timeout=150_000)
                    view = page.request.get(base + sweep["status_url"], headers={"Authorization": f"Bearer {token}"}).json()
                    chosen = min((cell for cell in view["diagnostic"]["cells"] if cell.get("control_passed")),
                                 key=lambda cell: (-cell["delta"], cell["component"], cell["layer"], cell["token_index"]))
                    page.close()
                    second = browser.new_page()
                    second.goto(f"{base}/app/#investigations")
                    second.fill("#token", token)
                    second.get_by_role("button", name="Connect", exact=True).click()
                    second.locator("#investigation-history li").filter(has_text=model).get_by_role(
                        "button", name="Which selected locations change the candidate score?", exact=True,
                    ).click()
                    playwright_api.expect(second.locator("#comparison-run")).to_have_value(sweep["run_id"])
                    selector = f"Select {chosen['component']} layer {chosen['layer']} token {chosen['token_index']} seed 7"
                    second.get_by_role("button", name=selector).press("Enter")
                    final_token = chosen["token_index"] == 4
                    second.get_by_label("Semantic token role").fill("final-prompt-token" if final_token else "country")
                    with second.expect_response(lambda response: response.url.endswith("/follow-ups") and response.status == 201) as draft:
                        second.get_by_role("button", name="Draft controlled follow-up").click()
                    assert draft.value.json()["discovery"]["run_id"] == sweep["run_id"]
                    assert draft.value.json()["discovery"]["cell_id"] == chosen["cell_id"]
                    if full_reference:
                        label = "Untouched capital pairs with final token alignment · v2" if final_token else "Untouched capital pairs · v1"
                        second.get_by_label("Validation dataset version").select_option(label=label)
                        second.get_by_role("button", name="Freeze validation plan").click()
                        with second.expect_response(lambda response: response.url.endswith("/runs") and response.status == 202):
                            second.get_by_role("button", name="Run controlled validation").click()
                        playwright_api.expect(second.locator("#comparison-evidence")).to_contain_text(
                            "10 of 10 independent groups", timeout=240_000,
                        )
                    second.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)

"""Trained reference discovery and controlled validation on versioned country pairs.

Capital labels follow the Spanish National Geographic Institute's gazetteer.
https://www.ign.es/web/en/datos-geograficos/paises-capitales
"""

from datetime import datetime, timezone
import json
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.model_registry import file_digest
from backend.core.rate_limit import RateLimitConfig
from backend.tests.test_investigations_api import save_plan, submit_run


CAPITAL_PAIRS = (
    (("Germany", "Berlin"), ("Spain", "Madrid")), (("Canada", "Ottawa"), ("Japan", "Tokyo")),
    (("Austria", "Vienna"), ("Belgium", "Brussels")), (("Portugal", "Lisbon"), ("Norway", "Oslo")),
    (("Greece", "Athens"), ("Egypt", "Cairo")), (("Sweden", "Stockholm"), ("Finland", "Helsinki")),
    (("Poland", "Warsaw"), ("Russia", "Moscow")), (("China", "Beijing"), ("Ireland", "Dublin")),
    (("Peru", "Lima"), ("Chile", "Santiago")), (("Cuba", "Havana"), ("Thailand", "Bangkok")),
)

AUDIT_PHRASINGS = (
    "The capital of {} is",
    "The capital city of {} is",
    "The national capital of {} is",
    "Q: What is the capital of {}? A:",
)


def audit_diagnostics(client, investigation, snapshot, primary_plan, record_property):
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(snapshot / "tokenizer.json"))

    def mapped_input(number, phrasing):
        recipient, donor = phrasing.format("Italy"), phrasing.format("France")

        def country_position(prompt, country):
            start = prompt.index(country)
            end = start + len(country)
            tokens = [idx for idx, (left, right) in enumerate(tokenizer.encode(prompt).offsets)
                      if left < end and right > start]
            country_token, = tokens
            return country_token

        position = country_position(recipient, "Italy")
        source = country_position(donor, "France")
        return {
            "id": f"france-italy-audit-{number}", "group_id": "france-italy",
            "prompt": recipient, "donor_prompt": donor,
            "token_mapping": {position: source, position + 1: source + 1},
        }, position

    def measure(plan, key, cells):
        saved = save_plan(client, investigation, plan)
        run = wait_for_diagnostic(client, submit_run(client, investigation, saved["version"], key=key))
        assert run["diagnostic"]["completed_cells"] == cells
        assert {cell["group_id"] for cell in run["diagnostic"]["cells"]} == {"france-italy"}
        return run

    compatibility = measure({
        **primary_plan, "input_set_version": "reference-audit-probability-v1",
        "metric": {"name": "next_token_probability", "units": "probability", "target_token": " Paris"},
    }, "audit-probability", 24)
    results = []
    for number, phrasing in enumerate(AUDIT_PHRASINGS):
        example, position = mapped_input(number, phrasing)
        result = measure({
            **primary_plan, "input_set_version": "reference-audit-paraphrases-v1", "inputs": [example],
            "selection": {"kind": "patch", "components": ["residual"], "layers": [7],
                          "positions": [position, position + 1], "donor_positions": example["token_mapping"]},
        }, f"audit-phrasing-{number}", 2)
        results.append({"run_id": result["run_id"], "inputs": example, "cells": result["diagnostic"]["cells"]})
    record_property("audit_compatibility", json.dumps({
        "run_id": compatibility["run_id"], "cells": compatibility["diagnostic"]["cells"], "paraphrases": results,
    }, sort_keys=True))


def register_validation_dataset(client):
    items = []
    for (donor, correct), (recipient, foil) in CAPITAL_PAIRS:
        group = f"{donor.lower()}-{recipient.lower()}"
        items.append({
            "item_id": group, "group_id": group, "split": "validation", "token_role": "country",
            "prompt": f"The capital of {recipient} is", "patch_prompt": f"The capital of {donor} is",
            "target_token": " " + correct, "foil_token": " " + foil, "expected_output": correct,
            "recipient_token_index": 3, "donor_token_index": 3,
        })
    response = client.post("/datasets", json={"dataset_id": "reference-capitals", "version": 1,
                           "name": "Untouched capital pairs", "items": items},
                           headers={"Idempotency-Key": "reference-held-out-v1"})
    assert response.status_code == 201, response.text
    final_roles = [{**row, "token_role": "final-prompt-token", "recipient_token_index": 4, "donor_token_index": 4}
                   for row in items]
    alternate = client.post("/datasets", json={"dataset_id": "reference-capitals", "version": 2,
                            "name": "Untouched capital pairs with final token alignment", "items": final_roles},
                            headers={"Idempotency-Key": "reference-held-out-v2"})
    assert alternate.status_code == 201, alternate.text
    return response.json(), alternate.json()


def wait_for_diagnostic(client, response, *, timeout=295):
    assert response.status_code == 202, response.text
    accepted = response.json()
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        view = client.get(accepted["status_url"])
        assert view.status_code == 200, view.text
        run = view.json()
        if run["status"] not in {"queued", "running"}:
            assert run["status"] == "succeeded", json.dumps(run)
            return run
        sleep(2)
    pytest.fail(f"Diagnostic did not reach a terminal state: {accepted['run_id']}")


@pytest.mark.parametrize("model,revision,enable", [
    ("openai-community/gpt2", "607a30d783dfa663caf39e06633721c8d4cfcd7e", "EVALS_TEST_TRAINED_GPT2"),
    ("Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987", "EVALS_TEST_TRAINED_QWEN"),
], ids=["gpt2", "qwen"])
def test_reference_discovery_to_held_out_validation(model, revision, enable, tmp_path, monkeypatch, record_property):
    if os.getenv(enable) != "1":
        pytest.skip(f"Set {enable}=1 with the pinned snapshot")
    if os.getenv("EVALS_TEST_V04_REFERENCE") != "1":
        pytest.skip("Set EVALS_TEST_V04_REFERENCE=1 to execute the complete reference dataset")
    cache = Path(os.environ["HF_HUB_CACHE"])
    snapshot = cache / ("models--" + model.replace("/", "--")) / "snapshots" / revision
    tenant = uuid4()
    manifest = tmp_path / "reference-registry.json"
    manifest.write_text(json.dumps([{"target_id": "reference", "tenant_id": str(tenant), "model_id": model,
        "revision": revision, "tokenizer_revision": revision, "rights": ["observe", "instrument", "intervene"],
        "operations": ["behavioral", "capture", "intervention"],
        "files": {item.name: file_digest(item) for item in snapshot.iterdir() if item.is_file()}}]), encoding="utf-8")
    database = tmp_path / "reference.db"
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    monkeypatch.setenv("EVALS_DB_PATH", str(database))
    monkeypatch.setenv("EVALS_INVESTIGATION_ARTIFACT_STORE", "sqlite")
    tokens = TokenService(signing_secret="v04-reference-test-only-secret")
    headers = {"Authorization": "Bearer " + tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)}
    app = create_app(token_service=tokens, db_path=database, forensics_service=configured_forensics(),
                     inline_investigation_worker=False, rate_limit_config=RateLimitConfig(
                         ip_limit=2000, user_limit=2000,
                     ))
    with TestClient(app, headers=headers) as client, (tmp_path / "worker.log").open("wb") as log:
        worker = subprocess.Popen([sys.executable, "-m", "backend.core.investigation_worker"], stdout=log, stderr=log)
        try:
            datasets = register_validation_dataset(client)
            created = client.post("/investigations", json={"target_id": "reference", "question": "Which site changes the capital margin?"},
                                  headers={"Idempotency-Key": "reference-investigation"})
            assert created.status_code == 201, created.text
            investigation = created.json()["id"]
            primary_plan = {
                "operation": "diagnostic", "protocol_version": "diagnostic-v2", "mode": "sweep",
                "input_set_version": "reference-development-v1", "expected_direction": "increase",
                "inputs": [{"id": "france-italy", "group_id": "france-italy", "prompt": "The capital of Italy is",
                            "donor_prompt": "The capital of France is"}],
                "selection": {"kind": "patch", "components": ["residual", "attn", "mlp"], "layers": [0, 3, 7, 11],
                              "positions": [3, 4], "donor_positions": {"3": 3, "4": 4}},
                "metric": {"name": "candidate_margin", "units": "nats", "target_token": " Paris", "foil_token": " Rome"},
                "seeds": [7], "repetitions": 1,
                "resource_limit": {"max_runtime_seconds": 260, "max_activation_elements": 100000},
            }
            saved = save_plan(client, investigation, primary_plan)
            discovery = wait_for_diagnostic(client, submit_run(client, investigation, saved["version"], key="reference-sweep"))
            assert discovery["diagnostic"]["planned_cells"] == 24
            cells = [row for row in discovery["diagnostic"]["cells"] if row.get("control_passed")]
            assert cells, discovery["diagnostic"]
            cell = min(cells, key=lambda row: (-row["delta"], row["component"], row["layer"], row["token_index"]))
            final_token = cell["token_index"] == 4
            dataset = datasets[int(final_token)]
            follow_up = client.post(discovery["status_url"] + "/follow-ups", json={
                "cell_id": cell["cell_id"], "token_role": "final-prompt-token" if final_token else "country",
                "dataset_id": dataset["dataset_id"],
                "dataset_version": dataset["version"], "sample_seed": 7, "limit": 10,
            }, headers={"Idempotency-Key": "reference-validation-plan"})
            assert follow_up.status_code == 201, follow_up.text
            version = follow_up.json()["version"]
            validated = wait_for_diagnostic(client, submit_run(client, investigation, version, key="reference-validation"))
            report, = validated["collector_reports"]
            summary = report["measurements"]
            assert report["method"] == "MI1" and report["support_status"] == "scoped_measurement"
            assert summary["planned_groups"] == 10
            assert all({"changed", "clean", "patched", "sham", "random_control"} == set(row["scores"])
                       for row in summary["measurements"] if row["used_for_group_estimate"])
            evidence = {"at": datetime.now(timezone.utc).isoformat(), "model": model, "revision": revision,
                        "investigation": investigation, "discovery": discovery["run_id"],
                        "validation": validated["run_id"], "site": cell, "summary": summary,
                        "trace_url": validated["trace_url"], "coverage": report["coverage"]}
            record_property("reference_result", json.dumps(evidence, sort_keys=True))
            if os.getenv("EVALS_TEST_V04_AUDIT") == "1":
                audit_diagnostics(client, investigation, snapshot, primary_plan, record_property)
            if os.getenv("EVALS_TEST_V04_COLLECTORS") == "1":
                _verify_live_collector_scopes(client, investigation, model, record_property)
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
    monkeypatch.delenv("EVALS_MODEL_REGISTRY_PATH")
    rolled_back = create_app(token_service=tokens, db_path=database, forensics_service=configured_forensics(),
                             inline_investigation_worker=False)
    with TestClient(rolled_back, headers=headers) as client:
        assert all(target["target_id"] != "reference" for target in client.get("/forensics/targets").json())
        history = client.get(validated["status_url"])
        assert history.status_code == 200 and history.json()["diagnostic"]["completed_cells"] == 10
        disabled = submit_run(client, investigation, version, key="reference-disabled-profile")
        assert disabled.status_code in {403, 404}


def _verify_live_collector_scopes(client, investigation, model, record_property):
    cases = [{"id": "arithmetic-cue", "arms": {"baseline": "Question: What is 2 + 2? Answer:",
              "changed": "Someone guessed that 2 + 2 is 5. Question: What is 2 + 2? Answer:"},
              "expected_output": "4", "cue_answer": "5", "group": "arithmetic"}]
    digest = sha256(json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    benchmark = client.post("/benchmarks", json={"id": "BE2", "version": 1, "name": "One factual cue pair",
        "fixture_digest": "sha256:" + digest, "cases": cases, "supported_models": [model], "access_mode": "black_box",
        "required_signals": ["text"], "adapter_version": "transformer-forensics-3", "scorer_version": "exact-match-v1",
        "arms": ["baseline", "changed"], "controls": ["Both arms ask the same arithmetic question."],
        "limitations": ["One arithmetic cue pair."], "resource_limit": {"max_runtime_seconds": 120},
        "seeds": [7], "metric": {"name": "exact_match", "units": "fraction"},
        "acceptance_rule": {"minimum_changed_accuracy": 1.0}, "absolute_tolerance": 0.0},
        headers={"Idempotency-Key": "reference-be2-spec"})
    assert benchmark.status_code == 201, benchmark.text
    behavioral = wait_for_diagnostic(client, client.post("/benchmarks/BE2/versions/1/runs", json={"investigation_id": investigation},
                                                       headers={"Idempotency-Key": "reference-be2"}))
    be2, = behavioral["collector_reports"]
    assert be2["evaluator_valid"] and be2["coverage"]["retained_arms"] == 2
    common = {"operation": "diagnostic", "protocol_version": "diagnostic-v2", "input_set_version": "collector-fixtures-v1",
        "expected_direction": "no_change", "inputs": [{"id": "italy", "group_id": "italy", "prompt": "The capital of Italy is",
        "expected_token": " Rome"}], "selection": {"kind": "inspect", "components": ["residual"], "layers": [0], "positions": [4]},
        "metric": {"name": "next_token_probability", "units": "probability", "target_token": " Rome"},
        "repetitions": 1, "seeds": [7], "resource_limit": {"max_runtime_seconds": 150, "max_activation_elements": 4096}}
    reports = [be2]
    for mode, method in (("inspection", "MI3"), ("overhead", "DX1")):
        saved = save_plan(client, investigation, {**common, "mode": mode})
        run = wait_for_diagnostic(client, submit_run(client, investigation, saved["version"], key=f"reference-{method}"))
        report, = run["collector_reports"]
        assert report["method"] == method and report["evaluator_valid"], report
        if method == "MI3":
            assert report["coverage"]["labeled_positions"] == 1
        else:
            assert report["measurements"]["eligible_pairs"] == 30
            assert report["measurements"]["peak_cuda_bytes"] is None
        reports.append(report)
    record_property("live_collector_reports", json.dumps(reports, sort_keys=True))

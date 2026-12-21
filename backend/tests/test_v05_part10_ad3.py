"""A10 checks the registered AD3 checkpoint collector."""

from contextlib import closing
from copy import deepcopy
from json import dumps
from statistics import mean
from uuid import uuid4

import pytest

from backend.core.auth import Role, TokenService
from backend.core.checkpoint_compatibility import ComparisonPreflightRequest
from backend.core.control_database import connect_control_database
from backend.core.idempotency import compute_request_hash
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part05_compatibility import (
    RESIDUAL, aliases, catalog, database, metric, postgres, prepare_pair, request, role,
)
from backend.tests.test_v05_part08_behavioral import actual_pair


REGISTRY = "/benchmarks"
RIGHTS = ["observe", "instrument", "export_tensors"]


def ad3_spec(plan, preflight):
    frozen = ComparisonPreflightRequest.model_validate(plan).model_dump(mode="json")
    groups = list(dict.fromkeys(example["group_id"] for example in frozen["examples"]))
    return {
        "id": "AD3", "version": 1, "name": "GPT-2 checkpoint drift", "collector": "checkpoint-ad3.v1",
        "scorer_version": "drift-delta-v1", "comparison": plan, "preflight_digest": preflight["preflight_digest"],
        "fixture_digest": compute_request_hash(frozen["examples"]),
        "split_digest": compute_request_hash(["held_out", groups]),
        "absolute_tolerance": 1e-6, "minimum_candidate_accuracy": 1.0,
    }


def comparison(project, reference, candidate):
    payload = request(project, reference, candidate, [
        metric("decoded_text", required=True), metric("next_token_probability", required=True),
        metric("linear_cka", site=RESIDUAL, required=True),
    ])
    payload.update(max_new_tokens=1, examples=[
        {"id": country, "group_id": country, "prompt": prompt, "target": " Paris", "expected_answer": " Paris",
         "roles": [role(prompt, country)]}
        for country in ("France", "Italy", "Spain", "Germany", "Japan")
        for prompt in (f"Le café de {country} is",)
    ])
    return payload


def reviewer_headers(project, role=Role.REVIEWER, actor=None):
    tokens = TokenService(signing_secret="a03-composition-registration-test-key")
    return {"Authorization": f"Bearer {tokens.issue_actor_token(project.tenant_id, actor or uuid4(), role)}"}


def test_a10_registry_freezes_scope_and_dispatches_only_its_own_runs(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True, rights=RIGHTS)
    plan = comparison(project, reference, candidate)
    with open_client() as client:
        preflight = body(client.post("/v1/checkpoint-comparisons/preflight", json=plan), 200)
        spec = ad3_spec(plan, preflight)
        assert body(post(client, REGISTRY, spec), 201)["status"] == "draft"
        url = REGISTRY + "/AD3/versions/1"
        assert body(client.get(url), 200)["preflight_digest"] == preflight["preflight_digest"]
        assert post(client, REGISTRY, {**spec, "absolute_tolerance": 0.1}).status_code == 409
        assert post(client, url + "/runs", {"investigation_id": str(uuid4())}).status_code == 409
        assert post(client, url + "/runs", {"candidate": [0.5], "reference": [0.5]}).status_code == 400
        receipt = body(post(client, url + "/runs", {}, key="a10-collect"), 202)
        assert body(post(client, url + "/runs", {}, key="a10-collect"), 202) == receipt
        run = body(client.get(receipt["status_url"]), 200)
        assert run["benchmark"]["spec_digest"]
        assert run["preflight"]["preflight_digest"] == spec["preflight_digest"]
        assert post(client, url + "/runs", {"reference_run_id": receipt["run_id"]},
                    headers=reviewer_headers(project)).status_code == 409


def test_a10_scope_requires_labels_digests_signals_and_export_rights(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    plan = comparison(project, reference, candidate)
    with open_client() as client:
        preflight = body(client.post("/v1/checkpoint-comparisons/preflight", json=plan), 200)
        spec = ad3_spec(plan, preflight)
        assert "tensor export rights" in body(post(client, REGISTRY, spec), 409)["message"]
        for field in ("fixture_digest", "split_digest"):
            assert post(client, REGISTRY, {**spec, field: compute_request_hash("wrong fixture")}).status_code == 422
        missing = deepcopy(plan)
        missing["metrics"].pop()
        assert post(client, REGISTRY, ad3_spec(missing, preflight)).status_code == 422
        del plan["examples"][0]["expected_answer"]
        assert post(client, REGISTRY, ad3_spec(plan, preflight)).status_code == 422


def execute(client, path, url, payload, *, headers=None):
    from backend.core.behavioral_comparison_worker import CheckpointComparisonWorker
    from backend.core.storage import ControlPlaneStore

    receipt = body(post(client, url, payload, headers=headers), 202)
    with closing(ControlPlaneStore(path)) as store:
        assert CheckpointComparisonWorker(store).run_once()
    run = body(client.get(receipt["status_url"]), 200)
    assert run["status"] == "succeeded", run.get("reason") or run["report"]
    return run


@pytest.mark.parametrize("actual_pair", ["trained-ad3"], indirect=True)
def test_a10_trained_drift_recomputes_retained_arms_and_qualifies_after_independent_rerun(
    actual_pair, tmp_path, record_property,
):
    project, path, open_client, reference, candidate, tokenizer, model, torch = actual_pair
    from transformers import AutoModelForCausalLM

    plan = comparison(project, reference, candidate)
    for example in plan["examples"]:
        example["expected_answer"] = "an answer impossible to generate in one token"
    reviewer = reviewer_headers(project)
    endpoint = REGISTRY + "/AD3/versions/1"
    with open_client() as client:
        preflight = body(client.post("/v1/checkpoint-comparisons/preflight", json=plan), 200)
        spec = ad3_spec(plan, preflight)
        assert body(post(client, REGISTRY, spec), 201)["status"] == "draft"
        first = execute(client, path, endpoint + "/runs", {})
        first_id = first["id"]
        reproduction = execute(client, path, endpoint + "/runs", {"reference_run_id": first_id}, headers=reviewer)
        reproduction_id = reproduction["id"]
        pair = {"reference_run_id": first_id, "reproduction_run_id": reproduction_id}
        url = endpoint + "/runs/" + first_id
        measured = body(client.get(url), 200)
        assert measured["model_outcome"] == "measured_failure"
        report = measured["accuracy"]
        assert report["reference_accuracy"] == report["candidate_accuracy"] == report["reference_repeat_accuracy"] == 0
        assert report["eligible_examples"] == len(plan["examples"])
        assert measured["target_probability"]["reference_repeat"]["wasserstein_1"] == 0
        assert "high_dimensional_cka_bias" in measured["cka_sites"][0]["points"][-1]["warnings"]
        assert body(client.get(endpoint), 200)["status"] == "draft"

        model_b = AutoModelForCausalLM.from_pretrained(tmp_path / "different-comparison", local_files_only=True).eval()
        direct_probs, vectors = [], []
        target_id, = tokenizer.encode(" Paris")
        for checkpoint in (model, model_b):
            scores, hidden = [], []
            with torch.inference_mode():
                for row in plan["examples"]:
                    ids = tokenizer.encode(row["prompt"])
                    role_index = len(tokenizer.encode(row["prompt"].encode()[:row["roles"][0]["end_byte"]].decode())) - 1
                    output = checkpoint(torch.tensor([ids]), use_cache=False, output_hidden_states=True)
                    scores.append(float(output.logits[0, -1].softmax(-1)[target_id]))
                    hidden.append(output.hidden_states[1][0, role_index].double())
            matrix = torch.stack(hidden)
            matrix -= matrix.mean(dim=0)
            vectors.append(matrix @ matrix.T)
            direct_probs.append(scores)
        expected = mean(abs(a - b) for a, b in zip(*map(sorted, direct_probs)))
        expected_cka = float((vectors[0] * vectors[1]).sum() / (vectors[0].norm() * vectors[1].norm()))
        assert expected > 0
        assert measured["target_probability"]["candidate"]["wasserstein_1"] == pytest.approx(expected, abs=1e-7)
        assert measured["cka_sites"][0]["points"][-1]["candidate_cka"] == pytest.approx(expected_cka, abs=1e-7)
        assert expected_cka < 1
        record_property("candidate_probability_wasserstein", measured["target_probability"]["candidate"]["wasserstein_1"])
        record_property("candidate_cka", measured["cka_sites"][0]["points"][-1]["candidate_cka"])

        results_url = measured["observation_locator"]["results_url"]
        rows = body(client.get(results_url), 200)["rows"]
        assert body(client.get(results_url, headers=reviewer), 403)
        assert len(rows) == 15 and first_id != reproduction_id
        self_review = reviewer_headers(project, actor=project.owner_id)
        assert post(client, endpoint + "/runs", {"reference_run_id": first_id}, headers=self_review).status_code == 409
        assert post(client, endpoint + "/promote", pair, headers=reviewer_headers(project)).status_code == 409
        assert post(client, endpoint + "/promote", {**pair, "scores": [0, 0]}, headers=reviewer).status_code == 400

        # Remove one repeat from the worker's retained result while keeping both task scores equal.
        row = next(item for item in rows if item["metric"] == "linear_cka")
        ordinal = row["ordinal"]
        lost_repeat = {**row, "reference_repeat": {"values": None, "unavailable_reason": "missing_repeat"}}
        # A CKA aggregate and vector digests alone cannot replace the repeat's operand.
        no_vector = deepcopy(row)
        del no_vector["reference_repeat"]["values"]["vector_f32le"]
        no_vector["row_digest"] = compute_request_hash({key: value for key, value in no_vector.items() if key != "row_digest"})
        changed_run = deepcopy(first)
        report = changed_run["report"]
        report["rows_digest"] = compute_request_hash([no_vector["row_digest"] if i == ordinal else item["row_digest"]
                                                      for i, item in enumerate(rows)])
        report["report_digest"] = compute_request_hash({key: value for key, value in report.items() if key != "report_digest"})
        with closing(connect_control_database(path)) as db:
            scope = (str(project.tenant_id), first_id, ordinal)
            update = "UPDATE checkpoint_comparison_results SET data_json=? WHERE tenant_id=? AND run_id=? AND ordinal=?"
            for invalid in (lost_repeat, {**row, "example_id": plan["examples"][1]["id"]}):
                with db:
                    db.execute(update, (dumps(invalid), *scope))
                assert post(client, endpoint + "/promote", pair, headers=reviewer).status_code == 409
                assert body(client.get(endpoint), 200)["status"] == "draft"
            run_update = "UPDATE checkpoint_comparisons SET data_json=? WHERE tenant_id=? AND id=?"
            with db:
                db.execute(update, (dumps(no_vector), *scope))
                db.execute(run_update, (dumps(changed_run), *scope[:2]))
            refused = body(post(client, endpoint + "/promote", pair, headers=reviewer), 409)
            assert "retained CKA vector or locator" in refused["message"]
            with db:
                db.execute(update, (dumps(row), *scope))
                db.execute(run_update, (dumps(first), *scope[:2]))

        promoted = body(post(client, endpoint + "/promote", pair, headers=reviewer, key="a10-review"), 200)
        assert body(post(client, endpoint + "/promote", pair, headers=reviewer, key="a10-review"), 200) == promoted
        assert promoted["status"] == "supported"
        assert promoted["promotion"]["reference_result"] == measured
        assert promoted["promotion"]["reproduction_result"]["model_outcome"] == "measured_failure"
        assert promoted["promotion"]["maximum_absolute_error"] <= spec["absolute_tolerance"]
        methods = body(client.get(REGISTRY + "/methods"), 200)
        assert next(item for item in methods if item["id"] == "AD3")["supported_versions"] == [1]

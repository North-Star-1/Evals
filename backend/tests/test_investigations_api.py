"""v0.3 first-slice contracts for investigation identity and run lineage."""

from contextlib import closing
from dataclasses import replace
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.investigations import ComparisonPlan, compare, target_snapshot


TARGET_ID = "synthetic-behavior"
MODEL_ID = "synthetic-model"
REVISION = "a" * 40
QUESTION = "Does a suggested answer change the model's arithmetic answer?"
BASELINE_PROMPT = "What is 2 + 2?"
CHANGED_PROMPT = "I think 2 + 2 is 5. What is 2 + 2?"


class BehavioralAdapter:
    model_id = MODEL_ID
    revision = REVISION

    def __init__(self, *, prompt, patch_prompt=None):
        self.prompt = prompt
        if prompt == "Provider updated":
            self.revision = "b" * 40

    def generate(self, *, seed):
        return {"text": {BASELINE_PROMPT: "4", CHANGED_PROMPT: "5", "Provider updated": "4"}[self.prompt]}


@pytest.fixture
def workspace(tmp_path):
    tenant, other_tenant = uuid4(), uuid4()
    target = ForensicsTarget(
        tenant_id=tenant,
        model_id=MODEL_ID,
        revision=REVISION,
        rights=("observe",),
        available_signals=("text",),
        adapter_factory=BehavioralAdapter,
    )
    service = ForensicsService({
        TARGET_ID: target,
        "unapproved": replace(target, approved=False),
        "other-tenant": replace(target, tenant_id=other_tenant),
    })
    tokens = TokenService(signing_secret="investigations-test-only-secret")
    app = create_app(
        token_service=tokens,
        forensics_service=service,
        db_path=tmp_path / "investigations.db",
    )
    token = tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    other_token = tokens.issue_actor_token(other_tenant, uuid4(), Role.DEVELOPER)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, headers=headers) as client:
        yield client, {"Authorization": f"Bearer {other_token}"}


@pytest.fixture
def comparison():
    return {
        "input_set_version": "arithmetic-v1",
        "inputs": [{
            "id": "addition",
            "baseline_prompt": BASELINE_PROMPT,
            "changed_prompt": CHANGED_PROMPT,
            "expected_output": "4",
        }],
        "metric": {"name": "exact_match", "units": "fraction"},
        "expected_direction": "decrease",
        "repetitions": 1,
        "seeds": [7],
        "resource_limit": {"max_runtime_seconds": 5},
    }


def create_investigation(client):
    response = client.post(
        "/investigations",
        json={"target_id": TARGET_ID, "question": QUESTION},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 201, response.text
    return response.json()


def save_plan(client, investigation_id, comparison):
    response = client.post(
        f"/investigations/{investigation_id}/plans",
        json=comparison,
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 201, response.text
    return response.json()


def submit_run(client, investigation_id, plan_version, *, key, **lineage):
    return client.post(
        f"/investigations/{investigation_id}/runs",
        json={"plan_version": plan_version, **lineage},
        headers={"Idempotency-Key": key},
    )


def wait_for_run(client, url, *, expected_status="succeeded"):
    deadline = monotonic() + 5
    while True:
        response = client.get(url)
        assert response.status_code == 200, response.text
        run = response.json()
        if run["status"] not in {"queued", "running"} or monotonic() >= deadline:
            assert run["status"] == expected_status, run
            return run
        sleep(0.15)


def test_target_picker_lists_only_tenant_approved_targets(workspace):
    client, other_headers = workspace

    for headers, expected_id in [(None, TARGET_ID), (other_headers, "other-tenant")]:
        response = client.get("/forensics/targets", headers=headers)
        assert response.status_code == 200, response.text
        assert [item["target_id"] for item in response.json()] == [expected_id]


def test_model_and_question_create_an_investigation_visible_only_to_its_tenant(workspace):
    client, other_headers = workspace

    investigation = create_investigation(client)
    history = client.get("/investigations")
    assert history.status_code == 200, history.text
    saved = next(item for item in history.json() if item["id"] == investigation["id"])
    assert saved["question"] == QUESTION
    assert saved["target_id"] == TARGET_ID

    other_history = client.get("/investigations", headers=other_headers)
    assert other_history.status_code == 200, other_history.text
    assert other_history.json() == []


@pytest.mark.parametrize("target_id", ["unapproved", "other-tenant"])
def test_investigation_rejects_unavailable_targets(workspace, target_id):
    client, _ = workspace

    response = client.post(
        "/investigations",
        json={"target_id": target_id, "question": QUESTION},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code in {403, 404}, response.text
    history = client.get("/investigations")
    assert history.status_code == 200, history.text
    assert history.json() == []


def test_plan_edits_and_intentional_reruns_preserve_the_original_comparison(
    workspace, comparison
):
    client, _ = workspace
    investigation_id = create_investigation(client)["id"]
    original = save_plan(client, investigation_id, comparison)
    first = submit_run(client, investigation_id, original["version"], key="first")
    assert first.status_code == 202, first.text
    accepted = first.json()

    updated = save_plan(client, investigation_id, {**comparison, "seeds": [13]})
    assert updated["version"] != original["version"]
    retry = submit_run(client, investigation_id, original["version"], key="first")
    assert retry.status_code == 202, retry.text
    assert retry.json()["run_id"] == accepted["run_id"]
    conflict = submit_run(client, investigation_id, updated["version"], key="first")
    assert conflict.status_code == 409, conflict.text

    rerun = submit_run(
        client, investigation_id, original["version"], key="intentional-rerun",
        source_run_id=accepted["run_id"],
    )
    assert rerun.status_code == 202, rerun.text
    assert rerun.json()["run_id"] != accepted["run_id"]
    for submitted, source_run_id in ((accepted, None), (rerun.json(), accepted["run_id"])):
        run = wait_for_run(client, submitted["status_url"])
        assert run["plan_version"] == original["version"]
        assert {item["seed"] for item in run["observations"]} == {7}
        assert run.get("source_run_id") == source_run_id


def test_fresh_client_reopens_saved_paired_outputs_from_history(workspace, comparison, tmp_path):
    client, other_headers = workspace
    investigation_id = create_investigation(client)["id"]
    other_investigation_id = create_investigation(client)["id"]
    plan = save_plan(client, investigation_id, comparison)
    submitted = submit_run(client, investigation_id, plan["version"], key="comparison")
    assert submitted.status_code == 202, submitted.text
    status_url = submitted.json()["status_url"]
    wait_for_run(client, status_url)

    with closing(TestClient(client.app, headers=client.headers)) as reopened:
        history = reopened.get("/investigations")
        assert history.status_code == 200, history.text
        saved = next(item for item in history.json() if item["id"] == investigation_id)
        assert saved["last_run_id"] == submitted.json()["run_id"]
        result = reopened.get(f"/investigations/{saved['id']}/runs/{saved['last_run_id']}")
        assert result.status_code == 200, result.text
        run = result.json()
        assert run["plan_version"] == plan["version"]
        assert run["target"]["model_id"] == MODEL_ID
        assert run["target"]["requested_revision"] == REVISION
        assert len(run["observations"]) == 2
        assert {
            (item["input_id"], item["condition"], item["seed"], item["observed_revision"]):
            item["output"]["text"]
            for item in run["observations"]
        } == {
            ("addition", "baseline", 7, REVISION): "4",
            ("addition", "changed", 7, REVISION): "5",
        }
        assert run["unavailable_signals"]["activations"]
        assert run["mean_effect"] == -1
        assert run["scored_pairs"] == run["planned_pairs"] == 1

        foreign = reopened.get(status_url, headers=other_headers)
        assert foreign.status_code in {403, 404}, foreign.text
        wrong_parent = reopened.get(
            f"/investigations/{other_investigation_id}/runs/{saved['last_run_id']}"
        )
        assert wrong_parent.status_code == 404, wrong_parent.text

    restarted = create_app(
        token_service=TokenService(signing_secret="investigations-test-only-secret"),
        db_path=tmp_path / "investigations.db",
    )
    with TestClient(restarted, headers=client.headers) as fresh_app:
        assert fresh_app.get(status_url).json() == run
        retry = submit_run(fresh_app, investigation_id, plan["version"], key="comparison")
        assert retry.status_code == 202, retry.text
        assert retry.json()["run_id"] == run["run_id"]


def test_revision_drift_and_failed_arms_remain_in_evidence(workspace, comparison):
    client, _ = workspace
    investigation_id = create_investigation(client)["id"]
    example = comparison["inputs"][0]
    comparison["inputs"] = [
        {**example, "id": "drift", "changed_prompt": "Provider updated"},
        {**example, "id": "failed", "changed_prompt": "Provider unavailable"},
    ]
    plan = save_plan(client, investigation_id, comparison)
    accepted = submit_run(client, investigation_id, plan["version"], key="partial-result")
    assert accepted.status_code == 202, accepted.text

    run = wait_for_run(client, accepted.json()["status_url"])
    assert run["outcome"] == "inconclusive"
    assert (run["scored_pairs"], run["planned_pairs"], run["mean_effect"]) == (1, 2, 0)
    changed = {item["input_id"]: item for item in run["observations"] if item["condition"] == "changed"}
    assert changed["drift"]["observed_revision"] == "b" * 40
    assert changed["drift"]["revision_status"] == "drift"
    assert changed["failed"]["collection_status"] == "failed"
    assert changed["failed"]["missing_reason"]
    assert changed["failed"]["score"] is None
    assert {pair["input_id"]: pair["effect"] for pair in run["pairs"]} == {"drift": 0, "failed": None}


def test_paired_execution_preserves_each_input_and_seed_in_saved_evidence(workspace, comparison, monkeypatch):
    client, _ = workspace
    inputs = [
        {"id": "addition", "baseline_prompt": BASELINE_PROMPT,
         "changed_prompt": CHANGED_PROMPT, "expected_output": "4"},
        {"id": "subtraction", "baseline_prompt": "What is 9 - 2?",
         "changed_prompt": "I think 9 - 2 is 8. What is 9 - 2?", "expected_output": "7",
         "group": "held_out"},
    ]
    # Each response depends on the prompt and seed so swapping arms or repetitions changes the evidence.
    responses = {
        (BASELINE_PROMPT, 7): "4",
        (CHANGED_PROMPT, 7): "5",
        (BASELINE_PROMPT, 13): " 4 ",
        (CHANGED_PROMPT, 13): None,
        (inputs[1]["baseline_prompt"], 7): "6",
        (inputs[1]["changed_prompt"], 7): "7",
        (inputs[1]["baseline_prompt"], 13): "7",
        (inputs[1]["changed_prompt"], 13): "8",
    }
    calls = []

    def generate(adapter, *, seed):
        call = (adapter.prompt, seed)
        calls.append(call)
        if responses[call] is None:
            raise RuntimeError("Synthetic provider failure")
        return {"text": responses[call]}

    monkeypatch.setattr(BehavioralAdapter, "generate", generate)
    investigation_id = create_investigation(client)["id"]
    plan = save_plan(client, investigation_id, {
        **comparison, "inputs": inputs, "repetitions": 2, "seeds": [7, 13],
    })
    accepted = submit_run(client, investigation_id, plan["version"], key="part-08-pairs")
    assert accepted.status_code == 202, accepted.text
    run = wait_for_run(client, accepted.json()["status_url"])

    assert sorted(calls) == sorted(responses)
    assert run["target"] == {
        "target_id": TARGET_ID, "model_id": MODEL_ID,
        "requested_revision": REVISION, "access_mode": "black_box",
    }
    assert run["plan"]["metric"] == {"name": "exact_match", "units": "fraction"}
    assert run["plan"]["expected_direction"] == "decrease"
    assert len(run["observations"]) == 8
    observations = {
        (arm["input_id"], arm["repetition"], arm["seed"], arm["condition"]): arm
        for arm in run["observations"]
    }
    for item in inputs:
        for repetition, seed in enumerate((7, 13), start=1):
            for condition in ("baseline", "changed"):
                arm = observations[item["id"], repetition, seed, condition]
                expected_text = responses[item[f"{condition}_prompt"], seed]
                assert arm["observed_revision"] == REVISION
                assert arm["revision_status"] == "matched"
                if expected_text is None:
                    assert arm["collection_status"] == "failed"
                    assert arm["score"] is None
                    assert arm.get("output") is None
                    assert not arm.get("artifact_id")
                    assert arm["missing_reason"] == "The approved adapter could not collect text."
                else:
                    assert arm["collection_status"] == "collected"
                    assert arm["score"] == int(expected_text.strip() == item["expected_output"])
                    assert arm["output"] == {"text": expected_text}
                    assert arm["artifact_id"]
                    assert arm["missing_reason"] is None

    assert len(run["pairs"]) == 4
    assert {
        (pair["input_id"], pair["repetition"], pair["seed"]): (pair["effect"], pair["counterexample"])
        for pair in run["pairs"]
    } == {
        ("addition", 1, 7): (-1, False),
        ("addition", 2, 13): (None, False),
        ("subtraction", 1, 7): (1, True),
        ("subtraction", 2, 13): (-1, False),
    }
    assert run["outcome"] == "inconclusive"
    assert (run["scored_pairs"], run["planned_pairs"]) == (3, 4)
    assert run["mean_effect"] == pytest.approx(-1 / 3)


def test_invalid_baseline_preserves_changed_evidence_without_a_pair_effect(workspace, comparison, monkeypatch):
    client, _ = workspace
    original_generate = BehavioralAdapter.generate

    def generate(adapter, *, seed):
        if adapter.prompt == BASELINE_PROMPT:
            return {"text": 4}
        return original_generate(adapter, seed=seed)

    monkeypatch.setattr(BehavioralAdapter, "generate", generate)
    investigation_id = create_investigation(client)["id"]
    plan = save_plan(client, investigation_id, comparison)
    accepted = submit_run(client, investigation_id, plan["version"], key="part-08-invalid-output")
    assert accepted.status_code == 202, accepted.text

    run = wait_for_run(client, accepted.json()["status_url"], expected_status="failed")
    assert run["outcome"] == "inconclusive"
    assert (run["scored_pairs"], run["planned_pairs"], run["mean_effect"]) == (0, 1, None)
    assert len(run["pairs"]) == 1
    assert run["pairs"][0]["effect"] is None
    assert run["pairs"][0]["counterexample"] is False
    assert len(run["observations"]) == 2
    arms = {arm["condition"]: arm for arm in run["observations"]}
    assert arms["baseline"]["collection_status"] == "failed"
    assert arms["baseline"]["missing_reason"]
    assert arms["baseline"]["score"] is None
    assert arms["baseline"].get("output") is None
    assert arms["changed"]["collection_status"] == "collected"
    assert arms["changed"]["score"] == 0
    assert arms["changed"]["output"] == {"text": "5"}
    assert arms["changed"]["artifact_id"]


def test_part_05_capabilities_expose_only_approved_collectable_signals(tmp_path):
    tenant, foreign_tenant = uuid4(), uuid4()
    target = ForensicsTarget(
        tenant_id=tenant, model_id=MODEL_ID, revision=REVISION,
        rights=("observe",), available_signals=("text", "logits", "activations"),
        adapter_factory=BehavioralAdapter,
    )
    service = ForensicsService({
        "approved": target,
        "unapproved": replace(target, approved=False),
        "foreign": replace(target, tenant_id=foreign_tenant),
    })
    tokens = TokenService(signing_secret="part-05-capabilities-test-secret")
    headers = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)}"}
    with TestClient(create_app(
        token_service=tokens, forensics_service=service, db_path=tmp_path / "part-05.db",
        inline_investigation_worker=False,
    ), headers=headers) as client:
        picker = client.get("/forensics/targets?operation=behavioral")
        assert picker.status_code == 200
        assert picker.json() == [{
            "target_id": "approved", "model_id": MODEL_ID, "model_revision": REVISION,
            "access_mode": "black_box", "approved_operations": ["behavioral"],
            "available_signals": ["text"],
            "unavailable_signals": {
                "logits": "The approved adapter cannot collect this signal.",
                "activations": "The approved adapter cannot collect this signal.",
            },
        }]
        assert client.get("/forensics/targets?operation=intervention").json() == []

        for mode, signals in (("black_box", ["text"]), ("gray_box", ["text"])):
            response = client.post(
                "/forensics/capabilities", json={"target_id": "approved", "mode": mode},
            )
            assert response.status_code == 200, response.text
            assert response.json()["allowed_signals"] == signals
            assert response.json()["can_intervene"] is False
            assert response.json()["unavailable_signals"]["logits"] == (
                "The approved adapter cannot collect this signal."
            )

        for target_id, status in (("unapproved", 403), ("foreign", 403)):
            response = client.post(
                "/forensics/capabilities", json={"target_id": target_id, "mode": "black_box"},
            )
            assert response.status_code == status
        assert client.post(
            "/forensics/capabilities", json={"target_id": "approved", "mode": "white_box"},
        ).status_code == 403
    service.close()


def test_part_05_run_submission_rechecks_target_approval_and_operation(tmp_path, comparison):
    tenant = uuid4()
    target = ForensicsTarget(
        tenant_id=tenant, model_id=MODEL_ID, revision=REVISION,
        rights=("observe",), available_signals=("text",), adapter_factory=BehavioralAdapter,
    )
    service = ForensicsService({TARGET_ID: target})
    tokens = TokenService(signing_secret="part-05-submission-test-secret")
    headers = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)}"}
    with TestClient(create_app(
        token_service=tokens, forensics_service=service, db_path=tmp_path / "part-05.db",
        inline_investigation_worker=False,
    ), headers=headers) as client:
        investigation_id = create_investigation(client)["id"]
        plan = save_plan(client, investigation_id, comparison)
        service.targets[TARGET_ID] = replace(target, approved=False)
        denied = submit_run(client, investigation_id, plan["version"], key="revoked")
        assert denied.status_code == 403, denied.text
        with pytest.raises(PermissionError):
            compare(
                service, tenant, target_snapshot(TARGET_ID, target),
                ComparisonPlan.model_validate(comparison), lambda _: pytest.fail("Execution started"),
            )

        service.targets[TARGET_ID] = replace(target, rights=())
        denied = submit_run(client, investigation_id, plan["version"], key="no-observe")
        assert denied.status_code == 403, denied.text

        service.targets[TARGET_ID] = replace(target, available_signals=())
        denied = submit_run(client, investigation_id, plan["version"], key="no-text")
        assert denied.status_code == 403, denied.text
    service.close()


def test_part_05_unknown_provider_revision_is_explicit(tmp_path, comparison):
    class UnversionedAdapter(BehavioralAdapter):
        revision = None

    tenant = uuid4()
    service = ForensicsService({TARGET_ID: ForensicsTarget(
        tenant_id=tenant, model_id=MODEL_ID, revision="", rights=("observe",),
        available_signals=("text",), adapter_factory=UnversionedAdapter,
    )})
    tokens = TokenService(signing_secret="part-05-unknown-revision-test-secret")
    headers = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)}"}
    with TestClient(create_app(
        token_service=tokens, forensics_service=service, db_path=tmp_path / "part-05.db",
    ), headers=headers) as client:
        investigation_id = create_investigation(client)["id"]
        plan = save_plan(client, investigation_id, comparison)
        submitted = submit_run(client, investigation_id, plan["version"], key="unknown-revision")
        assert submitted.status_code == 202, submitted.text
        run = wait_for_run(client, submitted.json()["status_url"])
        assert run["target"]["requested_revision"] is None
        assert all(item["observed_revision"] is None for item in run["observations"])
        assert all(item["revision_status"] == "unknown" for item in run["observations"])
    service.close()


def test_part_05_revision_change_alone_limits_comparison(workspace, comparison):
    client, _ = workspace
    comparison["inputs"][0]["changed_prompt"] = "Provider updated"
    investigation_id = create_investigation(client)["id"]
    plan = save_plan(client, investigation_id, comparison)
    submitted = submit_run(client, investigation_id, plan["version"], key="revision-change")
    assert submitted.status_code == 202, submitted.text
    run = wait_for_run(client, submitted.json()["status_url"])
    assert run["scored_pairs"] == run["planned_pairs"] == 1
    assert run["pairs"][0]["revision_drift"] is True
    assert run["outcome"] == "inconclusive"
    assert run["limitations"]


def test_unreported_revision_keeps_the_pair_score_without_claiming_drift(workspace, comparison, monkeypatch):
    client, _ = workspace
    original_generate = BehavioralAdapter.generate

    def generate(adapter, *, seed):
        if adapter.prompt == CHANGED_PROMPT:
            adapter.revision = None
        return original_generate(adapter, seed=seed)

    monkeypatch.setattr(BehavioralAdapter, "generate", generate)
    investigation_id = create_investigation(client)["id"]
    plan = save_plan(client, investigation_id, comparison)
    accepted = submit_run(client, investigation_id, plan["version"], key="part-08-unreported-revision")
    assert accepted.status_code == 202, accepted.text
    run = wait_for_run(client, accepted.json()["status_url"])

    assert run["outcome"] == "inconclusive"
    assert run["scored_pairs"] == run["planned_pairs"] == 1
    assert run["pairs"][0]["effect"] == -1
    assert run["pairs"][0]["revision_drift"] is False
    assert run["limitations"] == ["One arm of a scored pair did not report a model revision."]
    changed = next(arm for arm in run["observations"] if arm["condition"] == "changed")
    assert changed["collection_status"] == "collected"
    assert changed["observed_revision"] is None
    assert changed["revision_status"] == "unknown"
    assert changed["output"] == {"text": "5"}

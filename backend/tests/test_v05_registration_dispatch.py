"""Registration outbox delivery to eligible family subscriptions."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.capability_probes import OperationProbe, ProbeMeasurements
from backend.core.model_registry import file_digest
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import NOW, fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_subscription_provisioning import SUBSCRIPTIONS, contract_in_state, subscription_request


MODEL_VERSIONS = "/v1/model-versions"


@pytest.fixture
def checkpoint(compiler_source, monkeypatch, tmp_path):
    case = compiler_source
    cache = tmp_path / "hub"
    revision = "a" * 40
    snapshot = cache / "models--example--dispatch-fixture" / "snapshots" / revision
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_text(json.dumps({
        "model_type": "qwen2", "hidden_size": 8, "num_hidden_layers": 2, "num_attention_heads": 2,
        "max_position_embeddings": 32, "vocab_size": 64,
    }), encoding="utf-8")
    (snapshot / "tokenizer.json").write_text("{}", encoding="utf-8")
    # Dispatch pins these fixture bytes. No inference loads them.
    weights = snapshot / "model.safetensors"
    weights.write_bytes(b"registration dispatch fixture")
    entry = {
        "target_id": "dispatch-fixture", "tenant_id": str(case.tenant), "family_id": fixture_id(21),
        "model_id": "example/dispatch-fixture", "revision": revision, "tokenizer_revision": revision,
        "operations": ["intervention"], "rights": ["observe", "instrument", "intervene"],
        "files": {path.name: file_digest(path) for path in snapshot.iterdir()},
    }
    manifest = tmp_path / "registry.json"
    manifest.write_text(json.dumps([entry]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    # These placeholder weight bytes exercise dispatch and claims. Real probe behavior has its own A04 tests.
    def measured_probe(_entry, _cache, _runtime, _profile, operations):
        return {operation: OperationProbe(status="eligible", measurements=ProbeMeasurements(
            forward_passes={"behavioral": 2, "capture": 3, "intervention": 12}[operation],
            vocabulary_size=64, prompt_tokens=5, layers=2, hidden_size=8, forward_hooks_restored=True,
            parity_error=0.0, sham_error=0.0,
        )) for operation in operations}

    monkeypatch.setattr("backend.core.capability_probes.execute_probe", measured_probe)
    return entry, manifest, weights


def registration_request(case, entry):
    return {"project_id": str(case.finding.project_id), "target_id": entry["target_id"]}


def persisted_records(database):
    with closing(sqlite3.connect(database)) as connection:
        return {
            table: [json.loads(row[0]) for row in connection.execute(f"SELECT data_json FROM {table} ORDER BY rowid")]
            for table in ("model_versions", "verification_outbox", "verification_runs")
        }


def test_a11_contract_pins_the_measured_reference_version_and_family(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    model = body(post(case.client, MODEL_VERSIONS, registration_request(case, entry)), 202)["model_version"]
    selection = {**case.request, "reference_version_id": model["id"]}
    case.install_package(reviewed=True)
    assert body(post(case.client, case.url, selection), 409)["error"] == "reference_checkpoint_mismatch"

    def bind_reference(records):
        records["source_eligibility.json"].update(checkpoint_digest=model["artifact_digest"], num_layers=2)
        records["model_identity.json"].update(
            checkpoint_digest=model["artifact_digest"], model_id=model["model_id"], requested_revision=model["revision"],
        )
        for name in ("run.json", "rerun.json"):
            records[name]["checkpoint_digest"] = model["artifact_digest"]

    case.install_package(reviewed=True, edit_records=bind_reference)
    draft = body(post(case.client, case.url, selection), 201)
    execution = draft["execution"]
    assert execution["candidate_family_id"] == model["family_id"]
    assert execution["reference"]["model_version_id"] == model["id"]
    assert execution["reference"]["artifact_digest"] == model["artifact_digest"]
    assert execution["reference"]["capability_proof_id"]
    assert execution["profile"]["device"] == "cpu" and execution["profile"]["dtype"] == "float32"
    target = f"/v1/mechanistic-contracts/{draft['id']}/versions/{draft['version']}"
    expected = {"expected_digest": draft["contract_digest"]}
    body(post(case.client, target + "/review", expected), 200)
    body(post(case.client, target + "/approve", expected, headers=case.reviewer_auth), 200)
    active = body(post(case.client, target + "/activate", expected, headers=case.reviewer_auth), 200)
    wrong_family = {**subscription_request(active), "family_id": fixture_id(22)}
    assert body(post(case.client, SUBSCRIPTIONS, wrong_family), 409)["error"] == "candidate_family_mismatch"
    body(post(case.client, SUBSCRIPTIONS, subscription_request(active)), 201)
    alias = {**entry, "target_id": "new-alias"}
    manifest.write_text(json.dumps([entry, alias]), encoding="utf-8")
    registered = body(post(case.client, MODEL_VERSIONS, registration_request(case, alias)), 202)
    event = body(case.client.get(registered["status_url"]), 200)
    run_id, = event["runs"]
    frozen = body(case.client.get(f"/v1/verifications/{run_id}/plan"), 200)["plan"]
    assert frozen["reference"] == execution["reference"]


def test_registration_dispatches_only_matching_project_family_and_trigger(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    active = contract_in_state(case, "active")
    selection = subscription_request(active)
    subscription = body(post(case.client, SUBSCRIPTIONS, selection), 201)
    body(post(case.client, SUBSCRIPTIONS, {**selection, "family_id": fixture_id(22)}), 201)
    case.request["contract_slug"] = "schedule-only"
    scheduled = contract_in_state(case, "active")
    body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(scheduled), "trigger_types": ["schedule"], "schedule_utc": "03:30",
    }), 201)

    response = post(case.client, MODEL_VERSIONS, registration_request(case, entry), key="register-fixture")
    receipt = body(response, 202)
    model = receipt["model_version"]
    assert response.headers["Location"] == receipt["status_url"]
    assert model["family_id"] == selection["family_id"] and model["revision"] == entry["revision"]
    assert model["tokenizer_revision"] == entry["tokenizer_revision"]
    event = body(case.client.get(receipt["status_url"]), 200)
    assert event["status"] == "completed" and event["skipped"] == [] and event["checkpoint_error"] is None
    run_id, = event["runs"]
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["event_id"] == receipt["event_id"] and run["model_version_id"] == model["id"]
    assert run["subscription_id"] == subscription["id"] and run["contract_digest"] == active["contract_digest"]
    assert run["contract_version"] == active["version"] and run["candidate_artifact_digest"] == model["artifact_digest"]
    assert run["status"] == "queued" and run["trigger"] == "registration"
    assert run["runtime_fingerprint"].startswith("sha256:")

    for key in ("register-fixture", "register-with-another-key"):
        assert body(post(case.client, MODEL_VERSIONS, registration_request(case, entry), key=key), 202) == receipt
    assert body(case.client.post(receipt["status_url"] + "/dispatch"), 200) == event
    assert case.client.get(receipt["status_url"], headers=case.foreign).status_code == 404
    assert case.client.post(receipt["status_url"] + "/dispatch", headers=case.foreign).status_code == 404
    assert case.client.get(f"/v1/verifications/{run_id}", headers=case.foreign).status_code == 404
    assert persisted_records(case.database) == {
        "model_versions": [model], "verification_outbox": [event], "verification_runs": [run],
    }

    other_project = uuid4()
    with closing(ControlPlaneStore(case.database)) as store:
        existing = store.get_project(case.finding.project_id)
        store.save_project(existing.model_copy(update={"id": other_project}))
    other_receipt = body(post(case.client, MODEL_VERSIONS, {
        **registration_request(case, entry), "project_id": str(other_project),
    }), 202)
    assert body(case.client.get(other_receipt["status_url"]), 200)["runs"] == []
    wrong_family = {**entry, "target_id": "unsubscribed-family", "family_id": fixture_id(23)}
    manifest.write_text(json.dumps([entry, wrong_family]), encoding="utf-8")
    other_family = body(post(case.client, MODEL_VERSIONS, registration_request(case, wrong_family)), 202)
    assert body(case.client.get(other_family["status_url"]), 200)["runs"] == []
    assert persisted_records(case.database)["verification_runs"] == [run]


@pytest.mark.parametrize("compiler_source", [False], indirect=True)
@pytest.mark.parametrize(("change", "reason"), [
    ("expire", "review_expired"),
    ("remove", "missing_source_evidence"),
    ("retire", "mechanistic_contract_inactive"),
])
def test_delayed_dispatch_rechecks_current_contract_and_source(compiler_source, checkpoint, change, reason):
    case = compiler_source
    entry, _, _ = checkpoint
    active = contract_in_state(case, "active")
    subscription = body(post(case.client, SUBSCRIPTIONS, subscription_request(active)), 201)
    receipt = body(post(case.client, MODEL_VERSIONS, registration_request(case, entry)), 202)
    url = receipt["status_url"]
    assert body(case.client.get(url), 200)["status"] == "pending"
    assert persisted_records(case.database)["verification_runs"] == []

    if change == "expire":
        case.clock.current = NOW
    elif change == "remove":
        case.archive_path.unlink()
    else:
        contract_url = f"/v1/mechanistic-contracts/{active['id']}/versions/{active['version']}"
        retired = body(post(case.client, contract_url + "/retire", {
            "expected_digest": active["contract_digest"],
        }, headers=case.reviewer_auth), 200)
        assert retired["status"] == "retired"

    event = body(case.client.post(url + "/dispatch"), 200)
    assert event["status"] == "completed" and event["runs"] == [] and event["checkpoint_error"] is None
    assert event["skipped"] == [{"subscription_id": subscription["id"], "reason": reason}]
    if change == "remove":
        case.install_package(reviewed=True)
    assert body(case.client.post(url + "/dispatch"), 200) == event
    assert persisted_records(case.database)["verification_runs"] == []


@pytest.mark.parametrize("compiler_source", [False], indirect=True)
def test_concurrent_duplicate_delivery_freezes_fanout(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    active = contract_in_state(case, "active")
    original = body(post(case.client, SUBSCRIPTIONS, subscription_request(active)), 201)
    receipt = body(post(case.client, MODEL_VERSIONS, registration_request(case, entry)), 202)
    case.request["contract_slug"] = "late-subscription"
    late_contract = contract_in_state(case, "active")
    body(post(case.client, SUBSCRIPTIONS, subscription_request(late_contract)), 201)

    def deliver(_):
        return body(case.client.post(receipt["status_url"] + "/dispatch"), 200)

    with ThreadPoolExecutor(max_workers=4) as pool:
        first, *duplicates = pool.map(deliver, range(4))
    assert all(duplicate == first for duplicate in duplicates)
    record, = persisted_records(case.database)["verification_runs"]
    assert first["runs"] == [record["id"]] and record["subscription_id"] == original["id"]


@pytest.mark.parametrize("compiler_source", [False], indirect=True)
@pytest.mark.parametrize(("change", "reason"), [
    ("tamper", "checkpoint_integrity_unavailable"),
    ("reassign", "checkpoint_registration_changed"),
])
def test_stale_checkpoint_creates_no_run(compiler_source, checkpoint, change, reason):
    case = compiler_source
    entry, manifest, weights = checkpoint
    active = contract_in_state(case, "active")
    body(post(case.client, SUBSCRIPTIONS, subscription_request(active)), 201)
    receipt = body(post(case.client, MODEL_VERSIONS, registration_request(case, entry)), 202)
    if change == "tamper":
        weights.write_bytes(b"changed")
    else:
        manifest.write_text(json.dumps([{**entry, "family_id": fixture_id(22)}]), encoding="utf-8")
    event = body(case.client.post(receipt["status_url"] + "/dispatch"), 200)
    assert event["checkpoint_error"] == reason and event["runs"] == []
    assert persisted_records(case.database)["verification_runs"] == []


def test_family_assignment_is_operator_owned(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    manifest.write_text(json.dumps([{**entry, "family_id": None}]), encoding="utf-8")
    request = registration_request(case, entry)
    denied = body(post(case.client, MODEL_VERSIONS, request), 409)
    assert denied["error"] == "model_family_unassigned"
    override = post(case.client, MODEL_VERSIONS, {**request, "family_id": fixture_id(21)})
    assert body(override, 400)["error"] == "validation_error"
    manifest.write_text(json.dumps([{**entry, "tenant_id": str(uuid4())}]), encoding="utf-8")
    assert body(post(case.client, MODEL_VERSIONS, request), 404)["error"] == "approved_checkpoint_not_found"
    assert all(not records for records in persisted_records(case.database).values())


@pytest.mark.parametrize("compiler_source", [False], indirect=True)
def test_restart_drains_committed_event(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    active = contract_in_state(case, "active")
    subscription = body(post(case.client, SUBSCRIPTIONS, subscription_request(active)), 201)
    settings = {"token_service": case.tokens, "db_path": case.database, "inline_investigation_worker": False}
    headers = {"Authorization": case.client.headers["Authorization"]}

    with TestClient(create_app(**settings, automatic_registration_dispatch=False), headers=headers) as writer:
        receipt = body(post(writer, MODEL_VERSIONS, registration_request(case, entry)), 202)
        assert body(writer.get(receipt["status_url"]), 200)["status"] == "pending"
    assert persisted_records(case.database)["verification_runs"] == []

    with TestClient(create_app(**settings), headers=headers) as recovered:
        deadline = monotonic() + 5
        event = body(recovered.get(receipt["status_url"]), 200)
        while event["status"] == "pending" and monotonic() < deadline:
            sleep(0.02)
            event = body(recovered.get(receipt["status_url"]), 200)
        assert event["status"] == "completed"
        assert body(recovered.post(receipt["status_url"] + "/dispatch"), 200) == event
    run, = persisted_records(case.database)["verification_runs"]
    assert event["runs"] == [run["id"]] and run["subscription_id"] == subscription["id"]


def test_registration_honors_subscription_daily_run_quota(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    active = contract_in_state(case, "active")
    subscription = body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(active), "max_runs_per_day": 1,
    }), 201)
    next_entry = {**entry, "target_id": "second-approved-target"}
    manifest.write_text(json.dumps([entry, next_entry]), encoding="utf-8")
    first = body(post(case.client, MODEL_VERSIONS, registration_request(case, entry)), 202)
    second = body(post(case.client, MODEL_VERSIONS, registration_request(case, next_entry)), 202)
    first_event = body(case.client.get(first["status_url"]), 200)
    second_event = body(case.client.get(second["status_url"]), 200)
    assert second_event["runs"] == []
    assert second_event["skipped"] == [{"subscription_id": subscription["id"], "reason": "daily_run_limit"}]
    run, = persisted_records(case.database)["verification_runs"]
    assert first_event["runs"] == [run["id"]]

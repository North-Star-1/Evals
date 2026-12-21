"""A14 restart, schedule races and CI identity across durable stores."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import json
from threading import Barrier
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.idempotency import compute_request_hash
from backend.core.registration_dispatch import VerificationRun
from backend.core.storage import ControlPlaneStore
from backend.core.verification_triggers import CiTrigger
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import NOW, fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_paired_verification_worker import worker_for
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_subscription_provisioning import SUBSCRIPTIONS, contract_in_state, subscription_request
from backend.tests.test_v05_verification_holdout import queue


ENGINES = [pytest.param(False, id="sqlite"), pytest.param((False, "postgres"), id="postgres")]


def open_api(case, *, automatic=False):
    return TestClient(create_app(
        db_path=case.database, token_service=case.tokens, artifact_store=case.artifacts,
        inline_investigation_worker=False, automatic_registration_dispatch=automatic,
    ), headers=case.client.headers)


def change(case, url, status, revision, *, key=None):
    return case.client.patch(url, json={"status": status, "expected_revision": revision},
                             headers={"Idempotency-Key": key or f"{status}-{revision}"})


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a14_paused_generation_cannot_deliver_a_pre_restart_registration(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    active = contract_in_state(case, "active")
    subscription = body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(active), "reuse_fixture_for_surveillance": True,
    }), 201)
    url = f"{SUBSCRIPTIONS}/{subscription['id']}"
    retired_delivery = queue(case, entry)
    paused = body(change(case, url, "paused", 1), 200)
    assert paused["status"] == "paused" and paused["revision"] == 2
    assert body(change(case, url, "paused", 1), 200) == paused
    assert body(change(case, url, "active", 1), 409)["error"] == "subscription_revision_conflict"
    body(change(case, url, "active", 2), 200)
    same_family = [{**entry, "target_id": f"candidate-{suffix}"} for suffix in ("one", "two")]
    unrelated = {**entry, "target_id": "unrelated", "family_id": fixture_id(55)}
    manifest.write_text(json.dumps([entry, unrelated, *same_family]), encoding="utf-8")
    queued = [queue(case, candidate) for candidate in [*same_family, unrelated]]

    with open_api(case) as reopened:
        old = body(reopened.post(retired_delivery["status_url"] + "/dispatch"), 200)
        assert old["runs"] == [] and old["skipped"][0]["reason"] == "subscription_revision_changed"
        for position, event in enumerate(queued):
            first = body(reopened.post(event["status_url"] + "/dispatch"), 200)
            assert len(first["runs"]) == (0 if position == 2 else 1)
            assert body(reopened.post(event["status_url"] + "/dispatch"), 200) == first
        history = body(reopened.get(url + "/history"), 200)
        assert [row["status"] for row in history] == ["active", "paused", "active"]


@pytest.mark.parametrize("compiler_source", [(False, None, 4), (False, "postgres", 4)], indirect=True)
def test_a14_two_schedulers_share_a_slot_and_record_skipped_days(compiler_source, checkpoint):
    case = compiler_source
    case.clock.current = NOW - timedelta(days=4)
    entry, manifest, _ = checkpoint
    active = contract_in_state(case, "active")
    subscription = body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(active), "trigger_types": ["schedule"], "schedule_utc": "08:00",
    }), 201)
    url = f"{SUBSCRIPTIONS}/{subscription['id']}"
    second = {**entry, "target_id": "second"}
    manifest.write_text(json.dumps([entry, second]), encoding="utf-8")
    for candidate in (entry, second):
        receipt = queue(case, candidate)
        assert body(case.client.post(receipt["status_url"] + "/dispatch"), 200)["runs"] == []

    case.clock.current = NOW - timedelta(days=1, minutes=1)
    race = Barrier(2, timeout=10)

    def tick(client):
        race.wait()
        return body(client.post(url + "/schedule/dispatch"), 200)

    with open_api(case) as reopened, ThreadPoolExecutor(2) as pool:
        left, right = [pool.submit(tick, client) for client in (case.client, reopened)]
        assert left.result(timeout=30) == right.result(timeout=30)
    event, = body(case.client.get(url + "/slots"), 200)
    assert event["skipped_slots"]["count"] == 2
    assert event["status"] == "completed" and len(event["runs"]) == 2
    for run_id in event["runs"]:
        run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
        assert run["trigger"] == "schedule" and run["trigger_event_id"] == event["id"]
    assert case.client.get(url + "/slots", headers=case.foreign).status_code == 404

    # Cancelling the first, unexposed reservation must preserve candidate two's fixture.
    first, second = event["runs"]
    body(post(case.client, f"/v1/verifications/{first}/cancel"), 200)
    exposed = []
    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, exposed.append).execute(case.tenant, UUID(second))
    assert len(exposed) == 1 and exposed[0].run.id == UUID(second)
    case.clock.current = NOW - timedelta(minutes=1)
    next_event = body(case.client.post(url + "/schedule/dispatch"), 200)
    assert next_event["candidate_ids"] == event["candidate_ids"] and len(next_event["runs"]) == 2
    assert next_event["id"] != event["id"] and set(next_event["runs"]).isdisjoint(event["runs"])
    with closing(ControlPlaneStore(case.database)) as store:
        for run_id in map(UUID, next_event["runs"]):
            assert worker_for(case, store, exposed.append).execute(case.tenant, run_id)
            assert not store.first_candidate_look(VerificationRun.model_validate(store.verification_run(case.tenant, run_id)))


@pytest.mark.parametrize("compiler_source", [(False, None, 4), (False, "postgres", 4)], indirect=True)
def test_a14_schedules_freeze_candidates_wait_for_proofs_and_show_deadline_skips(compiler_source, checkpoint):
    case = compiler_source
    case.clock.current = NOW - timedelta(hours=2)
    entry, manifest, _ = checkpoint
    late = {**entry, "target_id": "late-registration"}
    manifest.write_text(json.dumps([entry, late]), encoding="utf-8")
    active = contract_in_state(case, "active")
    sub = body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(active), "trigger_types": ["registration", "schedule"], "schedule_utc": "08:00",
    }), 201)
    original = queue(case, entry)
    case.clock.current = NOW - timedelta(minutes=60)
    url = f"{SUBSCRIPTIONS}/{sub['id']}/schedule/dispatch"
    pending = body(case.client.post(url), 200)
    assert pending["status"] == "pending" and len(pending["candidate_ids"]) == 1
    case.clock.current += timedelta(minutes=1)
    late_receipt = queue(case, late)
    body(case.client.post(late_receipt["status_url"] + "/dispatch"), 200)
    assert body(case.client.post(url), 200) == pending
    case.clock.current += timedelta(minutes=4)
    delivery = body(case.client.post(original["status_url"] + "/dispatch"), 200)
    assert delivery["runs"] == [] and delivery["skipped"][0]["reason"] == "capability_proof_deadline"
    model_id = original["model_version"]["id"]
    proofs = body(case.client.get(f"/v1/model-versions/{model_id}/capability-proofs"), 200)
    assert any(proof["operation"] == "intervention" and proof["status"] == "eligible" for proof in proofs)
    expired = body(case.client.post(url), 200)
    assert expired["id"] == pending["id"] and expired["status"] == "skipped"
    assert expired["candidate_ids"] == pending["candidate_ids"] and expired["runs"] == []
    assert expired["skipped"][0]["reason"] == "capability_proof_deadline"


@pytest.mark.parametrize("compiler_source", [(False, None, 4)], indirect=True)
def test_a14_paused_schedule_records_elapsed_slots_without_catch_up_on_resume(compiler_source):
    case = compiler_source
    case.clock.current = NOW - timedelta(days=3)
    active = contract_in_state(case, "active")
    subscription = body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(active), "trigger_types": ["schedule"], "schedule_utc": "08:00",
    }), 201)
    url = f"{SUBSCRIPTIONS}/{subscription['id']}"
    body(change(case, url, "paused", 1), 200)
    case.clock.current = NOW - timedelta(minutes=1)
    body(change(case, url, "active", 2), 200)
    event, = body(case.client.get(url + "/slots"), 200)
    assert event["skipped_slots"]["count"] == 3
    assert event["id"] == body(case.client.post(url + "/schedule/dispatch"), 200)["id"]
    assert event["runs"] == [] and event["skipped"][0]["reason"] == "subscription_paused"


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a14_ci_redelivery_binds_repo_head_workflow_artifact_and_required_set(
    compiler_source, checkpoint, tmp_path, monkeypatch,
):
    case = compiler_source
    entry, _, _ = checkpoint
    active = contract_in_state(case, "active")
    registered = queue(case, entry)
    candidate = registered["model_version"]
    endpoint = "/v1/ci-verifications"
    payload = {
        "project_id": str(case.finding.project_id), "repository": "Example/Repo", "head_sha": "1" * 40,
        "workflow_run_id": "17", "candidate_version_id": candidate["id"],
        "candidate_artifact_digest": candidate["artifact_digest"],
        "required": [{"contract_id": active["id"], "contract_version": active["version"],
                      "contract_digest": active["contract_digest"]}],
    }
    assert post(case.client, endpoint, payload).status_code == 403
    path = tmp_path / "ci-bindings.json"
    binding = {name: payload[name] for name in ("project_id", "repository", "head_sha", "candidate_version_id",
                                               "candidate_artifact_digest")}
    binding.update(tenant_id=str(case.tenant), actor_id=str(case.finding.author_id),
                   required_digest=CiTrigger.model_validate(payload).required_digest)
    path.write_text(json.dumps([binding]), encoding="utf-8")
    monkeypatch.setenv("EVALS_VERIFICATION_CI_BINDINGS_FILE", str(path))
    for changed in ({"head_sha": "2" * 40}, {"repository": "example/other"},
                    {"candidate_artifact_digest": compute_request_hash("other weights")},
                    {"required": [{**payload["required"][0], "contract_digest": compute_request_hash("unapproved set")}]}):
        assert post(case.client, endpoint, {**payload, **changed}).status_code == 403

    race = Barrier(2, timeout=10)

    def submit(client):
        race.wait()
        return body(post(client, endpoint, payload), 202)

    with open_api(case) as other, ThreadPoolExecutor(2) as pool:
        one, two = [pool.submit(submit, client) for client in (case.client, other)]
        receipt = one.result(timeout=30)
        assert two.result(timeout=30) == receipt
        assert body(other.post(receipt["status_url"] + "/dispatch"), 200)["status"] == "pending"
        body(other.post(registered["status_url"] + "/dispatch"), 200)
        event = body(other.post(receipt["status_url"] + "/dispatch"), 200)
        assert body(other.post(receipt["status_url"] + "/dispatch"), 200) == event
    identifier, = event["runs"]
    run = body(case.client.get(f"/v1/verifications/{identifier}"), 200)
    assert run["trigger"] == "ci" and run["ci"]["head_sha"] == payload["head_sha"]
    assert run["ci"]["workflow_run_id"] == "17" and run["ci"]["repository"] == "example/repo"
    with closing(ControlPlaneStore(case.database)) as store:
        path.write_text("[]", encoding="utf-8")
        assert not worker_for(case, store, lambda _: pytest.fail("revoked binding reached inference")).execute(case.tenant, UUID(identifier))
    assert body(case.client.get(f"/v1/verifications/{identifier}"), 200)["reason"] == "ci_binding_denied"


def test_a14_subscription_replacement_requires_explicit_approved_successor(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    original = contract_in_state(case, "active")
    first = body(post(case.client, SUBSCRIPTIONS, subscription_request(original)), 201)
    successor = contract_in_state(case, "active")
    assert successor["id"] == original["id"] and successor["version"] > original["version"]
    assert body(case.client.get(f"{SUBSCRIPTIONS}/{first['id']}"), 200)["status"] == "active"
    second = body(post(case.client, SUBSCRIPTIONS, {
        **subscription_request(successor), "replaces_subscription_id": first["id"],
    }), 201)
    history = body(case.client.get(f"{SUBSCRIPTIONS}/{first['id']}/history"), 200)
    assert history[-1]["status"] == "replaced" and history[-1]["replacement_id"] == second["id"]
    receipt = queue(case, entry)
    delivered = body(case.client.post(receipt["status_url"] + "/dispatch"), 200)
    run_id, = delivered["runs"]
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["subscription_id"] == second["id"] and run["contract_version"] == successor["version"]

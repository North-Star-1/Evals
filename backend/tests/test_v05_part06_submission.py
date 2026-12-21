"""A06 exercises durable submission, ordered whole-group shards and exact joins."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
import json
from threading import Barrier
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.control_database import connect_control_database, is_postgres
from backend.core.evidence import _sha256_digest
from backend.core.idempotency import compute_request_hash
from backend.core.paired_inference_results import CapitalArmScores, PairedBranch, PairedCell, PairedInferenceError
from backend.core.paired_plan import join_paired_cells
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part04_capabilities import tiny_checkpoint
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_paired_verification_worker import enqueue, worker_for
from backend.tests.test_v05_production_paired_inference import enqueue_pair, execute_queued, set_operator_inputs
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_subscription_provisioning import contract_in_state
from backend.tests.test_v05_verification_holdout import add_group, queue, subscribe


URL = "/v1/verifications"
ROLES = ["reference", "reference_repeat", "candidate"]
ENGINES = [pytest.param(False, id="sqlite"), pytest.param((False, "postgres"), id="postgres")]


def manual_request(active, candidate):
    return {
        "contract_id": active["id"], "contract_version": active["version"],
        "contract_digest": active["contract_digest"], "candidate_version_id": candidate["id"],
    }


def open_api(case):
    app = create_app(
        db_path=case.database, token_service=case.tokens, artifact_store=case.artifacts,
        inline_investigation_worker=False, automatic_registration_dispatch=False,
    )
    return TestClient(app, headers=case.client.headers)


def concurrent_requests(case, send, *, expected=200):
    barrier = Barrier(2, timeout=10)

    def request(client):
        barrier.wait()
        return body(send(client), expected)

    with open_api(case) as other, ThreadPoolExecutor(2) as pool:
        requests = [pool.submit(request, client) for client in (case.client, other)]
        first, second = (request.result(timeout=30) for request in requests)
    assert first == second
    return first


def persisted_counts(case):
    with closing(connect_control_database(case.database)) as db:
        return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in (
            "verification_runs", "verification_plans", "verification_children", "verification_holdout_reservations",
            "verification_holdout_identities",
        ))


def grouped_source(records):
    add_group(records)
    plan = records["plan.json"]
    original = plan["inputs"][0]
    # Interleave an additional member of the first group after the second group.
    item = {**original, "id": "italy-france-alt", "prompt": "Italy's capital is"}
    plan["inputs"].append(item)
    plan["dataset"]["sample_ids"].append(item["id"])
    plan["dataset"]["dataset_digest"] = _sha256_digest(b"three grouped inputs")
    plan["seeds"] = [7, 47]
    plan["repetitions"] = 2
    controls = records["source_eligibility.json"]["controls"]
    controls[item["id"]] = controls[original["id"]].copy()


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a06_concurrent_registration_freezes_one_ordered_child_set(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    case.install_package = partial(case.install_package, edit_records=grouped_source)
    active, _ = subscribe(case)
    registration = queue(case, entry, "a06-registration")
    event = concurrent_requests(case, lambda client: client.post(registration["status_url"] + "/dispatch"))
    run_id, = event["runs"]
    parent = body(case.client.get(f"{URL}/{run_id}"), 200)
    view = body(case.client.get(f"{URL}/{run_id}/plan"), 200)
    plan, children = view["plan"], view["children"]
    assert plan["digest"] == parent["plan_digest"]
    assert plan["digest"] == compute_request_hash({key: value for key, value in plan.items() if key != "digest"})
    assert plan["dataset"] == active["experiment"]["dataset"]
    assert [group["id"] for group in plan["groups"]] == ["italy-france", "france-germany"]
    assert [len(group["cells"]) for group in plan["groups"]] == [4, 2]
    assert [cell["input_id"] for cell in plan["groups"][0]["cells"]] == ["italy-france"] * 2 + ["italy-france-alt"] * 2
    assert [cell["seed"] for cell in plan["groups"][0]["cells"]] == [7, 47] * 2
    assert plan["arms"] == list(CapitalArmScores.model_fields)
    assert plan["candidate"]["capability_proof_id"] == parent["capability_proof_id"]
    assert plan["reference"]["artifact_digest"] == active["source"]["checkpoint_digest"]
    assert [child["manifest"]["id"] for child in children] == parent["child_ids"]
    assert {child["status"] for child in children} == {"queued"}
    for index, role in enumerate(ROLES):
        shards = [child["manifest"] for child in children[2 * index:2 * index + 2]]
        for manifest, group in zip(shards, plan["groups"], strict=True):
            assert manifest["role"] == role and manifest["group_id"] == group["id"]
            assert manifest["group_digest"] == compute_request_hash(group)
            assert manifest["cell_ids"] == [cell["cell_id"] for cell in group["cells"]]
            assert manifest["arms"] == plan["arms"]
            assert all(cell["scoring_digest"] and cell["control_digest"] for cell in group["cells"])
    assert "capital of" not in json.dumps(view)
    assert persisted_counts(case) == (1, 1, 6, 2, 8)
    assert queue(case, entry, "a06-registration") == registration
    with open_api(case) as restarted:
        assert body(restarted.get(f"{URL}/{run_id}/plan"), 200) == view
        assert restarted.get(f"{URL}/{run_id}/plan", headers=case.foreign).status_code == 404


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a06_manual_key_replays_atomically_and_changed_candidate_conflicts(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    alias = {**entry, "target_id": "a06-alias"}
    manifest.write_text(json.dumps([entry, alias]), encoding="utf-8")
    active = contract_in_state(case, "active")
    first, second = (queue(case, target) for target in (entry, alias))
    for registration in (first, second):
        body(case.client.post(registration["status_url"] + "/dispatch"), 200)
    payload = manual_request(active, first["model_version"])
    receipt = concurrent_requests(case, lambda client: post(client, URL, payload, key="manual-a06"), expected=202)
    run = body(case.client.get(receipt["status_url"]), 200)
    assert run["trigger"] == "manual" and run["model_version_id"] == payload["candidate_version_id"]
    assert "subscription_id" not in run
    assert run["child_ids"] == receipt["child_ids"] and run["plan_digest"] == receipt["plan_digest"]
    conflict = post(case.client, URL, manual_request(active, second["model_version"]), key="manual-a06")
    assert conflict.status_code == 409 and conflict.json()["error"] == "idempotency_conflict"
    assert post(case.client, URL, payload, headers=case.reviewer_auth).status_code == 403
    assert post(case.client, URL, payload, headers=case.foreign).status_code == 404
    case.install_package(reviewed=True, edit_records=add_group)
    assert body(post(case.client, URL, payload, key="manual-a06"), 202) == receipt
    assert persisted_counts(case) == (1, 1, 3, 1, 3)


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a06_linked_rerun_preserves_plan_but_gets_fresh_execution_and_children(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    active = contract_in_state(case, "active")
    registration = queue(case, entry)
    body(case.client.post(registration["status_url"] + "/dispatch"), 200)
    payload = manual_request(active, registration["model_version"])
    first = body(post(case.client, URL, payload, key="a06-original"), 202)
    rerun_payload = {**payload, "rerun_of": first["run_id"]}
    assert post(case.client, URL, rerun_payload, key="a06-rerun").status_code == 409

    executions = []

    def observe(claim):
        executions.append(claim.execution.id)
        view = body(case.client.get(f"{URL}/{claim.run.id}/plan"), 200)
        assert {child["status"] for child in view["children"]} == {"running"}
        assert view["plan"]["digest"] == first["plan_digest"]

    with closing(ControlPlaneStore(case.database)) as store:
        worker = worker_for(case, store, observe)
        assert worker.execute(case.tenant, UUID(first["run_id"]))
        assert post(case.client, URL, payload).status_code == 409
        rerun = body(post(case.client, first["status_url"] + "/rerun", key="a06-rerun"), 202)
        assert rerun == body(post(case.client, URL, rerun_payload, key="a06-rerun"), 202)
        assert worker.execute(case.tenant, UUID(rerun["run_id"]))
    assert rerun["run_id"] != first["run_id"] and rerun["plan_digest"] == first["plan_digest"]
    assert set(rerun["child_ids"]).isdisjoint(first["child_ids"])
    assert len(set(executions)) == 2
    assert persisted_counts(case) == (2, 2, 6, 2, 3)
    status = body(case.client.get(rerun["status_url"]), 200)
    assert status["rerun_of"] == status["holdout_owner_id"] == first["run_id"]


@pytest.mark.parametrize(("mutation", "reason"), [
    ("source-export", "source_manifest_changed"),
    ("missing-child", "verification_children_mismatch"),
    ("changed-child", "verification_children_mismatch"),
    ("legacy", "verification_plan_missing"),
])
def test_a06_mutations_reject_the_whole_run_before_exposure(compiler_source, checkpoint, mutation, reason):
    case = compiler_source
    entry, _, _ = checkpoint
    active, run_id = enqueue(case, entry)
    before = body(case.client.get(f"{URL}/{run_id}/plan"), 200)
    child = before["children"][0]["manifest"]
    if mutation == "source-export":
        case.install_package(reviewed=True, edit_records=add_group)
    else:
        with closing(connect_control_database(case.database)) as db, db:
            if mutation == "missing-child":
                db.execute("DELETE FROM verification_children WHERE id=?", (child["id"],))
            elif mutation == "legacy":
                db.execute("DELETE FROM verification_children WHERE run_id=?", (str(run_id),))
                db.execute("DELETE FROM verification_plans WHERE run_id=?", (str(run_id),))
                parent = json.loads(db.execute("SELECT data_json FROM verification_runs WHERE id=?", (str(run_id),)).fetchone()[0])
                del parent["plan_digest"], parent["child_ids"]
                db.execute("UPDATE verification_runs SET data_json=? WHERE id=?", (json.dumps(parent), str(run_id)))
            else:
                child["arms"].pop()
                db.execute("UPDATE verification_children SET data_json=? WHERE id=?", (json.dumps(child), child["id"]))
    with closing(ControlPlaneStore(case.database)) as store:
        assert not worker_for(case, store, lambda _: pytest.fail("unexpected holdout access")).execute(case.tenant, run_id)
    status = body(case.client.get(f"{URL}/{run_id}"), 200)
    assert status["status"] == "rejected" and "execution" not in status
    assert status["reason"] == reason
    if mutation != "legacy":
        assert status["plan_digest"] == before["plan"]["digest"]
    assert status["contract_digest"] == active["contract_digest"]
    with closing(connect_control_database(case.database)) as db:
        assert db.execute("SELECT exposed_at FROM verification_holdout_reservations").fetchone()[0] is None


def test_a06_linked_rerun_executes_three_fresh_branches_on_the_same_shards(compiler_source, tiny_checkpoint, tmp_path, monkeypatch):
    case = compiler_source
    reference, _ = tiny_checkpoint
    candidate = {**reference, "target_id": "a06-real-candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    run_id = enqueue_pair(case, reference, 2, candidate, multiple_groups=True)
    original = execute_queued(case, run_id)
    assert original["status"] == "succeeded", original
    payload = {
        "contract_id": original["contract_id"], "contract_version": original["contract_version"],
        "contract_digest": original["contract_digest"], "candidate_version_id": original["model_version_id"],
        "rerun_of": str(run_id),
    }
    receipt = body(post(case.client, URL, payload, key="a06-real-rerun"), 202)
    repeated = execute_queued(case, UUID(receipt["run_id"]))
    assert repeated["status"] == "succeeded", repeated
    left, right = original["paired_result"], repeated["paired_result"]
    assert left["plan_digest"] == right["plan_digest"] and left["execution_id"] != right["execution_id"]
    assert {row["worker_receipt_id"] for row in left["branches"]}.isdisjoint(row["worker_receipt_id"] for row in right["branches"])
    for branch in right["branches"]:
        assert len(branch["cells"]) == 2 and branch["provenance"]["forward_passes"] == 24
    view = body(case.client.get(receipt["status_url"] + "/plan"), 200)
    assert {child["status"] for child in view["children"]} == {"succeeded"}
    assert persisted_counts(case) == (2, 2, 12, 4, 6)


def test_a06_pair_join_accepts_reordered_arrival_and_rejects_wrong_or_missing_keys(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    candidate = {**entry, "target_id": "a06-join"}
    manifest.write_text(json.dumps([entry, candidate]), encoding="utf-8")
    run_id = enqueue_pair(case, entry, 2, candidate, multiple_groups=True)
    with closing(ControlPlaneStore(case.database)) as store:
        plan = store.verification_plan(case.tenant, run_id).plan
    scores = CapitalArmScores(**dict.fromkeys(plan.arms, 0.0))
    fields = {"cell_id", "group_id", "input_id", "repetition", "seed"}
    cells = [PairedCell(**cell.model_dump(include=fields), scores=scores) for group in plan.groups for cell in group.cells]

    def branch(role, rows):
        checkpoint = plan.candidate if role == "candidate" else plan.reference
        return PairedBranch(
            role=role, worker_receipt_id=uuid4(), target_id=checkpoint.target_id, revision=checkpoint.revision,
            artifact_digest=checkpoint.artifact_digest, runtime_fingerprint=checkpoint.runtime_fingerprint, cells=rows,
        )

    reference, repeat, candidate = branches = tuple(branch(role, list(reversed(cells))) for role in ROLES)
    assert all(item.cells == cells for item in join_paired_cells(plan, branches))
    wrong = [cells[:1], [cells[0], cells[0]]]
    wrong.extend([cells[0].model_copy(update={field: value}), cells[1]] for field, value in (
        ("group_id", "wrong-group"), ("input_id", "wrong-input"), ("repetition", 99), ("seed", 123),
        ("cell_id", compute_request_hash("unplanned cell")),
    ))
    for invalid in wrong:
        with pytest.raises(PairedInferenceError, match="incomplete_paired_measurements"):
            join_paired_cells(plan, (reference, repeat, candidate.model_copy(update={"cells": invalid})))


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a06_migration_preserves_existing_parents_and_foreign_keys(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    subscribe(case)
    registration = queue(case, entry)
    run_id, = body(case.client.post(registration["status_url"] + "/dispatch"), 200)["runs"]
    path = f"{URL}/{run_id}"
    before = body(case.client.get(path), 200), body(case.client.get(path + "/plan"), 200)
    with closing(connect_control_database(case.database)) as db, db:
        if is_postgres(case.database):
            db.execute("ALTER TABLE verification_runs ALTER COLUMN subscription_id SET NOT NULL")
        else:
            db.execute("PRAGMA foreign_keys=OFF")
            schema = db.execute("SELECT sql FROM sqlite_schema WHERE name='verification_runs'").fetchone()[0]
            db.execute(schema.replace("verification_runs (", "old_runs (", 1).replace(
                "subscription_id TEXT,", "subscription_id TEXT NOT NULL,", 1,
            ))
            db.execute("INSERT INTO old_runs SELECT * FROM verification_runs")
            db.execute("DROP TABLE verification_runs")
            db.execute("ALTER TABLE old_runs RENAME TO verification_runs")
    with open_api(case) as migrated:
        assert (body(migrated.get(path), 200), body(migrated.get(path + "/plan"), 200)) == before
    with closing(connect_control_database(case.database)) as db:
        if is_postgres(case.database):
            assert db.execute("SELECT is_nullable FROM information_schema.columns WHERE table_schema=current_schema() "
                              "AND table_name='verification_runs' AND column_name='subscription_id'").fetchone()[0] == "YES"
        else:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            columns = db.execute("PRAGMA table_info(verification_runs)").fetchall()
            assert next(row for row in columns if row["name"] == "subscription_id")["notnull"] == 0

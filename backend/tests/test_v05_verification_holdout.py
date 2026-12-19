"""Durable holdout reservations and the write-ahead first-access gate."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta, timezone
from functools import partial
import json
import sqlite3
from threading import Barrier
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.evidence import _sha256_digest
from backend.core.mechanistic_contracts import MechanisticDraft, resolve_verified_source
from backend.core.source_eligibility import SourceEligibilityError
from backend.core.storage import ControlPlaneStore
from backend.core.verification_holdout import VerificationHoldoutError, resolve_holdout_groups
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import NOW, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_registration_dispatch import MODEL_VERSIONS, checkpoint, registration_request
from backend.tests.test_v05_subscription_provisioning import SUBSCRIPTIONS, contract_in_state, subscription_request


def add_group(records, *, group_id="france-germany", item_id="france-germany"):
    plan = records["plan.json"]
    original = plan["inputs"][0]
    plan["inputs"].append({
        **original, "id": item_id, "group_id": group_id, "prompt": "The capital of Germany is",
    })
    dataset = plan["dataset"]
    dataset["sample_ids"].append(item_id)
    dataset["dataset_version"] += 1
    dataset["dataset_digest"] = _sha256_digest(f"fixture revision {dataset['dataset_version']}:{item_id}".encode())
    plan["frozen_hypothesis"]["planned_groups"] += 1
    controls = records["source_eligibility.json"]["controls"]
    controls[item_id] = controls[original["id"]].copy()


def ledger(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        return {
            table: [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("verification_runs", "verification_holdout_reservations", "verification_holdout_identities")
        }


def subscribe(case):
    active = contract_in_state(case, "active")
    return active, body(post(case.client, SUBSCRIPTIONS, subscription_request(active)), 201)


def queue(case, entry, key=None):
    return body(post(case.client, MODEL_VERSIONS, registration_request(case, entry), key=key), 202)


def test_duplicate_registration_and_delivery_keep_one_complete_reservation(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    case.install_package = partial(case.install_package, edit_records=add_group)
    active, _ = subscribe(case)
    receipt = queue(case, entry, "holdout-registration")
    url = receipt["status_url"]
    event = body(case.client.get(url), 200)
    run_id, = event["runs"]
    before = ledger(case.database)
    rows = before["verification_holdout_reservations"]
    assert {row["group_id"] for row in rows} == {"italy-france", "france-germany"}
    assert len(before["verification_holdout_identities"]) == 6
    assert {row["run_id"] for row in rows} == {run_id}
    assert {row["purpose"] for row in rows} == {"fixture_surveillance"}
    assert {row["split"] for row in rows} == {"validation"}
    assert {row["dataset_digest"] for row in rows} == {active["experiment"]["dataset"]["dataset_digest"]}
    assert all(row["reserved_at"] and row["exposed_at"] is None for row in rows)
    assert queue(case, entry, "holdout-registration") == queue(case, entry, "holdout-registration-retry") == receipt
    for _ in range(2):
        assert body(case.client.post(url + "/dispatch"), 200) == event
    assert ledger(case.database) == before


@pytest.mark.parametrize("compiler_source", [False], indirect=True)
def test_concurrent_runs_cannot_reserve_same_holdout_across_connections(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    other = {**entry, "target_id": "holdout-competitor"}
    manifest.write_text(json.dumps([entry, other]), encoding="utf-8")
    case.install_package = partial(case.install_package, edit_records=add_group)
    _, subscription = subscribe(case)
    first, second = queue(case, entry), queue(case, other)
    assert first["event_id"] != second["event_id"]
    assert ledger(case.database)["verification_holdout_reservations"] == []
    barrier = Barrier(2, timeout=10)

    def dispatch(client, receipt):
        barrier.wait()
        return body(client.post(receipt["status_url"] + "/dispatch"), 200)

    other_app = create_app(
        token_service=case.tokens, db_path=case.database, inline_investigation_worker=False,
        automatic_registration_dispatch=False,
    )
    with TestClient(other_app, headers=case.client.headers) as second_client, ThreadPoolExecutor(2) as pool:
        one = pool.submit(dispatch, case.client, first)
        two = pool.submit(dispatch, second_client, second)
        winner, blocked = sorted((one.result(), two.result()), key=lambda event: not event["runs"])
    run_id, = winner["runs"]
    assert winner["skipped"] == [] and blocked["runs"] == []
    assert blocked["skipped"] == [{"subscription_id": subscription["id"], "reason": "holdout_unavailable"}]
    after = ledger(case.database)
    assert [row["id"] for row in after["verification_runs"]] == [run_id]
    assert len(after["verification_holdout_reservations"]) == 2
    assert {row["run_id"] for row in after["verification_holdout_identities"]} == {run_id}


def test_one_conflicting_group_rejects_the_entire_new_dataset_version(compiler_source, checkpoint):
    case = compiler_source
    entry, manifest, _ = checkpoint
    other = {**entry, "target_id": "overlapping-dataset"}
    manifest.write_text(json.dumps([entry, other]), encoding="utf-8")
    subscribe(case)
    first = queue(case, entry)
    assert len(body(case.client.get(first["status_url"]), 200)["runs"]) == 1
    before = ledger(case.database)
    assert len(before["verification_holdout_reservations"]) == 1

    case.install_package = partial(case.install_package, edit_records=add_group)
    case.request["contract_slug"] = "expanded-holdout"
    expanded, subscription = subscribe(case)
    assert expanded["experiment"]["dataset"]["dataset_digest"] != (
        before["verification_holdout_reservations"][0]["dataset_digest"]
    )
    second = queue(case, other)
    event = body(case.client.get(second["status_url"]), 200)
    # The original version was superseded when the signed package changed.
    assert event["runs"] == []
    assert {"subscription_id": subscription["id"], "reason": "holdout_unavailable"} in event["skipped"]
    assert ledger(case.database) == before


def test_renaming_group_and_item_preserves_the_signed_prompt_identity(compiler_source, checkpoint):
    case = compiler_source
    install = case.install_package
    case.install_package = partial(install, edit_records=add_group)
    original = MechanisticDraft.model_validate(contract_in_state(case, "draft"))
    original_source = resolve_verified_source(original.source.binding, now=case.clock.now(timezone.utc))
    original_groups = {group.id: group.identity_keys for group in resolve_holdout_groups(original, original_source)}
    case.request["contract_slug"] = "renamed-holdout"
    case.install_package = partial(install, edit_records=partial(add_group, group_id="renamed", item_id="new-item"))
    renamed = MechanisticDraft.model_validate(contract_in_state(case, "draft"))
    renamed_source = resolve_verified_source(renamed.source.binding, now=case.clock.now(timezone.utc))
    renamed_groups = {group.id: group.identity_keys for group in resolve_holdout_groups(renamed, renamed_source)}
    assert len(set(original_groups["france-germany"]) & set(renamed_groups["renamed"])) == 1


@pytest.mark.parametrize("legacy_queue_row", [False, True])
def test_first_access_persists_exposure_for_every_group(compiler_source, checkpoint, legacy_queue_row):
    case = compiler_source
    entry, _, _ = checkpoint
    case.install_package = partial(case.install_package, edit_records=add_group)
    subscribe(case)
    receipt = queue(case, entry)
    run_id, = body(case.client.get(receipt["status_url"]), 200)["runs"]
    if legacy_queue_row:
        # Simulate a queued row written before ledger installation.
        with closing(sqlite3.connect(case.database)) as connection, connection:
            connection.execute("DROP TABLE verification_holdout_identities")
            connection.execute("DROP TABLE verification_holdout_reservations")

    case.clock.current += timedelta(milliseconds=250)
    now = partial(case.clock.now, timezone.utc)
    with closing(ControlPlaneStore(case.database)) as store:
        assert store.record_verification_exposure(
            case.tenant, UUID(run_id), clock=now, memory_review=lambda _: None,
        ) == now()
    exposed = ledger(case.database)["verification_holdout_reservations"]
    assert len(exposed) == 2 and {row["exposed_at"] for row in exposed} == {now().isoformat()}
    assert all(row["reserved_at"] <= row["exposed_at"] for row in exposed)
    case.clock.current += timedelta(milliseconds=250)
    with closing(ControlPlaneStore(case.database)) as reopened, pytest.raises(VerificationHoldoutError) as exc:
        reopened.record_verification_exposure(case.tenant, UUID(run_id), clock=now, memory_review=lambda _: None)
    assert exc.value.code == "holdout_already_exposed"
    assert ledger(case.database)["verification_holdout_reservations"] == exposed


def test_stale_source_prevents_first_access_without_releasing_groups(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    subscribe(case)
    receipt = queue(case, entry)
    run_id, = body(case.client.get(receipt["status_url"]), 200)["runs"]
    before = ledger(case.database)
    case.clock.current = NOW
    with closing(ControlPlaneStore(case.database)) as store, pytest.raises(SourceEligibilityError) as exc:
        store.record_verification_exposure(
            case.tenant, UUID(run_id), clock=partial(case.clock.now, timezone.utc), memory_review=lambda _: None,
        )
    assert exc.value.code == "review_expired"
    assert ledger(case.database) == before

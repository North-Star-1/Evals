"""A07 verification leases, durable cell checkpoints, and cancellation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta, timezone
from functools import partial
from multiprocessing import get_context
from os import getpid
from threading import Barrier
from uuid import UUID

import pytest
import psutil

from backend.core.paired_inference import _watch_verification_parent, configured_paired_executor
from backend.core.paired_inference_results import CapitalArmScores, PairedCell, PairedInferenceError
from backend.core.paired_verification_worker import VerificationJournal
from backend.core.control_database import connect_control_database
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part04_capabilities import tiny_checkpoint
from backend.tests.test_v05_part06_submission import ENGINES, URL, manual_request
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_paired_verification_worker import worker_for
from backend.tests.test_v05_production_paired_inference import enqueue_pair, execute_queued, set_operator_inputs
from backend.tests.test_v05_verification_holdout import add_group, queue, subscribe


def submit(case, entry):
    case.clock.current -= timedelta(minutes=20)
    case.install_package = partial(case.install_package, edit_records=add_group)
    subscribe(case)
    registration = queue(case, entry)
    run_id, = body(case.client.post(registration["status_url"] + "/dispatch"), 200)["runs"]
    return UUID(run_id)


def claim(store, tenant_id, run_id, now):
    return store.claim_verification_execution(
        tenant_id, run_id, clock=lambda: now, memory_review=lambda _: None, lease_seconds=10,
    )


def row(work, shard):
    group = next(group for group in work.frozen_plan.groups if group.id == shard.group_id)
    return PairedCell(
        **group.cells[0].model_dump(include={"cell_id", "group_id", "input_id", "seed", "repetition"}),
        scores=CapitalArmScores(**dict.fromkeys(shard.arms, 0.0)),
    )


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a07_cancel_queued_parent_and_replay_its_receipt(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    run = submit(case, entry)
    url = f"{URL}/{run}"
    assert post(case.client, url + "/cancel", headers=case.reviewer_auth).status_code == 403
    assert post(case.client, url + "/cancel", headers=case.foreign).status_code == 404
    response = body(post(case.client, url + "/cancel", key="cancel-a07"), 200)
    assert response == body(post(case.client, url + "/cancel", key="cancel-a07"), 200)
    assert body(case.client.get(url), 200)["status"] == "cancelled"
    assert {item["status"] for item in body(case.client.get(url + "/plan"), 200)["children"]} == {"cancelled"}
    with closing(ControlPlaneStore(case.database)) as store:
        assert claim(store, case.tenant, run, case.clock.now(timezone.utc)) is None
    parent = body(case.client.get(url), 200)
    body(post(case.client, URL, manual_request(
        {"id": parent["contract_id"], "version": parent["contract_version"], "contract_digest": parent["contract_digest"]},
        {"id": parent["model_version_id"]},
    )), 202)  # The cancelled parent had never exposed the holdout.


def commit_then_wait(database, tenant, run_id, now, channel, *, start_next=False):
    with closing(ControlPlaneStore(database)) as store, channel:
        work = claim(store, tenant, run_id, now)
        shard = work.children[0]
        measurement = row(work, shard)
        ident = (tenant, run_id, work.attempt_id, shard.id)
        assert store.begin_verification_cell(*ident, measurement.cell_id, now=now)
        assert not store.begin_verification_cell(*ident, measurement.cell_id, now=now)
        assert store.commit_verification_cell(*ident, measurement, forward_passes=12, now=now)
        assert store.commit_verification_cell(*ident, measurement, forward_passes=12, now=now)
        if start_next:
            following = work.children[1]
            assert store.begin_verification_cell(tenant, run_id, work.attempt_id, following.id, row(work, following).cell_id, now=now)
        channel.send((work, shard, measurement))
        channel.recv()


def kill_worker(case, run_id, now, *, start_next=False):
    context = get_context("spawn")
    parent, channel = context.Pipe()
    with parent, channel:
        child = context.Process(target=commit_then_wait, args=(case.database, case.tenant, run_id, now, channel),
                                kwargs={"start_next": start_next})
        child.start()
        channel.close()
        try:
            assert parent.poll(30), "Worker never reached the committed checkpoint"
            return parent.recv()
        finally:
            if child.is_alive():
                child.kill()
            child.join(timeout=10)
            assert child.exitcode is not None and child.exitcode != 0
            child.close()


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a07_expired_attempt_preserves_a_committed_group_and_fences_the_old_writer(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    run_id = submit(case, entry)
    now = case.clock.now(timezone.utc)
    work, shard, measurement = kill_worker(case, run_id, now)
    ident = (case.tenant, run_id, work.attempt_id, shard.id)

    barrier = Barrier(2, timeout=10)
    with closing(ControlPlaneStore(case.database)) as successor, closing(ControlPlaneStore(case.database)) as competitor:
        expired = now + timedelta(seconds=11)
        assert successor.reconcile_expired_verification_leases(now=expired) == 1
        assert claim(successor, case.tenant, run_id, expired) is None
        latest = expired + timedelta(seconds=2)
        def take_over(store):
            barrier.wait()
            return claim(store, case.tenant, run_id, latest)

        with ThreadPoolExecutor(2) as workers:
            claims = tuple(workers.map(take_over, (successor, competitor)))
        recovered, = (item for item in claims if item is not None)
        assert recovered.attempt_id != work.attempt_id
        assert recovered.execution.id == work.execution.id
        assert not successor.commit_verification_cell(*ident, measurement, forward_passes=12, now=latest)
        assert not successor.finish_verification_execution(
            case.tenant, run_id, work.execution.id, attempt_id=work.attempt_id, now=latest, failed=True,
        )
        progress = body(case.client.get(f"{URL}/{run_id}/progress"), 200)
        assert len(progress["measurements"]) == 1
        assert progress["measurements"][0]["attempt_id"] == str(work.attempt_id)


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a07_loss_after_starting_a_cell_requires_a_linked_rerun(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    run_id = submit(case, entry)
    now = case.clock.now(timezone.utc)
    work, _, _ = kill_worker(case, run_id, now, start_next=True)
    expired = now + timedelta(seconds=11)
    case.clock.current = expired
    with closing(ControlPlaneStore(case.database)) as reopened:
        assert reopened.reconcile_expired_verification_leases(now=expired) == 1
        assert claim(reopened, case.tenant, run_id, expired) is None
    url = f"{URL}/{run_id}"
    original = body(case.client.get(url), 200)
    assert original["status"] == "interrupted" and original["reason"] == "ambiguous_inference_loss"
    assert "paired_result" not in original
    retained = body(case.client.get(url + "/progress"), 200)
    assert len(retained["measurements"]) == 1
    assert retained["attempts"][0]["id"] == str(work.attempt_id)
    rerun = body(post(case.client, url + "/rerun"), 202)
    assert rerun["run_id"] != str(run_id) and rerun["plan_digest"] == original["plan_digest"]
    assert body(case.client.get(rerun["status_url"] + "/progress"), 200)["measurements"] == []


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a07_cancel_in_flight_keeps_completed_shards_and_fences_late_results(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    run_id = submit(case, entry)
    now = case.clock.now(timezone.utc)
    url = f"{URL}/{run_id}"
    with closing(ControlPlaneStore(case.database)) as store:
        work = claim(store, case.tenant, run_id, now)
        first, second, *_ = work.children
        ident = (case.tenant, run_id, work.attempt_id)
        measured = row(work, first)
        pending = row(work, second)
        assert store.begin_verification_cell(*ident, first.id, measured.cell_id, now=now)
        assert store.commit_verification_cell(*ident, first.id, measured, forward_passes=12, now=now)
        assert store.begin_verification_cell(*ident, second.id, pending.cell_id, now=now)
        assert body(post(case.client, url + "/cancel"), 200)["status"] == "cancelled"

    with closing(ControlPlaneStore(case.database)) as reopened:
        assert not reopened.heartbeat_verification_attempt(*ident, now=now)
        assert not reopened.commit_verification_cell(*ident, second.id, pending, forward_passes=12, now=now)
        assert not reopened.finish_verification_execution(
            case.tenant, run_id, work.execution.id, attempt_id=work.attempt_id, now=now, failed=True,
        )
        assert reopened.reconcile_expired_verification_leases(now=now + timedelta(minutes=1)) == 0
    progress = body(case.client.get(url + "/progress"), 200)
    assert len(progress["measurements"]) == 1 and progress["attempts"][0]["state"] == "cancelled"
    children = body(case.client.get(url + "/plan"), 200)["children"]
    assert [child["status"] for child in children] == ["succeeded"] + ["cancelled"] * 5
    assert "paired_result" not in body(case.client.get(url), 200)
    assert case.client.get(url + "/progress", headers=case.foreign).status_code == 404


def test_a07_heartbeat_extends_an_owned_lease_and_retry_budget_is_bounded(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    run_id = submit(case, entry)
    now = case.clock.now(timezone.utc)
    with closing(ControlPlaneStore(case.database)) as store:
        first = claim(store, case.tenant, run_id, now)
        assert store.heartbeat_verification_attempt(
            case.tenant, run_id, first.attempt_id, now=now + timedelta(seconds=6), lease_seconds=10,
        )
        assert store.reconcile_expired_verification_leases(now=now + timedelta(seconds=12)) == 0
        cutoff = now + timedelta(seconds=16)
        assert not store.heartbeat_verification_attempt(case.tenant, run_id, first.attempt_id, now=cutoff)
        for ordinal in (1, 2):
            assert store.reconcile_expired_verification_leases(now=cutoff) == 1
            assert store.next_queued_verification(now=cutoff) is None
            next_at = cutoff + timedelta(seconds=ordinal)
            assert store.next_queued_verification(now=next_at) == (case.tenant, run_id)
            assert claim(store, case.tenant, run_id, next_at).execution.id == first.execution.id
            cutoff = next_at + timedelta(seconds=10)
        assert store.reconcile_expired_verification_leases(now=cutoff) == 1
        assert store.next_queued_verification(now=cutoff + timedelta(minutes=1)) is None
    original = body(case.client.get(f"{URL}/{run_id}"), 200)
    assert original["status"] == "interrupted" and original["reason"] == "verification_retry_exhausted"


@pytest.mark.parametrize("compiler_source", ENGINES, indirect=True)
def test_a07_upgrade_interrupts_a_legacy_running_parent_without_reexposing_it(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    run_id = submit(case, entry)
    now = case.clock.now(timezone.utc)
    with closing(ControlPlaneStore(case.database)) as old:
        work = claim(old, case.tenant, run_id, now)
    with closing(connect_control_database(case.database)) as db, db:
        db.execute("DROP TABLE verification_cells")
        db.execute("DROP TABLE verification_attempts")

    with closing(ControlPlaneStore(case.database)) as reopened:
        raw = reopened.verification_run(case.tenant, run_id)
        assert raw["execution"]["id"] == str(work.execution.id)
        assert reopened.reconcile_expired_verification_leases(now=now + timedelta(seconds=1)) == 1
        stopped = reopened.verification_run(case.tenant, run_id)
        assert stopped["status"] == "interrupted" and stopped["reason"] == "verification_lease_missing"
        assert stopped["execution"]["started_at"] == raw["execution"]["started_at"]
        assert claim(reopened, case.tenant, run_id, now + timedelta(seconds=2)) is None


def wait_with_parent_watch(channel):
    with channel:
        finished = _watch_verification_parent()
        channel.send(getpid())
        finished.wait(60)


def start_watched_child(channel):
    context = get_context("spawn")
    child = context.Process(target=wait_with_parent_watch, args=(channel,))
    child.start()
    channel.close()
    child.join()


def test_a07_orphaned_inference_process_exits_when_its_supervisor_dies():
    context = get_context("spawn")
    read, write = context.Pipe(duplex=False)
    with read, write:
        supervisor = context.Process(target=start_watched_child, args=(write,))
        supervisor.start()
        write.close()
        orphan = None
        try:
            assert read.poll(30)
            orphan = psutil.Process(read.recv())
            assert orphan.is_running()
            supervisor.kill()
            supervisor.join(timeout=10)
            assert read.poll(10), "Inference process kept its pipe open after its supervisor was killed"
            with pytest.raises(EOFError):
                read.recv()
        finally:
            if supervisor.is_alive():
                supervisor.kill()
                supervisor.join(timeout=10)
            supervisor.close()
            if orphan is not None and orphan.is_running():
                try:
                    if orphan.status() != psutil.STATUS_ZOMBIE:
                        orphan.kill()
                except psutil.NoSuchProcess:
                    pass


def test_a07_real_worker_resumes_and_reduces_only_durable_cells(compiler_source, tiny_checkpoint, tmp_path, monkeypatch):
    case = compiler_source
    case.clock.current -= timedelta(minutes=20)
    reference, _ = tiny_checkpoint
    candidate = {**reference, "target_id": "a07-candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    run_id = enqueue_pair(case, reference, 2, candidate, multiple_groups=True)
    commit = VerificationJournal.commit
    accepted_once = []
    unexpected = []
    executor_type = type(configured_paired_executor())
    execute = executor_type.execute_with_recovery

    def lose_delivery(journal, *args):
        accepted = commit(journal, *args)
        if accepted and not accepted_once:
            accepted_once.append(args[0])
            raise PairedInferenceError("paired_delivery_unavailable")
        return accepted

    def capture_worker_failure(executor, *args):
        try:
            return execute(executor, *args)
        except PairedInferenceError:
            raise
        except Exception as exc:
            unexpected.append(exc)
            raise

    monkeypatch.setattr(VerificationJournal, "commit", lose_delivery)
    monkeypatch.setattr(executor_type, "execute_with_recovery", capture_worker_failure)
    with closing(ControlPlaneStore(case.database)) as first:
        assert worker_for(case, first, configured_paired_executor()).execute(case.tenant, run_id)
    url = f"{URL}/{run_id}"
    partial_run = body(case.client.get(url + "/progress"), 200)
    assert partial_run["status"] == "queued"
    assert len(partial_run["measurements"]) == 1
    original_measurement = partial_run["measurements"][0]
    case.clock.current += timedelta(seconds=2)
    resumed = execute_queued(case, run_id)
    if unexpected:
        raise unexpected[0]
    assert resumed["status"] == "succeeded", resumed
    durable = body(case.client.get(url + "/progress"), 200)
    assert [attempt["state"] for attempt in durable["attempts"]] == ["superseded", "succeeded"]
    assert durable["measurements"][0] == original_measurement and len(durable["measurements"]) == 6
    receipt = body(post(case.client, url + "/rerun"), 202)
    uninterrupted = execute_queued(case, UUID(receipt["run_id"]))
    assert uninterrupted["status"] == "succeeded", uninterrupted
    expected, actual = uninterrupted["paired_result"], resumed["paired_result"]
    assert actual["groups"] == expected["groups"]
    for left, right in zip(actual["branches"], expected["branches"], strict=True):
        assert left["cells"] == right["cells"]
        assert left["provenance"]["forward_passes"] == right["provenance"]["forward_passes"] == 24


def test_a11_disagreement_after_first_exposure_prevents_result_publication(
    compiler_source, tiny_checkpoint, tmp_path, monkeypatch,
):
    case = compiler_source
    reference, _ = tiny_checkpoint
    candidate = {**reference, "target_id": "a11-candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    run_id = enqueue_pair(case, reference, 2, candidate)
    actual = configured_paired_executor()

    def measure_then_withdraw(claim):
        outcome = actual(claim)
        with closing(FindingsRegistry(case.database)) as registry:
            registry.review(
                finding=case.finding, reviewer_id=case.reviewer,
                payload=FindingReviewRequest(disposition="disagree", rationale="Withdraw agreement after exposure"),
                key="a11-withdraw-before-publication",
            )
        return outcome

    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, measure_then_withdraw).execute(case.tenant, run_id)
    run = body(case.client.get(f"{URL}/{run_id}"), 200)
    assert run["status"] == "failed" and run["reason"] == "source_review_changed"
    assert "paired_result" not in run and run["execution"]["finished_at"]

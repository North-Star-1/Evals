"""The paired verification worker gates input access on an atomic claim."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from datetime import timezone
from functools import partial
from threading import Barrier, Event
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.paired_verification_worker import PairedVerificationWorker
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import NOW, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_verification_holdout import add_group, ledger, queue, subscribe


def enqueue(case, entry):
    active, _ = subscribe(case)
    receipt = queue(case, entry)
    event = body(case.client.get(receipt["status_url"]), 200)
    run_id, = event["runs"]
    return active, UUID(run_id)


def worker_for(case, store, executor):
    return PairedVerificationWorker(
        store, executor, clock=partial(case.clock.now, timezone.utc), memory_review=lambda _: None,
    )


def assert_committed_claim(case, claim, run_id):
    assert claim.run.id == run_id
    assert claim.plan.inputs
    rows = ledger(case.database)["verification_holdout_reservations"]
    assert rows
    committed = claim.execution.started_at.isoformat()
    assert {row["run_id"] for row in rows} == {str(run_id)}
    assert {row["exposed_at"] for row in rows} == {committed}
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "running"
    assert run["execution"]["id"] == str(claim.execution.id)


def test_configured_worker_executes_after_persisting_first_access(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    case.install_package = partial(case.install_package, edit_records=add_group)
    active, run_id = enqueue(case, entry)
    completed = Event()
    executions = []

    def run_pair(claim):
        assert_committed_claim(case, claim, run_id)
        assert claim.run.contract_digest == active["contract_digest"]
        assert claim.candidate.target_id == entry["target_id"]
        assert claim.reference_checkpoint_digest == active["source"]["checkpoint_digest"]
        assert claim.source_manifest_digest == active["source"]["manifest_digest"]
        executions.append(claim.execution.id)
        completed.set()

    app = create_app(
        token_service=case.tokens, db_path=case.database, inline_investigation_worker=False,
        paired_verification_executor=run_pair,
    )
    with TestClient(app, headers=case.client.headers):
        assert completed.wait(5)
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "failed" and run["reason"] == "missing_execution_provenance"
    assert len(executions) == 1 and run["execution"]["id"] == str(executions[0])
    assert run["execution"]["finished_at"]


def test_duplicate_workers_execute_exactly_once_across_connections(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    _, run_id = enqueue(case, entry)
    barrier, started, release = Barrier(2, timeout=5), Event(), Event()
    executions = []

    def run_pair(claim):
        assert_committed_claim(case, claim, run_id)
        executions.append(claim.execution.id)
        started.set()
        assert release.wait(5)

    def submit(worker):
        barrier.wait()
        return worker.execute(case.tenant, run_id)

    with closing(ControlPlaneStore(case.database)) as first, closing(ControlPlaneStore(case.database)) as second:
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(submit, worker_for(case, store, run_pair)) for store in (first, second)]
            try:
                assert started.wait(5)
                finished, _ = wait(futures, timeout=4, return_when=FIRST_COMPLETED)
                duplicate, = finished
                assert duplicate.result() is False
                assert first.finish_verification_execution(
                    case.tenant, run_id, uuid4(), now=case.clock.now(timezone.utc), failed=False,
                ) is False
            finally:
                release.set()
            assert sorted(future.result() for future in futures) == [False, True]
    with closing(ControlPlaneStore(case.database)) as restarted:
        assert worker_for(case, restarted, run_pair).execute(case.tenant, run_id) is False
    assert len(executions) == 1
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "failed" and run["reason"] == "missing_execution_provenance"
    assert run["execution"]["id"] == str(executions[0])


@pytest.mark.parametrize(("change", "reason"), [
    ("expire", "review_expired"),
    ("missing", "missing_source_evidence"),
    ("retire", "mechanistic_contract_inactive"),
    ("checkpoint", "checkpoint_integrity_unavailable"),
])
def test_stale_queued_run_never_reaches_executor(compiler_source, checkpoint, change, reason):
    case = compiler_source
    entry, _, weights = checkpoint
    active, run_id = enqueue(case, entry)
    before = ledger(case.database)["verification_holdout_reservations"]
    if change == "expire":
        case.clock.current = NOW
    elif change == "missing":
        case.archive_path.unlink()
    elif change == "retire":
        target = f"/v1/mechanistic-contracts/{active['id']}/versions/{active['version']}/retire"
        retired = body(post(case.client, target, {
            "expected_digest": active["contract_digest"],
        }, headers=case.reviewer_auth), 200)
        assert retired["status"] == "retired"
    else:
        weights.write_bytes(b"changed after queueing")

    executions = []
    with closing(ControlPlaneStore(case.database)) as store:
        worker = worker_for(case, store, executions.append)
        assert worker.run_once() is True
        assert worker.execute(case.tenant, run_id) is False
        assert worker.run_once() is False
    blocked = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert blocked["status"] == "rejected" and blocked["reason"] == reason
    assert "execution" not in blocked and executions == []
    assert ledger(case.database)["verification_holdout_reservations"] == before
    assert all(row["exposed_at"] is None for row in before)


def test_failed_executor_is_not_retried_after_first_access(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    _, run_id = enqueue(case, entry)
    executions = []

    def fail_after_access(claim):
        assert_committed_claim(case, claim, run_id)
        executions.append(claim.execution.id)
        raise RuntimeError("fixture failure")

    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, fail_after_access).execute(case.tenant, run_id) is True
    with closing(ControlPlaneStore(case.database)) as restarted:
        assert worker_for(case, restarted, fail_after_access).run_once() is False
        assert worker_for(case, restarted, fail_after_access).execute(case.tenant, run_id) is False
    assert len(executions) == 1
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "failed" and run["reason"] == "paired_execution_failed"
    assert run["execution"]["id"] == str(executions[0])
    assert all(row["exposed_at"] for row in ledger(case.database)["verification_holdout_reservations"])

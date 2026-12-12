"""Part 10 contracts for queue transactions, leases and isolated recovery.

These tests exercise the current file-backed SQLite control plane. They do not
claim to verify the proposed PostgreSQL deployment or GPU/compute isolation.
The supervisor test uses a real spawned inference process that never returns.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from multiprocessing import get_context
import sqlite3
from threading import Barrier, Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from backend.core import investigation_worker as worker_module
from backend.core.investigation_worker import InvestigationWorker, investigation_artifacts
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_observability import (
    EvidenceAdapter, deployment, registered_target,
)
from backend.tests.test_investigations_api import (
    TARGET_ID, comparison, create_investigation, save_plan, submit_run, wait_for_run,
)


def accepted(response):
    assert response.status_code == 202, response.text
    return response.json()


@pytest.fixture
def queued(deployment, comparison, tmp_path):
    with deployment(inline=False) as (client, _):
        tenant = client.get("/session").json()["tenant_id"]
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, comparison)
        receipt = accepted(submit_run(client, investigation, plan["version"], key="part-10-first"))
        run = client.get(receipt["status_url"]).json()
        assert run["status"] == "queued"
        assert run["observations"] == []
        assert run.get("attempts", []) == []
    return SimpleNamespace(
        path=tmp_path / "observability.db", tenant=tenant, investigation=investigation,
        scope=(tenant, investigation, receipt["run_id"]), receipt=receipt, plan=plan,
        targets=((tenant, TARGET_ID),),
    )


def freeze_storage_clock(monkeypatch, instant):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr("backend.core.storage.datetime", Clock)


def test_failed_submission_commit_leaves_neither_queued_run_nor_receipt(deployment, comparison, tmp_path):
    path = tmp_path / "observability.db"
    with deployment(inline=False) as (client, _):
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, comparison)
        with closing(sqlite3.connect(path)) as database, database:
            database.execute("""
                CREATE TRIGGER reject_submission_receipt BEFORE INSERT ON idempotency_records
                WHEN NEW.idempotency_key = 'part-10-atomic'
                BEGIN SELECT RAISE(ABORT, 'synthetic receipt commit failure'); END
            """)
        with pytest.raises(sqlite3.IntegrityError, match="synthetic receipt commit failure"):
            submit_run(client, investigation, plan["version"], key="part-10-atomic")
        with closing(sqlite3.connect(path)) as database, database:
            assert database.execute("SELECT COUNT(*) FROM investigation_runs").fetchone()[0] == 0
            assert database.execute(
                "SELECT COUNT(*) FROM idempotency_records WHERE idempotency_key='part-10-atomic'",
            ).fetchone()[0] == 0
            database.execute("DROP TRIGGER reject_submission_receipt")
        receipt = accepted(submit_run(client, investigation, plan["version"], key="part-10-atomic"))

    with deployment(inline=False) as (client, _):
        replay = accepted(submit_run(client, investigation, plan["version"], key="part-10-atomic"))
        assert replay == receipt
        saved = client.get(f"/investigations/{investigation}").json()
        assert [run["run_id"] for run in saved["runs"]] == [receipt["run_id"]]
        trace = client.get(receipt["trace_url"]).json()
        assert [span["operation"] for span in trace["spans"]] == ["submission"]


def test_queue_survives_api_restart_without_executing_inference(queued, deployment, monkeypatch):
    def unexpected_inference(*args, **kwargs):
        pytest.fail("An external-worker API must not execute queued inference")

    monkeypatch.setattr(EvidenceAdapter, "generate", unexpected_inference)
    with deployment(inline=False) as (client, _):
        replay = accepted(submit_run(
            client, queued.investigation, queued.plan["version"], key="part-10-first",
        ))
        assert replay == queued.receipt
        saved = client.get(replay["status_url"]).json()
        assert saved["status"] == "queued"
        assert saved["observations"] == []
        assert saved.get("attempts", []) == []


def test_two_independent_workers_cannot_claim_the_same_run(queued):
    barrier = Barrier(2)
    now = datetime.now(timezone.utc)

    def compete(store):
        barrier.wait(timeout=5)
        return store.claim_investigation_run(queued.targets, now=now)

    with closing(ControlPlaneStore(queued.path)) as first, closing(ControlPlaneStore(queued.path)) as second:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete, store) for store in (first, second)]
            claims = [future.result(timeout=10) for future in futures]
    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    scope, claimed = winners[0]
    assert scope == queued.scope
    with closing(ControlPlaneStore(queued.path)) as restarted:
        durable = restarted.get_investigation_run(*scope)
        assert durable["status"] == "running"
        assert durable["attempts"] == claimed["attempts"]
        assert len(durable["attempts"]) == 1
        assert restarted.claim_investigation_run(queued.targets, now=now) is None


def test_worker_never_calls_provider_before_claim_transaction_commits(queued, monkeypatch):
    calls = []
    original_generate = EvidenceAdapter.generate

    def generate(adapter, *, seed):
        calls.append((adapter.prompt, seed))
        return original_generate(adapter, seed=seed)

    monkeypatch.setattr(EvidenceAdapter, "generate", generate)
    with closing(sqlite3.connect(queued.path)) as database, database:
        database.execute("""
            CREATE TRIGGER reject_claim BEFORE UPDATE ON investigation_runs
            WHEN OLD.status='queued' AND NEW.status='running'
            BEGIN SELECT RAISE(ABORT, 'synthetic claim commit failure'); END
        """)
    service = registered_target(UUID(queued.tenant))
    with closing(ControlPlaneStore(queued.path)) as store, closing(service):
        worker = InvestigationWorker(store, investigation_artifacts(queued.path), service, expires_in_days=30)
        with pytest.raises(sqlite3.IntegrityError, match="synthetic claim commit failure"):
            worker.run_once()
        assert calls == []
        saved = store.get_investigation_run(*queued.scope)
        assert saved["status"] == "queued"
        assert saved.get("attempts", []) == []
        assert saved["observations"] == []
        with closing(sqlite3.connect(queued.path)) as database, database:
            database.execute("DROP TRIGGER reject_claim")
        assert worker.run_once()
        assert len(calls) == 2
        assert store.get_investigation_run(*queued.scope)["status"] == "succeeded"


@pytest.mark.parametrize("target_scope", ["empty", "wrong-tenant", "wrong-target"])
def test_claim_requires_an_approved_tenant_and_target_pair(queued, target_scope):
    scopes = {
        "empty": (), "wrong-tenant": ((str(uuid4()), TARGET_ID),),
        "wrong-target": ((queued.tenant, "not-approved-here"),),
    }
    with closing(ControlPlaneStore(queued.path)) as store:
        assert store.claim_investigation_run(scopes[target_scope], now=datetime.now(timezone.utc)) is None
        assert store.get_investigation_run(*queued.scope)["status"] == "queued"
        assert store.claim_investigation_run(queued.targets, now=datetime.now(timezone.utc)) is not None


def test_claims_use_queue_order_and_the_frozen_plan_budget(queued, deployment, comparison):
    with deployment(inline=False) as (client, _):
        newer = save_plan(client, queued.investigation, {
            **comparison, "resource_limit": {"max_runtime_seconds": 30},
        })
        second = accepted(submit_run(client, queued.investigation, newer["version"], key="part-10-second"))
    now = datetime.now(timezone.utc)
    with closing(ControlPlaneStore(queued.path)) as store:
        first_scope, first = store.claim_investigation_run(queued.targets, now=now)
        second_scope, later = store.claim_investigation_run(queued.targets, now=now)
        assert first_scope == queued.scope
        assert second_scope[-1] == second["run_id"]
        assert first["plan"] == queued.plan["plan"]
        for run, expected_seconds in ((first, 5), (later, 30)):
            attempt = run["attempts"][0]
            assert attempt["budget_seconds"] == expected_seconds
            assert datetime.fromisoformat(attempt["lease_expires_at"]) == now + timedelta(seconds=expected_seconds)


@pytest.mark.parametrize("limit", [{"max_cpu_seconds": 1}, {"max_memory_mb": 128}])
def test_inline_submission_rejects_limits_it_cannot_enforce(deployment, comparison, limit):
    with deployment(inline=True) as (client, _):
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, {
            **comparison, "resource_limit": {**comparison["resource_limit"], **limit},
        })
        response = submit_run(client, investigation, plan["version"], key="external-limits-required")
        assert response.status_code == 409, response.text
        assert "require EVALS_INVESTIGATION_WORKER=external" in response.text
        assert client.get(f"/investigations/{investigation}").json()["runs"] == []


@pytest.mark.parametrize("publication", ["before-expiry", "at-expiry", "after-expiry", "wrong-attempt", "foreign-tenant"])
def test_publication_is_fenced_by_attempt_tenant_and_lease(queued, monkeypatch, publication):
    now = datetime.now(timezone.utc)
    with closing(ControlPlaneStore(queued.path)) as store:
        scope, run = store.claim_investigation_run(queued.targets, now=now)
        attempt = run["attempts"][0]
        deadline = datetime.fromisoformat(attempt["lease_expires_at"])
        offsets = {"before-expiry": -1, "at-expiry": 0, "after-expiry": 1}
        instant = deadline + timedelta(microseconds=offsets[publication]) if publication in offsets else now
        freeze_storage_clock(monkeypatch, instant)
        supplied_attempt = "stale-attempt" if publication == "wrong-attempt" else attempt["attempt_id"]
        supplied_scope = (str(uuid4()), *scope[1:]) if publication == "foreign-tenant" else scope
        callbacks = []

        def publish(data):
            callbacks.append(True)
            data["observations"].append({"synthetic_measurement": 1})

        allowed = publication == "before-expiry"
        assert store.advance_investigation_attempt(supplied_scope, supplied_attempt, publish) is allowed
        saved = store.get_investigation_run(*scope)
        assert callbacks == ([True] if allowed else [])
        assert saved["observations"] == ([{"synthetic_measurement": 1}] if allowed else [])


def test_expiry_keeps_partial_evidence_and_never_automatically_retries_unknown_work(queued, monkeypatch):
    now = datetime.now(timezone.utc)
    freeze_storage_clock(monkeypatch, now)
    with closing(ControlPlaneStore(queued.path)) as store:
        scope, run = store.claim_investigation_run(queued.targets, now=now)
        attempt = run["attempts"][0]
        partial = {"input_id": "addition", "condition": "baseline", "score": 1, "attempt_id": attempt["attempt_id"]}
        assert store.advance_investigation_attempt(scope, attempt["attempt_id"], lambda data: data["observations"].append(partial))
        deadline = datetime.fromisoformat(attempt["lease_expires_at"])
        store.reconcile_expired_investigation_leases(now=deadline - timedelta(microseconds=1))
        assert store.get_investigation_run(*scope)["status"] == "running"
        store.reconcile_expired_investigation_leases(now=deadline)

    with closing(ControlPlaneStore(queued.path)) as restarted:
        interrupted = restarted.get_investigation_run(*scope)
        assert interrupted["status"] == interrupted["attempts"][0]["status"] == "interrupted"
        assert interrupted["attempts"][0]["completion"] == "unknown"
        assert interrupted["observations"] == [partial]
        assert interrupted["outcome"] == "inconclusive"
        assert "completion is unknown" in interrupted["error"]
        assert datetime.fromisoformat(interrupted["finished_at"]) == deadline
        restarted.reconcile_expired_investigation_leases(now=deadline + timedelta(hours=1))
        assert restarted.get_investigation_run(*scope) == interrupted
        assert restarted.claim_investigation_run(queued.targets, now=deadline) is None
        assert not restarted.advance_investigation_attempt(scope, attempt["attempt_id"], lambda _: pytest.fail("Late result accepted"))


@pytest.mark.parametrize("terminal_status", ["succeeded", "failed"])
def test_terminal_worker_results_survive_restart_and_reject_duplicate_execution(queued, deployment, terminal_status):
    class FailingAdapter(EvidenceAdapter):
        def generate(self, *, seed):
            raise RuntimeError("Synthetic provider failure")

    adapter = FailingAdapter if terminal_status == "failed" else EvidenceAdapter
    service = registered_target(UUID(queued.tenant), adapter)
    with closing(ControlPlaneStore(queued.path)) as store, closing(service):
        worker = InvestigationWorker(store, investigation_artifacts(queued.path), service, expires_in_days=30)
        assert worker.run_once()
        assert not worker.run_once()
        saved = store.get_investigation_run(*queued.scope)
        assert saved["status"] == saved["attempts"][0]["status"] == terminal_status
        attempt = saved["attempts"][0]
        assert datetime.fromisoformat(attempt["finished_at"]) >= datetime.fromisoformat(attempt["started_at"])
        assert len(saved["observations"]) == 2
        assert attempt["consumed_runtime_seconds"] >= 0
        if terminal_status == "failed":
            assert saved["outcome"] == "inconclusive"
            assert all(arm["score"] is None and arm["missing_reason"] for arm in saved["observations"])
        assert not store.advance_investigation_attempt(
            queued.scope, attempt["attempt_id"], lambda _: pytest.fail("Terminal result overwritten"),
        )
        store.interrupt_investigation_attempt(queued.scope, attempt["attempt_id"], now=datetime.now(timezone.utc))
        assert store.get_investigation_run(*queued.scope) == saved

    with deployment(inline=False) as (client, _):
        reopened = wait_for_run(client, queued.receipt["status_url"], expected_status=terminal_status)
        assert reopened["attempts"] == saved["attempts"]
        assert [{key: value for key, value in arm.items() if key != "output"}
                for arm in reopened["observations"]] == saved["observations"]
        assert [arm["output"] for arm in reopened["observations"]] == (
            [None, None] if terminal_status == "failed" else [{"text": "4"}, {"text": "5"}]
        )
        assert accepted(submit_run(client, queued.investigation, queued.plan["version"], key="part-10-first")) == queued.receipt


def execute_stalled_claim(database, scope, attempt_id, inference_started):
    """Real inference child: publish one arm, then ignore all cooperative limits."""
    class StallingAdapter(EvidenceAdapter):
        def generate(self, *, seed):
            if self.prompt.startswith("I think"):
                inference_started.set()
                Event().wait()
            return super().generate(seed=seed)

    service = registered_target(UUID(scope[0]), StallingAdapter)
    with closing(ControlPlaneStore(database)) as store, closing(service):
        run = store.get_investigation_run(*scope)
        assert run["attempts"][0]["attempt_id"] == attempt_id
        worker = InvestigationWorker(store, investigation_artifacts(database), service, expires_in_days=30)
        worker.execute(scope, run)


def test_supervisor_kills_uncooperative_inference_then_restart_allows_only_deliberate_rerun(
    queued, deployment, monkeypatch,
):
    context = get_context("spawn")
    started = context.Event()
    children, exit_codes = [], []
    store = ControlPlaneStore(queued.path)
    service = registered_target(UUID(queued.tenant))
    worker = InvestigationWorker(store, investigation_artifacts(queued.path), service, expires_in_days=30)
    original_claim = worker.claim
    claims = []

    def claim_once():
        if claims:
            raise KeyboardInterrupt
        claims.append(True)
        return original_claim()

    class SupervisedChild:
        def __init__(self, child):
            self.child = child

        def __getattr__(self, name):
            return getattr(self.child, name)

        def close(self):
            exit_codes.append(self.child.exitcode)
            self.child.close()

    class RealProcesses:
        def Process(self, *, target, args):
            assert target is worker_module.execute_claim
            child = context.Process(target=execute_stalled_claim, args=(*args, started))
            supervised = SupervisedChild(child)
            children.append(supervised)
            return supervised

    monkeypatch.setenv("EVALS_DB_PATH", str(queued.path))
    monkeypatch.setattr(worker, "claim", claim_once)
    monkeypatch.setattr(worker_module, "configured_worker", lambda _: worker)
    monkeypatch.setattr(worker_module, "get_context", lambda method: RealProcesses())
    try:
        worker_module.main()
    finally:
        for child in children:
            try:
                if child.is_alive():
                    child.kill()
                    child.join(timeout=5)
                child.close()
            except ValueError:  # The supervisor already closed the child handle.
                pass
    assert started.is_set(), "Inference child never reached the blocking second arm"
    assert len(exit_codes) == 1 and exit_codes[0] not in {None, 0}

    with deployment(inline=False) as (client, _):
        interrupted = wait_for_run(client, queued.receipt["status_url"], expected_status="interrupted")
        assert interrupted["attempts"][0]["completion"] == "unknown"
        interrupted_attempt = interrupted["attempts"][0]
        assert interrupted_attempt["budget_seconds"] == 5
        assert interrupted_attempt["stop_reason"] == "runtime_budget_exhausted"
        assert interrupted_attempt["consumed_runtime_seconds"] >= 5
        assert interrupted_attempt["resource_usage"]["peak_memory_bytes"] > 0
        assert datetime.fromisoformat(interrupted_attempt["finished_at"]) >= datetime.fromisoformat(
            interrupted_attempt["lease_expires_at"],
        )
        assert [arm["condition"] for arm in interrupted["observations"]] == ["baseline"]
        assert interrupted["observations"][0]["output"] == {"text": "4"}
        assert accepted(submit_run(client, queued.investigation, queued.plan["version"], key="part-10-first")) == queued.receipt
        rerun = accepted(submit_run(
            client, queued.investigation, queued.plan["version"], key="part-10-intentional-retry",
            source_run_id=queued.receipt["run_id"],
        ))
        assert rerun["run_id"] != queued.receipt["run_id"]

    with closing(ControlPlaneStore(queued.path)) as restarted, closing(registered_target(UUID(queued.tenant))) as service:
        recovered_worker = InvestigationWorker(restarted, investigation_artifacts(queued.path), service, expires_in_days=30)
        assert recovered_worker.run_once()
        assert not recovered_worker.run_once()
        recovered = restarted.get_investigation_run(queued.tenant, queued.investigation, rerun["run_id"])
        assert recovered["status"] == "succeeded"
        assert recovered["source_run_id"] == queued.receipt["run_id"]
        assert recovered["plan_version"] == interrupted["plan_version"]
        assert recovered["attempts"][0]["attempt_id"] != interrupted["attempts"][0]["attempt_id"]
        assert recovered["attempts"][0]["budget_seconds"] == interrupted_attempt["budget_seconds"]
        locators = [(arm["input_id"], arm["repetition"], arm["condition"]) for arm in recovered["observations"]]
        assert len(locators) == len(set(locators)) == 2
        assert restarted.get_investigation_run(*queued.scope)["observations"] == [
            {key: value for key, value in arm.items() if key != "output"}
            for arm in interrupted["observations"]
        ]


def consume_cpu():
    while True:
        sum(range(10000))


def consume_memory():
    retained = bytearray(160 * 1024 * 1024)
    Event().wait()
    return len(retained)


@pytest.mark.parametrize(
    ("target", "limits", "expected_reason"),
    [(consume_cpu, {"max_cpu_seconds": 1}, "cpu_budget_exhausted"),
     (consume_memory, {"max_memory_mb": 128}, "memory_budget_exhausted")],
)
def test_supervisor_enforces_compute_limits_outside_uncooperative_model_code(target, limits, expected_reason):
    child = get_context("spawn").Process(target=target)
    child.start()
    try:
        reason, usage = worker_module.supervise_inference(child, datetime.now(timezone.utc) + timedelta(seconds=15), limits)
        assert reason == expected_reason
        assert not child.is_alive()
        assert child.exitcode not in {None, 0}
        assert usage["measurement"] == "sampled_process_tree"
        if target is consume_cpu:
            assert usage["cpu_seconds"] >= 1
        else:
            assert usage["peak_memory_bytes"] >= 128 * 1024 * 1024
    finally:
        if child.is_alive():
            child.kill()
            child.join(timeout=5)
        child.close()


@pytest.mark.parametrize("failure_stage", ["construct", "start"])
def test_inference_startup_failure_is_persisted_instead_of_stranding_running_job(
    queued, deployment, monkeypatch, failure_stage,
):
    store = ControlPlaneStore(queued.path)
    service = registered_target(UUID(queued.tenant))
    worker = InvestigationWorker(store, investigation_artifacts(queued.path), service, expires_in_days=30)
    original_claim = worker.claim
    claims = []

    def claim_once():
        if claims:
            raise KeyboardInterrupt
        claims.append(True)
        return original_claim()

    class FailedStart:
        pid = None

        def start(self):
            raise RuntimeError("Synthetic OS process-start failure")

        def close(self):
            pass

    monkeypatch.setenv("EVALS_DB_PATH", str(queued.path))
    monkeypatch.setattr(worker, "claim", claim_once)
    monkeypatch.setattr(worker_module, "configured_worker", lambda _: worker)
    def make_process(**kwargs):
        if failure_stage == "construct":
            raise RuntimeError("Synthetic OS process-construction failure")
        return FailedStart()

    monkeypatch.setattr(worker_module, "get_context", lambda _: SimpleNamespace(Process=make_process))
    worker_module.main()
    with deployment(inline=False) as (client, _):
        saved = wait_for_run(client, queued.receipt["status_url"], expected_status="interrupted")
        assert saved["observations"] == []
        assert saved["attempts"][0]["completion"] == "unknown"
        assert saved["attempts"][0]["stop_reason"] == "worker_process_failed"

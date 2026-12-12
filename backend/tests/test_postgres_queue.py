"""Live PostgreSQL contracts; set EVALS_TEST_POSTGRES_DSN to a disposable DB.

Each case creates its own schema. Artifact bytes use an in-memory double; these
tests verify PostgreSQL transactions and restarts, not S3 durability.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import os
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.core.investigation_worker import InvestigationWorker
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_observability import registered_target
from backend.tests.test_investigations_api import comparison, create_investigation, save_plan, submit_run
from backend.tests.test_investigation_findings import body, finding_payload, post


@pytest.fixture
def postgres():
    dsn = os.environ.get("EVALS_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set EVALS_TEST_POSTGRES_DSN for live PostgreSQL verification")
    psycopg = pytest.importorskip("psycopg")
    from psycopg.conninfo import make_conninfo
    from psycopg import sql

    schema = "evals_test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    database = make_conninfo(dsn, options=f"-csearch_path={schema}")
    # Use a URL so the application chooses PostgreSQL rather than a file path.
    from urllib.parse import urlencode
    separator = "&" if "?" in dsn else "?"
    database_url = dsn + separator + urlencode({"options": f"-csearch_path={schema}"})
    tenant, author, reviewer = uuid4(), uuid4(), uuid4()
    tokens = TokenService(signing_secret="postgres-part-ten-test-only-secret")
    artifacts = ArtifactStore()

    def headers(owner, actor, role):
        return {"Authorization": "Bearer " + tokens.issue_actor_token(owner, actor, role)}

    @contextmanager
    def open_api():
        app = create_app(
            db_path=database_url, token_service=tokens, artifact_store=artifacts,
            forensics_service=registered_target(tenant), inline_investigation_worker=False,
        )
        with TestClient(app, headers=headers(tenant, author, Role.DEVELOPER)) as client:
            yield SimpleNamespace(
                client=client, tenant=str(tenant), author_id=str(author), reviewer_id=str(reviewer),
                reviewer=headers(tenant, reviewer, Role.REVIEWER),
                foreign=headers(uuid4(), uuid4(), Role.REVIEWER),
            )

    try:
        yield SimpleNamespace(
            open_api=open_api, database=database_url, connect_dsn=database,
            tenant=tenant, artifacts=artifacts,
        )
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def queue(postgres, comparison):
    with postgres.open_api() as work:
        investigation = create_investigation(work.client)["id"]
        plan = save_plan(work.client, investigation, comparison)
        receipt = body(submit_run(work.client, investigation, plan["version"], key="pg-submit"), 202)
    return investigation, plan, receipt


def test_postgres_claim_is_unique_across_connections_and_keeps_frozen_budget(postgres, comparison):
    investigation, plan, receipt = queue(postgres, comparison)
    barrier = Barrier(2)

    def claim(store):
        barrier.wait(timeout=5)
        return store.claim_investigation_run(((str(postgres.tenant), "synthetic-behavior"),), now=datetime.now(timezone.utc))

    with closing(ControlPlaneStore(postgres.database)) as first, closing(ControlPlaneStore(postgres.database)) as second:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, store) for store in (first, second)]
            claims = [future.result(timeout=10) for future in futures]
        winners = [item for item in claims if item is not None]
        assert len(winners) == 1
        scope, run = winners[0]
        assert scope == (str(postgres.tenant), investigation, receipt["run_id"])
        assert run["plan"] == plan["plan"]
        assert len(run["attempts"]) == 1
        attempt = run["attempts"][0]
        assert attempt["resource_limit"] == plan["plan"]["resource_limit"]
        deadline = datetime.fromisoformat(attempt["lease_expires_at"])
        first.reconcile_expired_investigation_leases(now=deadline)
        assert not first.advance_investigation_attempt(scope, attempt["attempt_id"], lambda _: pytest.fail("Stale write"))
        saved = second.get_investigation_run(*scope)
        assert saved["status"] == "interrupted"
        assert saved["attempts"][0]["completion"] == "unknown"


def test_postgres_run_and_submission_receipt_commit_atomically(postgres, comparison):
    import psycopg

    with postgres.open_api() as work:
        investigation = create_investigation(work.client)["id"]
        plan = save_plan(work.client, investigation, comparison)
        with psycopg.connect(postgres.connect_dsn, autocommit=True) as database:
            database.execute("""
                CREATE FUNCTION reject_receipt() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN IF NEW.idempotency_key='pg-submit' THEN
                    RAISE EXCEPTION 'synthetic PostgreSQL receipt failure';
                END IF; RETURN NEW; END $$;
                CREATE TRIGGER fail_receipt BEFORE INSERT ON idempotency_records
                FOR EACH ROW EXECUTE FUNCTION reject_receipt();
            """)
        with pytest.raises(psycopg.errors.RaiseException, match="synthetic PostgreSQL receipt failure"):
            submit_run(work.client, investigation, plan["version"], key="pg-submit")
        with psycopg.connect(postgres.connect_dsn, autocommit=True) as database:
            assert database.execute("SELECT COUNT(*) FROM investigation_runs").fetchone()[0] == 0
            assert database.execute("SELECT COUNT(*) FROM idempotency_records WHERE idempotency_key='pg-submit'").fetchone()[0] == 0
            database.execute("DROP TRIGGER fail_receipt ON idempotency_records")
        receipt = body(submit_run(work.client, investigation, plan["version"], key="pg-submit"), 202)
    with postgres.open_api() as work:
        assert body(submit_run(work.client, investigation, plan["version"], key="pg-submit"), 202) == receipt


def test_postgres_restart_preserves_evidence_findings_filters_and_trace_export(postgres, comparison):
    investigation, plan, receipt = queue(postgres, comparison)
    service = registered_target(postgres.tenant)
    with closing(ControlPlaneStore(postgres.database)) as store, closing(service):
        worker = InvestigationWorker(store, postgres.artifacts, service, expires_in_days=30)
        assert worker.run_once()
        assert not worker.run_once()

    with postgres.open_api() as work:
        run = body(work.client.get(receipt["status_url"]), 200)
        assert run["status"] == "succeeded"
        assert len(run["observations"]) == 2
        trace = body(work.client.get(run["trace_url"]), 200)
        assert trace["missing_expected_spans"] == []
        assert trace["integrity_errors"] == []
        finding = finding_payload(work, None, run)
        revision = body(post(work.client, "/findings", finding), 201)
        review_url = f"/findings/{finding['id']}/revisions/1/reviews"
        review = body(post(work.client, review_url, {
            "disposition": "agree", "rationale": "Verified both retained measurements.",
        }, headers=work.reviewer), 201)

    with postgres.open_api() as work:
        history = body(work.client.get(f"/findings/{finding['id']}"), 200)
        assert history["revisions"][0]["reviews"] == [review]
        evidence = body(work.client.get(revision["evidence_url"]), 200)
        assert {arm["availability"] for arm in evidence["claims"][0]["measurements"]} == {"available"}
        assert work.client.get(revision["evidence_url"], headers=work.foreign).status_code in {403, 404}
        matching = body(work.client.get("/investigations", params={
            "model_revision": "a" * 40, "operation": "behavioral", "outcome": "measured_effect",
        }), 200)
        assert [item["last_run_id"] for item in matching] == [receipt["run_id"]]
        assert body(work.client.get("/investigations", params={"model_revision": "b" * 40}), 200) == []

    now = datetime.now(timezone.utc)
    with closing(ControlPlaneStore(postgres.database)) as store:
        pending = store.pending_investigation_trace_exports(now=now)
        assert len(pending) == 1
        scope, trace = pending[0]
        store.mark_investigation_trace_exported(scope, "delivered", now=now)
        assert store.pending_investigation_trace_exports(now=now) == []
        store.purge_expired_investigation_traces(now=now + timedelta(days=31))
        saved = store.get_investigation_run(*scope)
        assert saved["_trace"]["spans"] == []
        assert saved["_trace"]["expired"] is True

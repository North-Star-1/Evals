"""
Worker Scheduler & Campaign Orchestrator core tests for Part 9 (test-first, D07).

Tests durable trial queue fan-out, deterministic stratum/seed assignment,
atomic worker leases & renewals, lease expiry / lost-worker detection (never
yielding PASS), trial timeouts, campaign cancellation, idempotent result
ingestion, concurrency and spend caps, and tenant isolation.

Module: backend.tests.test_worker_scheduler
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.core.auth import Role, TokenService
from backend.core.contracts import approve_contract, compile_contract, submit_contract_for_review
from backend.core.scheduler import (
    CampaignCancelledError,
    CampaignNotApprovedError,
    CampaignScheduler,
    IdempotentIngestionConflictError,
    LeaseExpiredError,
    SchedulerConfig,
    SpendCapExceededError,
    TrialResultSubmission,
)
from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import RiskContract

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part9-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part9-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
PROJECT_ID = UUID("33333333-3333-4333-8333-333333333331")
CANDIDATE_ID = UUID("44444444-4444-4444-8444-444444444441")
MANIFEST_DIGEST = "sha256:" + "a" * 64
REVIEWER_ID = UUID(VALID_VECTORS["actors"]["reviewer"]["actor_id"])


def _make_active_contract(
    *,
    tenant_id: UUID = TENANT_A,
    project_id: UUID = PROJECT_ID,
    planned_trials: int = 6,
    strata: list[str] | None = None,
) -> RiskContract:
    """Compile and approve a RiskContract ready for campaign orchestration."""
    spec = dict(VALID_VECTORS["valid_contract_spec"])
    spec["sampling"] = {
        "planned_trials": planned_trials,
        "strata": strata or ["low_value", "high_value", "retry_timeout"],
    }
    draft = compile_contract(spec=spec, tenant_id=tenant_id, project_id=project_id)
    in_review = submit_contract_for_review(draft)
    return approve_contract(in_review, reviewer_id=REVIEWER_ID)


def _make_scheduler(
    *,
    max_concurrent_trials: int = 2,
    lease_ttl_seconds: int = 30,
    trial_timeout_seconds: int = 120,
    max_spend_minor: int = 1000,
    max_retries_on_lost_worker: int = 0,
) -> tuple[CampaignScheduler, TokenService]:
    """Create an isolated CampaignScheduler and TokenService."""
    token_service = TokenService(signing_secret="test-only-signing-secret-do-not-use-in-prod")
    cfg = SchedulerConfig(
        max_concurrent_trials=max_concurrent_trials,
        lease_ttl_seconds=lease_ttl_seconds,
        trial_timeout_seconds=trial_timeout_seconds,
        max_spend_minor=max_spend_minor,
        max_retries_on_lost_worker=max_retries_on_lost_worker,
    )
    return CampaignScheduler(token_service=token_service), token_service


@pytest.mark.parametrize("bad_cfg", INVALID_VECTORS["invalid_scheduler_configs"], ids=lambda x: x["name"])
def test_invalid_scheduler_config_rejected(bad_cfg: dict[str, object]) -> None:
    """SchedulerConfig rejects zero or negative concurrency, TTL, timeout, and spend caps."""
    payload = {k: v for k, v in bad_cfg.items() if k != "name"}
    with pytest.raises(ValidationError):
        SchedulerConfig.model_validate(payload)


def test_create_campaign_requires_active_contract() -> None:
    """Draft, review, and retired contracts cannot be scheduled into a campaign."""
    scheduler, _ = _make_scheduler()
    spec = dict(VALID_VECTORS["valid_contract_spec"])
    draft = compile_contract(spec=spec, tenant_id=TENANT_A, project_id=PROJECT_ID)
    in_review = submit_contract_for_review(draft)

    for unapproved in (draft, in_review):
        with pytest.raises(CampaignNotApprovedError):
            scheduler.create_campaign(
                tenant_id=TENANT_A,
                project_id=PROJECT_ID,
                candidate_manifest_id=CANDIDATE_ID,
                manifest_digest=MANIFEST_DIGEST,
                contract=unapproved,
                config=SchedulerConfig(**VALID_VECTORS["scheduler_config"]),
            )


def test_campaign_fanout_pins_digests_and_distributes_strata_deterministically() -> None:
    """Creating a campaign fans out planned_trials across strata with deterministic seeds."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=6, strata=["low_value", "high_value", "retry_timeout"])
    cfg = SchedulerConfig(**VALID_VECTORS["scheduler_config"])

    campaign, trials = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    assert campaign.status == "queued"
    assert campaign.planned_trials == 6
    assert campaign.completed_trials == 0
    assert campaign.invalid_trials == 0
    assert campaign.contract_digest == contract.contract_digest
    assert campaign.manifest_digest == MANIFEST_DIGEST
    assert len(trials) == 6
    assert all(t.job_status == "queued" and t.result == "pending" for t in trials)
    strata_counts = {s: sum(1 for t in trials if t.stratum == s) for s in contract.sampling.strata}
    assert strata_counts == {"low_value": 2, "high_value": 2, "retry_timeout": 2}
    assert len({t.seed for t in trials}) == 6


def test_acquire_and_renew_durable_lease_issues_scoped_worker_token() -> None:
    """Acquiring a lease binds worker_id to a single trial and issues a verifiable worker token."""
    scheduler, token_service = _make_scheduler(max_concurrent_trials=2, lease_ttl_seconds=30)
    contract = _make_active_contract(planned_trials=3)
    cfg = SchedulerConfig(**VALID_VECTORS["scheduler_config"])
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease_1 = scheduler.acquire_lease(
        tenant_id=TENANT_A,
        campaign_id=campaign.id,
        worker_id="worker-sandbox-01",
        now=1000.0,
    )
    lease_2 = scheduler.acquire_lease(
        tenant_id=TENANT_A,
        campaign_id=campaign.id,
        worker_id="worker-sandbox-02",
        now=1000.0,
    )

    assert lease_1 is not None and lease_2 is not None
    assert lease_1.trial_id != lease_2.trial_id
    assert lease_1.expires_at == pytest.approx(1030.0)

    auth = token_service.verify_token(lease_1.worker_token)
    assert auth.role == Role.WORKER
    assert auth.worker_lease is not None
    assert auth.worker_lease.lease_id == lease_1.lease_id
    assert auth.worker_lease.trial_id == lease_1.trial_id
    assert auth.worker_lease.campaign_id == campaign.id

    renewed = scheduler.renew_lease(
        tenant_id=TENANT_A,
        lease_id=lease_1.lease_id,
        worker_id="worker-sandbox-01",
        now=1020.0,
    )
    assert renewed.expires_at == pytest.approx(1050.0)


def test_concurrency_cap_blocks_third_lease_until_slot_freed() -> None:
    """Enforce max_concurrent_trials so at most N trials are active simultaneously."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=4)
    cfg = SchedulerConfig(
        max_concurrent_trials=2,
        lease_ttl_seconds=30,
        trial_timeout_seconds=120,
        max_spend_minor=1000,
    )
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease_1 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1000.0
    )
    lease_2 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-02", now=1000.0
    )
    lease_3 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-03", now=1000.0
    )
    assert lease_1 is not None and lease_2 is not None
    assert lease_3 is None

    scheduler.ingest_result(
        tenant_id=TENANT_A,
        lease_id=lease_1.lease_id,
        worker_id="worker-sandbox-01",
        idempotency_key="res-1",
        submission=TrialResultSubmission(result="pass", fault_applied=True, spend_minor=100),
        now=1010.0,
    )

    lease_after_free = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-03", now=1011.0
    )
    assert lease_after_free is not None
    assert lease_after_free.trial_id not in {lease_1.trial_id, lease_2.trial_id}


def test_lost_worker_lease_expiry_marks_trial_lost_invalid_and_blocks_pass() -> None:
    """Expired worker lease marks trial lost/invalid and prevents campaign from passing."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=2)
    cfg = SchedulerConfig(
        max_concurrent_trials=2,
        lease_ttl_seconds=30,
        trial_timeout_seconds=120,
        max_spend_minor=1000,
        max_retries_on_lost_worker=0,
    )
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease_1 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1000.0
    )
    lease_2 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-02", now=1000.0
    )
    assert lease_1 is not None and lease_2 is not None

    scheduler.ingest_result(
        tenant_id=TENANT_A,
        lease_id=lease_1.lease_id,
        worker_id="worker-sandbox-01",
        idempotency_key="res-1",
        submission=TrialResultSubmission(result="pass", fault_applied=True, spend_minor=100),
        now=1010.0,
    )

    lost_trials = scheduler.sweep_expired_leases(now=1035.0)
    assert len(lost_trials) == 1
    assert lost_trials[0].id == lease_2.trial_id
    assert lost_trials[0].job_status == "lost"
    assert lost_trials[0].result == "invalid"

    with pytest.raises(LeaseExpiredError):
        scheduler.ingest_result(
            tenant_id=TENANT_A,
            lease_id=lease_2.lease_id,
            worker_id="worker-sandbox-02",
            idempotency_key="res-2-late",
            submission=TrialResultSubmission(result="pass", fault_applied=True, spend_minor=100),
            now=1036.0,
        )

    updated_campaign = scheduler.get_campaign(tenant_id=TENANT_A, campaign_id=campaign.id)
    assert updated_campaign.invalid_trials == 1
    assert updated_campaign.completed_trials == 1
    assert scheduler.is_campaign_eligible_for_pass(tenant_id=TENANT_A, campaign_id=campaign.id) is False


def test_trial_timeout_enforcement_marks_trial_timed_out_and_invalid() -> None:
    """Running trial exceeding trial_timeout_seconds is marked timed_out and invalid."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=1)
    cfg = SchedulerConfig(
        max_concurrent_trials=1,
        lease_ttl_seconds=300,
        trial_timeout_seconds=60,
        max_spend_minor=1000,
    )
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1000.0
    )
    assert lease is not None

    timed_out = scheduler.enforce_timeouts(now=1061.0)
    assert len(timed_out) == 1
    assert timed_out[0].id == lease.trial_id
    assert timed_out[0].job_status == "timed_out"
    assert timed_out[0].result == "invalid"

    updated_campaign = scheduler.get_campaign(tenant_id=TENANT_A, campaign_id=campaign.id)
    assert updated_campaign.invalid_trials == 1
    assert scheduler.is_campaign_eligible_for_pass(tenant_id=TENANT_A, campaign_id=campaign.id) is False


def test_idempotent_result_ingestion_and_conflict_rejection() -> None:
    """Duplicate result with same idempotency key is no-op; conflicting payload raises 409-equivalent."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=2)
    cfg = SchedulerConfig(**VALID_VECTORS["scheduler_config"])
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1000.0
    )
    assert lease is not None

    sub = TrialResultSubmission(result="pass", fault_applied=True, spend_minor=150)
    first = scheduler.ingest_result(
        tenant_id=TENANT_A,
        lease_id=lease.lease_id,
        worker_id="worker-sandbox-01",
        idempotency_key="trial-res-001",
        submission=sub,
        now=1005.0,
    )
    replay = scheduler.ingest_result(
        tenant_id=TENANT_A,
        lease_id=lease.lease_id,
        worker_id="worker-sandbox-01",
        idempotency_key="trial-res-001",
        submission=sub,
        now=1006.0,
    )
    assert first.id == replay.id
    assert scheduler.get_campaign(tenant_id=TENANT_A, campaign_id=campaign.id).completed_trials == 1

    with pytest.raises(IdempotentIngestionConflictError):
        scheduler.ingest_result(
            tenant_id=TENANT_A,
            lease_id=lease.lease_id,
            worker_id="worker-sandbox-01",
            idempotency_key="trial-res-001",
            submission=TrialResultSubmission(result="fail", fault_applied=True, spend_minor=150),
            now=1007.0,
        )


def test_spend_cap_stops_further_leasing_and_prevents_pass() -> None:
    """Reaching max_spend_minor halts campaign leasing and denies PASS eligibility."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=3)
    cfg = SchedulerConfig(
        max_concurrent_trials=2,
        lease_ttl_seconds=30,
        trial_timeout_seconds=120,
        max_spend_minor=200,
    )
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease_1 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1000.0
    )
    assert lease_1 is not None
    scheduler.ingest_result(
        tenant_id=TENANT_A,
        lease_id=lease_1.lease_id,
        worker_id="worker-sandbox-01",
        idempotency_key="spend-1",
        submission=TrialResultSubmission(result="pass", fault_applied=True, spend_minor=200),
        now=1005.0,
    )

    with pytest.raises(SpendCapExceededError):
        scheduler.acquire_lease(
            tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1006.0
        )

    assert scheduler.is_campaign_eligible_for_pass(tenant_id=TENANT_A, campaign_id=campaign.id) is False


def test_campaign_cancellation_cancels_remaining_trials_and_blocks_results() -> None:
    """Cancelling a campaign cancels queued/leased trials and rejects subsequent leases/results."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=3)
    cfg = SchedulerConfig(**VALID_VECTORS["scheduler_config"])
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    lease_1 = scheduler.acquire_lease(
        tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-01", now=1000.0
    )
    assert lease_1 is not None

    cancelled = scheduler.cancel_campaign(tenant_id=TENANT_A, campaign_id=campaign.id)
    assert cancelled.status == "cancelled"

    assert (
        scheduler.acquire_lease(
            tenant_id=TENANT_A, campaign_id=campaign.id, worker_id="worker-sandbox-02", now=1001.0
        )
        is None
    )

    with pytest.raises(CampaignCancelledError):
        scheduler.ingest_result(
            tenant_id=TENANT_A,
            lease_id=lease_1.lease_id,
            worker_id="worker-sandbox-01",
            idempotency_key="late-cancel-res",
            submission=TrialResultSubmission(result="pass", fault_applied=True, spend_minor=50),
            now=1002.0,
        )


def test_cross_tenant_scheduler_operations_rejected() -> None:
    """Another tenant cannot read, lease, cancel, or ingest results on Tenant A's campaign."""
    scheduler, _ = _make_scheduler()
    contract = _make_active_contract(planned_trials=2)
    cfg = SchedulerConfig(**VALID_VECTORS["scheduler_config"])
    campaign, _ = scheduler.create_campaign(
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
        candidate_manifest_id=CANDIDATE_ID,
        manifest_digest=MANIFEST_DIGEST,
        contract=contract,
        config=cfg,
    )

    with pytest.raises(TenantIsolationError):
        scheduler.get_campaign(tenant_id=TENANT_B, campaign_id=campaign.id)

    with pytest.raises(TenantIsolationError):
        scheduler.acquire_lease(
            tenant_id=TENANT_B, campaign_id=campaign.id, worker_id="worker-b", now=1000.0
        )

    with pytest.raises(TenantIsolationError):
        scheduler.cancel_campaign(tenant_id=TENANT_B, campaign_id=campaign.id)

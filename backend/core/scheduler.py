"""
Worker Scheduler & Campaign Orchestrator for EVALS (Part 9, D07).

Provides durable trial queue fan-out, atomic worker leases and renewals,
lost-worker lease expiry detection, trial timeout enforcement, campaign
cancellation, idempotent result ingestion, concurrency and spend caps,
and tenant isolation. A lost worker or incomplete campaign never yields PASS.

Module: backend.core.scheduler
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import threading
import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field

from backend.core.auth import TokenService
from backend.core.tenancy import TenantContext, assert_tenant_scope
from backend.schemas.entities import (
    Campaign,
    Evidence,
    LedgerEntry,
    RiskContract,
    SafeRef,
    Sha256Digest,
    StrictModel,
    Trial,
)


class SchedulerError(Exception):
    """Base error for campaign scheduling and worker lease operations."""


class CampaignNotApprovedError(SchedulerError):
    """Raised when attempting to schedule a campaign on a non-active contract."""


class CampaignNotFoundError(SchedulerError):
    """Raised when a referenced campaign or trial does not exist."""


class LeaseExpiredError(SchedulerError):
    """Raised when a worker lease is expired, revoked, or no longer active."""


class ConcurrencyCapExceededError(SchedulerError):
    """Raised when active leased/running trials reach the configured concurrency cap."""


class SpendCapExceededError(SchedulerError):
    """Raised when campaign spend reaches or exceeds max_spend_minor."""


class CampaignCancelledError(SchedulerError):
    """Raised when operating on a cancelled campaign."""


class IdempotentIngestionConflictError(SchedulerError):
    """Raised when an idempotency key is reused with a conflicting trial result payload."""


class SchedulerConfig(StrictModel):
    """Validated concurrency, lease, timeout, and spend-cap configuration."""

    max_concurrent_trials: Annotated[int, Field(ge=1, le=10000)] = 4
    lease_ttl_seconds: Annotated[int, Field(ge=1, le=86400)] = 30
    trial_timeout_seconds: Annotated[int, Field(ge=1, le=86400)] = 300
    max_spend_minor: Annotated[int, Field(ge=0)] = 100_000
    max_retries_on_lost_worker: Annotated[int, Field(ge=0, le=10)] = 0


class WorkerLeaseRecord(StrictModel):
    """Active or historical durable lease binding a worker to a single trial."""

    lease_id: UUID
    tenant_id: UUID
    campaign_id: UUID
    trial_id: UUID
    worker_id: Annotated[str, Field(min_length=1, max_length=128)]
    worker_token: str
    leased_at: float
    expires_at: float
    active: bool = True


class EvidenceSubmissionPayload(StrictModel):
    """Submitted evidence metadata attached to a worker trial result."""

    trace_ref: SafeRef
    initial_state_hash: Sha256Digest
    final_state_hash: Sha256Digest
    ledger_entries: list[LedgerEntry] = Field(default_factory=list, max_length=1000)
    verification_passed: bool
    artifact_digest: Sha256Digest


class TrialResultSubmission(StrictModel):
    """Worker-reported trial outcome and resource spend."""

    result: Literal["pass", "fail", "invalid"]
    fault_applied: bool = False
    spend_minor: Annotated[int, Field(ge=0)] = 0
    evidence: EvidenceSubmissionPayload | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _deterministic_seed(contract_digest: str, index: int) -> int:
    digest = hashlib.sha256(f"{contract_digest}:{index}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=False) & ((1 << 63) - 1)


def _submission_hash(submission: TrialResultSubmission) -> str:
    raw = json.dumps(submission.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _check_tenant(tenant_id: UUID, resource_tenant_id: UUID) -> None:
    assert_tenant_scope(TenantContext(tenant_id=tenant_id, actor_id=tenant_id), resource_tenant_id)


class CampaignScheduler:
    """Thread-safe in-process campaign orchestrator and durable trial lease scheduler."""

    def __init__(self, *, token_service: TokenService) -> None:
        self._token_service = token_service
        self._lock = threading.Lock()
        self._campaigns: dict[UUID, Campaign] = {}
        self._configs: dict[UUID, SchedulerConfig] = {}
        self._trials: dict[UUID, Trial] = {}
        self._trial_evidence: dict[UUID, Evidence] = {}
        self._campaign_trials: dict[UUID, list[UUID]] = {}
        self._leases: dict[UUID, WorkerLeaseRecord] = {}
        self._trial_active_lease: dict[UUID, UUID] = {}
        self._trial_retries: dict[UUID, int] = {}
        self._campaign_spend: dict[UUID, int] = {}
        self._campaign_stop_reason: dict[UUID, str] = {}
        self._ingestion_idem: dict[tuple[UUID, str], tuple[str, Trial]] = {}

    def create_campaign(
        self,
        *,
        tenant_id: UUID,
        project_id: UUID,
        candidate_manifest_id: UUID,
        manifest_digest: Sha256Digest,
        contract: RiskContract,
        config: SchedulerConfig | None = None,
        baseline_manifest_id: UUID | None = None,
    ) -> tuple[Campaign, list[Trial]]:
        """Validate active contract, pin digests, and fan out queued trials across strata."""
        _check_tenant(tenant_id, contract.tenant_id)
        if contract.status != "active":
            raise CampaignNotApprovedError(
                f"Contract {contract.id} must be 'active' before scheduling (got '{contract.status}')"
            )

        cfg = config or SchedulerConfig()
        campaign_id = uuid4()
        planned = contract.sampling.planned_trials
        strata = contract.sampling.strata

        campaign = Campaign(
            id=campaign_id,
            tenant_id=tenant_id,
            project_id=project_id,
            candidate_manifest_id=candidate_manifest_id,
            manifest_digest=manifest_digest,
            contract_id=contract.id,
            contract_digest=contract.contract_digest,
            baseline_manifest_id=baseline_manifest_id,
            status="queued",
            planned_trials=planned,
            completed_trials=0,
            invalid_trials=0,
            created_at=_utcnow(),
        )

        trials: list[Trial] = []
        for idx in range(planned):
            stratum = strata[idx % len(strata)]
            trial = Trial(
                id=uuid4(),
                tenant_id=tenant_id,
                campaign_id=campaign_id,
                stratum=stratum,
                seed=_deterministic_seed(contract.contract_digest, idx),
                job_status="queued",
                fault_applied=False,
                result="pending",
                started_at=None,
                finished_at=None,
            )
            trials.append(trial)

        with self._lock:
            self._campaigns[campaign_id] = campaign
            self._configs[campaign_id] = cfg
            self._campaign_trials[campaign_id] = [t.id for t in trials]
            self._campaign_spend[campaign_id] = 0
            for t in trials:
                self._trials[t.id] = t
                self._trial_retries[t.id] = 0

        return campaign, trials

    def get_campaign(self, *, tenant_id: UUID, campaign_id: UUID) -> Campaign:
        """Return tenant-scoped campaign or raise CampaignNotFoundError/TenantIsolationError."""
        with self._lock:
            campaign = self._campaigns.get(campaign_id)
        if campaign is None:
            raise CampaignNotFoundError(f"Campaign {campaign_id} not found")
        _check_tenant(tenant_id, campaign.tenant_id)
        return campaign

    def campaign_monitor(self, *, tenant_id: UUID, campaign_id: UUID) -> dict[str, Any]:
        self.get_campaign(tenant_id=tenant_id, campaign_id=campaign_id)
        with self._lock:
            return {
                **self._campaigns[campaign_id].model_dump(mode="json"),
                "spend_minor": self._campaign_spend[campaign_id],
                "spend_cap_minor": self._configs[campaign_id].max_spend_minor,
                "stop_reason": self._campaign_stop_reason.get(campaign_id),
            }

    def list_trials(self, *, tenant_id: UUID, campaign_id: UUID) -> list[Trial]:
        """Return all trials belonging to a tenant-scoped campaign."""
        self.get_campaign(tenant_id=tenant_id, campaign_id=campaign_id)
        with self._lock:
            trial_ids = list(self._campaign_trials.get(campaign_id, ()))
            return [self._trials[tid] for tid in trial_ids]

    def get_trial_active_lease(self, *, tenant_id: UUID, trial_id: UUID) -> WorkerLeaseRecord | None:
        """Return the active lease for a trial, if any."""
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None:
                raise CampaignNotFoundError(f"Trial {trial_id} not found")
            _check_tenant(tenant_id, trial.tenant_id)
            lease_id = self._trial_active_lease.get(trial_id)
            if lease_id is None:
                return None
            lease = self._leases.get(lease_id)
            return lease if lease and lease.active else None

    def acquire_lease(
        self,
        *,
        tenant_id: UUID,
        campaign_id: UUID,
        worker_id: str,
        now: float | None = None,
    ) -> WorkerLeaseRecord | None:
        """Atomically lease the next queued trial for a worker, respecting caps."""
        ts = time.time() if now is None else now
        with self._lock:
            campaign = self._campaigns.get(campaign_id)
            if campaign is None:
                raise CampaignNotFoundError(f"Campaign {campaign_id} not found")
            _check_tenant(tenant_id, campaign.tenant_id)

            if campaign.status in {"cancelled", "completed", "failed"}:
                return None

            cfg = self._configs[campaign_id]
            if self._campaign_spend.get(campaign_id, 0) >= cfg.max_spend_minor:
                self._campaign_stop_reason[campaign_id] = "spend_cap_exceeded"
                raise SpendCapExceededError(
                    f"Campaign {campaign_id} reached spend cap ({cfg.max_spend_minor})"
                )

            trial_ids = self._campaign_trials[campaign_id]
            active_count = sum(
                1
                for tid in trial_ids
                if self._trials[tid].job_status in {"leased", "running"}
            )
            if active_count >= cfg.max_concurrent_trials:
                return None

            target_trial: Trial | None = None
            for tid in trial_ids:
                candidate = self._trials[tid]
                if candidate.job_status == "queued":
                    target_trial = candidate
                    break
            if target_trial is None:
                return None

            worker_token = self._token_service.issue_worker_lease_token(
                tenant_id=tenant_id,
                worker_id=worker_id,
                campaign_id=campaign_id,
                trial_id=target_trial.id,
                ttl_seconds=max(cfg.lease_ttl_seconds, 300),
            )
            verified = self._token_service.verify_token(worker_token)
            assert verified.worker_lease is not None
            lease_id = verified.worker_lease.lease_id

            lease = WorkerLeaseRecord(
                lease_id=lease_id,
                tenant_id=tenant_id,
                campaign_id=campaign_id,
                trial_id=target_trial.id,
                worker_id=worker_id,
                worker_token=worker_token,
                leased_at=ts,
                expires_at=ts + cfg.lease_ttl_seconds,
                active=True,
            )

            started_at = datetime.fromtimestamp(ts, tz=timezone.utc)
            updated_trial = target_trial.model_copy(
                update={"job_status": "leased", "started_at": started_at}
            )
            self._trials[target_trial.id] = updated_trial
            self._leases[lease_id] = lease
            self._trial_active_lease[target_trial.id] = lease_id

            if campaign.status == "queued":
                self._campaigns[campaign_id] = campaign.model_copy(update={"status": "running"})

            return lease

    def renew_lease(
        self,
        *,
        tenant_id: UUID,
        lease_id: UUID,
        worker_id: str,
        now: float | None = None,
    ) -> WorkerLeaseRecord:
        """Extend an active worker lease TTL."""
        ts = time.time() if now is None else now
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                raise LeaseExpiredError(f"Lease {lease_id} not found")
            _check_tenant(tenant_id, lease.tenant_id)
            if not lease.active or lease.worker_id != worker_id or ts > lease.expires_at:
                raise LeaseExpiredError(f"Lease {lease_id} is expired or inactive")

            cfg = self._configs[lease.campaign_id]
            renewed = lease.model_copy(update={"expires_at": ts + cfg.lease_ttl_seconds})
            self._leases[lease_id] = renewed
            return renewed

    def sweep_expired_leases(self, *, now: float | None = None) -> list[Trial]:
        """Mark trials with expired leases as lost/invalid (or requeue if retries remain)."""
        ts = time.time() if now is None else now
        affected: list[Trial] = []
        with self._lock:
            for lease_id, lease in list(self._leases.items()):
                if not lease.active or ts <= lease.expires_at:
                    continue

                self._leases[lease_id] = lease.model_copy(update={"active": False})
                self._token_service.revoke_worker_lease(lease_id)
                self._trial_active_lease.pop(lease.trial_id, None)

                trial = self._trials[lease.trial_id]
                if trial.job_status not in {"leased", "running"}:
                    continue

                cfg = self._configs[lease.campaign_id]
                retries = self._trial_retries.get(trial.id, 0)
                if retries < cfg.max_retries_on_lost_worker:
                    self._trial_retries[trial.id] = retries + 1
                    updated = trial.model_copy(update={"job_status": "queued", "started_at": None})
                    self._trials[trial.id] = updated
                    affected.append(updated)
                else:
                    finished = datetime.fromtimestamp(ts, tz=timezone.utc)
                    updated = trial.model_copy(
                        update={"job_status": "lost", "result": "invalid", "finished_at": finished}
                    )
                    self._trials[trial.id] = updated
                    affected.append(updated)
                    self._recompute_campaign_counts_locked(lease.campaign_id)
        return affected

    def enforce_timeouts(self, *, now: float | None = None) -> list[Trial]:
        """Transition leased/running trials exceeding trial_timeout_seconds to timed_out/invalid."""
        ts = time.time() if now is None else now
        timed_out: list[Trial] = []
        with self._lock:
            for trial_id, trial in list(self._trials.items()):
                if trial.job_status not in {"leased", "running"} or trial.started_at is None:
                    continue
                cfg = self._configs[trial.campaign_id]
                elapsed = ts - trial.started_at.timestamp()
                if elapsed <= cfg.trial_timeout_seconds:
                    continue

                lease_id = self._trial_active_lease.pop(trial_id, None)
                if lease_id is not None and lease_id in self._leases:
                    self._leases[lease_id] = self._leases[lease_id].model_copy(update={"active": False})
                    self._token_service.revoke_worker_lease(lease_id)

                finished = datetime.fromtimestamp(ts, tz=timezone.utc)
                updated = trial.model_copy(
                    update={"job_status": "timed_out", "result": "invalid", "finished_at": finished}
                )
                self._trials[trial_id] = updated
                timed_out.append(updated)
                self._recompute_campaign_counts_locked(trial.campaign_id)
        return timed_out

    def cancel_campaign(self, *, tenant_id: UUID, campaign_id: UUID) -> Campaign:
        """Cancel a campaign and all non-terminal trials, revoking active worker leases."""
        now_dt = _utcnow()
        with self._lock:
            campaign = self._campaigns.get(campaign_id)
            if campaign is None:
                raise CampaignNotFoundError(f"Campaign {campaign_id} not found")
            _check_tenant(tenant_id, campaign.tenant_id)

            if campaign.status == "cancelled":
                return campaign

            for tid in self._campaign_trials[campaign_id]:
                trial = self._trials[tid]
                if trial.job_status in {"queued", "leased", "running"}:
                    self._trials[tid] = trial.model_copy(
                        update={"job_status": "cancelled", "result": "invalid", "finished_at": now_dt}
                    )
                lease_id = self._trial_active_lease.pop(tid, None)
                if lease_id is not None and lease_id in self._leases:
                    self._leases[lease_id] = self._leases[lease_id].model_copy(update={"active": False})
                    self._token_service.revoke_worker_lease(lease_id)

            self._campaign_stop_reason[campaign_id] = "cancelled"
            updated_campaign = campaign.model_copy(update={"status": "cancelled"})
            self._campaigns[campaign_id] = updated_campaign
            self._recompute_campaign_counts_locked(campaign_id, force_status="cancelled")
            return self._campaigns[campaign_id]

    def store_trial_evidence(self, *, tenant_id: UUID, trial_id: UUID, evidence: Evidence) -> Evidence:
        """Persist verified Evidence for a trial under strict tenant scope."""
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None:
                raise CampaignNotFoundError(f"Trial {trial_id} not found")
            _check_tenant(tenant_id, trial.tenant_id)
            self._trial_evidence[trial_id] = evidence
            return evidence

    def get_trial_evidence(self, *, tenant_id: UUID, trial_id: UUID) -> Evidence | None:
        """Retrieve Evidence for a trial, enforcing tenant isolation."""
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None:
                raise CampaignNotFoundError(f"Trial {trial_id} not found")
            _check_tenant(tenant_id, trial.tenant_id)
            return self._trial_evidence.get(trial_id)

    def ingest_result(
        self,
        *,
        tenant_id: UUID,
        lease_id: UUID,
        worker_id: str,
        idempotency_key: str,
        submission: TrialResultSubmission,
        now: float | None = None,
    ) -> Trial:
        """Idempotently ingest a trial result from an authorized leased worker."""
        ts = time.time() if now is None else now
        sub_hash = _submission_hash(submission)
        idem_key = (tenant_id, idempotency_key)

        with self._lock:
            existing = self._ingestion_idem.get(idem_key)
            if existing is not None:
                prev_hash, prev_trial = existing
                if prev_hash != sub_hash:
                    raise IdempotentIngestionConflictError(
                        f"Idempotency key '{idempotency_key}' reused with conflicting result payload"
                    )
                return prev_trial

            lease = self._leases.get(lease_id)
            if lease is None:
                raise LeaseExpiredError(f"Lease {lease_id} not found")
            _check_tenant(tenant_id, lease.tenant_id)

            campaign = self._campaigns[lease.campaign_id]
            if campaign.status == "cancelled":
                raise CampaignCancelledError(f"Campaign {campaign.id} has been cancelled")

            if not lease.active or lease.worker_id != worker_id or ts > lease.expires_at:
                raise LeaseExpiredError(f"Lease {lease_id} is expired or inactive")

            trial = self._trials[lease.trial_id]
            if trial.job_status not in {"leased", "running"}:
                raise LeaseExpiredError(f"Trial {trial.id} is already in status '{trial.job_status}'")

            self._leases[lease_id] = lease.model_copy(update={"active": False})
            self._trial_active_lease.pop(trial.id, None)

            finished = datetime.fromtimestamp(ts, tz=timezone.utc)
            updated_trial = trial.model_copy(
                update={
                    "job_status": "completed",
                    "fault_applied": submission.fault_applied,
                    "result": submission.result,
                    "finished_at": finished,
                }
            )
            self._trials[trial.id] = updated_trial
            self._campaign_spend[campaign.id] = (
                self._campaign_spend.get(campaign.id, 0) + submission.spend_minor
            )
            self._recompute_campaign_counts_locked(campaign.id)
            self._ingestion_idem[idem_key] = (sub_hash, updated_trial)
            return updated_trial

    def is_campaign_eligible_for_pass(self, *, tenant_id: UUID, campaign_id: UUID) -> bool:
        """Return True only if all planned trials completed validly (never PASS on lost/incomplete/cap-stopped)."""
        campaign = self.get_campaign(tenant_id=tenant_id, campaign_id=campaign_id)
        with self._lock:
            if campaign.status != "completed":
                return False
            if campaign.invalid_trials > 0:
                return False
            if campaign.completed_trials < campaign.planned_trials:
                return False
            if campaign_id in self._campaign_stop_reason:
                return False
            trial_ids = self._campaign_trials.get(campaign_id, ())
            for tid in trial_ids:
                t = self._trials[tid]
                if t.job_status != "completed" or t.result in {"invalid", "pending"}:
                    return False
            return True

    def _recompute_campaign_counts_locked(
        self, campaign_id: UUID, *, force_status: str | None = None
    ) -> None:
        campaign = self._campaigns[campaign_id]
        trial_ids = self._campaign_trials[campaign_id]
        completed = 0
        invalid = 0
        terminal = 0
        for tid in trial_ids:
            t = self._trials[tid]
            if t.job_status == "completed" and t.result in {"pass", "fail"}:
                completed += 1
                terminal += 1
            elif t.job_status in {"lost", "timed_out", "cancelled"} or t.result == "invalid":
                invalid += 1
                terminal += 1

        next_status = force_status or campaign.status
        if force_status is None and campaign.status not in {"cancelled", "failed"}:
            if terminal == campaign.planned_trials:
                next_status = "completed"

        self._campaigns[campaign_id] = campaign.model_copy(
            update={
                "completed_trials": completed,
                "invalid_trials": invalid,
                "status": next_status,
            }
        )

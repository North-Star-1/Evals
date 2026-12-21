"""Execute queued paired verification through an authorized executor."""

from collections.abc import Callable
from datetime import datetime
import logging
from threading import Event, Thread
from uuid import UUID

from backend.core.findings import FindingReview
from backend.core.paired_inference_results import PairedCell, PairedInferenceError, PairedInferenceResult
from backend.core.registration_dispatch import PairedVerificationClaim
from backend.core.source_eligibility import SourceBinding
from backend.core.storage import ControlPlaneStore
from backend.core.verification_recovery import DEFAULT_LEASE_SECONDS


PairedVerificationExecutor = Callable[[PairedVerificationClaim], PairedInferenceResult | None]


class VerificationJournal:
    """Pass fenced cell writes from a local inference subprocess to the store."""

    def __init__(self, worker, claim: PairedVerificationClaim):
        self.store = worker.store
        self.clock = worker.clock
        self.stopping = worker.stopping
        self.owner = (claim.run.tenant_id, claim.run.id, claim.attempt_id)
        self.lost = Event()

    def cancelled(self) -> bool:
        return self.lost.is_set() or self.stopping()

    def begin(self, child_id: UUID, cell_id: str) -> bool:
        return not self.cancelled() and self.store.begin_verification_cell(
            *self.owner, child_id, cell_id, now=self.clock(), clock=self.clock,
        )

    def commit(self, child_id: UUID, cell: PairedCell, forward_passes: int) -> bool:
        return not self.cancelled() and self.store.commit_verification_cell(
            *self.owner, child_id, cell, forward_passes=forward_passes, now=self.clock(), clock=self.clock,
        )

    def accepted(self):
        progress = self.store.verification_progress(*self.owner[:2])
        if progress is None or self.cancelled():
            raise PairedInferenceError("cancelled")
        return progress.measurements


class PairedVerificationWorker:
    def __init__(
        self, store: ControlPlaneStore, executor: PairedVerificationExecutor, *,
        clock: Callable[[], datetime], memory_review: Callable[[SourceBinding], FindingReview | None],
        lease_seconds: float = DEFAULT_LEASE_SECONDS, stopping: Callable[[], bool] = lambda: False,
    ) -> None:
        self.store = store
        self.executor = executor
        self.clock = clock
        self.memory_review = memory_review
        self.lease_seconds = lease_seconds
        self.stopping = stopping

    def run_once(self) -> bool:
        now = self.clock()
        self.store.reconcile_expired_verification_leases(now=now)
        queued = self.store.next_queued_verification(now=now)
        if queued is None:
            return False
        self.execute(*queued)
        return True

    def execute(self, tenant_id: UUID, run_id: UUID) -> bool:
        recoverable = getattr(self.executor, "execute_with_recovery", None)
        claim = self.store.claim_verification_execution(
            tenant_id, run_id, clock=self.clock, memory_review=self.memory_review,
            lease_seconds=self.lease_seconds, journaled=callable(recoverable),
        )
        if claim is None:
            return False

        journal = VerificationJournal(self, claim)
        done = Event()

        def heartbeat():
            interval = min(5, self.lease_seconds / 3)
            while not done.wait(interval):
                try:
                    if self.store.heartbeat_verification_attempt(
                        *journal.owner, now=self.clock(), lease_seconds=self.lease_seconds, clock=self.clock,
                    ):
                        continue
                except Exception:
                    logging.getLogger(__name__).exception("Verification heartbeat failed for run %s", run_id)
                journal.lost.set()
                break

        pulse = Thread(target=heartbeat, name="verification-heartbeat", daemon=True)
        pulse.start()
        try:
            self._execute_claim(claim, journal, recoverable)
        finally:
            done.set()
            pulse.join()
        return True

    def _execute_claim(self, claim: PairedVerificationClaim, journal: VerificationJournal, recoverable) -> None:
        reason = None
        result = None
        try:
            result = recoverable(claim, journal) if callable(recoverable) else self.executor(claim)
            if result is not None and (
                result.source_manifest_digest != claim.source_manifest_digest
                or result.dataset_digest != claim.plan.dataset.dataset_digest
                or result.metric != claim.plan.metric.name
                or result.branches[0].artifact_digest != claim.reference_checkpoint_digest
            ):
                raise PairedInferenceError("execution_provenance_mismatch")
        except PairedInferenceError as exc:
            reason = exc.code
            result = None
        except Exception:
            reason = "paired_execution_failed"
            result = None
            logging.getLogger(__name__).warning("Paired verification executor failed for run %s", claim.run.id)
        if reason in {"paired_worker_process_failed", "paired_delivery_unavailable", "cancelled"}:
            self.store.recover_verification_delivery(*journal.owner, now=self.clock(), clock=self.clock, reason=reason)
            return
        self.store.finish_verification_execution(
            claim.run.tenant_id, claim.run.id, claim.execution.id, attempt_id=claim.attempt_id,
            now=self.clock(), clock=self.clock, failed=reason is not None, reason=reason, result=result,
            memory_review=self.memory_review,
        )

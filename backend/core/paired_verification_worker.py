"""Execute queued paired verification through an authorized executor."""

from collections.abc import Callable
from datetime import datetime
import logging
from uuid import UUID

from backend.core.findings import FindingReview
from backend.core.paired_inference_results import PairedInferenceError, PairedInferenceResult
from backend.core.registration_dispatch import PairedVerificationClaim
from backend.core.source_eligibility import SourceBinding
from backend.core.storage import ControlPlaneStore


PairedVerificationExecutor = Callable[[PairedVerificationClaim], PairedInferenceResult | None]


class PairedVerificationWorker:
    def __init__(
        self, store: ControlPlaneStore, executor: PairedVerificationExecutor, *,
        clock: Callable[[], datetime], memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> None:
        self.store = store
        self.executor = executor
        self.clock = clock
        self.memory_review = memory_review

    def run_once(self) -> bool:
        queued = self.store.next_queued_verification()
        if queued is None:
            return False
        self.execute(*queued)
        return True

    def execute(self, tenant_id: UUID, run_id: UUID) -> bool:
        claim = self.store.claim_verification_execution(
            tenant_id, run_id, clock=self.clock, memory_review=self.memory_review,
        )
        if claim is None:
            return False

        execution_id = claim.execution.id
        reason = None
        result = None
        try:
            result = self.executor(claim)
        except PairedInferenceError as exc:
            reason = exc.code
        except Exception:
            reason = "paired_execution_failed"
            logging.getLogger(__name__).warning("Paired verification executor failed for run %s", run_id)
        if not self.store.finish_verification_execution(
            tenant_id, run_id, execution_id, now=self.clock(), failed=reason is not None, reason=reason, result=result,
        ):
            raise RuntimeError("The verification execution receipt no longer owns its run")
        return True

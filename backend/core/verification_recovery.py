"""Durable attempt and cell evidence for verification recovery."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, PositiveInt

from backend.core.paired_inference_results import PairedCell
from backend.core.paired_plan import RunStatus
from backend.schemas.entities import StrictModel


DEFAULT_LEASE_SECONDS = 30
MAX_ATTEMPTS = 3
AttemptState = Literal["running", "superseded", "interrupted", "cancelled", "failed", "succeeded"]


class VerificationAttempt(StrictModel):
    id: UUID
    ordinal: PositiveInt
    state: AttemptState
    mode: Literal["cells", "opaque"]
    started_at: AwareDatetime
    lease_expires_at: AwareDatetime
    finished_at: AwareDatetime | None
    reason: str | None


class AcceptedVerificationCell(StrictModel):
    child_id: UUID
    attempt_id: UUID
    accepted_at: AwareDatetime
    forward_passes: Literal[12, 20]
    cell: PairedCell


class VerificationProgress(StrictModel):
    run_id: UUID
    status: RunStatus
    next_attempt_at: AwareDatetime | None
    attempts: tuple[VerificationAttempt, ...]
    measurements: tuple[AcceptedVerificationCell, ...]


class VerificationCancellation(StrictModel):
    run_id: UUID
    status: RunStatus
    status_url: str

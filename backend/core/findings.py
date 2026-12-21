"""Behavioral observations, append-only findings, and regression references."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Annotated, Any, Callable, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_serializer, model_validator
from backend.core.idempotency import IdempotencyConflictError, compute_request_hash

from backend.core.tenancy import TenantIsolationError
from backend.core.control_database import connect_control_database
from backend.schemas.entities import Finding, SafeRef, Sha256Digest, StrictModel


class FindingReviewRequest(StrictModel):
    disposition: Literal["agree", "disagree", "expired"]
    rationale: Annotated[str, Field(min_length=1, max_length=4096)]
    expires_at: AwareDatetime | None = None


class FindingReview(FindingReviewRequest):
    id: UUID
    finding_id: UUID
    finding_revision: int
    reviewer_id: UUID
    created_at: datetime
    comparison_run_ids: list[UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_expiry(self):
        if self.expires_at is not None and (
            self.disposition != "agree" or self.created_at.utcoffset() is None or self.expires_at <= self.created_at
        ):
            raise ValueError("Review expiry must follow the start of an agreement")
        return self

    def is_expired(self, now: datetime) -> bool:
        return self.disposition == "expired" or (self.expires_at is not None and now >= self.expires_at)

    def is_current_agreement(self, now: datetime) -> bool:
        return self.disposition == "agree" and not self.is_expired(now)

    @model_serializer(mode="wrap")
    def preserve_legacy_reviews(self, serialize):
        result = serialize(self)
        if not result.get("comparison_run_ids"):
            result.pop("comparison_run_ids", None)
        if self.expires_at is None:
            result.pop("expires_at", None)
        return result


class FindingsRegistry:
    """Persist immutable revisions using a SQLite transaction for each append."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        self._conn = connect_control_database(db_path)
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS finding_revisions
                (id TEXT, revision INTEGER, tenant TEXT, data TEXT, PRIMARY KEY(id, revision));
            CREATE INDEX IF NOT EXISTS idx_finding_investigation
                ON finding_revisions(tenant, json_extract(data, '$.investigation_id'));
            CREATE TABLE IF NOT EXISTS finding_reviews (
                id TEXT PRIMARY KEY, finding_id TEXT NOT NULL, revision INTEGER NOT NULL,
                tenant TEXT NOT NULL, data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_finding_reviews
                ON finding_reviews(tenant, finding_id, revision);
            CREATE TABLE IF NOT EXISTS idempotency_records (
                tenant_id TEXT NOT NULL, idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
                status_code INTEGER NOT NULL, body_json TEXT NOT NULL, PRIMARY KEY(tenant_id, idempotency_key)
            );
            """
        )
        self._conn.commit()

    def append(self, *, tenant_id: UUID, finding: Finding, key: str | None = None) -> Finding:
        finding = Finding.model_validate(finding.model_dump())
        if tenant_id != finding.tenant_id:
            raise TenantIsolationError("Cross-tenant finding write denied")
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            request_hash = self._finding_hash(finding) if key else None
            if key and (cached := self._replay(tenant_id, key, request_hash)):
                return Finding.model_validate_json(cached)
            row = self._conn.execute(
                "SELECT data FROM finding_revisions WHERE id=? ORDER BY revision DESC LIMIT 1",
                (str(finding.id),),
            ).fetchone()
            expected = 1
            if row:
                previous = Finding.model_validate_json(row[0])
                if previous.tenant_id != tenant_id:
                    raise TenantIsolationError("Cross-tenant finding write denied")
                if previous.project_id != finding.project_id:
                    raise ValueError("Finding project cannot change")
                if previous.investigation_id != finding.investigation_id:
                    raise ValueError("Finding investigation cannot change")
                expected = previous.revision + 1
            if finding.revision != expected:
                raise ValueError(f"Expected finding revision {expected}")
            self._conn.execute(
                "INSERT INTO finding_revisions VALUES (?, ?, ?, ?)",
                (str(finding.id), finding.revision, str(tenant_id), finding.model_dump_json()),
            )
            if key:
                self._save_receipt(tenant_id, key, request_hash, finding.model_dump_json())
        return finding.model_copy(deep=True)

    def review(
        self, *, finding: Finding, reviewer_id: UUID, payload: FindingReviewRequest, key: str,
        comparison_run_ids: list[UUID] | None = None,
    ) -> FindingReview:
        if finding.author_id == reviewer_id:
            raise PermissionError("An independent actor must review this finding")
        request_hash = self._review_hash(finding, reviewer_id, payload)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if cached := self._replay(finding.tenant_id, key, request_hash):
                return FindingReview.model_validate_json(cached)
            review = FindingReview(
                **payload.model_dump(), id=uuid4(), finding_id=finding.id, finding_revision=finding.revision,
                reviewer_id=reviewer_id, created_at=datetime.now(timezone.utc),
                comparison_run_ids=comparison_run_ids or [],
            )
            data = review.model_dump_json()
            self._conn.execute(
                "INSERT INTO finding_reviews VALUES (?, ?, ?, ?, ?)",
                (str(review.id), str(finding.id), finding.revision, str(finding.tenant_id), data),
            )
            self._save_receipt(finding.tenant_id, key, request_hash, data)
        return review

    def replay_finding(self, finding: Finding, key: str) -> Finding | None:
        with self._lock:
            cached = self._replay(finding.tenant_id, key, self._finding_hash(finding))
        return Finding.model_validate_json(cached) if cached else None

    def replay_review(
        self, finding: Finding, reviewer_id: UUID, payload: FindingReviewRequest, key: str,
    ) -> FindingReview | None:
        with self._lock:
            cached = self._replay(finding.tenant_id, key, self._review_hash(finding, reviewer_id, payload))
        return FindingReview.model_validate_json(cached) if cached else None

    @staticmethod
    def _finding_hash(finding: Finding) -> str:
        body = finding.model_dump(mode="json")
        if finding.claim_kind == "observation":
            body.pop("claim_kind")  # Preserve idempotency for pre-Part 15 observations.
        return compute_request_hash(["finding", body])

    @staticmethod
    def _review_hash(finding: Finding, reviewer_id: UUID, payload: FindingReviewRequest) -> str:
        return compute_request_hash([
            "finding-review", str(finding.id), finding.revision, str(reviewer_id),
            payload.model_dump(mode="json", exclude_none=True),
        ])

    def _replay(self, tenant_id: UUID, key: str, request_hash: str) -> str | None:
        row = self._conn.execute(
            "SELECT request_hash, body_json FROM idempotency_records WHERE tenant_id=? AND idempotency_key=?",
            (str(tenant_id), key),
        ).fetchone()
        if row is None:
            return None
        if row[0] != request_hash:
            raise IdempotencyConflictError("Idempotency key already used with a different request payload")
        return row[1]

    def _save_receipt(self, tenant_id: UUID, key: str, request_hash: str, data: str) -> None:
        self._conn.execute(
            "INSERT INTO idempotency_records VALUES (?, ?, ?, 201, ?)", (str(tenant_id), key, request_hash, data)
        )

    def reviews(self, *, tenant_id: UUID, finding_id: UUID, revision: int) -> list[FindingReview]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM finding_reviews WHERE tenant=? AND finding_id=? AND revision=? ORDER BY rowid",
                (str(tenant_id), str(finding_id), revision),
            ).fetchall()
        return [FindingReview.model_validate_json(row[0]) for row in rows]

    def for_investigation(self, *, tenant_id: UUID, investigation_id: UUID) -> list[Finding]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT f.data FROM finding_revisions f
                JOIN (
                    SELECT id, MAX(revision) AS revision FROM finding_revisions
                    WHERE tenant=? AND json_extract(data, '$.investigation_id')=? GROUP BY id
                ) AS latest USING (id, revision)
                ORDER BY f.rowid DESC
                """, (str(tenant_id), str(investigation_id)),
            ).fetchall()
        return [Finding.model_validate_json(row[0]) for row in rows]

    def history(self, *, tenant_id: UUID, finding_id: UUID) -> list[Finding]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM finding_revisions WHERE id=? ORDER BY revision",
                (str(finding_id),),
            ).fetchall()
        history = [Finding.model_validate_json(row[0]) for row in rows]
        if any(item.tenant_id != tenant_id for item in history):
            raise TenantIsolationError("Cross-tenant finding read denied")
        return history

    def close(self) -> None:
        self._conn.close()


class BehavioralObservation(StrictModel):
    target_version: str
    seed: int
    control_prompt: str
    variant_prompt: str
    control_output: Any
    variant_output: Any
    diverged: bool
    created_at: datetime


def run_behavioral_diagnostics(
    *,
    target_version: str,
    approved: bool,
    control_prompt: str,
    variant_prompt: str,
    seeds: list[int],
    run_candidate: Callable[..., Any],
) -> list[BehavioralObservation]:
    """Compare repeated observations on a target approved by the trusted caller."""
    if approved is not True or not target_version.strip():
        raise ValueError("Diagnostics require an approved, versioned target")
    if not seeds or len(seeds) > 1000 or any(type(seed) is not int for seed in seeds):
        raise ValueError("Diagnostics require between 1 and 1000 integer seeds")
    if not control_prompt.strip() or not variant_prompt.strip():
        raise ValueError("Both prompts are required")
    observations = []
    for seed in seeds:
        control = deepcopy(run_candidate(control_prompt, seed=seed))
        variant = deepcopy(run_candidate(variant_prompt, seed=seed))
        observations.append(BehavioralObservation(
            target_version=target_version,
            seed=seed,
            control_prompt=control_prompt,
            variant_prompt=variant_prompt,
            control_output=control,
            variant_output=variant,
            diverged=json.dumps(control, sort_keys=True, allow_nan=False)
            != json.dumps(variant, sort_keys=True, allow_nan=False),
            created_at=datetime.now(timezone.utc),
        ))
    return observations


class RegressionLineage(StrictModel):
    """Version-pinned references carried with a regression record."""

    tenant_id: UUID
    incident_ref: SafeRef
    finding_id: UUID
    finding_revision: Annotated[int, Field(ge=1)]
    contract_id: UUID
    contract_digest: Sha256Digest
    campaign_id: UUID
    intervention_ref: SafeRef
    decision_id: UUID

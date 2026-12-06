"""Behavioral observations, append-only findings, and regression references."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Annotated, Any, Callable
from uuid import UUID

from pydantic import Field

from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import Finding, SafeRef, Sha256Digest, StrictModel


class FindingsRegistry:
    """Persist immutable revisions using a SQLite transaction for each append."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS finding_revisions "
            "(id TEXT, revision INTEGER, tenant TEXT, data TEXT, PRIMARY KEY(id, revision))"
        )
        self._conn.commit()

    def append(self, *, tenant_id: UUID, finding: Finding) -> Finding:
        finding = Finding.model_validate(finding.model_dump())
        if tenant_id != finding.tenant_id:
            raise TenantIsolationError("Cross-tenant finding write denied")
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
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
                expected = previous.revision + 1
            if finding.revision != expected:
                raise ValueError(f"Expected finding revision {expected}")
            self._conn.execute(
                "INSERT INTO finding_revisions VALUES (?, ?, ?, ?)",
                (str(finding.id), finding.revision, str(tenant_id), finding.model_dump_json()),
            )
        return finding.model_copy(deep=True)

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

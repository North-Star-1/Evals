"""
SQLite-backed persistent storage for the EVALS control plane.

Provides durable storage for projects, candidate manifests, risk contracts, and
tenant-scoped idempotency records across server restarts, with ':memory:' support
for isolated unit tests.

Module: backend.core.storage
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Callable
from uuid import UUID, uuid4

from backend.core.findings import FindingReview
from backend.core.idempotency import (
    IdempotencyConflictError,
    IdempotencyRecord,
    compute_request_hash,
    validate_idempotency_key,
)
from backend.core.investigation_redaction import redact_investigation
from backend.core.control_database import connect_control_database, is_postgres
from backend.core.paired_inference_results import PairedInferenceResult
from backend.core.registration_dispatch import (
    ModelRegistrationReceipt, ModelVersion, PairedVerificationClaim, RegistrationError, RegistrationEvent,
    RegistrationSkip, VerificationExecution, VerificationRun, resolve_registered_runtime,
)
from backend.core.verification_holdout import HoldoutGroup, VerificationHoldoutError, resolve_holdout_groups
from backend.schemas.entities import Campaign, Evidence, Project, ReleaseDecision, RiskContract, Trial

if TYPE_CHECKING:
    from backend.core.mechanistic_contracts import MechanisticDraft
    from backend.core.mechanistic_lifecycle import Action, MechanisticEvent
    from backend.core.source_eligibility import SourceBinding, VerifiedCapitalSource
    from backend.core.verification_subscriptions import CreateVerificationSubscription, VerificationSubscription


class PlanInputUnavailableError(ValueError):
    """The worker cannot read the private portion of a frozen plan."""


class ControlPlaneStore:
    """Thread-safe SQLite store for control plane entities and idempotency records."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:" and not is_postgres(self._db_path):
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = connect_control_database(self._db_path)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    data_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_projects_tenant ON projects(tenant_id);

                CREATE TABLE IF NOT EXISTS candidates (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    data_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_candidates_tenant ON candidates(tenant_id);

                CREATE TABLE IF NOT EXISTS contracts (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    data_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_contracts_tenant ON contracts(tenant_id);

                CREATE TABLE IF NOT EXISTS mechanistic_contract_versions (
                    tenant_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    contract_id TEXT NOT NULL,
                    contract_slug TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, contract_id, version),
                    UNIQUE (tenant_id, project_id, contract_slug, version)
                );

                CREATE TABLE IF NOT EXISTS mechanistic_contract_events (
                    tenant_id TEXT NOT NULL,
                    contract_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('review', 'approved', 'active', 'retired')),
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, contract_id, version, status),
                    FOREIGN KEY (tenant_id, contract_id, version)
                        REFERENCES mechanistic_contract_versions (tenant_id, contract_id, version)
                );

                CREATE TABLE IF NOT EXISTS verification_subscriptions (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    contract_id TEXT NOT NULL,
                    contract_version INTEGER NOT NULL,
                    family_id TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, id),
                    UNIQUE (tenant_id, contract_id, contract_version, family_id),
                    FOREIGN KEY (tenant_id, contract_id, contract_version)
                        REFERENCES mechanistic_contract_versions (tenant_id, contract_id, version)
                );
                CREATE INDEX IF NOT EXISTS idx_verification_subscriptions_family
                    ON verification_subscriptions(tenant_id, family_id);

                CREATE TABLE IF NOT EXISTS model_versions (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    registration_digest TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, id),
                    UNIQUE (tenant_id, project_id, target_id, registration_digest)
                );

                CREATE TABLE IF NOT EXISTS verification_outbox (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    model_version_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'completed')),
                    subscription_ids_json TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, id),
                    UNIQUE (tenant_id, model_version_id),
                    FOREIGN KEY (tenant_id, model_version_id) REFERENCES model_versions (tenant_id, id)
                );
                CREATE INDEX IF NOT EXISTS idx_verification_outbox_status ON verification_outbox(status, id);

                CREATE TABLE IF NOT EXISTS verification_runs (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    subscription_id TEXT NOT NULL,
                    queued_day TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, id),
                    UNIQUE (tenant_id, event_id, subscription_id),
                    FOREIGN KEY (tenant_id, event_id) REFERENCES verification_outbox (tenant_id, id),
                    FOREIGN KEY (tenant_id, subscription_id) REFERENCES verification_subscriptions (tenant_id, id)
                );
                CREATE INDEX IF NOT EXISTS idx_verification_runs_quota
                    ON verification_runs(tenant_id, subscription_id, queued_day);

                CREATE TABLE IF NOT EXISTS verification_holdout_reservations (
                    tenant_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    dataset_version INTEGER NOT NULL,
                    dataset_digest TEXT NOT NULL,
                    split TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    planned_looks INTEGER NOT NULL,
                    reserved_at TEXT NOT NULL,
                    exposed_at TEXT,
                    PRIMARY KEY (tenant_id, run_id, group_id),
                    FOREIGN KEY (tenant_id, run_id) REFERENCES verification_runs (tenant_id, id)
                );

                CREATE TABLE IF NOT EXISTS verification_holdout_identities (
                    tenant_id TEXT NOT NULL,
                    identity_key TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, identity_key),
                    FOREIGN KEY (tenant_id, run_id, group_id)
                        REFERENCES verification_holdout_reservations (tenant_id, run_id, group_id)
                );
                CREATE INDEX IF NOT EXISTS idx_verification_holdout_identity_run
                    ON verification_holdout_identities(tenant_id, run_id);

                CREATE TABLE IF NOT EXISTS idempotency_records (
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    body_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, idempotency_key)
                );

                CREATE TABLE IF NOT EXISTS investigations (
                    tenant_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, id)
                );
                CREATE TABLE IF NOT EXISTS investigation_plans (
                    tenant_id TEXT NOT NULL,
                    investigation_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, investigation_id, version),
                    FOREIGN KEY (tenant_id, investigation_id) REFERENCES investigations(tenant_id, id)
                );
                CREATE TABLE IF NOT EXISTS investigation_runs (
                    tenant_id TEXT NOT NULL,
                    investigation_id TEXT NOT NULL,
                    id TEXT NOT NULL,
                    plan_version INTEGER NOT NULL,
                    source_run_id TEXT,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, investigation_id, id),
                    FOREIGN KEY (tenant_id, investigation_id, plan_version)
                        REFERENCES investigation_plans(tenant_id, investigation_id, version),
                    FOREIGN KEY (tenant_id, investigation_id, source_run_id)
                        REFERENCES investigation_runs(tenant_id, investigation_id, id)
                );
                CREATE TABLE IF NOT EXISTS investigation_uploads (
                    tenant_id TEXT NOT NULL,
                    investigation_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    artifact_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, investigation_id, run_id, attempt_id, artifact_id),
                    FOREIGN KEY (tenant_id, investigation_id, run_id)
                        REFERENCES investigation_runs(tenant_id, investigation_id, id)
                );
                CREATE INDEX IF NOT EXISTS idx_investigation_runs_history
                    ON investigation_runs(tenant_id, investigation_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_investigation_runs_tenant_time
                    ON investigation_runs(tenant_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_investigation_queue
                    ON investigation_runs(status, created_at);
                CREATE TABLE IF NOT EXISTS investigation_plan_private_inputs (
                    tenant_id TEXT NOT NULL,
                    investigation_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, investigation_id, version),
                    FOREIGN KEY (tenant_id, investigation_id, version)
                        REFERENCES investigation_plans(tenant_id, investigation_id, version)
                );

                CREATE TABLE IF NOT EXISTS forensics_signal_checks (
                    tenant_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    configuration TEXT NOT NULL,
                    signal TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, target_id, configuration, signal)
                );

                CREATE TABLE IF NOT EXISTS forensics_jobs (
                    job_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    expires_at REAL,
                    data_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_forensics_jobs_tenant ON forensics_jobs(tenant_id);
                CREATE INDEX IF NOT EXISTS idx_forensics_jobs_expires ON forensics_jobs(expires_at);

                CREATE TABLE IF NOT EXISTS benchmark_versions (
                    tenant_id TEXT NOT NULL,
                    benchmark_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    spec_json TEXT NOT NULL,
                    promotion_json TEXT,
                    PRIMARY KEY (tenant_id, benchmark_id, version)
                );

                CREATE TABLE IF NOT EXISTS retained_trial_evidence (
                    trial_id TEXT PRIMARY KEY, data_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS release_reports (
                    decision_id TEXT PRIMARY KEY, data_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS decided_campaigns (
                    campaign_id TEXT PRIMARY KEY, data_json TEXT NOT NULL, trials_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS datasets (
                    tenant_id TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    content_digest TEXT NOT NULL,
                    split_counts_json TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, dataset_id, version)
                );
                CREATE TABLE IF NOT EXISTS forensic_templates (
                    tenant_id TEXT NOT NULL,
                    template_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    content_digest TEXT NOT NULL,
                    spec_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, template_id, version)
                );
                """
            )
            self._conn.commit()

    def save_project(self, project: Project) -> None:
        """Persist or update a Project record."""
        payload = project.model_dump_json()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO projects (id, tenant_id, data_json)
                VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    data_json = excluded.data_json
                """,
                (str(project.id), str(project.tenant_id), payload),
            )
            self._conn.commit()

    def get_project(self, project_id: UUID) -> Project | None:
        """Fetch a Project by ID or return None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM projects WHERE id = ?",
                (str(project_id),),
            ).fetchone()
        if row is None:
            return None
        return Project.model_validate_json(row["data_json"])

    def list_projects(self, tenant_id: UUID) -> list[Project]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM projects WHERE tenant_id=? ORDER BY rowid DESC",
                (str(tenant_id),),
            ).fetchall()
        return [Project.model_validate_json(row[0]) for row in rows]

    def list_contracts(self, tenant_id: UUID) -> list[RiskContract]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM contracts WHERE tenant_id=? ORDER BY rowid DESC",
                (str(tenant_id),),
            ).fetchall()
        return [RiskContract.model_validate_json(row[0]) for row in rows]

    def save_candidate(
        self,
        *,
        candidate_id: UUID,
        tenant_id: UUID,
        project_id: UUID,
        data: dict[str, Any],
    ) -> None:
        """Persist a registered candidate record."""
        payload = json.dumps(data, sort_keys=True)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO candidates (id, tenant_id, project_id, data_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    project_id = excluded.project_id,
                    data_json = excluded.data_json
                """,
                (str(candidate_id), str(tenant_id), str(project_id), payload),
            )
            self._conn.commit()

    def get_candidate(self, candidate_id: UUID) -> dict[str, Any] | None:
        """Fetch a candidate record dict by ID or return None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM candidates WHERE id = ?",
                (str(candidate_id),),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["data_json"])

    def save_contract(self, contract: RiskContract) -> None:
        """Persist or update a RiskContract record."""
        payload = contract.model_dump_json()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO contracts (id, tenant_id, project_id, data_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    project_id = excluded.project_id,
                    data_json = excluded.data_json
                """,
                (str(contract.id), str(contract.tenant_id), str(contract.project_id), payload),
            )
            self._conn.commit()

    def get_contract(self, contract_id: UUID) -> RiskContract | None:
        """Fetch a RiskContract by ID or return None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM contracts WHERE id = ?",
                (str(contract_id),),
            ).fetchone()
        if row is None:
            return None
        return RiskContract.model_validate_json(row["data_json"])

    def check_or_reserve(
        self, tenant_id: UUID, key: str, payload: Any
    ) -> IdempotencyRecord | None:
        """Return cached response for matching payload, None if unseen, or raise on conflict."""
        validated_key = validate_idempotency_key(key)
        request_hash = compute_request_hash(payload)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT request_hash, status_code, body_json
                FROM idempotency_records
                WHERE tenant_id = ? AND idempotency_key = ?
                """,
                (str(tenant_id), validated_key),
            ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyConflictError(
                "Idempotency key already used with a different request payload"
            )
        return IdempotencyRecord(
            request_hash=row["request_hash"],
            status_code=int(row["status_code"]),
            body=json.loads(row["body_json"]),
        )

    def save_response(
        self,
        tenant_id: UUID,
        key: str,
        payload: Any,
        status_code: int,
        body: dict[str, Any],
    ) -> IdempotencyRecord:
        """Persist response for a tenant-scoped idempotency key."""
        validated_key = validate_idempotency_key(key)
        request_hash = compute_request_hash(payload)
        body_json = json.dumps(body, sort_keys=True)
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT request_hash FROM idempotency_records
                WHERE tenant_id = ? AND idempotency_key = ?
                """,
                (str(tenant_id), validated_key),
            ).fetchone()
            if existing is not None and existing["request_hash"] != request_hash:
                raise IdempotencyConflictError(
                    "Idempotency key already used with a different request payload"
                )
            self._conn.execute(
                """
                INSERT INTO idempotency_records (
                    tenant_id, idempotency_key, request_hash, status_code, body_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, idempotency_key) DO NOTHING
                """,
                (str(tenant_id), validated_key, request_hash, status_code, body_json),
            )
            self._conn.commit()
        return IdempotencyRecord(
            request_hash=request_hash,
            status_code=status_code,
            body=body,
        )

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def retain_trial_evidence(self, evidence: Evidence) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO retained_trial_evidence VALUES (?, ?)",
                (str(evidence.trial_id), evidence.model_dump_json()),
            )

    def retained_trial_evidence(self, trial_id: UUID) -> Evidence | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM retained_trial_evidence WHERE trial_id=?", (str(trial_id),)
            ).fetchone()
        return Evidence.model_validate_json(row[0]) if row else None

    def save_release_report(
        self, tenant_id: UUID, key: str, request: dict, decision: ReleaseDecision,
        report: dict, campaign: Campaign, trials: list[Trial],
    ) -> dict:
        def write():
            self._conn.execute(
                "INSERT INTO release_reports VALUES (?, ?)", (str(decision.id), json.dumps(report))
            )
            if report["finding_source"] is not None:
                self._conn.execute(
                    "INSERT OR REPLACE INTO decided_campaigns VALUES (?, ?, ?)",
                    (str(campaign.id), campaign.model_dump_json(),
                     json.dumps([trial.model_dump(mode="json") for trial in trials])),
                )
            return decision.model_dump(mode="json")

        return self._write_idempotent(str(tenant_id), key, request, 201, write)[0]

    def save_finding_contract(self, tenant_id: UUID, key: str, request: dict, contract: RiskContract) -> dict:
        def write():
            self._conn.execute(
                "INSERT INTO contracts (id, tenant_id, project_id, data_json) VALUES (?, ?, ?, ?)",
                (str(contract.id), str(tenant_id), str(contract.project_id), contract.model_dump_json()),
            )
            return contract.model_dump(mode="json")

        return self._write_idempotent(str(tenant_id), key, request, 201, write)[0]

    def save_mechanistic_draft(
        self, *, binding: SourceBinding, slug: str, key: str, request: dict,
        compile_draft: Callable[[UUID, int], MechanisticDraft],
    ) -> dict:
        tenant, project = str(binding.tenant_id), str(binding.project_id)

        def write():
            if self._db_path != ":memory:":
                # Use the same write transaction as the insert so a concurrent review cannot race this check.
                latest = self._latest_source_review(binding)
                if latest is None or latest.id != binding.review_id:
                    from backend.core.source_eligibility import SourceEligibilityError

                    raise SourceEligibilityError("source_review_changed", "The latest source review changed during compilation")
            previous = self._conn.execute(
                "SELECT contract_id, version FROM mechanistic_contract_versions "
                "WHERE tenant_id=? AND project_id=? AND contract_slug=? ORDER BY version DESC LIMIT 1",
                (tenant, project, slug),
            ).fetchone()
            identifier, version = (UUID(previous["contract_id"]), previous["version"] + 1) if previous else (uuid4(), 1)
            draft = compile_draft(identifier, version)
            self._conn.execute(
                "INSERT INTO mechanistic_contract_versions "
                "(tenant_id, project_id, contract_id, contract_slug, version, data_json) VALUES (?, ?, ?, ?, ?, ?)",
                (tenant, project, str(identifier), slug, version, draft.model_dump_json()),
            )
            return draft.model_dump(mode="json")

        return self._write_idempotent(tenant, key, request, 201, write)[0]

    def _latest_source_review(self, binding: SourceBinding) -> FindingReview | None:
        row = self._conn.execute(
            "SELECT data FROM finding_reviews WHERE tenant=? AND finding_id=? AND revision=? ORDER BY rowid DESC LIMIT 1",
            (str(binding.tenant_id), str(binding.finding_id), binding.finding_revision),
        ).fetchone()
        return FindingReview.model_validate_json(row[0]) if row is not None else None

    def _mechanistic_records(
        self, tenant: str, contract_id: UUID, version: int,
    ) -> tuple[MechanisticDraft, list[MechanisticEvent]] | None:
        from backend.core.mechanistic_contracts import MechanisticDraft
        from backend.core.mechanistic_lifecycle import MechanisticEvent

        identity = (tenant, str(contract_id), version)
        row = self._conn.execute(
            "SELECT data_json FROM mechanistic_contract_versions WHERE tenant_id=? AND contract_id=? AND version=?",
            identity,
        ).fetchone()
        if row is None:
            return None
        events = self._conn.execute(
            "SELECT data_json FROM mechanistic_contract_events "
            "WHERE tenant_id=? AND contract_id=? AND version=? ORDER BY rowid",
            identity,
        ).fetchall()
        return MechanisticDraft.model_validate_json(row[0]), [MechanisticEvent.model_validate_json(event[0]) for event in events]

    def mechanistic_version(self, tenant_id: UUID, contract_id: UUID, version: int) -> dict | None:
        from backend.core.mechanistic_lifecycle import mechanistic_version

        with self._lock:
            records = self._mechanistic_records(str(tenant_id), contract_id, version)
        return mechanistic_version(*records).model_dump(mode="json") if records is not None else None

    def transition_mechanistic_version(
        self, *, tenant_id: UUID, contract_id: UUID, version: int, action: Action, key: str, request: dict,
        build_event: Callable[[MechanisticDraft, list[MechanisticEvent], FindingReview | None], MechanisticEvent],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> dict:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError, mechanistic_version

        tenant = str(tenant_id)

        def write():
            records = self._mechanistic_records(tenant, contract_id, version)
            if records is None:
                raise MechanisticLifecycleError("not_found", "Mechanistic contract version not found", status=404)
            draft, events = records
            review = None
            if action in {"approve", "activate"}:
                binding = draft.source.binding
                # A durable store reads the review in the same transaction as the transition.
                # The two local in-memory registries use separate SQLite connections.
                resolve_review = memory_review if self._db_path == ":memory:" else self._latest_source_review
                review = resolve_review(binding)
            event = build_event(draft, events, review)
            self._conn.execute(
                "INSERT INTO mechanistic_contract_events (tenant_id, contract_id, version, status, data_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (tenant, str(contract_id), version, event.status, event.model_dump_json()),
            )
            return mechanistic_version(draft, [*events, event]).model_dump(mode="json")

        return self._write_idempotent(tenant, key, request, 200, write)[0]

    def save_verification_subscription(
        self, *, tenant_id: UUID, selection: CreateVerificationSubscription, key: str, request: dict,
        build_subscription: Callable[[MechanisticDraft, list[MechanisticEvent], FindingReview | None], VerificationSubscription],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> dict:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError

        tenant = str(tenant_id)
        identity = (tenant, str(selection.contract_id), selection.contract_version, str(selection.family_id))

        def write():
            records = self._mechanistic_records(tenant, selection.contract_id, selection.contract_version)
            if records is None:
                raise MechanisticLifecycleError("not_found", "Mechanistic contract version not found", status=404)
            draft, events = records
            review = None
            if events and events[-1].status == "active":
                resolve_review = memory_review if self._db_path == ":memory:" else self._latest_source_review
                review = resolve_review(draft.source.binding)
            # Check eligibility while holding the same transaction as the subscription insert.
            subscription = build_subscription(draft, events, review)
            existing = self._conn.execute(
                "SELECT id FROM verification_subscriptions WHERE tenant_id=? AND contract_id=? "
                "AND contract_version=? AND family_id=?", identity,
            ).fetchone()
            if existing is not None:
                raise MechanisticLifecycleError("subscription_exists", "This contract version already subscribes to the family")
            self._conn.execute(
                "INSERT INTO verification_subscriptions "
                "(tenant_id, contract_id, contract_version, family_id, id, data_json) VALUES (?, ?, ?, ?, ?, ?)",
                (*identity, str(subscription.id), subscription.model_dump_json()),
            )
            return subscription.model_dump(mode="json")

        return self._write_idempotent(tenant, key, request, 201, write)[0]

    def verification_subscription(self, tenant_id: UUID, subscription_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM verification_subscriptions WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(subscription_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def register_model_version(
        self, *, tenant_id: UUID, key: str, request: dict, build: Callable[[], ModelVersion],
    ) -> dict:
        from backend.core.verification_subscriptions import VerificationSubscription

        tenant = str(tenant_id)

        def write():
            model = build()
            previous = self._conn.execute(
                "SELECT m.data_json, e.id FROM model_versions m JOIN verification_outbox e "
                "ON e.tenant_id=m.tenant_id AND e.model_version_id=m.id "
                "WHERE m.tenant_id=? AND m.project_id=? AND m.target_id=? AND m.registration_digest=?",
                (tenant, str(model.project_id), model.target_id, model.registration_digest),
            ).fetchone()
            if previous:
                model = ModelVersion.model_validate_json(previous[0])
                event_id = UUID(previous[1])
            else:
                event_id = uuid4()
                event = RegistrationEvent(id=event_id, model_version_id=model.id)
                rows = self._conn.execute(
                    "SELECT s.data_json FROM verification_subscriptions s JOIN mechanistic_contract_versions c "
                    "ON c.tenant_id=s.tenant_id AND c.contract_id=s.contract_id AND c.version=s.contract_version "
                    "WHERE s.tenant_id=? AND c.project_id=? AND s.family_id=? ORDER BY s.id",
                    (tenant, str(model.project_id), str(model.family_id)),
                ).fetchall()
                subscriptions = [VerificationSubscription.model_validate_json(row[0]) for row in rows]
                selected = [str(item.id) for item in subscriptions if "registration" in item.trigger_types]
                self._conn.execute(
                    "INSERT INTO model_versions (tenant_id, id, project_id, target_id, registration_digest, data_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (tenant, str(model.id), str(model.project_id), model.target_id, model.registration_digest,
                     model.model_dump_json()),
                )
                self._conn.execute(
                    "INSERT INTO verification_outbox "
                    "(tenant_id, id, model_version_id, status, subscription_ids_json, data_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (tenant, str(event_id), str(model.id), event.status, json.dumps(selected), event.model_dump_json()),
                )
            return ModelRegistrationReceipt(
                model_version=model, event_id=event_id, status_url=f"/v1/registration-events/{event_id}",
            ).model_dump(mode="json")

        return self._write_idempotent(tenant, key, request, 202, write)[0]

    def registration_event(self, tenant_id: UUID, event_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM verification_outbox WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(event_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def pending_registration_events(self, limit: int = 32) -> list[tuple[UUID, UUID]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT tenant_id, id FROM verification_outbox WHERE status='pending' ORDER BY rowid LIMIT ?", (limit,),
            ).fetchall()
        return [(UUID(row[0]), UUID(row[1])) for row in rows]

    def verification_run(self, tenant_id: UUID, run_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM verification_runs WHERE tenant_id=? AND id=?", (str(tenant_id), str(run_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def next_queued_verification(self) -> tuple[UUID, UUID] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT tenant_id, id FROM verification_runs WHERE json_extract(data_json, '$.status')='queued' "
                "ORDER BY rowid LIMIT 1",
            ).fetchone()
        return (UUID(row[0]), UUID(row[1])) if row else None

    def dispatch_registration_event(
        self, tenant_id: UUID, event_id: UUID, *, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> dict | None:
        tenant = str(tenant_id)
        identity = (tenant, str(event_id))
        with self._lock:
            row = self._conn.execute(
                "SELECT e.data_json, m.data_json FROM verification_outbox e JOIN model_versions m "
                "ON e.tenant_id=m.tenant_id AND e.model_version_id=m.id WHERE e.tenant_id=? AND e.id=?", identity,
            ).fetchone()
        if row is None:
            return None
        event = RegistrationEvent.model_validate_json(row[0])
        if event.status == "completed":
            return event.model_dump(mode="json")
        model = ModelVersion.model_validate_json(row[1])
        checkpoint_error = None
        runtime_fingerprint = None
        try:
            runtime_fingerprint = resolve_registered_runtime(model)
        except RegistrationError as exc:
            checkpoint_error = exc.code

        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current = self._conn.execute(
                "SELECT data_json, subscription_ids_json FROM verification_outbox WHERE tenant_id=? AND id=?", identity,
            ).fetchone()
            event = RegistrationEvent.model_validate_json(current[0])
            if event.status == "completed":
                return event.model_dump(mode="json")
            if runtime_fingerprint is not None:
                for subscription_id in json.loads(current[1]):
                    self._queue_registration_run(
                        event, model, UUID(subscription_id), runtime_fingerprint, clock, memory_review,
                    )
            event.status = "completed"
            event.checkpoint_error = checkpoint_error
            self._conn.execute(
                "UPDATE verification_outbox SET status=?, data_json=? WHERE tenant_id=? AND id=?",
                (event.status, event.model_dump_json(), *identity),
            )
        return event.model_dump(mode="json")

    def _queue_registration_run(
        self, event: RegistrationEvent, model: ModelVersion, subscription_id: UUID, runtime_fingerprint: str,
        clock: Callable[[], datetime], memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> None:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
        from backend.core.source_eligibility import SourceEligibilityError
        from backend.core.verification_subscriptions import VerificationSubscription

        tenant = str(model.tenant_id)
        row = self.verification_subscription(model.tenant_id, subscription_id)
        if row is None:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason="subscription_not_found"))
            return
        subscription = VerificationSubscription.model_validate(row)
        if (subscription.tenant_id, subscription.project_id, subscription.family_id) != (
            model.tenant_id, model.project_id, model.family_id,
        ) or "registration" not in subscription.trigger_types:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason="subscription_scope_changed"))
            return
        records = self._mechanistic_records(tenant, subscription.contract_id, subscription.contract_version)
        if records is None:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason="contract_not_found"))
            return
        draft, events = records
        try:
            queued_at, source = self._check_verification_source(
                draft, events, subscription.contract_digest, clock, memory_review,
            )
        except (MechanisticLifecycleError, SourceEligibilityError) as exc:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason=exc.code))
            return
        queued_day = queued_at.astimezone(timezone.utc).date().isoformat()
        if subscription.max_runs_per_day is not None:
            count = self._conn.execute(
                "SELECT COUNT(*) FROM verification_runs WHERE tenant_id=? AND subscription_id=? AND queued_day=?",
                (tenant, str(subscription_id), queued_day),
            ).fetchone()[0]
            if count >= subscription.max_runs_per_day:
                event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason="daily_run_limit"))
                return

        run = VerificationRun(
            id=uuid4(), tenant_id=model.tenant_id, project_id=model.project_id, event_id=event.id,
            subscription_id=subscription_id, model_version_id=model.id, contract_id=draft.id,
            contract_version=draft.version, contract_digest=draft.contract_digest,
            candidate_artifact_digest=model.artifact_digest, runtime_fingerprint=runtime_fingerprint,
            requested_by=model.registered_by, queued_at=queued_at,
        )
        try:
            groups = resolve_holdout_groups(draft, source)
            self._require_holdout_available(tenant, groups)
        except VerificationHoldoutError as exc:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason=exc.code))
            return
        self._conn.execute(
            "INSERT INTO verification_runs (tenant_id, id, event_id, subscription_id, queued_day, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (tenant, str(run.id), str(event.id), str(subscription_id), queued_day, run.model_dump_json(exclude_none=True)),
        )
        self._insert_holdout_reservations(run, draft, groups, queued_at)
        event.runs.append(run.id)

    def _check_verification_source(
        self, draft: MechanisticDraft, events: list[MechanisticEvent], expected_digest: str,
        clock: Callable[[], datetime], memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> tuple[datetime, VerifiedCapitalSource]:
        from backend.core.mechanistic_lifecycle import require_active_mechanistic_source

        read_review = memory_review if self._db_path == ":memory:" else self._latest_source_review
        return require_active_mechanistic_source(
            draft, events, expected_digest=expected_digest,
            latest_review=read_review(draft.source.binding) if events and events[-1].status == "active" else None,
            clock=clock,
        )

    def _require_holdout_available(self, tenant: str, groups: list[HoldoutGroup]) -> None:
        keys = [key for group in groups for key in group.identity_keys]
        placeholders = ", ".join("?" for _ in keys)
        conflict = self._conn.execute(
            f"SELECT 1 FROM verification_holdout_identities "
            f"WHERE tenant_id=? AND identity_key IN ({placeholders}) LIMIT 1", (tenant, *keys),
        ).fetchone()
        if conflict:
            raise VerificationHoldoutError("holdout_unavailable", "A frozen holdout group is already assigned")

    def _insert_holdout_reservations(
        self, run: VerificationRun, draft: MechanisticDraft, groups: list[HoldoutGroup], reserved_at: datetime,
    ) -> None:
        dataset = draft.experiment.dataset
        scope = (str(run.tenant_id), str(run.id))
        for group in groups:
            self._conn.execute(
                "INSERT INTO verification_holdout_reservations "
                "(tenant_id, run_id, group_id, dataset_id, dataset_version, dataset_digest, split, purpose, "
                "planned_looks, reserved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*scope, group.id, dataset.dataset_id, dataset.dataset_version, dataset.dataset_digest,
                 dataset.split, "fixture_surveillance", draft.policy.planned_looks, reserved_at.isoformat()),
            )
            for key in group.identity_keys:
                self._conn.execute(
                    "INSERT INTO verification_holdout_identities (tenant_id, run_id, group_id, identity_key) "
                    "VALUES (?, ?, ?, ?)", (*scope, group.id, key),
                )

    def record_verification_exposure(
        self, tenant_id: UUID, run_id: UUID, *, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> datetime | None:
        """Commit first exposure before a worker can access the run's holdout."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            raw_run = self.verification_run(tenant_id, run_id)
            if raw_run is None:
                return None
            run = VerificationRun.model_validate(raw_run)
            exposed_at, _ = self._record_verification_exposure(run, clock, memory_review)
        return exposed_at

    def _record_verification_exposure(
        self, run: VerificationRun, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> tuple[datetime, VerifiedCapitalSource]:
        tenant = str(run.tenant_id)
        scope = (tenant, str(run.id))
        reservations = self._conn.execute(
            "SELECT group_id, exposed_at FROM verification_holdout_reservations WHERE tenant_id=? AND run_id=?",
            scope,
        ).fetchall()
        if any(row[1] is not None for row in reservations):
            raise VerificationHoldoutError("holdout_already_exposed", "First access is already recorded for this run")
        records = self._mechanistic_records(tenant, run.contract_id, run.contract_version)
        if records is None:
            raise VerificationHoldoutError("contract_not_found", "The run's frozen contract version is unavailable")
        draft, events = records
        exposed_at, source = self._check_verification_source(draft, events, run.contract_digest, clock, memory_review)
        groups = resolve_holdout_groups(draft, source)
        if reservations:
            identities = self._conn.execute(
                "SELECT group_id, identity_key FROM verification_holdout_identities WHERE tenant_id=? AND run_id=?",
                scope,
            ).fetchall()
            if (
                {row[0] for row in reservations} != {group.id for group in groups}
                or {(row[0], row[1]) for row in identities}
                != {(group.id, key) for group in groups for key in group.identity_keys}
            ):
                raise VerificationHoldoutError("holdout_reservation_mismatch", "The run lacks its complete holdout")
        else:
            # Runs queued before the ledger was installed need the same gate at first access.
            self._require_holdout_available(tenant, groups)
            self._insert_holdout_reservations(run, draft, groups, exposed_at)
        self._conn.execute(
            "UPDATE verification_holdout_reservations SET exposed_at=? WHERE tenant_id=? AND run_id=?",
            (exposed_at.isoformat(), *scope),
        )
        return exposed_at, source

    def _save_verification_run(self, run: VerificationRun) -> None:
        self._conn.execute(
            "UPDATE verification_runs SET data_json=? WHERE tenant_id=? AND id=?",
            (run.model_dump_json(exclude_none=True), str(run.tenant_id), str(run.id)),
        )

    def claim_verification_execution(
        self, tenant_id: UUID, run_id: UUID, *, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> PairedVerificationClaim | None:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
        from backend.core.source_eligibility import SourceEligibilityError

        raw = self.verification_run(tenant_id, run_id)
        if raw is None or raw["status"] != "queued":
            return None
        pending = VerificationRun.model_validate(raw)
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM model_versions WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(pending.model_version_id)),
            ).fetchone()
        candidate = ModelVersion.model_validate_json(row[0]) if row else None
        rejection = self._verification_checkpoint_rejection(pending, candidate)

        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current = self.verification_run(tenant_id, run_id)
            if current is None or current["status"] != "queued":
                return None
            run = VerificationRun.model_validate(current)
            if candidate is None or rejection is not None:
                run.status, run.reason = "rejected", rejection
                self._save_verification_run(run)
                return None
            try:
                started_at, source = self._record_verification_exposure(run, clock, memory_review)
            except (MechanisticLifecycleError, SourceEligibilityError, VerificationHoldoutError) as exc:
                run.status, run.reason = "rejected", exc.code
                self._save_verification_run(run)
                return None
            execution = VerificationExecution(id=uuid4(), started_at=started_at)
            run.status, run.execution = "running", execution
            self._save_verification_run(run)
        return PairedVerificationClaim(
            run=run, execution=execution, candidate=candidate, plan=source.plan,
            reference_checkpoint_digest=source.source.checkpoint_digest,
            reference_num_layers=source.source.num_layers,
            source_manifest_digest=source.manifest_digest, matched_controls=source.source.controls,
        )

    def _verification_checkpoint_rejection(self, run: VerificationRun, candidate: ModelVersion | None) -> str | None:
        # Hash checkpoint files before taking the write lock for the eligibility and exposure transaction.
        if candidate is None or (candidate.project_id, candidate.artifact_digest) != (
            run.project_id, run.candidate_artifact_digest,
        ):
            return "checkpoint_registration_missing"
        try:
            if resolve_registered_runtime(candidate) != run.runtime_fingerprint:
                return "checkpoint_runtime_changed"
        except RegistrationError as exc:
            return exc.code
        return None

    def finish_verification_execution(
        self, tenant_id: UUID, run_id: UUID, execution_id: UUID, *, now: datetime, failed: bool,
        reason: str | None = None, result: PairedInferenceResult | None = None,
    ) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            raw = self.verification_run(tenant_id, run_id)
            if raw is None or raw["status"] != "running":
                return False
            run = VerificationRun.model_validate(raw)
            if run.execution is None or run.execution.id != execution_id:
                return False
            if result is not None and (failed or result.execution_id != execution_id):
                return False
            run.execution.finished_at = now
            run.status = "failed" if failed else "succeeded"
            run.reason = (reason or "paired_execution_failed") if failed else None
            run.paired_result = result
            self._save_verification_run(run)
        return True

    def release_report(self, decision_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM release_reports WHERE decision_id=?", (str(decision_id),)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def decided_campaign(self, campaign_id: UUID) -> tuple[Campaign, list[Trial]] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json, trials_json FROM decided_campaigns WHERE campaign_id=?", (str(campaign_id),)
            ).fetchone()
        if row is None:
            return None
        return Campaign.model_validate_json(row[0]), [Trial.model_validate(item) for item in json.loads(row[1])]

    def create_investigation(
        self, tenant: str, key: str, payload: dict, new_record: Callable[[], dict]
    ) -> dict:
        def write():
            body = new_record()
            self._conn.execute(
                "INSERT INTO investigations VALUES (?, ?, ?)",
                (tenant, body["id"], json.dumps(body)),
            )
            return body

        return self._write_idempotent(tenant, key, ["create-investigation", payload], 201, write)[0]

    def record_pilot_event(self, tenant, investigation, actor, key, event):
        def write():
            record = self._investigation(tenant, investigation)
            if not record or not record.get("pilot_cohort") or record["creator_id"] != actor:
                raise KeyError("Pilot investigation not found for this actor")
            field = "first_view" if "run_id" in event else "closure"
            if field in record:
                if field == "closure" and record[field]["limitation"] != event["limitation"]:
                    raise ValueError("This investigation is already closed")
                return record[field]
            if field == "first_view":
                run = self.get_investigation_run(tenant, investigation, event["run_id"])
                if not run or run["status"] != "succeeded" or not run.get("scored_pairs"):
                    raise ValueError("A completed, scored pair is required")
            saved = {**event, "at": datetime.now(timezone.utc).isoformat(), "actor_id": actor}
            record[field] = saved
            self._conn.execute(
                "UPDATE investigations SET data_json=? WHERE tenant_id=? AND id=?",
                (json.dumps(record), tenant, investigation),
            )
            return saved

        return self._write_idempotent(tenant, key, ["pilot", investigation, actor, event], 200, write)[0]

    def save_follow_up_draft(self, tenant, investigation, key, draft):
        def write():
            record = self._investigation(tenant, investigation)
            if record is None:
                raise KeyError("Investigation not found")
            drafts = record.setdefault("diagnostic_drafts", [])
            existing = next((item for item in drafts if item["discovery"] == draft["discovery"]
                             and item["token_role"] == draft["token_role"]), None)
            if existing:
                return existing
            if len(drafts) >= 384:
                raise ValueError("The investigation has reached its follow-up draft limit")
            drafts.append(draft)
            self._conn.execute("UPDATE investigations SET data_json=? WHERE tenant_id=? AND id=?",
                               (json.dumps(record), tenant, investigation))
            return draft

        return self._write_idempotent(tenant, key, ["follow-up-draft", investigation, draft], 201, write)[0]

    def save_investigation_plan(
        self, tenant: str, investigation: str, key: str, plan: dict,
        freeze: Callable[[dict, dict], dict], *, retention_days: int,
    ) -> dict:
        def write():
            record = self._investigation(tenant, investigation)
            if record is None:
                raise KeyError("Investigation not found")
            version, public = self._insert_investigation_plan(
                tenant, investigation, freeze(record, plan), retention_days,
            )
            public.pop("_private_inputs_digest", None)
            return {"investigation_id": investigation, "version": version, "plan": public}

        return self._write_idempotent(tenant, key, ["save-plan", investigation, plan], 201, write)[0]

    def _insert_investigation_plan(self, tenant: str, investigation: str, plan: dict, retention_days: int):
        version = self._conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM investigation_plans"
            " WHERE tenant_id=? AND investigation_id=?", (tenant, investigation),
        ).fetchone()[0]
        public = redact_investigation(plan)
        protected = public != plan
        if protected:
            public["_private_inputs_digest"] = compute_request_hash(plan)
        self._conn.execute(
            "INSERT INTO investigation_plans VALUES (?, ?, ?, ?)",
            (tenant, investigation, version, json.dumps(public)),
        )
        if protected:
            expiry = datetime.now(timezone.utc) + timedelta(days=retention_days)
            self._conn.execute(
                "INSERT INTO investigation_plan_private_inputs VALUES (?, ?, ?, ?, ?)",
                (tenant, investigation, version, expiry.isoformat(), json.dumps(plan)),
            )
        return version, public

    def execution_plan(self, tenant: str, investigation: str, version: int, plan: dict) -> dict:
        digest = plan.get("_private_inputs_digest")
        if digest is None:
            return plan
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM investigation_plan_private_inputs"
                " WHERE tenant_id=? AND investigation_id=? AND version=? AND expires_at>?",
                (tenant, investigation, version, datetime.now(timezone.utc).isoformat()),
            ).fetchone()
        if row is None:
            raise PlanInputUnavailableError("Private inputs expired or are unavailable.")
        original = json.loads(row["data_json"])
        if compute_request_hash(original) != digest:
            raise PlanInputUnavailableError("Private input digest mismatch.")
        return original

    def purge_expired_plan_inputs(self, *, now: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM investigation_plan_private_inputs WHERE expires_at<=?", (now.isoformat(),),
            )

    def accept_investigation_run(
        self, tenant: str, investigation: str, key: str, payload: dict,
        new_run: Callable[[dict, dict, int, dict | None], dict],
        *, benchmark_plan: Callable[[dict], dict] | None = None, retention_days: int = 30,
    ) -> tuple[dict, bool]:
        def write():
            record = self._investigation(tenant, investigation)
            if record is None:
                raise KeyError("Investigation not found")
            source = payload.get("source_run_id")
            if benchmark_plan:
                version, plan = self._insert_investigation_plan(
                    tenant, investigation, benchmark_plan(record), retention_days,
                )
            else:
                version = payload["plan_version"]
                row = self._conn.execute(
                    "SELECT data_json FROM investigation_plans WHERE tenant_id=? AND investigation_id=? AND version=?",
                    (tenant, investigation, version),
                ).fetchone()
                if row is None:
                    raise KeyError("Investigation or plan not found")
                plan = json.loads(row["data_json"])
            original = None
            if source:
                parent = self._conn.execute(
                    "SELECT plan_version, data_json FROM investigation_runs"
                    " WHERE tenant_id=? AND investigation_id=? AND id=?",
                    (tenant, investigation, source),
                ).fetchone()
                if parent is None:
                    raise KeyError("Source run not found")
                if parent["plan_version"] != version:
                    raise ValueError("A rerun must use the source run's plan version")
                original = json.loads(parent["data_json"])
            body = new_run(record, plan, version, original)
            if original:
                if trace_id := original.get("trace_id"):
                    body["_trace"]["links"].append({
                        "trace_id": trace_id, "run_id": source,
                        "span_id": original.get("_trace", {}).get("root_span_id"),
                    })
            self._conn.execute(
                "INSERT INTO investigation_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (tenant, investigation, body["run_id"], version, source, body["created_at"],
                 "queued", json.dumps(body)),
            )
            return {key: value for key, value in body.items() if not key.startswith("_")}

        return self._write_idempotent(tenant, key, ["submit-run", investigation, payload], 202, write)

    def _write_idempotent(
        self, tenant: str, key: str, request: list | dict, status: int, write: Callable[[], dict]
    ) -> tuple[dict, bool]:
        request_hash = compute_request_hash(request)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            previous = self._conn.execute(
                "SELECT request_hash, body_json FROM idempotency_records WHERE tenant_id=? AND idempotency_key=?",
                (tenant, key),
            ).fetchone()
            if previous:
                if previous["request_hash"] != request_hash:
                    raise IdempotencyConflictError("Idempotency key already used with a different request payload")
                return json.loads(previous["body_json"]), False
            body = write()
            self._conn.execute(
                "INSERT INTO idempotency_records VALUES (?, ?, ?, ?, ?)",
                (tenant, key, request_hash, status, json.dumps(body)),
            )
            return body, True

    def forensics_signal_check(self, tenant: str, target: str, configuration: str, signal: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM forensics_signal_checks WHERE tenant_id=? AND target_id=?"
                " AND configuration=? AND signal=?", (tenant, target, configuration, signal),
            ).fetchone()
        return json.loads(row["data_json"]) if row else None

    def save_forensics_signal_check(
        self, tenant: str, target: str, configuration: str, key: str, payload: dict, result: dict,
    ) -> dict:
        def write():
            self._conn.execute(
                "INSERT INTO forensics_signal_checks VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(tenant_id, target_id, configuration, signal)"
                " DO UPDATE SET data_json=excluded.data_json",
                (tenant, target, configuration, payload["signal"], json.dumps(result)),
            )
            return result

        return self._write_idempotent(tenant, key, ["signal-check", target, configuration, payload], 201, write)[0]

    def register_benchmark(self, tenant: str, key: str, spec: dict) -> dict:
        def write():
            current = self.get_benchmark(tenant, spec["id"], spec["version"])
            if current is not None:
                if any(current[field] != value for field, value in spec.items()):
                    raise ValueError("Benchmark versions are immutable")
                return current
            self._conn.execute(
                "INSERT INTO benchmark_versions VALUES (?, ?, ?, ?, NULL)",
                (tenant, spec["id"], spec["version"], json.dumps(spec)),
            )
            return {**spec, "status": "draft"}

        return self._write_idempotent(tenant, key, ["register-benchmark", spec], 201, write)[0]

    def benchmark_catalog(self, tenant: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT spec_json, promotion_json FROM benchmark_versions WHERE tenant_id=?"
                " ORDER BY benchmark_id, version DESC", (tenant,),
            ).fetchall()
        return [{**{key: spec[key] for key in ("id", "version", "name", "access_mode", "supported_models",
                                               "required_signals", "scorer_version", "limitations")},
                 **self._benchmark_verification(row["promotion_json"])}
                for row in rows for spec in [json.loads(row["spec_json"])]]

    def get_benchmark(self, tenant: str, benchmark: str, version: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT spec_json, promotion_json FROM benchmark_versions"
                " WHERE tenant_id=? AND benchmark_id=? AND version=?", (tenant, benchmark, version),
            ).fetchone()
        if row is None:
            return None
        result = {**json.loads(row["spec_json"]), **self._benchmark_verification(row["promotion_json"])}
        if row["promotion_json"]:
            result["promotion"] = json.loads(row["promotion_json"])
        return result

    @staticmethod
    def _benchmark_verification(promotion_json: str | None) -> dict:
        if not promotion_json:
            return {"status": "draft"}
        if json.loads(promotion_json).get("validator"):
            return {"status": "supported", "verification_status": "verified"}
        return {"status": "unverified", "verification_status": "legacy_unverified"}

    def promote_benchmark(
        self, tenant: str, benchmark: str, version: int, key: str, payload: dict,
        verify: Callable[[dict, dict], dict],
    ) -> dict:
        def write():
            spec = self.get_benchmark(tenant, benchmark, version)
            if spec is None:
                raise KeyError("Benchmark version not found")
            if spec["status"] == "supported":
                raise ValueError("Benchmark version is already promoted")
            runs = []
            for run_id in (payload["reference_run_id"], payload["reproduction_run_id"]):
                row = self._conn.execute(
                    "SELECT r.status, r.data_json, p.data_json AS plan FROM investigation_runs r"
                    " JOIN investigation_plans p USING (tenant_id, investigation_id)"
                    " WHERE r.tenant_id=? AND r.id=? AND p.version=r.plan_version", (tenant, run_id),
                ).fetchone()
                if row is None:
                    raise KeyError("Reference or reproduction run not found")
                runs.append({**json.loads(row["data_json"]), "status": row["status"], "plan": json.loads(row["plan"])})
            promotion = verify(*runs)
            if "promotion" in spec:
                promotion = {**promotion, "previous_promotion": spec["promotion"]}
            self._conn.execute(
                "UPDATE benchmark_versions SET promotion_json=? WHERE tenant_id=? AND benchmark_id=? AND version=?",
                (json.dumps(promotion), tenant, benchmark, version),
            )
            return {**spec, "status": "supported", "verification_status": "verified", "promotion": promotion}

        return self._write_idempotent(tenant, key, ["promote-benchmark", benchmark, version, payload], 200, write)[0]

    def _investigation(self, tenant: str, investigation: str) -> dict | None:
        row = self._conn.execute(
            "SELECT data_json FROM investigations WHERE tenant_id=? AND id=?", (tenant, investigation)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def list_investigations(
        self, tenant: str, *, project_id: str | None = None, model_revision: str | None = None,
        operation: str | None = None, outcome: str | None = None,
    ) -> list[dict]:
        run_filter = any(value is not None for value in (model_revision, operation, outcome))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT i.data_json, r.id, r.created_at, r.status,
                       json_extract(r.data_json, '$.outcome') AS outcome
                FROM investigations i
                LEFT JOIN investigation_runs r ON r.rowid = (
                    SELECT rowid FROM investigation_runs
                    WHERE tenant_id=i.tenant_id AND investigation_id=i.id
                      AND (:operation IS NULL OR COALESCE(json_extract(data_json, '$.operation'), 'behavioral')=:operation)
                      AND (:outcome IS NULL OR json_extract(data_json, '$.outcome')=:outcome)
                      AND (:revision IS NULL OR EXISTS (
                          SELECT 1 FROM json_each(data_json, '$.observations') AS observation
                          WHERE json_extract(observation.value, '$.observed_revision')=:revision
                      ))
                    ORDER BY created_at DESC, rowid DESC LIMIT 1
                )
                WHERE i.tenant_id=:tenant AND (:run_filter=0 OR r.id IS NOT NULL)
                  AND (:project IS NULL OR json_extract(i.data_json, '$.project_id')=:project)
                ORDER BY COALESCE(r.created_at, json_extract(i.data_json, '$.created_at')) DESC
                """,
                {"tenant": tenant, "project": project_id, "revision": model_revision,
                 "operation": operation, "outcome": outcome, "run_filter": int(run_filter)},
            ).fetchall()
        return [{
            **json.loads(row["data_json"]), "last_run_id": row["id"], "last_run_at": row["created_at"],
            "last_run_status": row["status"], "last_run_outcome": row["outcome"],
        } for row in rows]

    def get_investigation(self, tenant: str, investigation: str) -> dict | None:
        with self._lock:
            record = self._investigation(tenant, investigation)
            if record is None:
                return None
            runs = self._conn.execute(
                """
                SELECT id AS run_id, plan_version, created_at, status, source_run_id,
                       json_extract(data_json, '$.outcome') AS outcome
                FROM investigation_runs WHERE tenant_id=? AND investigation_id=?
                ORDER BY created_at DESC, rowid DESC
                """,
                (tenant, investigation),
            ).fetchall()
        return {**record, "runs": [dict(run) for run in runs]}

    def get_investigation_run(self, tenant: str, investigation: str, run_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT r.status, r.data_json, p.data_json AS plan
                FROM investigation_runs r
                JOIN investigation_plans p USING (tenant_id, investigation_id)
                WHERE r.tenant_id=? AND r.investigation_id=? AND r.id=? AND r.plan_version=p.version
                """,
                (tenant, investigation, run_id),
            ).fetchone()
        if row is None:
            return None
        return {**json.loads(row["data_json"]), "status": row["status"], "plan": json.loads(row["plan"])}

    def claim_investigation_run(self, targets: tuple[tuple[str, str], ...], *, now: datetime):
        """Claim one queued run and persist a lease before executing model code."""
        if not targets:
            return None
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                """
                SELECT r.tenant_id, r.investigation_id, r.id, r.data_json, p.data_json AS plan
                FROM investigation_runs r JOIN investigation_plans p USING (tenant_id, investigation_id)
                WHERE r.status='queued' AND r.plan_version=p.version AND EXISTS (
                    SELECT 1 FROM json_each(?) AS target
                    WHERE json_extract(target.value, '$[0]')=r.tenant_id
                      AND json_extract(target.value, '$[1]')=json_extract(r.data_json, '$.target.target_id')
                )
                ORDER BY r.created_at, r.rowid LIMIT 1
                """, (json.dumps(targets),),
            ).fetchone()
            if row is None:
                return None
            scope = (row["tenant_id"], row["investigation_id"], row["id"])
            data, plan = json.loads(row["data_json"]), json.loads(row["plan"])
            duration = plan["resource_limit"]["max_runtime_seconds"]
            attempt = {
                "attempt_id": uuid4().hex, "status": "running", "started_at": now.isoformat(),
                "lease_expires_at": (now + timedelta(seconds=duration)).isoformat(),
                "budget_seconds": duration,
                "resource_limit": plan["resource_limit"],
            }
            data.update(started_at=now.isoformat(), attempts=[attempt])
            self._save_run(scope, "running", data)
            return scope, {**data, "plan": plan}

    def reserve_upload(self, scope, attempt_id: str, artifact_id: str, namespace: str) -> bool:
        """Commit the cleanup record before issuing a PUT, while the lease is valid."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            return self._conn.execute(
                """
                INSERT INTO investigation_uploads
                    (tenant_id, investigation_id, run_id, attempt_id, artifact_id, namespace)
                SELECT tenant_id, investigation_id, id, ?, ?, ? FROM investigation_runs
                WHERE tenant_id=? AND investigation_id=? AND id=? AND status='running'
                  AND json_extract(data_json, '$.attempts[0].attempt_id')=?
                  AND json_extract(data_json, '$.attempts[0].lease_expires_at')>?
                """, (attempt_id, artifact_id, namespace, *scope, attempt_id, datetime.now(timezone.utc).isoformat()),
            ).rowcount == 1

    def abandoned_uploads(self, namespace: str):
        # Terminal runs cannot publish again. Read only journal entries that
        # survived the manifest transaction, never scan or list the bucket.
        with self._lock:
            return self._conn.execute(
                """
                SELECT u.tenant_id, u.investigation_id, u.run_id, u.attempt_id, u.artifact_id
                FROM investigation_uploads u JOIN investigation_runs r
                  ON r.tenant_id=u.tenant_id AND r.investigation_id=u.investigation_id AND r.id=u.run_id
                WHERE u.namespace=? AND r.status IN ('failed','interrupted','succeeded')
                ORDER BY u.rowid LIMIT 100
                """, (namespace,),
            ).fetchall()

    def _clear_upload(self, scope, attempt_id, artifact_id):
        return self._conn.execute(
            "DELETE FROM investigation_uploads WHERE tenant_id=? AND investigation_id=? AND run_id=?"
            " AND attempt_id=? AND artifact_id=?", (*scope, attempt_id, artifact_id),
        ).rowcount

    def acknowledge_discard(self, scope, attempt_id, artifact_id):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._clear_upload(scope, attempt_id, artifact_id)

    def advance_investigation_attempt(
        self, scope: tuple[str, str, str], attempt_id: str, change: Callable[[dict], None],
        *, status: str = "running", published_ids: tuple[str, ...] = (),
    ) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT data_json FROM investigation_runs WHERE tenant_id=? AND investigation_id=?"
                " AND id=? AND status='running'", scope,
            ).fetchone()
            if row is None:
                return False
            data = json.loads(row[0])
            attempt = data["attempts"][-1]
            now = datetime.now(timezone.utc).isoformat()
            if attempt["attempt_id"] != attempt_id or attempt["lease_expires_at"] <= now:
                return False
            change(data)
            for artifact_id in published_ids:
                if self._clear_upload(scope, attempt_id, artifact_id) != 1:
                    raise RuntimeError("Artifact publication requires a reserved upload")
            if status != "running":
                attempt.update(status=status, finished_at=now)
                attempt["consumed_runtime_seconds"] = max(
                    0, (datetime.fromisoformat(now) - datetime.fromisoformat(attempt["started_at"])).total_seconds(),
                )
                data["finished_at"] = now
            self._save_run(scope, status, data)
            return True

    def reconcile_expired_investigation_leases(self, *, now: datetime) -> None:
        timestamp = now.isoformat()
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                """
                SELECT tenant_id, investigation_id, id, data_json FROM investigation_runs
                WHERE status='running' AND COALESCE(json_extract(data_json, '$.attempts[0].lease_expires_at'), '')<=?
                """, (timestamp,),
            ).fetchall()
            for tenant, investigation, run_id, body in rows:
                self._interrupt_run((tenant, investigation, run_id), json.loads(body), now)

    def interrupt_investigation_attempt(
        self, scope: tuple[str, str, str], attempt_id: str, *, now: datetime,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT data_json FROM investigation_runs WHERE tenant_id=? AND investigation_id=?"
                " AND id=? AND status='running'", scope,
            ).fetchone()
            if row is not None:
                data = json.loads(row[0])
                if data["attempts"][-1]["attempt_id"] == attempt_id:
                    self._interrupt_run(scope, data, now)

    def cancel_diagnostic_run(self, scope: tuple[str, str, str], actor: str, key: str, *, now: datetime) -> dict:
        def write():
            row = self._conn.execute(
                "SELECT status, data_json FROM investigation_runs WHERE tenant_id=? AND investigation_id=? AND id=?",
                scope,
            ).fetchone()
            if row is None:
                raise KeyError("Investigation run not found")
            data = json.loads(row["data_json"])
            if data.get("operation") != "diagnostic":
                raise ValueError("Cancellation is available for diagnostic runs")
            status = row["status"]
            if status in {"queued", "running"}:
                data["cancelled_by"] = actor
                status = "cancelled"
                self._interrupt_run(scope, data, now, status=status)
            return {"run_id": scope[2], "status": status, "status_url": data["status_url"]}

        return self._write_idempotent(scope[0], key, ["cancel-diagnostic", scope[1:], actor], 200, write)[0]

    def investigation_attempt_cancelled(self, scope: tuple[str, str, str]) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM investigation_runs WHERE tenant_id=? AND investigation_id=? AND id=?", scope,
            ).fetchone()
        return row is not None and row["status"] == "cancelled"

    def _interrupt_run(self, scope: tuple[str, str, str], data: dict, now: datetime, *, status="interrupted") -> None:
        timestamp = now.isoformat()
        if data.get("attempts"):
            data["attempts"][-1].update(status=status, finished_at=timestamp, completion="unknown")
            data["attempts"][-1]["consumed_runtime_seconds"] = max(
                0, (now - datetime.fromisoformat(data["attempts"][-1]["started_at"])).total_seconds(),
            )
        for span in data.get("_trace", {}).get("spans", []):
            if span["operation"] == "worker" and span.get("ended_at") is None:
                span.update(ended_at=timestamp, status=status, duration_ms=(
                    now - datetime.fromisoformat(span["started_at"])
                ).total_seconds() * 1000)
        data.update(outcome="inconclusive", finished_at=timestamp, error=(
            "Diagnostic execution was cancelled." if status == "cancelled" else
            "Worker stopped or its lease expired. In-flight model call completion is unknown."
        ))
        if benchmark := data.get("benchmark"):
            data["benchmark_result"] = {
                "status": "evaluator_failure", "eligible_pairs": 0, "excluded_pairs": benchmark["planned_pairs"],
                "baseline_accuracy": None, "changed_accuracy": None, "score_delta": None, "evidence_refs": [],
            }
        self._save_run(scope, status, data)

    def record_investigation_process(self, scope, attempt_id, usage, *, reason=None):
        """Attach supervisor measurements to exactly its accepted attempt."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT status, data_json FROM investigation_runs WHERE tenant_id=? AND investigation_id=? AND id=?",
                scope,
            ).fetchone()
            if row is None:
                return
            data = json.loads(row["data_json"])
            if not data.get("attempts") or data["attempts"][-1]["attempt_id"] != attempt_id:
                return
            attempt = data["attempts"][-1]
            attempt["resource_usage"] = usage
            if reason:
                attempt["stop_reason"] = reason
            self._save_run(scope, row["status"], data)

    def purge_expired_investigation_traces(self, *, now: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE investigation_runs
                SET data_json=json_set(data_json, '$._trace.spans', json('[]'), '$._trace.expired', json('true'))
                WHERE json_extract(data_json, '$._trace.retention_until')<=?
                  AND (COALESCE(CAST(json_extract(data_json, '$._trace.expired') AS TEXT), '0') IN ('0', 'false')
                       OR json_array_length(data_json, '$._trace.spans')>0)
                """, (now.isoformat(),),
            )

    def pending_investigation_trace_exports(self, *, now: datetime) -> list[tuple]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT tenant_id, investigation_id, id, json_extract(data_json, '$._trace')
                FROM investigation_runs
                WHERE status IN ('succeeded', 'failed', 'interrupted')
                  AND json_extract(data_json, '$._trace.retention_until')>?
                  AND json_extract(data_json, '$._trace.exported_at') IS NULL
                ORDER BY created_at LIMIT 10
                """, (now.isoformat(),),
            ).fetchall()
        return [(tuple(row[:3]), json.loads(row[3])) for row in rows]

    def mark_investigation_trace_exported(
        self, scope: tuple[str, str, str], outcome: str, *, now: datetime,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE investigation_runs SET data_json=json_set("
                "data_json, '$._trace.exported_at', ?, '$._trace.export_outcome', ?)"
                " WHERE tenant_id=? AND investigation_id=? AND id=?",
                (now.isoformat(), outcome, *scope),
            )

    def _save_run(self, scope: tuple[str, str, str], status: str, data: dict) -> None:
        self._conn.execute(
            "UPDATE investigation_runs SET status=?, data_json=? WHERE tenant_id=? AND investigation_id=? AND id=?",
            (status, json.dumps(data), *scope),
        )

    def save_forensics_job(
        self,
        job_id: str,
        tenant_id: UUID | str,
        target_id: str,
        status: str,
        expires_at: float | None,
        data: dict[str, Any],
    ) -> None:
        """Persist or update a standalone forensics job record."""
        payload = json.dumps(data)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO forensics_jobs (job_id, tenant_id, target_id, status, expires_at, data_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    expires_at=excluded.expires_at,
                    data_json=excluded.data_json
                """,
                (job_id, str(tenant_id), target_id, status, expires_at, payload),
            )
            self._conn.commit()

    def get_forensics_job(self, job_id: str) -> dict[str, Any] | None:
        """Load a persisted forensics job record by ID."""
        with self._lock:
            row = self._conn.execute(
                "SELECT tenant_id, target_id, status, expires_at, data_json"
                " FROM forensics_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        record = json.loads(row["data_json"])
        record["tenant_id"] = UUID(row["tenant_id"])
        record["target_id"] = row["target_id"]
        record["status"] = row["status"]
        record["expires_at"] = row["expires_at"]
        return record

    def list_forensics_jobs(self, tenant_id: UUID | str | None = None) -> dict[str, dict[str, Any]]:
        """List persisted forensics jobs, optionally filtered by tenant."""
        with self._lock:
            if tenant_id is None:
                rows = self._conn.execute(
                    "SELECT job_id, tenant_id, target_id, status, expires_at, data_json FROM forensics_jobs"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT job_id, tenant_id, target_id, status, expires_at, data_json"
                    " FROM forensics_jobs WHERE tenant_id=?",
                    (str(tenant_id),),
                ).fetchall()
        jobs: dict[str, dict[str, Any]] = {}
        for row in rows:
            record = json.loads(row["data_json"])
            record["tenant_id"] = UUID(row["tenant_id"])
            record["target_id"] = row["target_id"]
            record["status"] = row["status"]
            record["expires_at"] = row["expires_at"]
            jobs[row["job_id"]] = record
        return jobs

    def count_forensics_jobs(self) -> tuple[int, int]:
        """Return (total_count, active_count) for queued/running forensics jobs."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total,"
                " COALESCE(SUM(CASE WHEN status IN ('queued', 'running') THEN 1 ELSE 0 END), 0) AS active"
                " FROM forensics_jobs"
            ).fetchone()
        return int(row["total"]), int(row["active"])

    def interrupt_standalone_job(self, identifier: str, owner: str, *, expires_at: float) -> None:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT data_json FROM forensics_jobs WHERE job_id=? AND status IN ('queued','running')", (identifier,),
            ).fetchone()
            if row is None:
                return
            data = json.loads(row[0])
            if data.get("_owner", {}).get("id") != owner:
                return
            data.update(stop_reason="worker_stopped", error="The standalone worker stopped. Completion is unknown.")
            self._conn.execute("UPDATE forensics_jobs SET status='interrupted', expires_at=?, data_json=? WHERE job_id=?",
                               (expires_at, json.dumps(data), identifier))

    def purge_expired_forensics_jobs(self, *, now: float) -> int:
        """Delete expired forensics jobs and return the number of deleted rows."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM forensics_jobs WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (now,),
            )
            self._conn.commit()
            return int(cursor.rowcount)

    def register_dataset(
        self,
        tenant: str,
        key: str,
        actor_id: str,
        spec: dict[str, Any],
        *,
        content_digest: str,
        split_counts: dict[str, int],
    ) -> dict[str, Any]:
        """Persist an immutable versioned dataset with idempotency protection."""
        def write() -> dict[str, Any]:
            current = self.get_dataset(tenant, spec["dataset_id"], spec["version"])
            if current is not None:
                if current["content_digest"] != content_digest or current["name"] != spec["name"]:
                    raise ValueError("Dataset versions are immutable")
                return current
            now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                "INSERT INTO datasets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tenant,
                    spec["dataset_id"],
                    spec["version"],
                    spec["name"],
                    spec.get("description", ""),
                    content_digest,
                    json.dumps(split_counts),
                    json.dumps(spec["items"]),
                    now,
                    actor_id,
                ),
            )
            return {
                **spec,
                "content_digest": content_digest,
                "split_counts": split_counts,
                "created_at": now,
                "created_by": actor_id,
            }

        return self._write_idempotent(tenant, key, ["register-dataset", spec], 201, write)[0]

    def list_datasets(self, tenant: str) -> list[dict[str, Any]]:
        """List dataset version summaries for a tenant."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT dataset_id, version, name, description, content_digest,"
                " split_counts_json, created_at, created_by"
                " FROM datasets WHERE tenant_id=? ORDER BY dataset_id, version DESC",
                (tenant,),
            ).fetchall()
        summaries: list[dict[str, Any]] = []
        for row in rows:
            split_counts = json.loads(row["split_counts_json"])
            summaries.append(
                {
                    "dataset_id": row["dataset_id"],
                    "version": row["version"],
                    "name": row["name"],
                    "description": row["description"],
                    "content_digest": row["content_digest"],
                    "split_counts": split_counts,
                    "item_count": sum(split_counts.values()),
                    "created_at": row["created_at"],
                    "created_by": row["created_by"],
                }
            )
        return summaries

    def get_dataset(self, tenant: str, dataset_id: str, version: int) -> dict[str, Any] | None:
        """Fetch a full versioned dataset for a tenant."""
        with self._lock:
            row = self._conn.execute(
                "SELECT dataset_id, version, name, description, content_digest,"
                " split_counts_json, items_json, created_at, created_by"
                " FROM datasets WHERE tenant_id=? AND dataset_id=? AND version=?",
                (tenant, dataset_id, version),
            ).fetchone()
        if row is None:
            return None
        return {
            "dataset_id": row["dataset_id"],
            "version": row["version"],
            "name": row["name"],
            "description": row["description"],
            "content_digest": row["content_digest"],
            "split_counts": json.loads(row["split_counts_json"]),
            "items": json.loads(row["items_json"]),
            "created_at": row["created_at"],
            "created_by": row["created_by"],
        }

    def register_template(
        self,
        tenant: str,
        key: str,
        actor_id: str,
        spec: dict[str, Any],
        *,
        content_digest: str,
    ) -> dict[str, Any]:
        """Persist an immutable versioned forensic experiment template."""
        def write() -> dict[str, Any]:
            current = self.get_template(tenant, spec["template_id"], spec["version"])
            if current is not None:
                if current["content_digest"] != content_digest:
                    raise ValueError("Template versions are immutable")
                return current
            now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                "INSERT INTO forensic_templates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tenant,
                    spec["template_id"],
                    spec["version"],
                    spec["name"],
                    spec.get("description", ""),
                    spec["kind"],
                    spec["mode"],
                    content_digest,
                    json.dumps(spec),
                    now,
                    actor_id,
                ),
            )
            return {
                **spec,
                "content_digest": content_digest,
                "created_at": now,
                "created_by": actor_id,
            }

        return self._write_idempotent(tenant, key, ["register-template", spec], 201, write)[0]

    def list_templates(self, tenant: str) -> list[dict[str, Any]]:
        """List forensic experiment templates for a tenant."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT content_digest, spec_json, created_at, created_by"
                " FROM forensic_templates WHERE tenant_id=? ORDER BY template_id, version DESC",
                (tenant,),
            ).fetchall()
        return [
            {
                **json.loads(row["spec_json"]),
                "content_digest": row["content_digest"],
                "created_at": row["created_at"],
                "created_by": row["created_by"],
            }
            for row in rows
        ]

    def get_template(self, tenant: str, template_id: str, version: int) -> dict[str, Any] | None:
        """Fetch a single versioned forensic template for a tenant."""
        with self._lock:
            row = self._conn.execute(
                "SELECT content_digest, spec_json, created_at, created_by"
                " FROM forensic_templates WHERE tenant_id=? AND template_id=? AND version=?",
                (tenant, template_id, version),
            ).fetchone()
        if row is None:
            return None
        return {
            **json.loads(row["spec_json"]),
            "content_digest": row["content_digest"],
            "created_at": row["created_at"],
            "created_by": row["created_by"],
        }

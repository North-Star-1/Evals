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
from importlib.resources import files
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Callable
from uuid import UUID, uuid4

from backend.core.capability_probes import CapabilityProof, capability_profile, probe_registration
from backend.core.findings import FindingReview
from backend.core.idempotency import (
    IdempotencyConflictError,
    IdempotencyRecord,
    compute_request_hash,
    validate_idempotency_key,
)
from backend.core.investigation_redaction import redact_investigation
from backend.core.control_database import connect_control_database, is_postgres
from backend.core.model_composition import LoRAComposition
from backend.core.paired_inference_results import PairedCell, PairedInferenceError, PairedInferenceResult, verify_measurement_provenance
from backend.core.paired_plan import (
    FrozenCheckpoint, FrozenPairedPlan, SubmitVerification, VerificationChild, VerificationChildManifest, VerificationPlanView,
    VerificationSubmissionReceipt, child_manifests, freeze_paired_plan, validate_paired_result,
)
from backend.core.registration_dispatch import (
    ModelFamilyHistory, ModelParent, ModelRegistrationReceipt, ModelVersion, ModelVersionLineage,
    PairedVerificationClaim, RegistrationError, RegistrationEvent, RegistrationSkip, VerificationExecution,
    VerificationRun, freeze_reference_checkpoint, operator_checkpoint_registry, resolve_registered_checkpoint,
    resolve_registration_entry,
)
from backend.core.verification_holdout import HoldoutGroup, VerificationHoldoutError, resolve_holdout_groups
from backend.core.verification_recovery import (
    DEFAULT_LEASE_SECONDS, MAX_ATTEMPTS, AcceptedVerificationCell, VerificationAttempt, VerificationCancellation,
    VerificationProgress,
)
from backend.core.verification_subscriptions import SubscriptionRevision, VerificationSubscription
from backend.core.verification_triggers import (
    DELIVERY_WINDOW, SkippedSlots, TriggerError, TriggerSkip, VerificationTriggerEvent, authorize_ci_trigger,
    first_daily_slot, latest_daily_slot,
)
from backend.schemas.entities import Campaign, Evidence, Project, ReleaseDecision, RiskContract, Trial

if TYPE_CHECKING:
    from backend.core.behavioral_comparison_models import BehavioralComparisonReport, BehavioralComparisonRow, CheckpointComparisonRun
    from backend.core.checkpoint_compatibility import ComparisonPreflightRequest
    from backend.core.mechanistic_contracts import MechanisticDraft
    from backend.core.mechanistic_lifecycle import Action, MechanisticEvent
    from backend.core.source_eligibility import SourceBinding, VerifiedCapitalSource
    from backend.core.verification_subscriptions import CreateVerificationSubscription


class PlanInputUnavailableError(ValueError):
    """The worker cannot read the private portion of a frozen plan."""


_VERIFICATION_RUN_COLUMNS = """
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    subscription_id TEXT,
    queued_day TEXT NOT NULL,
    data_json TEXT NOT NULL,
    trigger_event_id TEXT,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, event_id) REFERENCES verification_outbox (tenant_id, id),
    FOREIGN KEY (tenant_id, subscription_id) REFERENCES verification_subscriptions (tenant_id, id)
"""


def _verification_timestamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="microseconds")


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

                """
                + f"CREATE TABLE IF NOT EXISTS verification_runs ({_VERIFICATION_RUN_COLUMNS});"
                + """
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
            self._migrate_model_lineage()
            self._apply_control_migration("0003_capability_proofs.sql")
            self._upgrade_verification_run_triggers()
            self._apply_control_migration("0004_verification_plans.sql")
            self._apply_control_migration("0005_verification_recovery.sql")
            self._apply_control_migration("0006_behavioral_comparisons.sql")
            self._apply_control_migration("0007_mechanistic_decisions.sql")
            self._apply_control_migration("0008_continuous_triggers.sql")

    def _upgrade_verification_run_triggers(self) -> None:
        if is_postgres(self._db_path):
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                required = self._conn.execute(
                    "SELECT is_nullable FROM information_schema.columns WHERE table_schema=current_schema() "
                    "AND table_name='verification_runs' AND column_name='subscription_id'",
                ).fetchone()[0]
                if required == "NO":
                    self._conn.execute("ALTER TABLE verification_runs ALTER COLUMN subscription_id DROP NOT NULL")
                self._conn.execute("ALTER TABLE verification_runs ADD COLUMN IF NOT EXISTS trigger_event_id TEXT")
                self._conn.execute(
                    "ALTER TABLE verification_runs DROP CONSTRAINT IF EXISTS verification_runs_tenant_id_event_id_subscription_id_key",
                )
            return

        self._conn.execute("PRAGMA foreign_keys=OFF")
        try:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                columns = self._conn.execute("PRAGMA table_info(verification_runs)").fetchall()
                has_trigger = any(row["name"] == "trigger_event_id" for row in columns)
                legacy_unique = any(row["origin"] == "u" for row in self._conn.execute("PRAGMA index_list(verification_runs)").fetchall())
                if has_trigger and not legacy_unique and not any(
                    row["name"] == "subscription_id" and row["notnull"] for row in columns
                ):
                    return
                self._conn.execute(f"CREATE TABLE verification_runs_with_manual ({_VERIFICATION_RUN_COLUMNS})")
                trigger = "trigger_event_id" if has_trigger else "NULL"
                self._conn.execute(
                    "INSERT INTO verification_runs_with_manual "
                    "(rowid, tenant_id, id, event_id, subscription_id, queued_day, data_json, trigger_event_id) "
                    f"SELECT rowid, tenant_id, id, event_id, subscription_id, queued_day, data_json, {trigger} FROM verification_runs",
                )
                self._conn.execute("DROP TABLE verification_runs")
                self._conn.execute("ALTER TABLE verification_runs_with_manual RENAME TO verification_runs")
                self._conn.execute("CREATE INDEX idx_verification_runs_quota ON verification_runs(tenant_id, subscription_id, queued_day)")
                if self._conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Verification run migration failed the foreign key check")
        finally:
            self._conn.execute("PRAGMA foreign_keys=ON")

    def _migrate_model_lineage(self) -> None:
        """Backfill family identities in one transaction without touching legacy JSON."""
        self._apply_control_migration("0002_model_lineage.sql")

    def _apply_control_migration(self, filename: str) -> None:
        migration = files("backend").joinpath("migrations", filename).read_text(encoding="utf-8")
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for statement in migration.split(";"):
                if statement.strip():
                    self._conn.execute(statement)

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
        compile_draft: Callable[[UUID, int, FindingReview], MechanisticDraft],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> dict:
        tenant, project = str(binding.tenant_id), str(binding.project_id)

        def write():
            read_review = memory_review if self._db_path == ":memory:" else self._latest_source_review
            latest = read_review(binding)
            if latest is None or latest.id != binding.review_id:
                from backend.core.source_eligibility import SourceEligibilityError

                raise SourceEligibilityError("source_review_changed", "The latest source review changed during compilation")
            previous = self._conn.execute(
                "SELECT contract_id, version FROM mechanistic_contract_versions "
                "WHERE tenant_id=? AND project_id=? AND contract_slug=? ORDER BY version DESC LIMIT 1",
                (tenant, project, slug),
            ).fetchone()
            identifier, version = (UUID(previous["contract_id"]), previous["version"] + 1) if previous else (uuid4(), 1)
            draft = compile_draft(identifier, version, latest)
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
            if action != "retire":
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
            if selection.replaces_subscription_id is not None:
                previous = self._subscription(tenant_id, selection.replaces_subscription_id)
                if (previous.contract_id != subscription.contract_id or previous.family_id != subscription.family_id
                        or previous.contract_version >= subscription.contract_version or previous.status == "replaced"):
                    raise TriggerError("subscription_replacement_mismatch")
                self._advance_subscription(previous, "replaced", subscription.created_by, subscription.created_at,
                                           replacement_id=subscription.id)
            self._conn.execute(
                "INSERT INTO verification_subscriptions "
                "(tenant_id, contract_id, contract_version, family_id, id, data_json) VALUES (?, ?, ?, ?, ?, ?)",
                (*identity, str(subscription.id), subscription.model_dump_json()),
            )
            self._record_subscription_revision(subscription, subscription.created_by, subscription.created_at)
            self._ensure_schedule_cursor(subscription)
            return subscription.model_dump(mode="json")

        return self._write_idempotent(tenant, key, request, 201, write)[0]

    def verification_subscription(self, tenant_id: UUID, subscription_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM verification_subscriptions WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(subscription_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def _subscription(self, tenant_id, subscription_id):
        raw = self.verification_subscription(tenant_id, subscription_id)
        if raw is None:
            raise TriggerError("subscription_not_found", status=404)
        return VerificationSubscription.model_validate(raw)

    def _record_subscription_revision(self, subscription, actor, now, replacement_id=None):
        row = SubscriptionRevision(
            revision=subscription.revision, status=subscription.status, actor_id=actor, recorded_at=now,
            replacement_id=replacement_id,
        )
        self._conn.execute(
            "INSERT INTO verification_subscription_revisions (tenant_id, subscription_id, revision, data_json) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (tenant_id, subscription_id, revision) DO NOTHING",
            (str(subscription.tenant_id), str(subscription.id), row.revision, row.model_dump_json(exclude_none=True)),
        )

    def _advance_subscription(self, subscription, status, actor, now, *, replacement_id=None):
        if subscription.revision == 1:
            self._record_subscription_revision(subscription, subscription.created_by, subscription.created_at)
        self._ensure_schedule_cursor(subscription)
        self._materialize_schedule(subscription, now)
        changed = subscription.model_copy(update={"status": status, "revision": subscription.revision + 1})
        self._conn.execute(
            "UPDATE verification_subscriptions SET data_json=? WHERE tenant_id=? AND id=?",
            (changed.model_dump_json(), str(changed.tenant_id), str(changed.id)),
        )
        self._record_subscription_revision(changed, actor, now, replacement_id)
        return changed

    def update_verification_subscription(self, tenant_id, subscription_id, actor_id, payload, key, *, clock, memory_review):
        def write():
            subscription = self._subscription(tenant_id, subscription_id)
            if subscription.revision != payload.expected_revision or subscription.status == "replaced":
                raise TriggerError("subscription_revision_conflict")
            if subscription.status == payload.status:
                return subscription.model_dump(mode="json")
            now = clock()
            if payload.status == "active":
                records = self._mechanistic_records(str(tenant_id), subscription.contract_id, subscription.contract_version)
                if records is None:
                    raise TriggerError("contract_not_found")
                now, _ = self._check_verification_source(*records, subscription.contract_digest, clock, memory_review)
            return self._advance_subscription(subscription, payload.status, actor_id, now).model_dump(mode="json")

        identity = ["update-verification-subscription", str(actor_id), str(subscription_id), payload.model_dump(mode="json")]
        return self._write_idempotent(str(tenant_id), key, identity, 200, write)[0]

    def verification_subscription_history(self, tenant_id, subscription_id):
        with self._lock:
            subscription = self._subscription(tenant_id, subscription_id)
            rows = self._conn.execute(
                "SELECT data_json FROM verification_subscription_revisions WHERE tenant_id=? AND subscription_id=? ORDER BY revision",
                (str(tenant_id), str(subscription_id)),
            ).fetchall()
        return [json.loads(row[0]) for row in rows] or [SubscriptionRevision(
            revision=1, status="active", actor_id=subscription.created_by, recorded_at=subscription.created_at,
        ).model_dump(mode="json", exclude_none=True)]

    def register_model_version(
        self, *, tenant_id: UUID, key: str, request: dict, build: Callable[[], ModelVersion],
        parents: list[ModelParent] | None = None,
    ) -> dict:
        tenant = str(tenant_id)
        cached = self.check_or_reserve(tenant_id, key, request)
        if cached is not None:
            return cached.body
        # Staged file hashing can be slow. The write transaction rechecks the receipt and lineage.
        proposed = build()

        def write():
            model = proposed
            previous = self._conn.execute(
                "SELECT m.data_json, e.id FROM model_versions m JOIN verification_outbox e "
                "ON e.tenant_id=m.tenant_id AND e.model_version_id=m.id "
                "WHERE m.tenant_id=? AND m.project_id=? AND m.target_id=? AND m.registration_digest=?",
                (tenant, str(model.project_id), model.target_id, model.registration_digest),
            ).fetchone()
            if previous:
                model = ModelVersion.model_validate_json(previous[0])
                event_id = UUID(previous[1])
                if parents is not None and parents != self._model_parents(model):
                    self._check_model_parents(model, parents, check_cycle=True)
                    raise RegistrationError("model_lineage_immutable", "The registered model's parents are immutable")
            else:
                self._check_model_parents(model, parents or [])
                event_id = uuid4()
                event = RegistrationEvent(
                    id=event_id, model_version_id=model.id, delivery_deadline=model.registered_at + DELIVERY_WINDOW,
                )
                rows = self._conn.execute(
                    "SELECT s.data_json FROM verification_subscriptions s JOIN mechanistic_contract_versions c "
                    "ON c.tenant_id=s.tenant_id AND c.contract_id=s.contract_id AND c.version=s.contract_version "
                    "WHERE s.tenant_id=? AND c.project_id=? AND s.family_id=? ORDER BY s.id",
                    (tenant, str(model.project_id), str(model.family_id)),
                ).fetchall()
                subscriptions = [VerificationSubscription.model_validate_json(row[0]) for row in rows]
                selected = [
                    {"id": str(item.id), "revision": item.revision}
                    for item in subscriptions if "registration" in item.trigger_types and item.status != "replaced"
                ]
                self._conn.execute(
                    "INSERT INTO model_families (tenant_id, project_id, id) VALUES (?, ?, ?) "
                    "ON CONFLICT (tenant_id, project_id, id) DO NOTHING",
                    (tenant, str(model.project_id), str(model.family_id)),
                )
                self._conn.execute(
                    "INSERT INTO model_versions (tenant_id, id, project_id, target_id, registration_digest, data_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (tenant, str(model.id), str(model.project_id), model.target_id, model.registration_digest,
                     model.model_dump_json()),
                )
                for position, parent in enumerate(parents or []):
                    self._conn.execute(
                        "INSERT INTO version_edges (tenant_id, project_id, child_id, position, parent_id, relationship) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (tenant, str(model.project_id), str(model.id), position, str(parent.version_id), parent.relationship),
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

    def _model_parents(self, model: ModelVersion) -> list[ModelParent]:
        rows = self._conn.execute(
            "SELECT parent_id, relationship FROM version_edges WHERE tenant_id=? AND project_id=? AND child_id=? "
            "ORDER BY position",
            (str(model.tenant_id), str(model.project_id), str(model.id)),
        ).fetchall()
        return [ModelParent(version_id=row[0], relationship=row[1]) for row in rows]

    def _check_model_parents(self, model: ModelVersion, parents: list[ModelParent], *, check_cycle: bool = False) -> None:
        scope = (str(model.tenant_id), str(model.project_id))
        base = None
        alias = False
        for parent in parents:
            parent_id = str(parent.version_id)
            row = self._conn.execute(
                "SELECT data_json FROM model_versions "
                "WHERE tenant_id=? AND project_id=? AND id=?",
                (*scope, parent_id),
            ).fetchone()
            if row is None:
                raise RegistrationError("model_parent_not_found", "Parent model version not found in this project", 404)
            if check_cycle and self._conn.execute(
                "WITH RECURSIVE ancestors(id) AS (SELECT CAST(? AS TEXT) UNION "
                "SELECT e.parent_id FROM version_edges e JOIN ancestors a ON a.id=e.child_id "
                "WHERE e.tenant_id=? AND e.project_id=?) SELECT 1 FROM ancestors WHERE id=?",
                (parent_id, *scope, str(model.id)),
            ).fetchone():
                raise RegistrationError("model_lineage_cycle", "The proposed parent would create a lineage cycle")
            parent_model = ModelVersion.model_validate_json(row[0])
            if parent.relationship == "alias_of":
                if parent_model.artifact_digest != model.artifact_digest:
                    raise RegistrationError("model_alias_mismatch", "An alias must have the same artifact digest as its parent")
                alias = True
            elif base is None:
                base = parent_model
        composition = model.composition
        if composition is None or composition.kind == "base" or (alias and base is None):
            return
        if base is None or base.artifact_digest != composition.base_artifact_digest:
            raise RegistrationError("composition_base_mismatch", "The first derivation parent must match the pinned base artifact")
        if isinstance(composition, LoRAComposition) and all(item.merge_state == "unmerged" for item in composition.adapters):
            if base.files is None:
                raise RegistrationError(
                    "composition_base_inventory_unavailable", "Register the base file inventory before attaching unmerged adapters",
                )
            if not model.files or model.files.get("model.safetensors") != base.files.get("model.safetensors"):
                raise RegistrationError("composition_base_mismatch", "Unmerged adapters must retain the pinned base model weights")

    def model_version_lineage(self, tenant_id: UUID, version_id: UUID) -> ModelVersionLineage | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM model_versions WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(version_id)),
            ).fetchone()
            return self._model_lineage(row[0]) if row else None

    def model_ancestor_artifacts(self, tenant_id: UUID, project_id: UUID, version_id: UUID) -> set[str]:
        scope = (str(tenant_id), str(project_id))
        with self._lock:
            rows = self._conn.execute(
                "WITH RECURSIVE ancestors(id) AS (SELECT CAST(? AS TEXT) UNION "
                "SELECT e.parent_id FROM version_edges e JOIN ancestors a ON e.child_id=a.id "
                "WHERE e.tenant_id=? AND e.project_id=?) "
                "SELECT json_extract(m.data_json, '$.artifact_digest') FROM model_versions m "
                "JOIN ancestors a ON a.id=m.id WHERE m.tenant_id=? AND m.project_id=?",
                (str(version_id), *scope, *scope),
            ).fetchall()
        return {row[0] for row in rows}

    def _model_lineage(self, data: str) -> ModelVersionLineage:
        model = ModelVersion.model_validate_json(data)
        return ModelVersionLineage(**model.model_dump(), parents=self._model_parents(model))

    def model_family_history(self, tenant_id: UUID, project_id: UUID, family_id: UUID) -> ModelFamilyHistory | None:
        scope = (str(tenant_id), str(project_id), str(family_id))
        with self._lock:
            family = self._conn.execute(
                "SELECT id FROM model_families WHERE tenant_id=? AND project_id=? AND id=?", scope,
            ).fetchone()
            if family is None:
                return None
            rows = self._conn.execute(
                "SELECT data_json FROM model_versions WHERE tenant_id=? AND project_id=? "
                "AND json_extract(data_json, '$.family_id')=? "
                "ORDER BY json_extract(data_json, '$.registered_at'), id",
                scope,
            ).fetchall()
            return ModelFamilyHistory(id=family_id, tenant_id=tenant_id, project_id=project_id,
                                      versions=[self._model_lineage(row[0]) for row in rows])

    def registration_event(self, tenant_id: UUID, event_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM verification_outbox WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(event_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def model_capability_proofs(self, tenant_id: UUID, version_id: UUID) -> list[CapabilityProof]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM capability_proofs WHERE tenant_id=? AND model_version_id=? ORDER BY operation",
                (str(tenant_id), str(version_id)),
            ).fetchall()
        return [CapabilityProof.model_validate_json(row[0]) for row in rows]

    def model_registration_event(self, tenant_id: UUID, version_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT e.data_json, p.registration_event_id FROM verification_outbox e "
                "LEFT JOIN capability_probes_in_progress p ON p.tenant_id=e.tenant_id AND p.registration_event_id=e.id "
                "WHERE e.tenant_id=? AND e.model_version_id=?",
                (str(tenant_id), str(version_id)),
            ).fetchone()
        return {**json.loads(row[0]), "probing": row[1] is not None} if row else None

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

    def submit_checkpoint_comparison(
        self, tenant_id: UUID, key: str, idempotency: list, payload: ComparisonPreflightRequest, run: CheckpointComparisonRun,
    ) -> dict:
        from backend.core.behavioral_comparison_models import ComparisonReceipt

        tenant = str(tenant_id)

        def write():
            self._conn.execute(
                "INSERT INTO checkpoint_comparisons "
                "(tenant_id, id, project_id, status, submitted_at, request_json, data_json) VALUES (?, ?, ?, 'queued', ?, ?, ?)",
                (tenant, str(run.id), str(run.project_id), run.submitted_at.isoformat(timespec="microseconds"),
                 payload.model_dump_json(), run.model_dump_json()),
            )
            return ComparisonReceipt(
                run_id=run.id, status_url=f"/v1/checkpoint-comparisons/{run.id}", preflight_digest=run.preflight.preflight_digest,
            ).model_dump(mode="json")

        return self._write_idempotent(tenant, key, idempotency, 202, write)[0]

    def checkpoint_comparison(self, tenant_id: UUID, run_id: UUID) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM checkpoint_comparisons WHERE tenant_id=? AND id=?", (str(tenant_id), str(run_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def checkpoint_comparison_rows(self, tenant_id: UUID, run_id: UUID, *, after: int, limit: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM checkpoint_comparison_results WHERE tenant_id=? AND run_id=? AND ordinal>? "
                "ORDER BY ordinal LIMIT ?", (str(tenant_id), str(run_id), after, limit),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def claim_checkpoint_comparison(self, *, now: datetime):
        from backend.core.behavioral_comparison_models import CheckpointComparisonRun
        from backend.core.checkpoint_compatibility import ComparisonPreflightRequest

        stamp = now.isoformat(timespec="microseconds")
        with self._lock:
            ready = self._conn.execute(
                "SELECT 1 FROM checkpoint_comparisons WHERE status='queued' OR "
                "(status='running' AND lease_expires_at<=?) LIMIT 1", (stamp,),
            ).fetchone()
            if ready is None:
                return None
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                expired = self._conn.execute(
                    "SELECT tenant_id, id, data_json FROM checkpoint_comparisons WHERE status='running' AND lease_expires_at<=?",
                    (stamp,),
                ).fetchall()
                for row in expired:
                    run = CheckpointComparisonRun.model_validate_json(row["data_json"])
                    run.status, run.reason, run.finished_at = "interrupted", "comparison_lease_expired", now
                    self._conn.execute(
                        "UPDATE checkpoint_comparisons SET status=?, data_json=?, attempt_id=NULL, lease_expires_at=NULL "
                        "WHERE tenant_id=? AND id=?", (run.status, run.model_dump_json(), row["tenant_id"], row["id"]),
                    )
                row = self._conn.execute(
                    "SELECT tenant_id, id, request_json, data_json FROM checkpoint_comparisons WHERE status='queued' "
                    "ORDER BY submitted_at, id LIMIT 1",
                ).fetchone()
                if row is None:
                    return None
                run = CheckpointComparisonRun.model_validate_json(row["data_json"])
                payload = ComparisonPreflightRequest.model_validate_json(row["request_json"])
                attempt = uuid4()
                deadline = now + timedelta(seconds=run.max_runtime_seconds)
                run.status, run.started_at = "running", now
                self._conn.execute(
                    "UPDATE checkpoint_comparisons SET status='running', attempt_id=?, lease_expires_at=?, data_json=? "
                    "WHERE tenant_id=? AND id=?",
                    (str(attempt), deadline.isoformat(timespec="microseconds"), run.model_dump_json(), row["tenant_id"], row["id"]),
                )
        return UUID(row["tenant_id"]), attempt, deadline, run, payload

    def finish_checkpoint_comparison(
        self, tenant_id: UUID, run_id: UUID, attempt_id: UUID, *, now: datetime,
        report: BehavioralComparisonReport | None = None, rows: list[BehavioralComparisonRow] | None = None,
        reason: str | None = None,
    ) -> bool:
        from backend.core.behavioral_comparison_models import CheckpointComparisonRun

        scope = (str(tenant_id), str(run_id))
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT data_json, lease_expires_at FROM checkpoint_comparisons WHERE tenant_id=? AND id=? "
                "AND status='running' AND attempt_id=?", (*scope, str(attempt_id)),
            ).fetchone()
            if row is None:
                return False
            run = CheckpointComparisonRun.model_validate_json(row[0])
            if row[1] <= now.isoformat(timespec="microseconds"):
                report, rows, reason = None, None, "comparison_lease_expired"
                run.status = "interrupted"
            elif report is None:
                run.status = "failed"
            else:
                run.status = "inconclusive" if report.required_outcome else "succeeded"
            run.reason, run.finished_at, run.report = reason, now, report
            for result in rows or ():
                self._conn.execute(
                    "INSERT INTO checkpoint_comparison_results (tenant_id, run_id, ordinal, data_json) VALUES (?, ?, ?, ?)",
                    (*scope, result.ordinal, result.model_dump_json()),
                )
            self._conn.execute(
                "UPDATE checkpoint_comparisons SET status=?, data_json=?, attempt_id=NULL, lease_expires_at=NULL "
                "WHERE tenant_id=? AND id=?", (run.status, run.model_dump_json(), *scope),
            )
            return True

    def verification_plan(self, tenant_id: UUID, run_id: UUID) -> VerificationPlanView | None:
        with self._lock:
            raw = self.verification_run(tenant_id, run_id)
            if raw is None or not raw.get("plan_digest"):
                return None
            return self._verification_plan(VerificationRun.model_validate(raw))

    def _verification_plan(self, run: VerificationRun) -> VerificationPlanView:
        scope = (str(run.tenant_id), str(run.id))
        parent = self._conn.execute(
            "SELECT data_json FROM verification_plans WHERE tenant_id=? AND run_id=?", scope,
        ).fetchone()
        if parent is None:
            raise PairedInferenceError("verification_plan_missing")
        rows = self._conn.execute(
            "SELECT c.id, c.role, c.group_id, c.ordinal, c.status, c.worker_receipt_id, c.data_json, "
            "(SELECT COUNT(*) FROM verification_cells m WHERE m.tenant_id=c.tenant_id AND m.child_id=c.id "
            "AND m.accepted_at IS NOT NULL) AS accepted FROM verification_children c "
            "WHERE c.tenant_id=? AND c.run_id=? ORDER BY c.ordinal", scope,
        ).fetchall()
        try:
            plan = FrozenPairedPlan.model_validate_json(parent[0])
            children = tuple(VerificationChild(
                manifest=VerificationChildManifest.model_validate_json(row["data_json"]),
                status=run.status if run.status in {"interrupted", "cancelled"} and row["status"] != "succeeded" else row["status"],
                worker_receipt_id=row["worker_receipt_id"], accepted_cells=row["accepted"],
            ) for row in rows)
        except ValueError as exc:
            raise PairedInferenceError("verification_plan_mismatch") from exc
        plan.require_digest(run.plan_digest)
        if len(children) != 3 * len(plan.groups) or tuple(row["id"] for row in rows) != tuple(map(str, run.child_ids or ())):
            raise PairedInferenceError("verification_children_mismatch")
        manifests = child_manifests(plan, run.id, ids=run.child_ids)
        if any(child.manifest != manifest or (row["role"], row["group_id"], row["ordinal"]) != (
            manifest.role, manifest.group_id, manifest.ordinal,
        ) for child, manifest, row in zip(children, manifests, rows, strict=True)):
            raise PairedInferenceError("verification_children_mismatch")
        return VerificationPlanView(plan=plan, children=children)

    def submit_manual_verification(
        self, tenant_id: UUID, actor_id: UUID, payload: SubmitVerification, key: str, *,
        clock: Callable[[], datetime], memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> dict:
        tenant = str(tenant_id)

        def write():
            records = self._mechanistic_records(tenant, payload.contract_id, payload.contract_version)
            if records is None:
                raise RegistrationError("contract_not_found", "Mechanistic contract version not found", 404)
            draft, events = records
            row = self._conn.execute(
                "SELECT m.data_json, e.id, e.status FROM model_versions m JOIN verification_outbox e "
                "ON m.tenant_id=e.tenant_id AND m.id=e.model_version_id WHERE m.tenant_id=? AND m.id=?",
                (tenant, str(payload.candidate_version_id)),
            ).fetchone()
            if row is None:
                raise RegistrationError("candidate_not_found", "Candidate model version not found", 404)
            model = ModelVersion.model_validate_json(row[0])
            if model.project_id != draft.source.binding.project_id:
                raise RegistrationError("candidate_scope_mismatch", "Candidate and contract must belong to the same project")
            proof = next((proof for proof in self.model_capability_proofs(tenant_id, model.id)
                          if proof.operation == "intervention" and proof.status == "eligible"), None)
            if (row[2] != "completed" or proof is None or str(proof.registration_event_id) != row[1]
                    or proof.artifact_digest != model.artifact_digest):
                raise RegistrationError("capability_proof_unavailable", "An eligible candidate intervention proof is required")
            resolve_registration_entry(model, require_intervention=True)
            queued_at, source = self._check_verification_source(draft, events, payload.contract_digest, clock, memory_review)
            run = VerificationRun(
                id=uuid4(), tenant_id=tenant_id, project_id=model.project_id, event_id=UUID(row[1]),
                model_version_id=model.id, contract_id=draft.id, contract_version=draft.version,
                contract_digest=draft.contract_digest, candidate_artifact_digest=model.artifact_digest,
                runtime_fingerprint=proof.profile.runtime_fingerprint, capability_proof_id=proof.id,
                trigger="manual", requested_by=actor_id, queued_at=queued_at, rerun_of=payload.rerun_of,
            )
            if payload.compatibility_challenge:
                reference = self._verification_reference(draft, model, allow_other_family=True)
                run.compatibility_reasons = self._verification_compatibility_challenge(run, model, draft, reference)
                run.status, run.reason = "rejected", "incompatible_checkpoint_pair"
            else:
                reference = None
            children = self._insert_verification_submission(run, draft, model, source, reference=reference)
            return VerificationSubmissionReceipt(
                run_id=run.id, plan_digest=run.plan_digest, child_ids=tuple(child.id for child in children),
                status_url=f"/v1/verifications/{run.id}",
            ).model_dump(mode="json")

        request = ["submit-verification", str(actor_id), payload.model_dump(mode="json")]
        return self._write_idempotent(tenant, key, request, 202, write)[0]

    def next_queued_verification(self, *, now: datetime | None = None) -> tuple[UUID, UUID] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT r.tenant_id, r.id FROM verification_runs r WHERE json_extract(r.data_json, '$.status')='queued' "
                "AND NOT EXISTS (SELECT 1 FROM verification_attempts a WHERE a.tenant_id=r.tenant_id AND a.run_id=r.id "
                "AND a.retry_at>?) ORDER BY r.rowid LIMIT 1", (_verification_timestamp(now or datetime.now(timezone.utc)),),
            ).fetchone()
        return (UUID(row[0]), UUID(row[1])) if row else None

    def _verification_attempts(self, run: VerificationRun) -> tuple[VerificationAttempt, ...]:
        rows = self._conn.execute(
            "SELECT id, ordinal, state, mode, started_at, lease_expires_at, finished_at, reason FROM verification_attempts "
            "WHERE tenant_id=? AND run_id=? ORDER BY ordinal", (str(run.tenant_id), str(run.id)),
        ).fetchall()
        return tuple(VerificationAttempt.model_validate(dict(row)) for row in rows)

    def _accepted_verification_cells(self, run: VerificationRun, frozen: VerificationPlanView) -> tuple[AcceptedVerificationCell, ...]:
        rows = self._conn.execute(
            "SELECT child_id, cell_id, attempt_id, accepted_at, forward_passes, data_json FROM verification_cells "
            "WHERE tenant_id=? AND run_id=? AND accepted_at IS NOT NULL", (str(run.tenant_id), str(run.id)),
        ).fetchall()
        indexed = {(row["child_id"], row["cell_id"]): row for row in rows}
        accepted = []
        for child in frozen.children:
            for cell_id in child.manifest.cell_ids:
                row = indexed.pop((str(child.manifest.id), cell_id), None)
                if row is not None:
                    cell = PairedCell.model_validate_json(row["data_json"])
                    if cell.cell_id != cell_id:
                        raise PairedInferenceError("verification_journal_mismatch")
                    accepted.append(AcceptedVerificationCell(
                        child_id=row["child_id"], attempt_id=row["attempt_id"], accepted_at=row["accepted_at"],
                        forward_passes=row["forward_passes"], cell=cell,
                    ))
        if indexed:
            raise PairedInferenceError("verification_journal_mismatch")
        return tuple(accepted)

    def verification_progress(self, tenant_id: UUID, run_id: UUID) -> VerificationProgress | None:
        with self._lock:
            raw = self.verification_run(tenant_id, run_id)
            if raw is None:
                return None
            run = VerificationRun.model_validate(raw)
            frozen = self._verification_plan(run) if run.plan_digest else None
            return VerificationProgress(
                run_id=run.id, status=run.status, next_attempt_at=run.next_attempt_at,
                attempts=self._verification_attempts(run),
                measurements=self._accepted_verification_cells(run, frozen) if frozen else (),
            )

    def cancel_verification(self, tenant_id: UUID, run_id: UUID, actor_id: UUID, key: str, *, now: datetime) -> dict:
        tenant = str(tenant_id)

        def write():
            raw = self.verification_run(tenant_id, run_id)
            if raw is None:
                raise RegistrationError("verification_not_found", "Verification run not found", 404)
            run = VerificationRun.model_validate(raw)
            if run.status in {"queued", "running"}:
                run.cancelled_at, run.cancelled_by = now, actor_id
                self._end_verification_attempt(run, now, state="cancelled", reason="cancelled_by_user")
                if run.execution is None:
                    self._release_unused_holdout(run)
            return VerificationCancellation(
                run_id=run_id, status=run.status, status_url=f"/v1/verifications/{run_id}",
            ).model_dump(mode="json")

        return self._write_idempotent(tenant, key, ["cancel-verification", str(actor_id), str(run_id)], 200, write)[0]

    def _ensure_schedule_cursor(self, subscription):
        if subscription.schedule_utc is not None:
            self._conn.execute(
                "INSERT INTO verification_schedule_cursors (tenant_id, subscription_id, next_due_at) "
                "VALUES (?, ?, ?) ON CONFLICT (tenant_id, subscription_id) DO NOTHING",
                (str(subscription.tenant_id), str(subscription.id),
                 _verification_timestamp(first_daily_slot(subscription.created_at, subscription.schedule_utc))),
            )

    def _store_trigger_event(self, event, identity):
        self._conn.execute(
            "INSERT INTO verification_trigger_events "
            "(tenant_id, id, kind, identity_key, subscription_id, status, created_at, data_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (str(event.tenant_id), str(event.id), event.kind, identity,
             str(event.subscription_id) if event.subscription_id else None, event.status,
             _verification_timestamp(event.created_at), event.model_dump_json(exclude_none=True)),
        )

    def _materialize_schedule(self, subscription, now):
        if subscription.schedule_utc is None or subscription.status == "replaced":
            return
        scope = (str(subscription.tenant_id), str(subscription.id))
        next_due = self._conn.execute(
            "SELECT next_due_at FROM verification_schedule_cursors WHERE tenant_id=? AND subscription_id=?", scope,
        ).fetchone()
        first = datetime.fromisoformat(next_due[0])
        slot = latest_daily_slot(now, subscription.schedule_utc)
        if slot < first:
            return
        paused = subscription.status == "paused"
        last_skipped = slot if paused else slot - timedelta(days=1)
        skipped = SkippedSlots(
            first=first, last=last_skipped, count=(last_skipped - first).days + 1,
            reason="subscription_paused" if paused else "coalesced",
        ) if last_skipped >= first else None
        rows = [] if paused else self._conn.execute(
            "SELECT id FROM model_versions WHERE tenant_id=? AND project_id=? "
            "AND json_extract(data_json, '$.family_id')=? ORDER BY rowid",
            (scope[0], str(subscription.project_id), str(subscription.family_id)),
        ).fetchall()
        event = VerificationTriggerEvent(
            id=uuid4(), tenant_id=subscription.tenant_id, project_id=subscription.project_id, kind="schedule",
            created_at=now, deadline=now + DELIVERY_WINDOW, requested_by=subscription.created_by,
            candidate_ids=tuple(UUID(row[0]) for row in rows), status="skipped" if paused else "pending",
            subscription_id=subscription.id, subscription_revision=subscription.revision, scheduled_for=slot,
            skipped_slots=skipped, skipped=[TriggerSkip(reason="subscription_paused")] if paused else [],
        )
        key = compute_request_hash([scope[1], subscription.revision, _verification_timestamp(slot)])
        self._store_trigger_event(event, key)
        self._conn.execute(
            "UPDATE verification_schedule_cursors SET next_due_at=? WHERE tenant_id=? AND subscription_id=?",
            (_verification_timestamp(slot + timedelta(days=1)), *scope),
        )

    def verification_schedule_history(self, tenant_id, subscription_id, *, limit=100):
        with self._lock:
            self._subscription(tenant_id, subscription_id)
            return [json.loads(row[0]) for row in self._conn.execute(
                "SELECT data_json FROM verification_trigger_events WHERE tenant_id=? AND subscription_id=? AND kind='schedule' "
                "ORDER BY json_extract(data_json, '$.scheduled_for') DESC LIMIT ?",
                (str(tenant_id), str(subscription_id), limit),
            ).fetchall()]

    def schedule_subscription(self, tenant_id, subscription_id, *, clock, memory_review):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            subscription = self._subscription(tenant_id, subscription_id)
            self._ensure_schedule_cursor(subscription)
            self._materialize_schedule(subscription, clock())
            latest = self.verification_schedule_history(tenant_id, subscription_id, limit=1)
        return self.deliver_verification_trigger(tenant_id, UUID(latest[0]["id"]), clock=clock,
                                                 memory_review=memory_review) if latest else None

    def collect_due_schedules(self, *, clock, limit=32):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            now = clock()
            rows = self._conn.execute(
                "SELECT s.data_json FROM verification_subscriptions s LEFT JOIN verification_schedule_cursors c "
                "ON s.tenant_id=c.tenant_id AND s.id=c.subscription_id "
                "WHERE json_extract(s.data_json, '$.schedule_utc') IS NOT NULL "
                "AND json_extract(s.data_json, '$.status')<>'replaced' "
                "AND (c.next_due_at IS NULL OR c.next_due_at<=?) "
                "ORDER BY CASE WHEN c.next_due_at IS NULL THEN 0 ELSE 1 END, c.next_due_at, s.id LIMIT ?",
                (_verification_timestamp(now), limit),
            ).fetchall()
            for row in rows:
                subscription = VerificationSubscription.model_validate_json(row[0])
                self._ensure_schedule_cursor(subscription)
                self._materialize_schedule(subscription, now)

    def verification_trigger_event(self, tenant_id, event_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM verification_trigger_events WHERE tenant_id=? AND id=?",
                (str(tenant_id), str(event_id)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def pending_verification_triggers(self, limit=32):
        with self._lock:
            return [(UUID(row[0]), UUID(row[1])) for row in self._conn.execute(
                "SELECT tenant_id, id FROM verification_trigger_events WHERE status='pending' ORDER BY created_at, id LIMIT ?",
                (limit,),
            ).fetchall()]

    def submit_ci_verification(self, tenant_id, actor_id, payload, key, *, clock):
        authorize_ci_trigger(tenant_id, actor_id, payload)
        tenant = str(tenant_id)

        def write():
            candidate = self.model_version_lineage(tenant_id, payload.candidate_version_id)
            if candidate is None or candidate.project_id != payload.project_id:
                raise TriggerError("ci_candidate_not_found", status=404)
            if candidate.artifact_digest != payload.candidate_artifact_digest:
                raise TriggerError("ci_candidate_artifact_mismatch")
            existing = self._conn.execute(
                "SELECT id FROM verification_trigger_events WHERE tenant_id=? AND kind='ci' AND identity_key=?",
                (tenant, payload.identity_key),
            ).fetchone()
            if existing is not None:
                identifier = UUID(existing[0])
            else:
                now, identifier = clock(), uuid4()
                event = VerificationTriggerEvent(
                    id=identifier, tenant_id=tenant_id, project_id=payload.project_id, kind="ci", ci=payload,
                    candidate_ids=(candidate.id,), created_at=now, deadline=now + DELIVERY_WINDOW, requested_by=actor_id,
                )
                self._store_trigger_event(event, payload.identity_key)
            return {"event_id": str(identifier), "status_url": f"/v1/verification-trigger-events/{identifier}"}

        return self._write_idempotent(
            tenant, key, ["ci-verification-trigger", str(actor_id), payload.model_dump(mode="json")], 202, write,
        )[0]

    def deliver_verification_trigger(self, tenant_id, event_id, *, clock, memory_review):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            raw = self.verification_trigger_event(tenant_id, event_id)
            if raw is None or raw["status"] != "pending":
                return raw
            event = VerificationTriggerEvent.model_validate(raw)
            subscription = None
            if event.kind == "schedule":
                subscription = self._subscription(tenant_id, event.subscription_id)
                if subscription.status != "active" or subscription.revision != event.subscription_revision:
                    event.skipped.append(TriggerSkip(reason="subscription_paused" if subscription.status == "paused"
                                                     else "subscription_revision_changed"))
            else:
                try:
                    authorize_ci_trigger(tenant_id, event.requested_by, event.ci)
                except TriggerError as exc:
                    event.skipped.append(TriggerSkip(reason=exc.code))
            if not event.skipped and not self._fanout_verification_trigger(event, subscription, clock, memory_review):
                return raw
            event.status = "completed" if event.runs else "skipped"
            self._conn.execute(
                "UPDATE verification_trigger_events SET data_json=?, status=? WHERE tenant_id=? AND id=?",
                (event.model_dump_json(exclude_none=True), event.status, str(tenant_id), str(event.id)),
            )
            return event.model_dump(mode="json", exclude_none=True)

    def _fanout_verification_trigger(self, event, subscription, clock, memory_review):
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
        from backend.core.source_eligibility import SourceEligibilityError

        if not event.candidate_ids:
            event.skipped.append(TriggerSkip(reason="no_family_candidates"))
            return True
        registrations = [self.model_registration_event(event.tenant_id, model_id) for model_id in event.candidate_ids]
        if clock() < event.deadline and any(item and item["status"] == "pending" for item in registrations):
            return False
        selections = event.ci.required if event.ci else (subscription,)
        for model_id, registration in zip(event.candidate_ids, registrations, strict=True):
            model = self.model_version_lineage(event.tenant_id, model_id)
            proof = next((item for item in self.model_capability_proofs(event.tenant_id, model_id)
                          if item.operation == "intervention" and item.status == "eligible"), None)
            if (model is None or model.project_id != event.project_id
                    or subscription and model.family_id != subscription.family_id
                    or event.ci and model.artifact_digest != event.ci.candidate_artifact_digest):
                event.skipped.append(TriggerSkip(model_version_id=model_id, reason="candidate_scope_mismatch"))
                continue
            if registration is None or registration["status"] != "completed" or proof is None:
                reason = "capability_proof_deadline" if registration and registration["status"] == "pending" else "capability_proof_unavailable"
                event.skipped.append(TriggerSkip(model_version_id=model_id, reason=reason))
                continue
            if proof.completed_at >= event.deadline:
                event.skipped.append(TriggerSkip(model_version_id=model_id, reason="capability_proof_deadline"))
                continue
            if proof.registration_event_id != UUID(registration["id"]) or proof.artifact_digest != model.artifact_digest:
                event.skipped.append(TriggerSkip(model_version_id=model_id, reason="capability_proof_invalid"))
                continue
            for selection in selections:
                try:
                    run = self._enqueue_trigger_run(model, proof, selection, clock, memory_review,
                                                    actor=event.requested_by, event=event, subscription=subscription)
                except (VerificationHoldoutError, RegistrationError, MechanisticLifecycleError, SourceEligibilityError) as exc:
                    event.skipped.append(TriggerSkip(model_version_id=model_id, contract_id=selection.contract_id, reason=exc.code))
                else:
                    event.runs.append(run.id)
        return True

    def dispatch_registration_event(
        self, tenant_id: UUID, event_id: UUID, *, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> dict | None:
        tenant = str(tenant_id)
        identity = (tenant, str(event_id))
        with self._lock:
            row = self._conn.execute(
                "SELECT e.data_json AS event_json, m.data_json AS model_json "
                "FROM verification_outbox e JOIN model_versions m "
                "ON e.tenant_id=m.tenant_id AND e.model_version_id=m.id WHERE e.tenant_id=? AND e.id=?", identity,
            ).fetchone()
        if row is None:
            return None
        event = RegistrationEvent.model_validate_json(row["event_json"])
        if event.status == "completed":
            return event.model_dump(mode="json")
        # Leave the original delivery state pending so a restart can resume a probe.
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current = self.registration_event(tenant_id, event_id)
            if current["status"] == "completed":
                return current
            self._conn.execute(
                "INSERT INTO capability_probes_in_progress (tenant_id, registration_event_id) VALUES (?, ?) "
                "ON CONFLICT (tenant_id, registration_event_id) DO NOTHING", identity,
            )
        model = ModelVersion.model_validate_json(row["model_json"])
        proofs, checkpoint_error = probe_registration(model, event.id, clock)
        paired = next((proof for proof in proofs if proof.operation == "intervention" and proof.status == "eligible"), None)

        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current = self._conn.execute(
                "SELECT data_json, subscription_ids_json FROM verification_outbox WHERE tenant_id=? AND id=?", identity,
            ).fetchone()
            event = RegistrationEvent.model_validate_json(current[0])
            if event.status == "completed":
                return event.model_dump(mode="json")
            expired = event.delivery_deadline is not None and clock() >= event.delivery_deadline
            for proof in proofs:
                self._conn.execute(
                    "INSERT INTO capability_proofs (tenant_id, id, model_version_id, registration_event_id, operation, data_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (tenant, proof.id, str(model.id), str(event.id), proof.operation, proof.model_dump_json()),
                )
            for selected in json.loads(current[1]):
                identifier = UUID(selected["id"] if isinstance(selected, dict) else selected)
                revision = selected.get("revision") if isinstance(selected, dict) else None
                if paired is not None and not expired:
                    self._queue_registration_run(event, model, identifier, revision, paired, clock, memory_review)
                else:
                    event.skipped.append(RegistrationSkip(
                        subscription_id=identifier, reason="capability_proof_deadline" if expired
                        else checkpoint_error or "capability_proof_unavailable",
                    ))
            event.status = "completed"
            event.checkpoint_error = checkpoint_error
            self._conn.execute(
                "UPDATE verification_outbox SET status=?, data_json=? WHERE tenant_id=? AND id=?",
                (event.status, event.model_dump_json(), *identity),
            )
            self._conn.execute(
                "DELETE FROM capability_probes_in_progress WHERE tenant_id=? AND registration_event_id=?", identity,
            )
        return event.model_dump(mode="json")

    def _queue_registration_run(
        self, event: RegistrationEvent, model: ModelVersion, subscription_id: UUID, revision: int | None, proof: CapabilityProof,
        clock: Callable[[], datetime], memory_review: Callable[[SourceBinding], FindingReview | None],
    ) -> None:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
        from backend.core.source_eligibility import SourceEligibilityError
        row = self.verification_subscription(model.tenant_id, subscription_id)
        if row is None:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason="subscription_not_found"))
            return
        subscription = VerificationSubscription.model_validate(row)
        if subscription.status != "active" or (revision is not None and subscription.revision != revision):
            event.skipped.append(RegistrationSkip(
                subscription_id=subscription_id, reason="subscription_paused" if subscription.status == "paused"
                else "subscription_revision_changed",
            ))
            return
        if (subscription.tenant_id, subscription.project_id, subscription.family_id) != (
            model.tenant_id, model.project_id, model.family_id,
        ) or "registration" not in subscription.trigger_types:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason="subscription_scope_changed"))
            return
        try:
            run = self._enqueue_trigger_run(
                model, proof, subscription, clock, memory_review, actor=model.registered_by, subscription=subscription,
            )
        except (VerificationHoldoutError, RegistrationError, MechanisticLifecycleError, SourceEligibilityError) as exc:
            event.skipped.append(RegistrationSkip(subscription_id=subscription_id, reason=exc.code))
        else:
            event.runs.append(run.id)

    def _enqueue_trigger_run(self, model, proof, selection, clock, memory_review, *, actor, subscription=None, event=None):
        tenant = str(model.tenant_id)
        records = self._mechanistic_records(tenant, selection.contract_id, selection.contract_version)
        if records is None:
            raise RegistrationError("contract_not_found", "The trigger contract is unavailable", 404)
        draft, events = records
        if draft.source.binding.project_id != model.project_id:
            raise RegistrationError("candidate_scope_mismatch", "Candidate and contract must belong to the same project")
        queued_at, source = self._check_verification_source(draft, events, selection.contract_digest, clock, memory_review)
        queued_day = queued_at.astimezone(timezone.utc).date().isoformat()
        if subscription is not None and subscription.max_runs_per_day is not None:
            count = self._conn.execute(
                "SELECT COUNT(*) FROM verification_runs WHERE tenant_id=? AND subscription_id=? AND queued_day=?",
                (tenant, str(subscription.id), queued_day),
            ).fetchone()[0]
            if count >= subscription.max_runs_per_day:
                raise RegistrationError("daily_run_limit", "The subscription reached its daily run limit")
        reuse = (event is not None and event.kind == "schedule") or (
            subscription is not None and subscription.reuse_fixture_for_surveillance
        )
        run = VerificationRun(
            id=uuid4(), tenant_id=model.tenant_id, project_id=model.project_id, event_id=proof.registration_event_id,
            subscription_id=subscription.id if subscription else None, model_version_id=model.id, contract_id=draft.id,
            contract_version=draft.version, contract_digest=draft.contract_digest,
            candidate_artifact_digest=model.artifact_digest, runtime_fingerprint=proof.profile.runtime_fingerprint,
            capability_proof_id=proof.id, requested_by=actor, queued_at=queued_at,
            trigger=event.kind if event else "registration", trigger_event_id=event.id if event else None,
            scheduled_for=event.scheduled_for if event else None, ci=event.ci if event else None,
            surveillance_reuse=True if reuse else None,
        )
        self._insert_verification_submission(run, draft, model, source)
        return run

    def _insert_verification_submission(
        self, run: VerificationRun, draft: MechanisticDraft, model: ModelVersion, source: VerifiedCapitalSource,
        *, reference: FrozenCheckpoint | None = None,
    ) -> tuple[VerificationChildManifest, ...]:
        tenant = str(run.tenant_id)
        rejected = run.status == "rejected"
        groups = [] if rejected else resolve_holdout_groups(draft, source)
        plan = freeze_paired_plan(
            run, model, source, reference or self._verification_reference(draft, model),
            paired_activation_limit=draft.policy.paired_activation_limit,
        )
        run.plan_digest = plan.digest
        if not rejected and run.rerun_of is None:
            if run.surveillance_reuse:
                run.holdout_owner_id = self._find_surveillance_owner(run, groups)
            else:
                self._require_holdout_available(tenant, groups)
        elif run.rerun_of is not None:
            raw = self.verification_run(run.tenant_id, run.rerun_of)
            if raw is None:
                raise RegistrationError("verification_not_found", "Original verification run not found", 404)
            previous = VerificationRun.model_validate(raw)
            if (previous.plan_digest != plan.digest or previous.status not in {"succeeded", "failed", "interrupted", "cancelled"}
                    or previous.execution is None or previous.execution.finished_at is None):
                raise RegistrationError("verification_rerun_mismatch", "A linked rerun requires a completed execution of the same plan")
            owner = previous.holdout_owner_id or previous.id
            self._require_exposed_holdout(tenant, previous.id, groups)
            self._require_holdout_identities(tenant, owner, groups)
            run.holdout_owner_id = owner

        children = child_manifests(plan, run.id)
        run.child_ids = tuple(child.id for child in children)
        scope = (tenant, str(run.id))
        queued_day = run.queued_at.astimezone(timezone.utc).date().isoformat()
        self._conn.execute(
            "INSERT INTO verification_runs (tenant_id, id, event_id, subscription_id, queued_day, data_json, trigger_event_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*scope, str(run.event_id), str(run.subscription_id) if run.subscription_id else None,
             queued_day, run.model_dump_json(exclude_none=True), str(run.trigger_event_id) if run.trigger_event_id else None),
        )
        self._conn.execute(
            "INSERT INTO verification_plans (tenant_id, run_id, data_json) VALUES (?, ?, ?)", (*scope, plan.model_dump_json()),
        )
        for child in children:
            self._conn.execute(
                "INSERT INTO verification_children (tenant_id, run_id, id, role, group_id, ordinal, status, data_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (*scope, str(child.id), child.role, child.group_id, child.ordinal, run.status, child.model_dump_json()),
            )
        if not rejected:
            self._insert_holdout_reservations(run, draft, groups, run.queued_at)
        return children

    def _verification_reference(self, draft, candidate, *, allow_other_family=False):
        execution = draft.execution
        if execution is None:
            return freeze_reference_checkpoint(candidate, draft.source.checkpoint_digest)
        if not allow_other_family and candidate.family_id != execution.candidate_family_id:
            raise RegistrationError("candidate_family_mismatch", "The candidate family differs from the frozen contract scope")
        reference = self.model_version_lineage(candidate.tenant_id, execution.reference.model_version_id)
        if (reference is None or reference.project_id != candidate.project_id
                or reference.family_id != execution.candidate_family_id
                or reference.artifact_digest != execution.reference.artifact_digest
                or reference.registration_digest != execution.reference.registration_digest):
            raise RegistrationError("reference_checkpoint_changed", "The registered reference differs from the frozen contract scope")
        resolve_registration_entry(reference, require_intervention=True)
        return execution.reference

    def _verification_compatibility_challenge(self, run, model, draft, reference):
        from backend.core.checkpoint_compatibility import _tokenizer_inventory

        if draft.execution is None:
            raise RegistrationError("reference_binding_required", "A compatibility challenge requires a registered reference")
        entries = operator_checkpoint_registry()
        pinned = self.model_version_lineage(run.tenant_id, reference.model_version_id)
        if pinned is None:
            raise RegistrationError("checkpoint_registration_missing", "The registered reference is unavailable")
        reference_entry, _, _, reference_runtime = resolve_registered_checkpoint(pinned, entries=entries)
        candidate_entry, _, _, candidate_runtime = resolve_registered_checkpoint(model, entries=entries)
        if (reference_runtime["fingerprint"], candidate_runtime["fingerprint"]) != (
            reference.runtime_fingerprint, run.runtime_fingerprint,
        ):
            raise RegistrationError("checkpoint_runtime_changed", "The registered runtime fingerprint changed")
        reasons = []
        if model.family_id != draft.execution.candidate_family_id:
            reasons.append("candidate_family_mismatch")
        if candidate_runtime["architecture"] != reference_runtime["architecture"]:
            reasons.append("architecture_mismatch")
        if _tokenizer_inventory(candidate_entry) != _tokenizer_inventory(reference_entry):
            reasons.append("tokenizer_mismatch")
        if not reasons:
            raise RegistrationError("compatible_checkpoint_pair", "Use paired verification for compatible checkpoints")
        return tuple(reasons)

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

    def _find_surveillance_owner(self, run, groups):
        tenant = str(run.tenant_id)
        keys = [key for group in groups for key in group.identity_keys]
        parameters = ", ".join("?" for _ in keys)
        rows = self._conn.execute(
            f"SELECT DISTINCT run_id FROM verification_holdout_identities WHERE tenant_id=? AND identity_key IN ({parameters})",
            (tenant, *keys),
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise VerificationHoldoutError("holdout_unavailable", "Surveillance requires one complete frozen fixture")
        owner = UUID(rows[0][0])
        self._require_surveillance_owner(run, owner, groups)
        return owner

    def _require_surveillance_owner(self, run, owner, groups):
        raw = self.verification_run(run.tenant_id, owner)
        if raw is None or (raw["project_id"], raw["contract_id"], raw["contract_version"], raw["contract_digest"]) != (
            str(run.project_id), str(run.contract_id), run.contract_version, run.contract_digest,
        ):
            raise VerificationHoldoutError("holdout_unavailable", "Surveillance is scoped to the same approved contract version")
        self._require_holdout_identities(str(run.tenant_id), owner, groups)

    def _release_unused_holdout(self, run):
        tenant, run_id = str(run.tenant_id), str(run.id)
        anchor = str(run.holdout_owner_id or run.id)
        if anchor != run_id:
            self._conn.execute("DELETE FROM verification_holdout_reservations WHERE tenant_id=? AND run_id=?", (tenant, run_id))
        dependent = self._conn.execute(
            "SELECT 1 FROM verification_runs r JOIN verification_holdout_reservations h "
            "ON h.tenant_id=r.tenant_id AND h.run_id=r.id WHERE r.tenant_id=? AND json_extract(r.data_json, '$.holdout_owner_id')=? LIMIT 1",
            (tenant, anchor),
        ).fetchone()
        if dependent:
            return
        owner = self.verification_run(run.tenant_id, UUID(anchor))
        if owner and owner["status"] == "cancelled" and not owner.get("execution"):
            self._conn.execute("DELETE FROM verification_holdout_identities WHERE tenant_id=? AND run_id=?", (tenant, anchor))
            self._conn.execute("DELETE FROM verification_holdout_reservations WHERE tenant_id=? AND run_id=?", (tenant, anchor))

    def _require_exposed_holdout(self, tenant: str, owner: UUID, groups: list[HoldoutGroup]) -> None:
        rows = self._conn.execute(
            "SELECT group_id FROM verification_holdout_reservations WHERE tenant_id=? AND run_id=? AND exposed_at IS NOT NULL",
            (tenant, str(owner)),
        ).fetchall()
        if {row[0] for row in rows} != {group.id for group in groups}:
            raise VerificationHoldoutError("holdout_reservation_mismatch", "A linked rerun requires the original exposed holdout")

    def _require_holdout_identities(self, tenant: str, owner: UUID, groups: list[HoldoutGroup]) -> None:
        rows = self._conn.execute(
            "SELECT group_id, identity_key FROM verification_holdout_identities WHERE tenant_id=? AND run_id=?",
            (tenant, str(owner)),
        ).fetchall()
        if {(row[0], row[1]) for row in rows} != {(group.id, key) for group in groups for key in group.identity_keys}:
            raise VerificationHoldoutError("holdout_reservation_mismatch", "The run lacks its complete holdout")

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
            if run.holdout_owner_id is None:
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
            exposed_at, _ = self._record_verification_exposure(
                run, clock, memory_review, frozen=self._verification_plan(run),
            )
        return exposed_at

    def _record_verification_exposure(
        self, run: VerificationRun, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
        *, frozen: VerificationPlanView, candidate: ModelVersion | None = None,
    ) -> tuple[datetime, VerifiedCapitalSource]:
        tenant = str(run.tenant_id)
        scope = (tenant, str(run.id))
        reservations = self._conn.execute(
            "SELECT group_id, exposed_at FROM verification_holdout_reservations WHERE tenant_id=? AND run_id=?",
            scope,
        ).fetchall()
        resumed = run.execution is not None
        if not resumed and any(row[1] is not None for row in reservations):
            raise VerificationHoldoutError("holdout_already_exposed", "First access is already recorded for this run")
        records = self._mechanistic_records(tenant, run.contract_id, run.contract_version)
        if records is None:
            raise VerificationHoldoutError("contract_not_found", "The run's frozen contract version is unavailable")
        draft, events = records
        self.verify_ci_run_context(run)
        exposed_at, source = self._check_verification_source(draft, events, run.contract_digest, clock, memory_review)
        groups = resolve_holdout_groups(draft, source)
        allowed = {"queued", "succeeded"} if resumed else {"queued"}
        if (source.manifest_digest != frozen.plan.source_manifest_digest
                or draft.policy.paired_activation_limit != frozen.plan.paired_activation_limit
                or any(child.status not in allowed for child in frozen.children)):
            raise PairedInferenceError("verification_plan_mismatch")
        if candidate is not None:
            reference = self._verification_reference(draft, candidate)
            if freeze_paired_plan(
                run, candidate, source, reference, paired_activation_limit=draft.policy.paired_activation_limit,
            ) != frozen.plan:
                raise PairedInferenceError("verification_plan_mismatch")
        if run.holdout_owner_id is not None:
            if run.surveillance_reuse and run.rerun_of is None:
                self._require_surveillance_owner(run, run.holdout_owner_id, groups)
            else:
                self._require_exposed_holdout(tenant, run.rerun_of or run.holdout_owner_id, groups)
        if resumed and {row[1] for row in reservations} != {run.execution.started_at.isoformat()}:
            raise VerificationHoldoutError("holdout_reservation_mismatch", "Recovery requires the original recorded exposure")
        if reservations:
            if {row[0] for row in reservations} != {group.id for group in groups}:
                raise VerificationHoldoutError("holdout_reservation_mismatch", "The run lacks its complete holdout")
            self._require_holdout_identities(tenant, run.holdout_owner_id or run.id, groups)
        else:
            if run.holdout_owner_id is not None:
                raise VerificationHoldoutError("holdout_reservation_mismatch", "The rerun lacks its holdout reservations")
            # Runs queued before the ledger was installed need the same gate at first access.
            self._require_holdout_available(tenant, groups)
            self._insert_holdout_reservations(run, draft, groups, exposed_at)
        if not resumed:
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

    def _set_verification_child_status(self, run: VerificationRun) -> None:
        status = "failed" if run.status in {"interrupted", "cancelled"} else run.status
        self._conn.execute(
            "UPDATE verification_children SET status=? WHERE tenant_id=? AND run_id=? AND status<>'succeeded'",
            (status, str(run.tenant_id), str(run.id)),
        )

    def _end_verification_attempt(self, run: VerificationRun, now: datetime, *, state: str, reason: str | None) -> None:
        self._conn.execute(
            "UPDATE verification_attempts SET state=?, finished_at=?, reason=? WHERE tenant_id=? AND run_id=? AND state='running'",
            (state, _verification_timestamp(now), reason, str(run.tenant_id), str(run.id)),
        )
        run.status, run.reason, run.next_attempt_at = state, reason, None
        if run.execution is not None:
            run.execution.finished_at = now
        self._save_verification_run(run)
        self._set_verification_child_status(run)

    def _recover_verification_attempt(self, run: VerificationRun, attempt: VerificationAttempt, now: datetime, reason: str) -> None:
        scope = (str(run.tenant_id), str(run.id))
        started = self._conn.execute(
            "SELECT 1 FROM verification_cells WHERE tenant_id=? AND run_id=? AND accepted_at IS NULL LIMIT 1", scope,
        ).fetchone()
        if attempt.mode == "opaque" or started is not None:
            self._end_verification_attempt(run, now, state="interrupted", reason="ambiguous_inference_loss")
        elif attempt.ordinal >= MAX_ATTEMPTS:
            self._end_verification_attempt(run, now, state="interrupted", reason="verification_retry_exhausted")
        else:
            retry_at = now + timedelta(seconds=2 ** (attempt.ordinal - 1))
            self._conn.execute(
                "UPDATE verification_attempts SET state='superseded', finished_at=?, retry_at=?, reason=? "
                "WHERE tenant_id=? AND id=? AND state='running'",
                (_verification_timestamp(min(now, attempt.lease_expires_at)), _verification_timestamp(retry_at),
                 reason, scope[0], str(attempt.id)),
            )
            run.status, run.reason, run.next_attempt_at = "queued", reason, retry_at
            self._save_verification_run(run)
            self._set_verification_child_status(run)

    def reconcile_expired_verification_leases(self, *, now: datetime) -> int:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                "SELECT r.data_json FROM verification_runs r LEFT JOIN verification_attempts a "
                "ON r.tenant_id=a.tenant_id AND r.id=a.run_id AND a.state='running' "
                "WHERE json_extract(r.data_json, '$.status')='running' AND (a.id IS NULL OR a.lease_expires_at<=?) "
                "ORDER BY r.rowid LIMIT 32", (_verification_timestamp(now),),
            ).fetchall()
            for row in rows:
                run = VerificationRun.model_validate_json(row[0])
                attempts = self._verification_attempts(run)
                if attempts and attempts[-1].state == "running":
                    self._recover_verification_attempt(run, attempts[-1], now, "verification_lease_expired")
                else:
                    self._end_verification_attempt(run, now, state="interrupted", reason="verification_lease_missing")
            return len(rows)

    def recover_verification_delivery(
        self, tenant_id: UUID, run_id: UUID, attempt_id: UUID, *, now: datetime, reason: str,
        clock: Callable[[], datetime] | None = None,
    ) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            now = clock() if clock is not None else now
            if self._owned_verification_attempt(tenant_id, run_id, attempt_id, now) is None:
                return False
            run = VerificationRun.model_validate(self.verification_run(tenant_id, run_id))
            self._recover_verification_attempt(run, self._verification_attempts(run)[-1], now, reason)
            return True

    def claim_verification_execution(
        self, tenant_id: UUID, run_id: UUID, *, clock: Callable[[], datetime],
        memory_review: Callable[[SourceBinding], FindingReview | None],
        lease_seconds: float = DEFAULT_LEASE_SECONDS, journaled: bool = True,
    ) -> PairedVerificationClaim | None:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
        from backend.core.source_eligibility import SourceEligibilityError

        if lease_seconds <= 0:
            raise ValueError("Verification leases must have a positive duration")
        raw = self.verification_run(tenant_id, run_id)
        if raw is None or raw["status"] != "queued":
            return None
        pending = VerificationRun.model_validate(raw)
        if pending.next_attempt_at is not None and pending.next_attempt_at > clock():
            return None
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
            if run.next_attempt_at is not None and run.next_attempt_at > clock():
                return None
            if candidate is None or rejection is not None:
                self._end_verification_attempt(run, clock(), state="rejected", reason=rejection)
                return None
            try:
                frozen = self._verification_plan(run)
                accepted = self._accepted_verification_cells(run, frozen)
                attempts = self._verification_attempts(run)
                if attempts and (not journaled or attempts[-1].state != "superseded"):
                    raise PairedInferenceError("verification_recovery_mismatch")
                started_at, source = self._record_verification_exposure(run, clock, memory_review, candidate=candidate, frozen=frozen)
            except (MechanisticLifecycleError, SourceEligibilityError, VerificationHoldoutError, PairedInferenceError,
                    RegistrationError, TriggerError) as exc:
                self._end_verification_attempt(run, clock(), state="rejected", reason=exc.code)
                return None
            execution = run.execution or VerificationExecution(id=uuid4(), started_at=started_at)
            attempt_id = uuid4()
            self._conn.execute(
                "INSERT INTO verification_attempts (tenant_id, run_id, id, ordinal, state, mode, started_at, lease_expires_at) "
                "VALUES (?, ?, ?, ?, 'running', ?, ?, ?)",
                (str(tenant_id), str(run_id), str(attempt_id), len(attempts) + 1, "cells" if journaled else "opaque",
                 _verification_timestamp(started_at), _verification_timestamp(started_at + timedelta(seconds=lease_seconds))),
            )
            run.status, run.execution = "running", execution
            run.next_attempt_at, run.reason = None, None
            self._save_verification_run(run)
            self._set_verification_child_status(run)
        return PairedVerificationClaim(
            run=run, execution=execution, candidate=candidate, plan=source.plan,
            reference_checkpoint_digest=source.source.checkpoint_digest,
            reference_num_layers=source.source.num_layers,
            source_manifest_digest=source.manifest_digest, matched_controls=source.source.controls,
            frozen_plan=frozen.plan, children=tuple(child.manifest for child in frozen.children),
            attempt_id=attempt_id, accepted_cells=accepted,
            prior_runtime_seconds=sum((item.finished_at - item.started_at).total_seconds() for item in attempts if item.finished_at),
            candidate_ancestor_artifacts=frozenset(self.model_ancestor_artifacts(tenant_id, run.project_id, candidate.id)),
        )

    def _verification_checkpoint_rejection(self, run: VerificationRun, candidate: ModelVersion | None) -> str | None:
        # Hash checkpoint files before taking the write lock for the eligibility and exposure transaction.
        if candidate is None or (candidate.project_id, candidate.artifact_digest) != (
            run.project_id, run.candidate_artifact_digest,
        ):
            return "checkpoint_registration_missing"
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM capability_proofs WHERE tenant_id=? AND id=? AND model_version_id=? "
                "AND registration_event_id=? AND operation='intervention'",
                (str(run.tenant_id), run.capability_proof_id, str(candidate.id), str(run.event_id)),
            ).fetchone()
        if row is None:
            return "capability_proof_missing"
        try:
            proof = CapabilityProof.model_validate_json(row[0])
        except ValueError:
            return "capability_proof_invalid"
        if (proof.id != run.capability_proof_id or proof.status != "eligible"
                or proof.artifact_digest != run.candidate_artifact_digest
                or proof.profile.runtime_fingerprint != run.runtime_fingerprint):
            return "capability_proof_invalid"
        try:
            entry, _, _, runtime = resolve_registered_checkpoint(candidate, entries=operator_checkpoint_registry())
            if runtime["fingerprint"] != run.runtime_fingerprint or proof.profile_digest != capability_profile(entry, runtime).digest:
                return "checkpoint_runtime_changed"
        except RegistrationError as exc:
            return exc.code
        return None

    def _owned_verification_attempt(self, tenant_id: UUID, run_id: UUID, attempt_id: UUID | None, now: datetime):
        if attempt_id is None:
            return None
        return self._conn.execute(
            "SELECT a.mode FROM verification_attempts a JOIN verification_runs r ON r.tenant_id=a.tenant_id AND r.id=a.run_id "
            "WHERE a.tenant_id=? AND a.run_id=? AND a.id=? AND a.state='running' AND a.lease_expires_at>? "
            "AND json_extract(r.data_json, '$.status')='running'",
            (str(tenant_id), str(run_id), str(attempt_id), _verification_timestamp(now)),
        ).fetchone()

    def heartbeat_verification_attempt(
        self, tenant_id: UUID, run_id: UUID, attempt_id: UUID, *, now: datetime, lease_seconds: float = DEFAULT_LEASE_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            now = clock() if clock is not None else now
            expires = _verification_timestamp(now + timedelta(seconds=lease_seconds))
            if self._owned_verification_attempt(tenant_id, run_id, attempt_id, now) is None:
                return False
            self._conn.execute(
                "UPDATE verification_attempts SET lease_expires_at=? WHERE tenant_id=? AND run_id=? AND id=? AND lease_expires_at<?",
                (expires, str(tenant_id), str(run_id), str(attempt_id), expires),
            )
            return True

    def begin_verification_cell(
        self, tenant_id: UUID, run_id: UUID, attempt_id: UUID, child_id: UUID, cell_id: str, *, now: datetime,
        clock: Callable[[], datetime] | None = None,
    ) -> bool:
        scope = (str(tenant_id), str(run_id), str(child_id))
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            now = clock() if clock is not None else now
            owner = self._owned_verification_attempt(tenant_id, run_id, attempt_id, now)
            if owner is None or owner[0] != "cells":
                return False
            child = self._conn.execute(
                "SELECT data_json FROM verification_children WHERE tenant_id=? AND run_id=? AND id=? AND status='running'", scope,
            ).fetchone()
            if child is None or cell_id not in VerificationChildManifest.model_validate_json(child[0]).cell_ids:
                return False
            return self._conn.execute(
                "INSERT INTO verification_cells (tenant_id, run_id, child_id, cell_id, attempt_id, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (tenant_id, child_id, cell_id) DO NOTHING",
                (*scope, cell_id, str(attempt_id), _verification_timestamp(now)),
            ).rowcount == 1

    def commit_verification_cell(
        self, tenant_id: UUID, run_id: UUID, attempt_id: UUID, child_id: UUID, cell: PairedCell, *,
        forward_passes: int, now: datetime, clock: Callable[[], datetime] | None = None,
    ) -> bool:
        scope = (str(tenant_id), str(run_id), str(child_id))
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            now = clock() if clock is not None else now
            owner = self._owned_verification_attempt(tenant_id, run_id, attempt_id, now)
            if owner is None or owner[0] != "cells":
                return False
            child = self._conn.execute(
                "SELECT c.data_json AS child_json, p.data_json AS plan_json FROM verification_children c JOIN verification_plans p "
                "ON p.tenant_id=c.tenant_id AND p.run_id=c.run_id "
                "WHERE c.tenant_id=? AND c.run_id=? AND c.id=? AND c.status IN ('running','succeeded')", scope,
            ).fetchone()
            if child is None:
                return False
            manifest = VerificationChildManifest.model_validate_json(child["child_json"])
            plan = json.loads(child["plan_json"])
            group = next((group for group in plan["groups"] if group["id"] == manifest.group_id), None)
            expected = next((item for item in group["cells"] if item["cell_id"] == cell.cell_id), None) if group else None
            locator = cell.model_dump(exclude={"scores"})
            if (cell.cell_id not in manifest.cell_ids or expected is None
                    or any(expected[key] != value for key, value in locator.items())
                    or forward_passes != (20 if plan["metric"] == "sequence_contrast" else 12)):
                return False
            committed = self._conn.execute(
                "UPDATE verification_cells SET accepted_at=?, forward_passes=?, data_json=? "
                "WHERE tenant_id=? AND run_id=? AND child_id=? AND cell_id=? AND attempt_id=? AND accepted_at IS NULL",
                (_verification_timestamp(now), forward_passes, cell.model_dump_json(), *scope, cell.cell_id, str(attempt_id)),
            ).rowcount == 1
            if not committed:
                replay = self._conn.execute(
                    "SELECT forward_passes, data_json FROM verification_cells WHERE tenant_id=? AND run_id=? "
                    "AND child_id=? AND cell_id=? AND attempt_id=? AND accepted_at IS NOT NULL",
                    (*scope, cell.cell_id, str(attempt_id)),
                ).fetchone()
                return replay is not None and replay[0] == forward_passes and PairedCell.model_validate_json(replay[1]) == cell
            count = self._conn.execute(
                "SELECT COUNT(*) FROM verification_cells WHERE tenant_id=? AND run_id=? AND child_id=? AND accepted_at IS NOT NULL", scope,
            ).fetchone()[0]
            if count == len(manifest.cell_ids):
                self._conn.execute("UPDATE verification_children SET status='succeeded' WHERE tenant_id=? AND run_id=? AND id=?", scope)
            return True

    def finish_verification_execution(
        self, tenant_id: UUID, run_id: UUID, execution_id: UUID, *, now: datetime, failed: bool,
        reason: str | None = None, result: PairedInferenceResult | None = None,
        attempt_id: UUID | None = None, clock: Callable[[], datetime] | None = None,
        memory_review: Callable[[SourceBinding], FindingReview | None] = lambda _binding: None,
    ) -> bool:
        from backend.core.mechanistic_lifecycle import MechanisticLifecycleError
        from backend.core.source_eligibility import SourceEligibilityError

        if failed and result is not None:
            return False
        if not failed:
            raw_result = self.verification_run(tenant_id, run_id)
            if not raw_result or raw_result["status"] != "running":
                return False
            pending = VerificationRun.model_validate(raw_result)
            if pending.execution is None or pending.execution.id != execution_id:
                return False
            with self._lock:
                if self._owned_verification_attempt(tenant_id, run_id, attempt_id, now) is None:
                    return False
            try:
                verify_measurement_provenance(
                    result, execution_id=execution_id, capability_proof_id=pending.capability_proof_id,
                    artifact_digest=pending.candidate_artifact_digest, runtime_fingerprint=pending.runtime_fingerprint,
                )
            except PairedInferenceError as exc:
                failed, reason, result = True, exc.code, None
            else:
                with self._lock:
                    row = self._conn.execute(
                        "SELECT data_json FROM model_versions WHERE tenant_id=? AND id=?",
                        (str(tenant_id), str(pending.model_version_id)),
                    ).fetchone()
                candidate = ModelVersion.model_validate_json(row[0]) if row else None
                if rejection := self._verification_checkpoint_rejection(pending, candidate):
                    failed, reason, result = True, rejection, None
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            now = clock() if clock is not None else now
            owner = self._owned_verification_attempt(tenant_id, run_id, attempt_id, now)
            if owner is None:
                return False
            raw = self.verification_run(tenant_id, run_id)
            if raw is None or raw["status"] != "running":
                return False
            run = VerificationRun.model_validate(raw)
            if run.execution is None or run.execution.id != execution_id:
                return False
            if result is not None:
                try:
                    self.verify_ci_run_context(run)
                    records = self._mechanistic_records(str(tenant_id), run.contract_id, run.contract_version)
                    if records is None:
                        raise PairedInferenceError("contract_not_found")
                    draft, events = records
                    now, source = self._check_verification_source(
                        draft, events, run.contract_digest, clock or (lambda: now), memory_review,
                    )
                    if self._owned_verification_attempt(tenant_id, run_id, attempt_id, now) is None:
                        return False
                    frozen = self._verification_plan(run)
                    if draft.execution is not None and self._verification_reference(draft, candidate) != frozen.plan.reference:
                        raise PairedInferenceError("reference_checkpoint_changed")
                    result = validate_paired_result(frozen, result, source.plan)
                    if owner[0] == "cells":
                        by_child = {child.manifest.id: child.manifest.role for child in frozen.children}
                        accepted = self._accepted_verification_cells(run, frozen)
                        for branch in result.branches:
                            if branch.cells != [row.cell for row in accepted if by_child[row.child_id] == branch.role]:
                                raise PairedInferenceError("verification_journal_mismatch")
                except (PairedInferenceError, MechanisticLifecycleError, SourceEligibilityError, RegistrationError, TriggerError) as exc:
                    failed, reason, result = True, exc.code, None
                if clock is not None:
                    now = clock()
                    if self._owned_verification_attempt(tenant_id, run_id, attempt_id, now) is None:
                        return False
            if result is not None:
                tenant = str(tenant_id)
                receipts = [str(branch.worker_receipt_id) for branch in result.branches]
                reused = self._conn.execute(
                    "SELECT id FROM verification_worker_receipts WHERE tenant_id=? AND id IN (?, ?, ?)",
                    (tenant, *receipts),
                ).fetchone()
                if reused is not None:
                    failed, reason, result = True, "measurement_receipt_reuse", None
                else:
                    for receipt in receipts:
                        self._conn.execute(
                            "INSERT INTO verification_worker_receipts (tenant_id, id, run_id) VALUES (?, ?, ?)",
                            (tenant, receipt, str(run_id)),
                        )
                    for branch in result.branches:
                        self._conn.execute(
                            "UPDATE verification_children SET worker_receipt_id=? WHERE tenant_id=? AND run_id=? AND role=?",
                            (str(branch.worker_receipt_id), tenant, str(run_id), branch.role),
                        )
            run.paired_result = result
            self._end_verification_attempt(
                run, now, state="failed" if failed else "succeeded",
                reason=(reason or "paired_execution_failed") if failed else None,
            )
        return True

    def verification_receipt_ids(self, tenant_id: UUID, run_id: UUID) -> set[UUID]:
        with self._lock:
            return {UUID(row[0]) for row in self._conn.execute(
                "SELECT id FROM verification_worker_receipts WHERE tenant_id=? AND run_id=?",
                (str(tenant_id), str(run_id)),
            ).fetchall()}

    def verify_ci_run_context(self, run):
        if run.trigger != "ci":
            return
        raw = self.verification_trigger_event(run.tenant_id, run.trigger_event_id)
        if raw is None or run.ci is None:
            raise TriggerError("ci_trigger_identity_missing")
        event = VerificationTriggerEvent.model_validate(raw)
        if (event.status != "completed" or event.kind != "ci" or event.ci != run.ci or run.id not in event.runs
                or event.requested_by != run.requested_by or run.model_version_id != run.ci.candidate_version_id
                or run.candidate_artifact_digest != run.ci.candidate_artifact_digest or run.project_id != run.ci.project_id
                or not any((item.contract_id, item.contract_version, item.contract_digest) == (
                    run.contract_id, run.contract_version, run.contract_digest,
                ) for item in run.ci.required)):
            raise TriggerError("ci_trigger_identity_mismatch")
        authorize_ci_trigger(run.tenant_id, run.requested_by, run.ci)

    def first_candidate_look(self, run):
        with self._lock:
            row = self._conn.execute(
                "SELECT r.id, MIN(h.exposed_at) AS exposed, MIN(r.rowid) AS run_order "
                "FROM verification_runs r JOIN verification_holdout_reservations h "
                "ON h.tenant_id=r.tenant_id AND h.run_id=r.id WHERE r.tenant_id=? AND h.exposed_at IS NOT NULL "
                "AND json_extract(r.data_json, '$.contract_digest')=? "
                "AND (json_extract(r.data_json, '$.model_version_id')=? "
                "OR json_extract(r.data_json, '$.candidate_artifact_digest')=?) "
                "GROUP BY r.id ORDER BY exposed, run_order LIMIT 1",
                (str(run.tenant_id), run.contract_digest, str(run.model_version_id), run.candidate_artifact_digest),
            ).fetchone()
        return row is not None and row[0] == str(run.id)

    def publish_mechanistic_release(self, tenant_id, actor_id, selection, key, *, clock, memory_review):
        from backend.core.mechanistic_decisions import ReleaseManifest, build_release_report, sign_release_decision

        raw = selection.model_dump(mode="json")
        manifest = ReleaseManifest(**selection.model_dump(), tenant_id=tenant_id)

        def write():
            report = build_release_report(self, manifest, actor_id, uuid4(), clock, memory_review)
            signed = sign_release_decision(report)
            self._conn.execute(
                "INSERT INTO verification_decisions (tenant_id, id, project_id, manifest_digest, data_json) VALUES (?, ?, ?, ?, ?)",
                (str(tenant_id), str(report.id), str(manifest.project_id), report.manifest_digest, signed.model_dump_json()),
            )
            self._conn.execute(
                "INSERT INTO verification_decision_publications (tenant_id, decision_id, report_digest, published_at) VALUES (?, ?, ?, ?)",
                (str(tenant_id), str(report.id), signed.signature.report_digest, report.decided_at.isoformat()),
            )
            return signed.model_dump(mode="json")

        return self._write_idempotent(str(tenant_id), key, ["mechanistic-release.v1", str(actor_id), raw], 201, write)[0]

    def mechanistic_release(self, tenant_id, decision_id, *, clock, memory_review):
        from backend.core.mechanistic_contracts import load_tenant_trust
        from backend.core.mechanistic_decisions import (
            DecisionError, MechanisticDecisionView, SignedMechanisticDecision, build_release_report, verify_release_signature,
        )
        from backend.core.source_eligibility import SourceEligibilityError

        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT d.data_json, p.report_digest FROM verification_decisions d "
                "LEFT JOIN verification_decision_publications p ON p.tenant_id=d.tenant_id AND p.decision_id=d.id "
                "WHERE d.tenant_id=? AND d.id=?", (str(tenant_id), str(decision_id)),
            ).fetchone()
            if row is None:
                return None
            signed = SignedMechanisticDecision.model_validate_json(row[0])
            report = signed.report
            reasons = []
            try:
                trust = load_tenant_trust("EVALS_MECHANISTIC_DECISION_TRUST_FILE", tenant_id)
                verify_release_signature(signed, trust)
                if (report.manifest.tenant_id, report.id, signed.signature.report_digest) != (tenant_id, decision_id, row[1]):
                    raise DecisionError("decision_publication_mismatch")
                if report.expires_at is not None and clock() >= report.expires_at:
                    raise DecisionError("decision_evidence_expired")
                current = build_release_report(self, report.manifest, report.decided_by, report.id, clock, memory_review)
                if (current.decision, current.common_identity_valid, current.required) != (
                    report.decision, report.common_identity_valid, report.required,
                ):
                    reasons.append("current_evidence_changed")
                    reasons.extend(reason for item in current.required for reason in item.reasons)
            except (DecisionError, SourceEligibilityError) as exc:
                reasons.append(exc.code)
            return MechanisticDecisionView(
                signed=signed, current=not reasons, reliance_allowed=not reasons and report.decision in {"PASS", "BLOCK"},
                current_reasons=list(dict.fromkeys(reasons)),
            )

    def linked_release_id(self, tenant_id, *, event_id=None, run_id=None):
        with self._lock:
            row = self._conn.execute(
                "SELECT d.id FROM verification_decisions d "
                "JOIN verification_decision_publications p ON d.tenant_id=p.tenant_id AND d.id=p.decision_id "
                "WHERE d.tenant_id=? AND (json_extract(d.data_json, '$.report.manifest.ci_trigger_id')=? OR "
                "(json_extract(d.data_json, '$.report.manifest.ci_trigger_id') IS NULL "
                "AND json_extract(d.data_json, '$.report.manifest.required[0].run_id')=? "
                "AND json_extract(d.data_json, '$.report.manifest.required[1].contract_id') IS NULL)) "
                "ORDER BY p.published_at DESC, d.id DESC LIMIT 1",
                (str(tenant_id), str(event_id) if event_id else None, str(run_id) if run_id else None),
            ).fetchone()
        return UUID(row[0]) if row else None

    def drift_publications(self, tenant_id, project_id, family_id):
        with self._lock:
            return self._conn.execute(
                "SELECT d.data_json, p.report_digest, d.id FROM verification_decisions d "
                "JOIN verification_decision_publications p ON d.tenant_id=p.tenant_id AND d.id=p.decision_id "
                "JOIN model_versions m ON m.tenant_id=d.tenant_id AND m.project_id=d.project_id "
                "AND m.id=json_extract(d.data_json, '$.report.manifest.candidate_version_id') "
                "WHERE d.tenant_id=? AND d.project_id=? AND json_extract(m.data_json, '$.family_id')=? "
                "ORDER BY p.published_at DESC, d.id DESC LIMIT 100",
                (str(tenant_id), str(project_id), str(family_id)),
            ).fetchall()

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
                    "SELECT plan_version, status, data_json FROM investigation_runs"
                    " WHERE tenant_id=? AND investigation_id=? AND id=?",
                    (tenant, investigation, source),
                ).fetchone()
                if parent is None:
                    raise KeyError("Source run not found")
                if parent["plan_version"] != version:
                    raise ValueError("A rerun must use the source run's plan version")
                original = {**json.loads(parent["data_json"]), "status": parent["status"]}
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

    def register_benchmark(self, tenant: str, key: str, spec: dict, *, identity: list | None = None) -> dict:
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

        return self._write_idempotent(tenant, key, identity or ["register-benchmark", spec], 201, write)[0]

    def benchmark_catalog(self, tenant: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT spec_json, promotion_json FROM benchmark_versions WHERE tenant_id=?"
                " ORDER BY benchmark_id, version DESC", (tenant,),
            ).fetchall()
        return [{**{key: spec[key] for key in ("id", "version", "name", "access_mode", "supported_models",
                                               "required_signals", "scorer_version", "limitations")},
                 **({"collector": spec["collector"], "profile": spec["profile"]} if "collector" in spec else {}),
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
        verify: Callable[[dict, dict], dict], *, load_run: Callable[[str], dict | None] | None = None,
    ) -> dict:
        def write():
            spec = self.get_benchmark(tenant, benchmark, version)
            if spec is None:
                raise KeyError("Benchmark version not found")
            if spec["status"] == "supported":
                raise ValueError("Benchmark version is already promoted")
            runs = []
            for run_id in (payload["reference_run_id"], payload["reproduction_run_id"]):
                if load_run is not None:
                    run = load_run(run_id)
                    if run is None:
                        raise KeyError("Reference or reproduction run not found")
                    runs.append(run)
                    continue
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

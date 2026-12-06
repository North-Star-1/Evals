"""
SQLite-backed persistent storage for the EVALS control plane.

Provides durable storage for projects, candidate manifests, risk contracts, and
tenant-scoped idempotency records across server restarts, with ':memory:' support
for isolated unit tests.

Module: backend.core.storage
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
from uuid import UUID

from backend.core.idempotency import (
    IdempotencyConflictError,
    IdempotencyRecord,
    compute_request_hash,
    validate_idempotency_key,
)
from backend.schemas.entities import Project, RiskContract


class ControlPlaneStore:
    """Thread-safe SQLite store for control plane entities and idempotency records."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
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

                CREATE TABLE IF NOT EXISTS idempotency_records (
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    body_json TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, idempotency_key)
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

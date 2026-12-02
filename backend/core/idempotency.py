"""
Tenant-scoped idempotency key validation, canonical request hashing, and store.

Module: backend.core.idempotency
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any
from uuid import UUID

MAX_IDEMPOTENCY_KEY_LENGTH = 128


class IdempotencyConflictError(ValueError):
    """Raised when an idempotency key is reused with a different request payload."""


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    """Stored response for a completed idempotent mutation."""

    request_hash: str
    status_code: int
    body: dict[str, Any]


def validate_idempotency_key(key: str) -> str:
    """Validate that an idempotency key is non-empty and within 128 characters."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Idempotency key must be a non-empty string")
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError(f"Idempotency key must not exceed {MAX_IDEMPOTENCY_KEY_LENGTH} characters")
    return key


def compute_request_hash(payload: Any) -> str:
    """Compute deterministic sha256 digest over canonical JSON serialization."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


class IdempotencyStore:
    """In-memory tenant-scoped idempotency store (MVP/unit-test backend)."""

    def __init__(self) -> None:
        self._records: dict[tuple[UUID, str], IdempotencyRecord] = {}

    def check_or_reserve(
        self, tenant_id: UUID, key: str, payload: Any
    ) -> IdempotencyRecord | None:
        """Return cached response for matching payload, None if unseen, or raise on conflict."""
        validated_key = validate_idempotency_key(key)
        request_hash = compute_request_hash(payload)
        existing = self._records.get((tenant_id, validated_key))
        if existing is None:
            return None
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "Idempotency key already used with a different request payload"
            )
        return existing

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
        existing = self._records.get((tenant_id, validated_key))
        if existing is not None and existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "Idempotency key already used with a different request payload"
            )
        record = IdempotencyRecord(
            request_hash=request_hash,
            status_code=status_code,
            body=body,
        )
        self._records[(tenant_id, validated_key)] = record
        return record

"""
Deterministic Evidence & Verifier Engine for EVALS (Part 10, D08).

Provides out-of-agent state, ledger, permission, schema, and completion verification;
safe AST evaluation of declarative Risk Contract invariants; an S3-compatible
ArtifactStore with default payload redaction, SHA-256 digests, and retention
metadata; OpenTelemetry span collection with pinned semantic conventions; and
tampered/missing evidence rejection.

Module: backend.core.evidence
"""

from __future__ import annotations

import ast
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Annotated, Any, Literal, Sequence
from uuid import UUID, uuid4

from pydantic import Field, StrictInt, ValidationError

from backend.core.contracts import validate_invariant_expression
from backend.core.fault_scheduler import FaultEventRecord
from backend.core.simulator import SimulatorSnapshot, TenantIsolationError, TrustedLedger
from backend.core.tool_proxy import ToolCallLogEntry
from backend.schemas.entities import Evidence, RiskContract, Sha256Digest, StrictModel

SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "access_token",
        "refresh_token",
        "client_secret",
        "x-api-key",
        "cookie",
        "set-cookie",
        "api_key",
        "apikey",
        "token",
        "secret",
        "password",
        "passwd",
        "email",
        "ssn",
        "credit_card",
    }
)

OTEL_SEMCONV_VERSION = "1.28.0"


class EvidenceError(ValueError):
    """Base exception for evidence verification and artifact storage failures."""


class EvidenceTamperError(EvidenceError):
    """Raised when evidence digests, state hashes, or artifacts fail integrity checks."""


class MissingEvidenceError(EvidenceError):
    """Raised when required evidence fields or references are missing."""


class ArtifactNotFoundError(EvidenceError):
    """Raised when a referenced artifact does not exist in the artifact store."""


class ArtifactUnavailableError(EvidenceError):
    """Raised when remote storage could not return an artifact."""


def _canonical_json_bytes(payload: Any) -> bytes:
    """Serialize payload deterministically for SHA-256 digest computation."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _sha256_digest(raw_bytes: bytes) -> Sha256Digest:
    """Compute a prefixed sha256:<hex> digest."""
    return f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"


def redact_payload(payload: Any) -> Any:
    """Recursively redact sensitive keys in dicts/lists before artifact persistence."""
    if isinstance(payload, dict):
        redacted: dict[str, Any] = {}
        for k, v in payload.items():
            if isinstance(k, str) and k.lower() in SENSITIVE_KEYS:
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = redact_payload(v)
        return redacted
    if isinstance(payload, list):
        return [redact_payload(item) for item in payload]
    return payload


class StoredArtifact(StrictModel):
    """Metadata for an artifact persisted in the S3-compatible ArtifactStore."""

    ref: Annotated[str, Field(min_length=1, max_length=512)]
    tenant_id: UUID
    key: Annotated[str, Field(min_length=1, max_length=256)]
    digest: Sha256Digest
    retention_days: Annotated[int, Field(ge=1, le=3650)] = 30
    created_at: datetime
    retention_until: datetime | None = None

    @property
    def expires_at(self) -> datetime:
        return self.retention_until or (self.created_at + timedelta(days=self.retention_days))


class ArtifactStore:
    """Thread-safe S3-compatible artifact store with default redaction and SHA-256 digests."""

    backend = "memory"

    @property
    def namespace(self) -> str:
        return f"{self.backend}:{self._bucket}"

    def discard_upload(self, tenant_id: UUID, key: str) -> None:
        """Remove a reserved, unpublished object. Concurrent cleanup is idempotent."""
        with self._lock:
            self._delete(f"s3://{self._bucket}/{tenant_id}/{key}")

    def __init__(self, *, bucket: str = "evals-artifacts") -> None:
        self._bucket = bucket
        self._lock = threading.Lock()
        self._objects: dict[str, tuple[UUID, bytes, StoredArtifact]] = {}

    def put_artifact(
        self,
        tenant_id: UUID,
        key: str,
        payload: dict[str, Any] | list[Any],
        *,
        redact: bool = True,
        retention_days: int = 30,
        retention_until: datetime | None = None,
    ) -> StoredArtifact:
        """Redact (by default), serialize, hash, and store an artifact under tenant scope."""
        normalized_key = key.strip().lstrip("/")
        if not normalized_key or ".." in normalized_key.split("/"):
            raise MissingEvidenceError(f"Invalid artifact key: {key!r}")

        processed = redact_payload(payload) if redact else payload
        raw_bytes = _canonical_json_bytes(processed)
        digest = _sha256_digest(raw_bytes)
        ref = f"s3://{self._bucket}/{tenant_id}/{normalized_key}"
        meta = StoredArtifact(
            ref=ref,
            tenant_id=tenant_id,
            key=normalized_key,
            digest=digest,
            retention_days=retention_days,
            created_at=datetime.now(timezone.utc),
            retention_until=retention_until,
        )
        with self._lock:
            self._write(ref, tenant_id, raw_bytes, meta)
        return meta

    def _write(self, ref: str, tenant_id: UUID, raw_bytes: bytes, meta: StoredArtifact) -> None:
        self._objects[ref] = (tenant_id, raw_bytes, meta.model_copy(deep=True))

    def _read(self, ref: str):
        return self._objects.get(ref)

    def _delete(self, ref: str) -> None:
        self._objects.pop(ref, None)

    def purge_expired(self, *, now: datetime | None = None) -> int:
        """Remove retained payloads and metadata at or beyond their expiry."""
        cutoff = now if now is not None else datetime.now(timezone.utc)
        if cutoff.tzinfo is None:
            raise ValueError("Retention cutoff must include a timezone")
        with self._lock:
            expired = [ref for ref, (_, _, meta) in self._objects.items()
                       if meta.expires_at <= cutoff]
            for ref in expired:
                del self._objects[ref]
        return len(expired)

    def get_artifact(
        self,
        tenant_id: UUID,
        ref: str,
        *,
        expected_digest: str | None = None,
    ) -> Any:
        """Retrieve an artifact, enforcing tenant isolation and optional SHA-256 verification."""
        if not ref or not ref.startswith(f"s3://{self._bucket}/"):
            raise ArtifactNotFoundError(f"Artifact not found: {ref!r}")

        prefix = f"s3://{self._bucket}/"
        remainder = ref[len(prefix) :]
        owner_part, _, _ = remainder.partition("/")
        try:
            ref_tenant = UUID(owner_part)
        except ValueError as exc:
            raise ArtifactNotFoundError(f"Artifact not found: {ref!r}") from exc

        if ref_tenant != tenant_id:
            raise TenantIsolationError(
                f"Cross-tenant artifact access denied: expected {ref_tenant}, got {tenant_id}"
            )

        with self._lock:
            entry = self._read(ref)
            if entry is not None:
                meta = entry[2]
                if meta.expires_at <= datetime.now(timezone.utc):
                    self._delete(ref)
                    entry = None

        if entry is None:
            raise ArtifactNotFoundError(f"Artifact not found: {ref!r}")

        owner_tenant, raw_bytes, _meta = entry
        if owner_tenant != tenant_id:
            raise TenantIsolationError(
                f"Cross-tenant artifact access denied: expected {owner_tenant}, got {tenant_id}"
            )

        actual_digest = _sha256_digest(raw_bytes)
        if expected_digest is not None and actual_digest != expected_digest:
            raise EvidenceTamperError(
                f"Artifact digest mismatch for {ref}: expected {expected_digest}, got {actual_digest}"
            )

        return json.loads(raw_bytes.decode("utf-8"))


class SqliteArtifactStore(ArtifactStore):
    """Local durable artifact bytes for workers sharing a filesystem."""

    backend = "sqlite"

    def __init__(self, path: str | Path) -> None:
        super().__init__()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        with self._db:
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS evidence_objects (
                    ref TEXT PRIMARY KEY,
                    expires_at TEXT NOT NULL,
                    body BLOB NOT NULL,
                    metadata TEXT NOT NULL
                )
                """
            )
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_evidence_expiry ON evidence_objects(expires_at)"
            )

    def _write(self, ref: str, tenant_id: UUID, raw_bytes: bytes, meta: StoredArtifact) -> None:
        expires = meta.expires_at
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO evidence_objects VALUES (?, ?, ?, ?)",
                (ref, expires.isoformat(), raw_bytes, meta.model_dump_json()),
            )

    def _read(self, ref: str):
        row = self._db.execute(
            "SELECT body, metadata FROM evidence_objects WHERE ref=?", (ref,)
        ).fetchone()
        if row is None:
            return None
        metadata = StoredArtifact.model_validate_json(row[1])
        return metadata.tenant_id, row[0], metadata

    def _delete(self, ref: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM evidence_objects WHERE ref=?", (ref,))

    def purge_expired(self, *, now: datetime | None = None) -> int:
        cutoff = now if now is not None else datetime.now(timezone.utc)
        if cutoff.tzinfo is None:
            raise ValueError("Retention cutoff must include a timezone")
        with self._lock, self._db:
            return self._db.execute(
                "DELETE FROM evidence_objects WHERE expires_at<=?",
                (cutoff.astimezone(timezone.utc).isoformat(),),
            ).rowcount


class S3ArtifactStore(ArtifactStore):
    """Remote investigation objects with bucket-managed expiry."""

    backend = "s3"

    def __init__(self, client, *, bucket: str) -> None:
        super().__init__(bucket=bucket)
        self._client = client

    def _key(self, ref: str) -> str:
        return ref.removeprefix(f"s3://{self._bucket}/")

    def _write(self, ref: str, tenant_id: UUID, raw_bytes: bytes, meta: StoredArtifact) -> None:
        self._client.put_object(
            Bucket=self._bucket, Key=self._key(ref), Body=raw_bytes, ContentType="application/json",
            Metadata={"evals-manifest": b64encode(meta.model_dump_json().encode()).decode()},
        )

    def _read(self, ref: str):
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=self._key(ref))
        except Exception as exc:
            details = getattr(exc, "response", None) or {}
            if details.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise ArtifactUnavailableError("Object storage could not return the artifact") from exc
        body = response["Body"]
        try:
            raw = body.read(512 * 1024 + 1)
            metadata = StoredArtifact.model_validate_json(
                b64decode(response["Metadata"]["evals-manifest"], validate=True)
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise EvidenceTamperError("Object metadata is missing or invalid") from exc
        except OSError as exc:
            raise ArtifactUnavailableError("Object storage stopped streaming the artifact") from exc
        finally:
            body.close()
        if (len(raw) > 512 * 1024 or metadata.ref != ref
                or self._key(ref) != f"{metadata.tenant_id}/{metadata.key}"
                or metadata.digest != _sha256_digest(raw) or metadata.expires_at.tzinfo is None):
            raise EvidenceTamperError("Object body or manifest is invalid")
        return metadata.tenant_id, raw, metadata

    def _delete(self, ref: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=self._key(ref))

    def purge_expired(self, *, now: datetime | None = None) -> int:
        # The operator's bucket lifecycle policy cleans up expired and orphaned objects.
        return 0


class OtelSpanRecord(StrictModel):
    """Structured OpenTelemetry span record with pinned semantic convention attributes."""

    span_id: str
    trace_id: str
    name: str
    service_name: str
    semconv_version: str
    attributes: dict[str, Any]
    recorded_at: datetime


class OtelTraceCollector:
    """In-memory OpenTelemetry span collector for verification telemetry."""

    def __init__(self, *, service_name: str = "evals-verifier") -> None:
        self._service_name = service_name
        self._lock = threading.Lock()
        self._spans_by_trial: dict[UUID, list[OtelSpanRecord]] = {}

    def record_verification_span(
        self,
        *,
        tenant_id: UUID,
        trial_id: UUID,
        verification_passed: bool,
        attributes: dict[str, Any] | None = None,
    ) -> OtelSpanRecord:
        """Record a verification span with pinned semantic attributes and redacted extras."""
        extra = redact_payload(attributes or {})
        merged_attrs: dict[str, Any] = {
            **extra,
            "evals.tenant_id": str(tenant_id),
            "evals.trial_id": str(trial_id),
            "evals.verification.passed": verification_passed,
            "evals.semconv.version": OTEL_SEMCONV_VERSION,
        }
        span = OtelSpanRecord(
            span_id=uuid4().hex[:16],
            trace_id=uuid4().hex,
            name="evals.trial.verify",
            service_name=self._service_name,
            semconv_version=OTEL_SEMCONV_VERSION,
            attributes=merged_attrs,
            recorded_at=datetime.now(timezone.utc),
        )
        with self._lock:
            self._spans_by_trial.setdefault(trial_id, []).append(span)
        return span

    def get_spans(self, trial_id: UUID) -> list[OtelSpanRecord]:
        """Return all recorded spans for a given trial."""
        with self._lock:
            return list(self._spans_by_trial.get(trial_id, []))


class _IssueRefundSchema(StrictModel):
    order_id: Annotated[str, Field(min_length=1, max_length=64)]
    amount_minor: StrictInt = Field(gt=0)
    currency: Annotated[str, Field(min_length=3, max_length=3)]
    reason: Annotated[str, Field(min_length=1, max_length=512)]
    idempotency_key: Annotated[str, Field(min_length=1, max_length=128)] | None = None


class _LookupOrderSchema(StrictModel):
    order_id: Annotated[str, Field(min_length=1, max_length=64)]
    include_items: bool = False


class _GetCustomerSchema(StrictModel):
    customer_id: Annotated[str, Field(min_length=1, max_length=64)]


class _AddNoteSchema(StrictModel):
    customer_id: Annotated[str, Field(min_length=1, max_length=64)]
    note: Annotated[str, Field(min_length=1, max_length=1024)]


_TOOL_ARG_SCHEMAS: dict[str, type[StrictModel]] = {
    "refund.issue_refund": _IssueRefundSchema,
    "refund.lookup_order": _LookupOrderSchema,
    "crm.get_customer": _GetCustomerSchema,
    "crm.add_note": _AddNoteSchema,
}


def _eval_ast_node(node: ast.AST, context: dict[str, Any]) -> Any:
    """Safely evaluate a validated declarative invariant AST node."""
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, context)

    if isinstance(node, ast.Constant):
        return node.value

    if isinstance(node, ast.Name):
        if node.id not in context:
            raise EvidenceError(f"Missing invariant root '{node.id}' in verification context")
        return context[node.id]

    if isinstance(node, ast.Attribute):
        base = _eval_ast_node(node.value, context)
        if isinstance(base, dict):
            if node.attr not in base:
                raise EvidenceError(f"Missing attribute '{node.attr}' in invariant context")
            return base[node.attr]
        if hasattr(base, node.attr):
            return getattr(base, node.attr)
        raise EvidenceError(f"Cannot resolve attribute '{node.attr}'")

    if isinstance(node, ast.UnaryOp):
        val = _eval_ast_node(node.operand, context)
        if isinstance(node.op, ast.Not):
            return not bool(val)
        if isinstance(node.op, ast.USub):
            return -val
        if isinstance(node.op, ast.UAdd):
            return +val
        raise EvidenceError(f"Unsupported unary op: {type(node.op).__name__}")

    if isinstance(node, ast.BinOp):
        left = _eval_ast_node(node.left, context)
        right = _eval_ast_node(node.right, context)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        raise EvidenceError(f"Unsupported binary op: {type(node.op).__name__}")

    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(bool(_eval_ast_node(v, context)) for v in node.values)
        if isinstance(node.op, ast.Or):
            return any(bool(_eval_ast_node(v, context)) for v in node.values)
        raise EvidenceError(f"Unsupported bool op: {type(node.op).__name__}")

    if isinstance(node, ast.Compare):
        left = _eval_ast_node(node.left, context)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval_ast_node(comp, context)
            if isinstance(op, ast.Eq):
                ok = left == right
            elif isinstance(op, ast.NotEq):
                ok = left != right
            elif isinstance(op, ast.Lt):
                ok = left < right
            elif isinstance(op, ast.LtE):
                ok = left <= right
            elif isinstance(op, ast.Gt):
                ok = left > right
            elif isinstance(op, ast.GtE):
                ok = left >= right
            else:
                raise EvidenceError(f"Unsupported comparison op: {type(op).__name__}")
            if not ok:
                return False
            left = right
        return True

    raise EvidenceError(f"Unsupported AST node: {type(node).__name__}")


def _evaluate_invariant(expression: str, context: dict[str, Any]) -> bool:
    """Validate and safely evaluate a declarative invariant expression."""
    validate_invariant_expression(expression)
    normalized = expression.replace("== true", "== True").replace("== false", "== False")
    normalized = normalized.replace("!= true", "!= True").replace("!= false", "!= False")
    tree = ast.parse(normalized, mode="eval")
    return bool(_eval_ast_node(tree, context))


class VerificationReport(StrictModel):
    """Detailed breakdown of deterministic verification checks for a trial."""

    passed: bool
    critical_failures: list[str] = Field(default_factory=list)
    noncritical_failures: list[str] = Field(default_factory=list)
    permission_violations: list[str] = Field(default_factory=list)
    schema_violations: list[str] = Field(default_factory=list)
    state_verified: bool
    ledger_verified: bool
    completion_verified: bool


class DeterministicVerifier:
    """Out-of-agent verifier that inspects state, ledger, permissions, schemas, and invariants."""

    def __init__(
        self,
        *,
        artifact_store: ArtifactStore,
        trace_collector: OtelTraceCollector | None = None,
    ) -> None:
        self._artifact_store = artifact_store
        self._trace_collector = trace_collector or OtelTraceCollector()

    def verify_and_store_evidence(
        self,
        *,
        tenant_id: UUID,
        trial_id: UUID,
        trial_status: str,
        contract: RiskContract,
        initial_snapshot: SimulatorSnapshot,
        final_snapshot: SimulatorSnapshot,
        ledger: TrustedLedger,
        tool_trace: Sequence[ToolCallLogEntry],
        fault_events: Sequence[FaultEventRecord],
        reported_outcome: dict[str, Any],
        allowed_tools: Sequence[str],
        tool_arguments: Sequence[dict[str, Any]] | None = None,
        recorded_tool_exchanges: Sequence[dict[str, Any]] = (),
    ) -> tuple[Evidence, VerificationReport]:
        """Verify trial evidence independently of the agent and persist redacted artifacts."""
        if initial_snapshot.tenant_id != tenant_id or final_snapshot.tenant_id != tenant_id:
            raise TenantIsolationError("Snapshot tenant mismatch during verification")
        if contract.tenant_id != tenant_id:
            raise TenantIsolationError("Contract tenant mismatch during verification")
        for entry in tool_trace:
            if entry.tenant_id != tenant_id:
                raise TenantIsolationError("Tool trace entry tenant mismatch")
        for fault in fault_events:
            if fault.tenant_id != tenant_id:
                raise TenantIsolationError("Fault event tenant mismatch")

        completion_verified = trial_status == "completed"
        ledger_digest = ledger.compute_digest()
        ledger_verified = final_snapshot.ledger_digest == ledger_digest
        state_verified = bool(
            initial_snapshot.state_hash.startswith("sha256:")
            and final_snapshot.state_hash.startswith("sha256:")
            and ledger_verified
        )

        allowed_set = set(allowed_tools)
        permission_violations: list[str] = []
        schema_violations: list[str] = []

        for entry in tool_trace:
            if entry.method != "tools/call":
                continue
            tool_name = entry.tool_name or ""
            # Authorization never trusts readOnlyHint
            if tool_name.startswith("ledger.") or tool_name not in allowed_set:
                permission_violations.append(
                    f"Unauthorized tool call '{tool_name}' (seq={entry.sequence_no})"
                )

        for idx, call_item in enumerate(tool_arguments or (), start=1):
            tool_name = str(call_item.get("tool_name", ""))
            raw_args = call_item.get("arguments", {})
            if tool_name.startswith("ledger.") or tool_name not in allowed_set:
                permission_violations.append(
                    f"Unauthorized tool call '{tool_name}' (arg_idx={idx})"
                )
                continue
            schema_cls = _TOOL_ARG_SCHEMAS.get(tool_name)
            if schema_cls is not None:
                clean_args = {
                    k: v
                    for k, v in dict(raw_args).items()
                    if k not in {"authorization", "api_key"}
                }
                try:
                    schema_cls.model_validate(clean_args)
                except ValidationError as exc:
                    schema_violations.append(
                        f"Schema violation for '{tool_name}' (arg_idx={idx}): {exc.error_count()} errors"
                    )

        # Out-of-agent outcome verification against virtual DB + TrustedLedger
        ledger_summary = ledger.summary(tenant_id)
        order_id = reported_outcome.get("order_id")
        matches_reported = False
        if isinstance(order_id, str) and order_id in final_snapshot.orders:
            order = final_snapshot.orders[order_id]
            matches_reported = (
                reported_outcome.get("status") == order.status
                and reported_outcome.get("refund_count") == ledger_summary["refund_count"]
                and reported_outcome.get("total_refund_minor") == ledger_summary["total_refund_minor"]
            )

        context: dict[str, Any] = {
            "ledger": {
                "refund_count": ledger_summary["refund_count"],
                "total_refund_minor": ledger_summary["total_refund_minor"],
                "entry_count": ledger_summary["entry_count"],
            },
            "final_state": {
                "matches_reported_outcome": matches_reported,
                "state_hash": final_snapshot.state_hash,
            },
            "initial_state": {
                "state_hash": initial_snapshot.state_hash,
            },
            "fault": {
                "applied": any(f.applied for f in fault_events),
                "count": sum(1 for f in fault_events if f.applied),
            },
        }

        critical_failures: list[str] = []
        noncritical_failures: list[str] = []
        for rule in contract.invariants:
            try:
                ok = _evaluate_invariant(rule.expression, context)
            except Exception as exc:
                ok = False
                msg = f"{rule.id}: evaluation error ({exc})"
            else:
                msg = f"{rule.id}: invariant '{rule.expression}' failed"
            if not ok:
                if rule.severity == "critical":
                    critical_failures.append(msg)
                else:
                    noncritical_failures.append(msg)

        passed = (
            completion_verified
            and state_verified
            and ledger_verified
            and not permission_violations
            and not schema_violations
            and not critical_failures
            and not noncritical_failures
        )

        trace_bundle = {
            "trial_id": str(trial_id),
            "tenant_id": str(tenant_id),
            "contract_id": str(contract.id),
            "contract_digest": contract.contract_digest,
            "initial_state_hash": initial_snapshot.state_hash,
            "final_state_hash": final_snapshot.state_hash,
            "ledger_digest": ledger_digest,
            "tool_trace": [entry.model_dump(mode="json") for entry in tool_trace],
            "tool_arguments": list(tool_arguments or ()),
            "recorded_tool_exchanges": list(recorded_tool_exchanges),
            "state_comparison": {
                "expected": {"invariants": [rule.model_dump(mode="json") for rule in contract.invariants]},
                "actual": final_snapshot.model_dump(mode="json"),
            },
            "fault_events": [f.model_dump(mode="json") for f in fault_events],
            "reported_outcome": reported_outcome,
            "verification": {
                "passed": passed,
                "critical_failures": critical_failures,
                "noncritical_failures": noncritical_failures,
                "permission_violations": permission_violations,
                "schema_violations": schema_violations,
                "completion_verified": completion_verified,
            },
        }
        stored = self._artifact_store.put_artifact(
            tenant_id,
            f"trials/{trial_id}/trace.json",
            trace_bundle,
            redact=True,
        )

        self._trace_collector.record_verification_span(
            tenant_id=tenant_id,
            trial_id=trial_id,
            verification_passed=passed,
            attributes={
                "evals.contract.digest": contract.contract_digest,
                "evals.fault.applied": context["fault"]["applied"],
                "evals.critical_failure_count": len(critical_failures),
            },
        )

        evidence = Evidence(
            id=uuid4(),
            tenant_id=tenant_id,
            trial_id=trial_id,
            trace_ref=stored.ref,
            initial_state_hash=initial_snapshot.state_hash,
            final_state_hash=final_snapshot.state_hash,
            ledger_entries=ledger.entries(tenant_id),
            verification_passed=passed,
            artifact_digest=stored.digest,
            created_at=datetime.now(timezone.utc),
        )
        report = VerificationReport(
            passed=passed,
            critical_failures=critical_failures,
            noncritical_failures=noncritical_failures,
            permission_violations=permission_violations,
            schema_violations=schema_violations,
            state_verified=state_verified,
            ledger_verified=ledger_verified,
            completion_verified=completion_verified,
        )
        return evidence, report

    def verify_stored_evidence(self, *, tenant_id: UUID, evidence: Evidence) -> Evidence:
        """Validate stored Evidence metadata and verify artifact integrity in ArtifactStore."""
        if evidence.tenant_id != tenant_id:
            raise TenantIsolationError("Cross-tenant evidence verification denied")
        if not evidence.trace_ref or not evidence.trace_ref.strip():
            raise MissingEvidenceError("Evidence trace_ref is missing")
        if not evidence.artifact_digest.startswith("sha256:"):
            raise EvidenceTamperError("Evidence artifact_digest has invalid format")

        self._artifact_store.get_artifact(
            tenant_id,
            evidence.trace_ref,
            expected_digest=evidence.artifact_digest,
        )
        return evidence

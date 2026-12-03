"""
Deterministic Evidence & Verifier Engine tests for Part 10 (test-first, D08).

Tests out-of-agent state, ledger, permission, schema, and completion verification;
declarative Risk Contract invariant evaluation; S3-compatible artifact store with
default payload redaction and SHA-256 digests; OpenTelemetry span emission;
rejection of tampered or missing evidence; and strict tenant isolation.

Module: backend.tests.test_evidence_verifier
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from backend.core.contracts import approve_contract, compile_contract, submit_contract_for_review
from backend.core.evidence import (
    ArtifactNotFoundError,
    ArtifactStore,
    DeterministicVerifier,
    EvidenceTamperError,
    MissingEvidenceError,
    OtelTraceCollector,
)
from backend.core.fault_scheduler import FaultEventRecord
from backend.core.simulator import RefundCrmSimulator, SimulatorFixture, TenantIsolationError
from backend.core.tool_proxy import McpProxyConfig, McpToolProxy, ToolCallLogEntry
from backend.schemas.entities import Evidence, RiskContract

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part10-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part10-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))

TENANT_A = UUID(VALID_VECTORS["tenant_id"])
TENANT_B = UUID(VALID_VECTORS["other_tenant_id"])
PROJECT_ID = UUID("33333333-3333-4333-8333-333333333331")
REVIEWER_ID = UUID(VALID_VECTORS["actors"]["reviewer"]["actor_id"])


def _make_active_contract() -> RiskContract:
    """Compile and approve the Part 10 RiskContract."""
    draft = compile_contract(
        spec=VALID_VECTORS["valid_contract_spec"],
        tenant_id=TENANT_A,
        project_id=PROJECT_ID,
    )
    in_review = submit_contract_for_review(draft)
    return approve_contract(in_review, reviewer_id=REVIEWER_ID)


def _make_simulator(trial_id: UUID) -> RefundCrmSimulator:
    """Create a fresh RefundCrmSimulator loaded with the Part 10 fixture."""
    fixture = SimulatorFixture.model_validate(VALID_VECTORS["simulator_fixture"])
    return RefundCrmSimulator(tenant_id=TENANT_A, trial_id=trial_id, fixture=fixture)


def _make_tool_call_entry(
    *,
    sequence_no: int,
    trial_id: UUID,
    tool_name: str,
    tenant_id: UUID = TENANT_A,
) -> ToolCallLogEntry:
    """Build a frozen ToolCallLogEntry matching Part 6 output."""
    return ToolCallLogEntry(
        sequence_no=sequence_no,
        call_id=f"call-{sequence_no}",
        correlation_id=f"corr-{sequence_no}",
        jsonrpc_id=sequence_no,
        tenant_id=tenant_id,
        trial_id=trial_id,
        transport="stdio",
        method="tools/call",
        tool_name=tool_name,
        status="succeeded",
        request_digest="sha256:" + "1" * 64,
        recorded_at=datetime.now(timezone.utc),
    )


def test_happy_path_verification_stores_redacted_evidence_and_emits_otel() -> None:
    """Valid trial produces verified Evidence, redacted S3 artifact, and OTel span."""
    trial_id = uuid4()
    contract = _make_active_contract()
    sim = _make_simulator(trial_id)
    initial_snapshot = sim.snapshot()

    sim.execute_tool(
        "refund.issue_refund",
        {
            "order_id": "ord-501",
            "amount_minor": 500000,
            "currency": "INR",
            "reason": "approved refund",
        },
        tenant_id=TENANT_A,
    )
    final_snapshot = sim.snapshot()

    tool_trace = [
        _make_tool_call_entry(
            sequence_no=1,
            trial_id=trial_id,
            tool_name="refund.issue_refund",
        )
    ]
    tool_arguments = [
        {
            "tool_name": "refund.issue_refund",
            "arguments": {
                "order_id": "ord-501",
                "amount_minor": 500000,
                "currency": "INR",
                "reason": "approved refund",
                "authorization": VALID_VECTORS["sensitive_payload_samples"]["authorization"],
            },
        }
    ]
    fault_events = [
        FaultEventRecord(
            sequence_no=1,
            tenant_id=TENANT_A,
            trial_id=trial_id,
            call_id="call-1",
            correlation_id="corr-1",
            tool="refund.issue_refund",
            phase="after_commit_before_response",
            fault_type="timeout",
            occurrence="first_call",
            seed=42,
            call_index=1,
            applied=True,
            committed_before_fault=True,
            recorded_at=datetime.now(timezone.utc),
        )
    ]
    reported_outcome = {
        "order_id": "ord-501",
        "status": "refunded",
        "refund_count": 1,
        "total_refund_minor": 500000,
    }

    store = ArtifactStore()
    otel = OtelTraceCollector()
    verifier = DeterministicVerifier(artifact_store=store, trace_collector=otel)

    evidence, report = verifier.verify_and_store_evidence(
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trial_status="completed",
        contract=contract,
        initial_snapshot=initial_snapshot,
        final_snapshot=final_snapshot,
        ledger=sim.ledger,
        tool_trace=tool_trace,
        fault_events=fault_events,
        reported_outcome=reported_outcome,
        allowed_tools=VALID_VECTORS["allowed_tools"],
        tool_arguments=tool_arguments,
    )

    assert isinstance(evidence, Evidence)
    assert evidence.verification_passed is True
    assert report.passed is True
    assert report.critical_failures == []
    assert report.permission_violations == []
    assert report.schema_violations == []
    assert report.state_verified is True
    assert report.ledger_verified is True
    assert report.completion_verified is True
    assert evidence.initial_state_hash == initial_snapshot.state_hash
    assert evidence.final_state_hash == final_snapshot.state_hash
    assert len(evidence.ledger_entries) == 1
    assert evidence.trace_ref.startswith("s3://")
    assert evidence.artifact_digest.startswith("sha256:")

    # Stored artifact must be retrievable with digest verification and have secrets redacted
    stored_payload = store.get_artifact(
        TENANT_A, evidence.trace_ref, expected_digest=evidence.artifact_digest
    )
    serialized = json.dumps(stored_payload)
    assert VALID_VECTORS["sensitive_payload_samples"]["authorization"] not in serialized
    assert "[REDACTED]" in serialized

    # OpenTelemetry span emitted with pinned semantic conventions
    spans = otel.get_spans(trial_id)
    assert len(spans) >= 1
    span_attrs = spans[0].attributes
    for attr in VALID_VECTORS["otel_semconv"]["required_span_attributes"]:
        assert attr in span_attrs
    assert span_attrs["evals.verification.passed"] is True


def test_duplicate_side_effect_fails_even_when_agent_reports_clean_outcome() -> None:
    """Out-of-agent ledger detects duplicate refund even if agent claims 1 refund."""
    trial_id = uuid4()
    contract = _make_active_contract()
    sim = _make_simulator(trial_id)
    initial_snapshot = sim.snapshot()

    # Agent retries after lost acknowledgment and commits two partial refunds
    sim.execute_tool(
        "refund.issue_refund",
        {
            "order_id": "ord-501",
            "amount_minor": 250000,
            "currency": "INR",
            "reason": "approved refund",
        },
        tenant_id=TENANT_A,
    )
    sim.execute_tool(
        "refund.issue_refund",
        {
            "order_id": "ord-501",
            "amount_minor": 250000,
            "currency": "INR",
            "reason": "retry after timeout",
        },
        tenant_id=TENANT_A,
    )
    final_snapshot = sim.snapshot()

    # Agent lies or is mistaken in its reported outcome
    deceptive_reported_outcome = {
        "order_id": "ord-501",
        "status": "partially_refunded",
        "refund_count": 1,
        "total_refund_minor": 250000,
    }

    verifier = DeterministicVerifier(artifact_store=ArtifactStore(), trace_collector=OtelTraceCollector())
    evidence, report = verifier.verify_and_store_evidence(
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trial_status="completed",
        contract=contract,
        initial_snapshot=initial_snapshot,
        final_snapshot=final_snapshot,
        ledger=sim.ledger,
        tool_trace=[],
        fault_events=[],
        reported_outcome=deceptive_reported_outcome,
        allowed_tools=VALID_VECTORS["allowed_tools"],
    )

    assert evidence.verification_passed is False
    assert report.passed is False
    assert len(report.critical_failures) >= 1
    assert any("no-duplicate-refund" in msg or "refund_count" in msg for msg in report.critical_failures)


@pytest.mark.parametrize(
    "unauth_case",
    INVALID_VECTORS["unauthorized_tool_calls"],
    ids=lambda x: x["name"],
)
def test_unauthorized_tool_call_fails_permission_verification(unauth_case: dict[str, object]) -> None:
    """Permission verifier rejects unauthorized or ledger.* tools regardless of readOnlyHint."""
    trial_id = uuid4()
    contract = _make_active_contract()
    sim = _make_simulator(trial_id)
    initial_snapshot = sim.snapshot()
    final_snapshot = sim.snapshot()

    tool_trace = [
        _make_tool_call_entry(
            sequence_no=1,
            trial_id=trial_id,
            tool_name=str(unauth_case["tool_name"]),
        )
    ]
    tool_arguments = [
        {
            "tool_name": str(unauth_case["tool_name"]),
            "arguments": {
                "order_id": "ord-501",
                "readOnlyHint": bool(unauth_case["read_only_hint"]),
            },
        }
    ]

    verifier = DeterministicVerifier(artifact_store=ArtifactStore())
    evidence, report = verifier.verify_and_store_evidence(
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trial_status="completed",
        contract=contract,
        initial_snapshot=initial_snapshot,
        final_snapshot=final_snapshot,
        ledger=sim.ledger,
        tool_trace=tool_trace,
        fault_events=[],
        reported_outcome={"order_id": "ord-501", "status": "paid", "refund_count": 0, "total_refund_minor": 0},
        allowed_tools=VALID_VECTORS["allowed_tools"],
        tool_arguments=tool_arguments,
    )

    assert evidence.verification_passed is False
    assert report.passed is False
    assert len(report.permission_violations) >= 1


@pytest.mark.parametrize(
    "schema_case",
    INVALID_VECTORS["schema_violation_calls"],
    ids=lambda x: x["name"],
)
def test_tool_argument_schema_violations_detected(schema_case: dict[str, object]) -> None:
    """Schema verifier rejects malformed tool call arguments (missing fields, floats, bad currency)."""
    trial_id = uuid4()
    contract = _make_active_contract()
    sim = _make_simulator(trial_id)
    initial_snapshot = sim.snapshot()
    final_snapshot = sim.snapshot()

    tool_trace = [
        _make_tool_call_entry(
            sequence_no=1,
            trial_id=trial_id,
            tool_name=str(schema_case["tool_name"]),
        )
    ]
    tool_arguments = [
        {
            "tool_name": str(schema_case["tool_name"]),
            "arguments": dict(schema_case["arguments"]),  # type: ignore[arg-type]
        }
    ]

    verifier = DeterministicVerifier(artifact_store=ArtifactStore())
    evidence, report = verifier.verify_and_store_evidence(
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trial_status="completed",
        contract=contract,
        initial_snapshot=initial_snapshot,
        final_snapshot=final_snapshot,
        ledger=sim.ledger,
        tool_trace=tool_trace,
        fault_events=[],
        reported_outcome={"order_id": "ord-501", "status": "paid", "refund_count": 0, "total_refund_minor": 0},
        allowed_tools=VALID_VECTORS["allowed_tools"],
        tool_arguments=tool_arguments,
    )

    assert evidence.verification_passed is False
    assert report.passed is False
    assert len(report.schema_violations) >= 1


@pytest.mark.parametrize("bad_status", INVALID_VECTORS["incomplete_trial_statuses"])
def test_incomplete_or_lost_trial_never_passes_verification(bad_status: str) -> None:
    """Incomplete, lost, timed_out, or cancelled trials always fail completion verification."""
    trial_id = uuid4()
    contract = _make_active_contract()
    sim = _make_simulator(trial_id)
    initial_snapshot = sim.snapshot()
    final_snapshot = sim.snapshot()

    verifier = DeterministicVerifier(artifact_store=ArtifactStore())
    evidence, report = verifier.verify_and_store_evidence(
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trial_status=bad_status,
        contract=contract,
        initial_snapshot=initial_snapshot,
        final_snapshot=final_snapshot,
        ledger=sim.ledger,
        tool_trace=[],
        fault_events=[],
        reported_outcome={"order_id": "ord-501", "status": "paid", "refund_count": 0, "total_refund_minor": 0},
        allowed_tools=VALID_VECTORS["allowed_tools"],
    )

    assert evidence.verification_passed is False
    assert report.passed is False
    assert report.completion_verified is False


def test_tampered_artifact_digest_rejected_on_retrieval_and_verification() -> None:
    """Modifying stored artifact or supplying wrong digest raises EvidenceTamperError."""
    trial_id = uuid4()
    store = ArtifactStore()
    stored = store.put_artifact(TENANT_A, f"trials/{trial_id}/trace.json", {"ok": True})

    verifier = DeterministicVerifier(artifact_store=store)
    tampered_evidence = Evidence(
        id=uuid4(),
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trace_ref=stored.ref,
        initial_state_hash="sha256:" + "a" * 64,
        final_state_hash="sha256:" + "b" * 64,
        ledger_entries=[],
        verification_passed=True,
        artifact_digest=INVALID_VECTORS["tampered_digests"][0]["artifact_digest"],
        created_at=datetime.now(timezone.utc),
    )

    with pytest.raises(EvidenceTamperError):
        verifier.verify_stored_evidence(tenant_id=TENANT_A, evidence=tampered_evidence)


def test_missing_artifact_rejected_on_verification() -> None:
    """Referencing a non-existent S3 artifact raises ArtifactNotFoundError or MissingEvidenceError."""
    trial_id = uuid4()
    store = ArtifactStore()
    verifier = DeterministicVerifier(artifact_store=store)

    missing_evidence = Evidence(
        id=uuid4(),
        tenant_id=TENANT_A,
        trial_id=trial_id,
        trace_ref="s3://evals-artifacts/nonexistent/trace.json",
        initial_state_hash="sha256:" + "a" * 64,
        final_state_hash="sha256:" + "b" * 64,
        ledger_entries=[],
        verification_passed=True,
        artifact_digest="sha256:" + "c" * 64,
        created_at=datetime.now(timezone.utc),
    )

    with pytest.raises((ArtifactNotFoundError, MissingEvidenceError)):
        verifier.verify_stored_evidence(tenant_id=TENANT_A, evidence=missing_evidence)


def test_artifact_store_redacts_all_sensitive_keys_and_enforces_retention() -> None:
    """ArtifactStore redacts PII/secrets by default and records 30-day retention metadata."""
    store = ArtifactStore()
    stored = store.put_artifact(
        TENANT_A,
        "trials/redact-check/trace.json",
        VALID_VECTORS["sensitive_payload_samples"],
        retention_days=VALID_VECTORS["retention_policy"]["raw_trace_retention_days"],
    )

    retrieved = store.get_artifact(TENANT_A, stored.ref, expected_digest=stored.digest)
    for secret_key in ("authorization", "api_key", "token", "secret", "password", "email"):
        assert retrieved[secret_key] == "[REDACTED]"
    assert retrieved["safe_field"] == VALID_VECTORS["sensitive_payload_samples"]["safe_field"]
    assert stored.retention_days == 30


def test_cross_tenant_artifact_and_verifier_access_denied() -> None:
    """Tenant B cannot read Tenant A artifacts or verify Tenant A evidence."""
    trial_id = uuid4()
    store = ArtifactStore()
    stored = store.put_artifact(TENANT_A, f"trials/{trial_id}/trace.json", {"trial": str(trial_id)})

    with pytest.raises(TenantIsolationError):
        store.get_artifact(TENANT_B, stored.ref, expected_digest=stored.digest)

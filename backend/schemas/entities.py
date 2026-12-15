"""
Strict Pydantic v2 data models for EVALS core entities.

Module: backend.schemas.entities
"""

from __future__ import annotations

from datetime import datetime
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictInt, model_serializer, model_validator

SHA256_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _validate_safe_ref(value: str) -> str:
    """Reject path traversal and local absolute filesystem paths in string references."""
    if not value or len(value) > 512:
        raise ValueError("Reference must be between 1 and 512 characters")
    if ".." in value or value.startswith(("/", "\\", "~")):
        raise ValueError("Path traversal or absolute filesystem path is not allowed")
    return value


def _validate_sha256_digest(value: str) -> str:
    """Ensure digest matches 'sha256:<64 lowercase hex>'."""
    if not SHA256_DIGEST_RE.match(value):
        raise ValueError("Expected sha256:<64-hex> digest")
    return value


def _validate_commit_sha(value: str) -> str:
    """Ensure commit SHA is a 40-char lowercase hex Git SHA."""
    if not COMMIT_SHA_RE.match(value):
        raise ValueError("Expected 40-char lowercase hex commit SHA")
    return value


SafeRef = Annotated[str, AfterValidator(_validate_safe_ref)]
Sha256Digest = Annotated[str, AfterValidator(_validate_sha256_digest)]
CommitSha = Annotated[str, AfterValidator(_validate_commit_sha)]
StrictNonNegInt = Annotated[StrictInt, Field(ge=0)]


class StrictModel(BaseModel):
    """Base model enforcing extra='forbid' across all EVALS entities."""

    model_config = ConfigDict(extra="forbid")


class IsolationPolicy(StrictModel):
    """Sandbox isolation and resource cap policy for a project."""

    network_egress: Literal["deny_all", "allowlist"]
    max_cpu_cores: Annotated[int, Field(ge=1, le=64)]
    max_memory_mb: Annotated[int, Field(ge=128, le=262144)]
    timeout_seconds: Annotated[int, Field(ge=1, le=3600)]


class Project(StrictModel):
    """Tenant-scoped project and target environment configuration."""

    id: UUID
    tenant_id: UUID
    name: Annotated[str, Field(min_length=1, max_length=128)]
    owner_id: UUID
    adapter: Annotated[str, Field(min_length=1, max_length=64)]
    isolation_policy: IsolationPolicy
    credential_refs: list[SafeRef] = Field(max_length=100)
    fixture_versions: dict[SafeRef, str]
    tool_inventory: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default_factory=list, max_length=200)
    created_at: datetime


class CandidateManifest(StrictModel):
    """Immutable candidate build and configuration manifest."""

    id: UUID
    tenant_id: UUID
    project_id: UUID
    commit_sha: CommitSha
    image_digest: Sha256Digest
    model_revision: Annotated[str, Field(min_length=1, max_length=128)]
    prompt_hash: Sha256Digest
    tool_schema_digest: Sha256Digest
    config_hash: Sha256Digest
    dependency_hash: Sha256Digest
    created_at: datetime


class FindingMeasurement(StrictModel):
    input_id: Annotated[str, Field(min_length=1, max_length=128)]
    repetition: Annotated[int, Field(strict=True, ge=1, le=10)]
    seed: Annotated[int, Field(strict=True, ge=0, le=2**32 - 1)]
    condition: Literal["baseline", "changed", "sham", "intervention"]
    artifact_digest: Sha256Digest


class FindingCell(StrictModel):
    cell_id: Sha256Digest
    artifact_digest: Sha256Digest


class FindingClaim(StrictModel):
    id: SafeRef
    statement: Annotated[str, Field(min_length=1, max_length=4096)]
    run_id: UUID
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    observations: list[FindingMeasurement] = Field(default_factory=list, max_length=3)
    diagnostic_cells: list[FindingCell] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def require_measurements(self):
        if bool(self.observations) == bool(self.diagnostic_cells) or (self.observations and len(self.observations) < 2):
            raise ValueError("A finding claim needs matched observations or retained diagnostic cells")
        if len({cell.cell_id for cell in self.diagnostic_cells}) != len(self.diagnostic_cells):
            raise ValueError("Cited cell identities must be distinct")
        return self

    @model_serializer(mode="wrap")
    def preserve_legacy_citations(self, serialize):
        data = serialize(self)
        for field in ("observations", "diagnostic_cells"):
            if not data.get(field):
                data.pop(field, None)
        return data


class Finding(StrictModel):
    """Append-only behavioral or interpretability finding."""

    id: UUID
    tenant_id: UUID
    project_id: UUID | None = None
    revision: Annotated[int, Field(ge=1)]
    access_mode: Literal["black_box", "gray_box", "white_box"]
    target_version: Annotated[str, Field(min_length=1, max_length=128)]
    hypothesis: Annotated[str, Field(min_length=1, max_length=4096)]
    claim_kind: Literal["observation", "mechanism_hypothesis"] = "observation"
    severity: Literal["low", "medium", "high", "critical"]
    evidence_refs: list[SafeRef] = Field(max_length=100)
    validation_status: Literal["draft", "validated", "disproven", "superseded"]
    reviewer_id: UUID | None = None
    investigation_id: UUID | None = None
    author_id: UUID | None = None
    interpretation: Literal["supported", "inconclusive", "unsupported"] | None = None
    confidence_rationale: Annotated[str, Field(min_length=1, max_length=4096)] | None = None
    limitations: list[Annotated[str, Field(min_length=1, max_length=2048)]] = Field(default_factory=list, max_length=20)
    claims: list[FindingClaim] = Field(default_factory=list, max_length=30)
    scope: SafeRef
    created_at: datetime


class FaultScheduleItem(StrictModel):
    """Single seeded fault injection rule in a RiskContract."""

    tool: Annotated[str, Field(min_length=1, max_length=128)]
    phase: Annotated[str, Field(min_length=1, max_length=64)]
    fault_type: Annotated[str, Field(min_length=1, max_length=64)]
    occurrence: Annotated[str, Field(min_length=1, max_length=64)]
    seed: int


class InvariantRule(StrictModel):
    """Declarative verifier invariant expression."""

    id: Annotated[str, Field(min_length=1, max_length=64)]
    expression: Annotated[str, Field(min_length=1, max_length=512)]
    severity: Literal["critical", "noncritical"]


class SamplingPlan(StrictModel):
    """Predeclared trial count and risk strata."""

    planned_trials: Annotated[int, Field(ge=1, le=100000)]
    strata: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(min_length=1, max_length=100)


class ReleasePolicy(StrictModel):
    """Statistical and invariant gate thresholds."""

    critical_violation: Literal["block"]
    max_noncritical_failure_rate: Annotated[float, Field(ge=0.0, le=1.0)]
    confidence: Annotated[float, Field(gt=0.0, lt=1.0)]
    baseline_manifest_id: UUID | None = None


class ContractApproval(StrictModel):
    """Human review approval metadata for a RiskContract."""

    approved_by: UUID
    approved_at: datetime


class FindingSource(StrictModel):
    finding_id: UUID
    revision: Annotated[int, Field(ge=1)]
    review_id: UUID
    artifact_digests: list[Sha256Digest] = Field(min_length=1, max_length=90)


class RiskContract(StrictModel):
    """Versioned executable risk specification."""

    id: UUID
    tenant_id: UUID
    project_id: UUID
    contract_slug: SafeRef
    version: Annotated[int, Field(ge=1)]
    status: Literal["draft", "review", "active", "retired"]
    source_type: Literal["finding", "incident", "manual_policy"]
    finding_refs: list[UUID] = Field(max_length=100)
    finding_source: FindingSource | None = None
    incident_refs: list[str] = Field(max_length=100)
    fixture_ref: SafeRef
    fixture_digest: Sha256Digest
    scenario: Annotated[str, Field(min_length=1, max_length=256)]
    fault_schedule: list[FaultScheduleItem] = Field(max_length=100)
    invariants: list[InvariantRule] = Field(min_length=1, max_length=100)
    sampling: SamplingPlan
    release_policy: ReleasePolicy
    approval: ContractApproval | None = None
    contract_digest: Sha256Digest
    created_at: datetime


class Campaign(StrictModel):
    """Execution campaign binding candidate manifest and risk contract."""

    id: UUID
    tenant_id: UUID
    project_id: UUID
    candidate_manifest_id: UUID
    manifest_digest: Sha256Digest
    contract_id: UUID
    contract_digest: Sha256Digest
    baseline_manifest_id: UUID | None = None
    status: Literal["queued", "running", "completed", "cancelled", "failed"]
    planned_trials: Annotated[int, Field(ge=1)]
    completed_trials: Annotated[int, Field(ge=0)]
    invalid_trials: Annotated[int, Field(ge=0)]
    created_at: datetime


class Trial(StrictModel):
    """Individual sandboxed trial within a campaign."""

    id: UUID
    tenant_id: UUID
    campaign_id: UUID
    stratum: Annotated[str, Field(min_length=1, max_length=64)]
    seed: int
    job_status: Literal["queued", "leased", "running", "completed", "lost", "timed_out", "cancelled"]
    fault_applied: bool
    result: Literal["pass", "fail", "invalid", "pending"]
    started_at: datetime | None = None
    finished_at: datetime | None = None


class LedgerEntry(StrictModel):
    """Out-of-agent committed side effect using integer minor currency units."""

    entry_id: Annotated[str, Field(min_length=1, max_length=128)]
    action: Annotated[str, Field(min_length=1, max_length=64)]
    amount_minor: StrictNonNegInt
    currency: Annotated[str, Field(min_length=3, max_length=3)]
    committed_at: datetime


class Evidence(StrictModel):
    """Independent trial evidence bundle and ledger record."""

    id: UUID
    tenant_id: UUID
    trial_id: UUID
    trace_ref: SafeRef
    initial_state_hash: Sha256Digest
    final_state_hash: Sha256Digest
    ledger_entries: list[LedgerEntry] = Field(max_length=1000)
    verification_passed: bool
    artifact_digest: Sha256Digest
    created_at: datetime


class DecisionCoverage(StrictModel):
    """Trial coverage counts for a release decision."""

    planned_trials: Annotated[int, Field(ge=1)]
    valid_trials: Annotated[int, Field(ge=0)]
    invalid_trials: Annotated[int, Field(ge=0)]


class DecisionBounds(StrictModel):
    """Failure counts and statistical upper bound."""

    critical_failures: Annotated[int, Field(ge=0)]
    noncritical_failures: Annotated[int, Field(ge=0)]
    upper_bound_95: Annotated[float, Field(ge=0.0, le=1.0)]


class ReleaseDecision(StrictModel):
    """Signed policy-bound release gate decision."""

    id: UUID
    tenant_id: UUID
    campaign_id: UUID
    manifest_digest: Sha256Digest
    policy_hash: Sha256Digest
    coverage: DecisionCoverage
    counts_and_bounds: DecisionBounds
    status: Literal["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"]
    reason: Annotated[str, Field(min_length=1, max_length=2048)]
    signer: Annotated[str, Field(min_length=1, max_length=128)]
    signature: Annotated[str, Field(min_length=1, max_length=512)]
    expires_at: datetime
    exception_refs: list[str] = Field(max_length=100)
    created_at: datetime

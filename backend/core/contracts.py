"""
Risk Contract Registry, YAML/JSON parser, AST invariant validator, and lifecycle state machine.

Module: backend.core.contracts
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, ValidationError
import yaml

from backend.schemas.entities import (
    ContractApproval,
    FaultScheduleItem,
    Finding,
    FindingSource,
    InvariantRule,
    ReleasePolicy,
    RiskContract,
    SafeRef,
    SamplingPlan,
    Sha256Digest,
    StrictModel,
)


class ContractParseError(ValueError):
    """Raised when a YAML/JSON Risk Contract spec cannot be parsed or fails schema validation."""


class InvariantValidationError(ValueError):
    """Raised when an invariant expression is invalid or uses disallowed non-declarative syntax."""


class ContractLifecycleError(ValueError):
    """Raised when a Risk Contract lifecycle transition is invalid."""


class ContractImmutabilityError(ValueError):
    """Raised when attempting to modify or re-approve an immutable approved Risk Contract."""


class ContractSpecPayload(StrictModel):
    """Strict input schema for Risk Contract YAML/JSON specifications."""

    contract_slug: SafeRef
    version: int = Field(ge=1)
    source_type: Literal["finding", "incident", "manual_policy"]
    finding_refs: list[UUID] = Field(default_factory=list, max_length=100)
    incident_refs: list[str] = Field(default_factory=list, max_length=100)
    fixture_ref: SafeRef
    fixture_digest: Sha256Digest
    scenario: str = Field(min_length=1, max_length=256)
    fault_schedule: list[FaultScheduleItem] = Field(default_factory=list, max_length=100)
    invariants: list[InvariantRule] = Field(min_length=1, max_length=100)
    sampling: SamplingPlan
    release_policy: ReleasePolicy


_ALLOWED_ROOT_NAMES: frozenset[str] = frozenset({"ledger", "final_state", "initial_state", "fault"})
_ALLOWED_BOOL_OPS = (ast.And, ast.Or)
_ALLOWED_UNARY_OPS = (ast.Not, ast.USub, ast.UAdd)
_ALLOWED_CMP_OPS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)
_ALLOWED_BIN_OPS = (ast.Add, ast.Sub)


def _validate_ast_node(node: ast.AST) -> None:
    """Recursively validate that an AST node belongs strictly to the declarative expression subset."""
    if isinstance(node, ast.Expression):
        _validate_ast_node(node.body)
        return

    if isinstance(node, ast.BoolOp):
        if not isinstance(node.op, _ALLOWED_BOOL_OPS):
            raise InvariantValidationError("Unsupported boolean operator in invariant expression")
        for value in node.values:
            _validate_ast_node(value)
        return

    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARY_OPS):
            raise InvariantValidationError("Unsupported unary operator in invariant expression")
        _validate_ast_node(node.operand)
        return

    if isinstance(node, ast.Compare):
        _validate_ast_node(node.left)
        for op in node.ops:
            if not isinstance(op, _ALLOWED_CMP_OPS):
                raise InvariantValidationError("Unsupported comparison operator in invariant expression")
        for comparator in node.comparators:
            _validate_ast_node(comparator)
        return

    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BIN_OPS):
            raise InvariantValidationError("Unsupported arithmetic operator in invariant expression")
        _validate_ast_node(node.left)
        _validate_ast_node(node.right)
        return

    if isinstance(node, ast.Attribute):
        if node.attr.startswith("_"):
            raise InvariantValidationError("Dunder or private attributes are forbidden in invariants")
        _validate_ast_node(node.value)
        return

    if isinstance(node, ast.Name):
        if node.id.startswith("_"):
            raise InvariantValidationError("Private or dunder names are forbidden in invariants")
        if node.id not in _ALLOWED_ROOT_NAMES:
            raise InvariantValidationError(f"Unknown root identifier '{node.id}' in invariant")
        return

    if isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float, bool, str)):
            raise InvariantValidationError("Unsupported literal type in invariant expression")
        return

    raise InvariantValidationError(f"Disallowed syntax node '{type(node).__name__}' in invariant")


def validate_invariant_expression(expression: str) -> None:
    """Validate that an invariant expression is pure, declarative, and free of code execution."""
    if not isinstance(expression, str) or not expression.strip():
        raise InvariantValidationError("Invariant expression must be a non-empty string")

    normalized = expression.replace("== true", "== True").replace("== false", "== False")
    normalized = normalized.replace("!= true", "!= True").replace("!= false", "!= False")

    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise InvariantValidationError(f"Invalid invariant syntax: {exc.msg}") from exc

    _validate_ast_node(tree)


def parse_contract_spec(raw_spec: str | dict[str, Any], *, fmt: Literal["yaml", "json"]) -> dict[str, Any]:
    """Parse a YAML or JSON Risk Contract specification into a dictionary."""
    if fmt == "json":
        if isinstance(raw_spec, dict):
            return dict(raw_spec)
        try:
            parsed = json.loads(raw_spec)
        except json.JSONDecodeError as exc:
            raise ContractParseError(f"Invalid JSON contract spec: {exc.msg}") from exc
    elif fmt == "yaml":
        if not isinstance(raw_spec, str):
            raise ContractParseError("YAML contract spec must be a string")
        try:
            parsed = yaml.safe_load(raw_spec)
        except yaml.YAMLError as exc:
            raise ContractParseError(f"Invalid YAML contract spec: {exc}") from exc
    else:
        raise ContractParseError(f"Unsupported contract format: {fmt}")

    if not isinstance(parsed, dict):
        raise ContractParseError("Contract specification root must be a mapping/object")

    return parsed


def compute_contract_digest(spec: ContractSpecPayload, finding_source: FindingSource | None = None) -> str:
    """Compute deterministic SHA-256 digest of canonicalized Risk Contract specification."""
    payload = spec.model_dump(mode="json")
    if finding_source is not None:
        payload["finding_source"] = finding_source.model_dump(mode="json")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


def compile_contract(
    *,
    spec: dict[str, Any],
    tenant_id: UUID,
    project_id: UUID,
    finding_source: FindingSource | None = None,
) -> RiskContract:
    """Validate spec schema and invariant expressions, returning a draft RiskContract."""
    try:
        spec = dict(spec)
        if spec.pop("finding_source", None) is not None:
            raise ContractParseError("Finding provenance must come from a reviewed finding revision")
        validated = ContractSpecPayload.model_validate(spec)
    except ValidationError as exc:
        raise ContractParseError(f"Contract schema validation failed: {exc}") from exc

    for rule in validated.invariants:
        validate_invariant_expression(rule.expression)

    if finding_source and (validated.source_type != "finding" or validated.finding_refs != [finding_source.finding_id]):
        raise ContractParseError("Finding provenance must match the contract source")
    digest = compute_contract_digest(validated, finding_source)

    return RiskContract(
        id=uuid4(),
        tenant_id=tenant_id,
        project_id=project_id,
        contract_slug=validated.contract_slug,
        version=validated.version,
        status="draft",
        source_type=validated.source_type,
        finding_refs=validated.finding_refs,
        finding_source=finding_source,
        incident_refs=validated.incident_refs,
        fixture_ref=validated.fixture_ref,
        fixture_digest=validated.fixture_digest,
        scenario=validated.scenario,
        fault_schedule=validated.fault_schedule,
        invariants=validated.invariants,
        sampling=validated.sampling,
        release_policy=validated.release_policy,
        approval=None,
        contract_digest=digest,
        created_at=datetime.now(timezone.utc),
    )


def compile_contract_from_finding(
    *,
    finding: Finding,
    contract_slug: str,
    fixture_ref: str,
    fixture_digest: str,
    scenario: str,
    invariants: list[dict[str, Any]],
    fault_schedule: list[dict[str, Any]] | None = None,
    planned_trials: int = 60,
    strata: list[str] | None = None,
) -> RiskContract:
    """R01: Compile a validated Finding into a draft RiskContract linked to that finding."""
    if finding.project_id is None:
        raise ContractParseError("A project is required for a Risk Contract")
    spec = {
        "contract_slug": contract_slug,
        "version": 1,
        "source_type": "finding",
        "finding_refs": [str(finding.id)],
        "incident_refs": [],
        "fixture_ref": fixture_ref,
        "fixture_digest": fixture_digest,
        "scenario": scenario,
        "fault_schedule": fault_schedule or [],
        "invariants": invariants,
        "sampling": {
            "planned_trials": planned_trials,
            "strata": strata or [finding.scope],
        },
        "release_policy": {
            "critical_violation": "block",
            "max_noncritical_failure_rate": 0.05,
            "confidence": 0.95,
        },
    }
    return compile_contract(
        spec=spec,
        tenant_id=finding.tenant_id,
        project_id=finding.project_id,
    )


def submit_contract_for_review(contract: RiskContract) -> RiskContract:
    """Transition a draft RiskContract into review status."""
    if contract.status != "draft":
        raise ContractLifecycleError(
            f"Only draft contracts can be submitted for review (current: {contract.status})"
        )
    return contract.model_copy(update={"status": "review"})


def approve_contract(contract: RiskContract, *, reviewer_id: UUID) -> RiskContract:
    """Approve a reviewed RiskContract, transitioning it to immutable active status."""
    if contract.status in ("active", "retired"):
        raise ContractImmutabilityError(
            f"Approved contract version is immutable (current: {contract.status})"
        )
    if contract.status != "review":
        raise ContractLifecycleError(
            f"Contract must be in 'review' status before approval (current: {contract.status})"
        )

    approval = ContractApproval(
        approved_by=reviewer_id,
        approved_at=datetime.now(timezone.utc),
    )
    return contract.model_copy(update={"status": "active", "approval": approval})


def retire_contract(contract: RiskContract) -> RiskContract:
    """Transition an active RiskContract into retired status."""
    if contract.status != "active":
        raise ContractLifecycleError(
            f"Only active contracts can be retired (current: {contract.status})"
        )
    return contract.model_copy(update={"status": "retired"})


def create_next_version(
    contract: RiskContract,
    *,
    updated_scenario: str | None = None,
) -> RiskContract:
    """Create a new draft version (version + 1) from an existing contract without mutating it."""
    next_scenario = updated_scenario if updated_scenario is not None else contract.scenario
    spec_payload = ContractSpecPayload(
        contract_slug=contract.contract_slug,
        version=contract.version + 1,
        source_type=contract.source_type,
        finding_refs=contract.finding_refs,
        incident_refs=contract.incident_refs,
        fixture_ref=contract.fixture_ref,
        fixture_digest=contract.fixture_digest,
        scenario=next_scenario,
        fault_schedule=contract.fault_schedule,
        invariants=contract.invariants,
        sampling=contract.sampling,
        release_policy=contract.release_policy,
    )
    digest = compute_contract_digest(spec_payload, contract.finding_source)
    return RiskContract(
        id=uuid4(),
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
        contract_slug=spec_payload.contract_slug,
        version=spec_payload.version,
        status="draft",
        source_type=spec_payload.source_type,
        finding_refs=spec_payload.finding_refs,
        finding_source=contract.finding_source,
        incident_refs=spec_payload.incident_refs,
        fixture_ref=spec_payload.fixture_ref,
        fixture_digest=spec_payload.fixture_digest,
        scenario=spec_payload.scenario,
        fault_schedule=spec_payload.fault_schedule,
        invariants=spec_payload.invariants,
        sampling=spec_payload.sampling,
        release_policy=spec_payload.release_policy,
        approval=None,
        contract_digest=digest,
        created_at=datetime.now(timezone.utc),
    )

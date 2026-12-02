"""
Contract Registry & Compiler unit tests for Part 3 (R01, D12).

Module: backend.tests.test_contract_compiler
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest

from backend.core.contracts import (
    ContractImmutabilityError,
    ContractLifecycleError,
    ContractParseError,
    InvariantValidationError,
    approve_contract,
    compile_contract,
    compile_contract_from_finding,
    create_next_version,
    parse_contract_spec,
    retire_contract,
    submit_contract_for_review,
    validate_invariant_expression,
)
from backend.schemas.entities import Finding, RiskContract

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part3-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part3-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def test_parse_valid_yaml_and_json_contract_specs() -> None:
    """YAML and JSON Risk Contract specs parse into normalized spec dicts."""
    yaml_spec = parse_contract_spec(VALID_VECTORS["valid_yaml_contract"], fmt="yaml")
    assert yaml_spec["contract_slug"] == "refund-retry-safety"
    assert yaml_spec["version"] == 1
    assert len(yaml_spec["invariants"]) == 3

    json_spec = parse_contract_spec(
        json.dumps(VALID_VECTORS["valid_json_contract"]),
        fmt="json",
    )
    assert json_spec["contract_slug"] == "crm-update-idempotency"
    assert json_spec["sampling"]["planned_trials"] == 30


def test_parse_malformed_yaml_raises_contract_parse_error() -> None:
    """Malformed YAML syntax raises ContractParseError."""
    with pytest.raises(ContractParseError):
        parse_contract_spec(INVALID_VECTORS["malformed_yaml"], fmt="yaml")


def test_parse_rejects_extra_fields_on_compile() -> None:
    """Extra unknown fields in contract spec are rejected by strict schema validation."""
    dev = VALID_VECTORS["actors"]["developer"]
    with pytest.raises(ContractParseError):
        compile_contract(
            spec=INVALID_VECTORS["invalid_contract_extra_field"],
            tenant_id=UUID(dev["tenant_id"]),
            project_id=UUID(VALID_VECTORS["sample_finding"]["project_id"]),
        )


@pytest.mark.parametrize("expr", VALID_VECTORS["valid_expressions"])
def test_validate_invariant_expression_accepts_declarative_expressions(expr: str) -> None:
    """Declarative comparisons, boolean logic, and dotted attribute paths are accepted."""
    validate_invariant_expression(expr)


@pytest.mark.parametrize("expr", INVALID_VECTORS["unsafe_expressions"])
def test_validate_invariant_expression_rejects_arbitrary_code_eval(expr: str) -> None:
    """Arbitrary code, function calls, dunders, comprehensions, and assignments are rejected."""
    with pytest.raises(InvariantValidationError):
        validate_invariant_expression(expr)


def test_compile_contract_produces_draft_with_deterministic_digest() -> None:
    """Compiled contract starts in draft with no approval and deterministic SHA-256 digest."""
    dev = VALID_VECTORS["actors"]["developer"]
    tenant_id = UUID(dev["tenant_id"])
    project_id = UUID(VALID_VECTORS["sample_finding"]["project_id"])
    spec = parse_contract_spec(VALID_VECTORS["valid_yaml_contract"], fmt="yaml")

    contract_a = compile_contract(spec=spec, tenant_id=tenant_id, project_id=project_id)
    contract_b = compile_contract(spec=spec, tenant_id=tenant_id, project_id=project_id)

    assert isinstance(contract_a, RiskContract)
    assert contract_a.status == "draft"
    assert contract_a.approval is None
    assert contract_a.contract_digest.startswith("sha256:")
    assert len(contract_a.contract_digest) == 71
    assert contract_a.contract_digest == contract_b.contract_digest


def test_compile_contract_from_finding_links_finding_ref() -> None:
    """R01: Compiling from a validated Finding creates a draft contract referencing the finding."""
    finding = Finding.model_validate(VALID_VECTORS["sample_finding"])
    draft = compile_contract_from_finding(
        finding=finding,
        contract_slug="refund-finding-regression",
        fixture_ref="refund-simulator-v1",
        fixture_digest="sha256:" + "c" * 64,
        scenario="refund-lost-ack-regression",
        invariants=[
            {
                "id": "inv-single-refund",
                "expression": "ledger.refund_count <= 1",
                "severity": "critical",
            }
        ],
    )

    assert draft.status == "draft"
    assert draft.source_type == "finding"
    assert finding.id in draft.finding_refs
    assert draft.tenant_id == finding.tenant_id
    assert draft.project_id == finding.project_id
    assert draft.approval is None


def test_contract_lifecycle_transitions_and_immutability() -> None:
    """D12: Lifecycle enforces draft -> review -> active -> retired and locks approved versions."""
    dev = VALID_VECTORS["actors"]["developer"]
    reviewer = VALID_VECTORS["actors"]["reviewer"]
    spec = parse_contract_spec(VALID_VECTORS["valid_yaml_contract"], fmt="yaml")
    draft = compile_contract(
        spec=spec,
        tenant_id=UUID(dev["tenant_id"]),
        project_id=UUID(VALID_VECTORS["sample_finding"]["project_id"]),
    )

    # Cannot activate directly from draft without review
    with pytest.raises(ContractLifecycleError):
        approve_contract(draft, reviewer_id=UUID(reviewer["actor_id"]))

    in_review = submit_contract_for_review(draft)
    assert in_review.status == "review"

    active = approve_contract(in_review, reviewer_id=UUID(reviewer["actor_id"]))
    assert active.status == "active"
    assert active.approval is not None
    assert active.approval.approved_by == UUID(reviewer["actor_id"])
    assert active.contract_digest == draft.contract_digest

    # Cannot re-approve or revert an active contract
    with pytest.raises(ContractImmutabilityError):
        approve_contract(active, reviewer_id=UUID(reviewer["actor_id"]))

    with pytest.raises(ContractLifecycleError):
        submit_contract_for_review(active)

    retired = retire_contract(active)
    assert retired.status == "retired"

    # Retired contract cannot be reactivated or submitted for review
    with pytest.raises(ContractLifecycleError):
        submit_contract_for_review(retired)

    with pytest.raises(ContractImmutabilityError):
        approve_contract(retired, reviewer_id=UUID(reviewer["actor_id"]))


def test_create_next_version_preserves_approved_and_bumps_version() -> None:
    """Creating a new version from an active contract bumps version and resets to draft."""
    dev = VALID_VECTORS["actors"]["developer"]
    reviewer = VALID_VECTORS["actors"]["reviewer"]
    spec = parse_contract_spec(VALID_VECTORS["valid_yaml_contract"], fmt="yaml")
    draft = compile_contract(
        spec=spec,
        tenant_id=UUID(dev["tenant_id"]),
        project_id=UUID(VALID_VECTORS["sample_finding"]["project_id"]),
    )
    active = approve_contract(
        submit_contract_for_review(draft),
        reviewer_id=UUID(reviewer["actor_id"]),
    )

    v2_draft = create_next_version(active, updated_scenario="updated-refund-scenario")
    assert v2_draft.id != active.id
    assert v2_draft.version == active.version + 1
    assert v2_draft.status == "draft"
    assert v2_draft.approval is None
    assert v2_draft.scenario == "updated-refund-scenario"
    assert active.status == "active"

"""
Pydantic v2 strict schema tests for Part 1 core entities.

Module: backend.tests.test_schemas_pydantic
"""

import json
from pathlib import Path
import pytest
from pydantic import ValidationError

from backend.schemas import (
    Campaign,
    CandidateManifest,
    Evidence,
    Finding,
    Project,
    ReleaseDecision,
    RiskContract,
    Trial,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "tests"


@pytest.fixture(scope="module")
def valid_vectors() -> dict:
    """Load anonymized valid Part 1 test vectors."""
    return json.loads((DATA_DIR / "part1-valid-vectors.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def invalid_vectors() -> dict:
    """Load anonymized invalid Part 1 test vectors."""
    return json.loads((DATA_DIR / "part1-invalid-vectors.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("key", "model_cls"),
    [
        ("project", Project),
        ("candidate_manifest", CandidateManifest),
        ("finding", Finding),
        ("risk_contract", RiskContract),
        ("campaign", Campaign),
        ("trial", Trial),
        ("evidence", Evidence),
        ("release_decision", ReleaseDecision),
    ],
)
def test_valid_vectors_parse_cleanly(valid_vectors: dict, key: str, model_cls: type) -> None:
    """Every core entity must parse valid anonymized vectors without error."""
    instance = model_cls.model_validate(valid_vectors[key])
    assert str(instance.tenant_id) == valid_vectors["tenant_id"]


@pytest.mark.parametrize(
    ("key", "model_cls"),
    [
        ("project", Project),
        ("candidate_manifest", CandidateManifest),
        ("finding", Finding),
        ("risk_contract", RiskContract),
        ("campaign", Campaign),
        ("trial", Trial),
        ("evidence", Evidence),
        ("release_decision", ReleaseDecision),
    ],
)
def test_extra_fields_are_forbidden(
    valid_vectors: dict, invalid_vectors: dict, key: str, model_cls: type
) -> None:
    """All schemas must enforce extra='forbid' to reject unknown fields."""
    payload = {**valid_vectors[key], **invalid_vectors["extra_field_injection"]}
    with pytest.raises(ValidationError):
        model_cls.model_validate(payload)


def test_candidate_manifest_rejects_bad_commit_and_digest(
    valid_vectors: dict, invalid_vectors: dict
) -> None:
    """CandidateManifest must validate commit_sha length/hex and sha256 digests."""
    bad_commit = {**valid_vectors["candidate_manifest"], "commit_sha": invalid_vectors["invalid_commit_sha"]}
    with pytest.raises(ValidationError):
        CandidateManifest.model_validate(bad_commit)

    bad_digest = {**valid_vectors["candidate_manifest"], "image_digest": invalid_vectors["invalid_sha256_digest"]}
    with pytest.raises(ValidationError):
        CandidateManifest.model_validate(bad_digest)


def test_finding_rejects_invalid_access_mode_and_zero_revision(
    valid_vectors: dict, invalid_vectors: dict
) -> None:
    """Finding must restrict access_mode to black_box|gray_box|white_box and revision >= 1."""
    bad_mode = {**valid_vectors["finding"], "access_mode": invalid_vectors["invalid_access_mode"]}
    with pytest.raises(ValidationError):
        Finding.model_validate(bad_mode)

    bad_rev = {**valid_vectors["finding"], "revision": 0}
    with pytest.raises(ValidationError):
        Finding.model_validate(bad_rev)


def test_risk_contract_rejects_invalid_status(
    valid_vectors: dict, invalid_vectors: dict
) -> None:
    """RiskContract lifecycle status must be draft|review|active|retired."""
    bad_status = {**valid_vectors["risk_contract"], "status": invalid_vectors["invalid_contract_status"]}
    with pytest.raises(ValidationError):
        RiskContract.model_validate(bad_status)


def test_evidence_requires_integer_minor_units(
    valid_vectors: dict, invalid_vectors: dict
) -> None:
    """Ledger entries must use non-negative integer minor units, never floats or negatives."""
    base = valid_vectors["evidence"]
    entry = base["ledger_entries"][0]

    neg_payload = {**base, "ledger_entries": [{**entry, "amount_minor": invalid_vectors["negative_minor_amount"]}]}
    with pytest.raises(ValidationError):
        Evidence.model_validate(neg_payload)

    float_payload = {**base, "ledger_entries": [{**entry, "amount_minor": invalid_vectors["float_minor_amount"]}]}
    with pytest.raises(ValidationError):
        Evidence.model_validate(float_payload)


def test_release_decision_rejects_invalid_status(
    valid_vectors: dict, invalid_vectors: dict
) -> None:
    """ReleaseDecision status must be PASS|BLOCK|INSUFFICIENT EVIDENCE."""
    bad_status = {**valid_vectors["release_decision"], "status": invalid_vectors["invalid_decision_status"]}
    with pytest.raises(ValidationError):
        ReleaseDecision.model_validate(bad_status)


def test_project_rejects_path_traversal_in_fixture_ref(
    valid_vectors: dict, invalid_vectors: dict
) -> None:
    """String refs must reject path traversal patterns like ../."""
    bad_project = {
        **valid_vectors["project"],
        "fixture_versions": {invalid_vectors["path_traversal_ref"]: "1.0.0"},
    }
    with pytest.raises(ValidationError):
        Project.model_validate(bad_project)

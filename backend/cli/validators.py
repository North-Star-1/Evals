"""
Input, path, UUID, contract, and candidate manifest validators for the EVALS CLI.

Module: backend.cli.validators
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from pydantic import Field, ValidationError
import yaml

from backend.core.contracts import (
    ContractParseError,
    ContractSpecPayload,
    InvariantValidationError,
    parse_contract_spec,
    validate_invariant_expression,
)
from backend.schemas.entities import CommitSha, SafeRef, Sha256Digest, StrictModel

MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB limit per OWASP input validation policy


class CliValidationError(ValueError):
    """Raised when CLI input, file path, UUID, contract, or manifest fails validation."""


class CandidateManifestPayload(StrictModel):
    """Strict schema for local candidate manifest JSON/YAML files."""

    project_id: UUID
    commit_sha: CommitSha
    image_digest: Sha256Digest
    model_revision: Annotated[str, Field(min_length=1, max_length=128)]
    prompt_hash: Sha256Digest
    tool_schema_digest: Sha256Digest
    config_hash: Sha256Digest
    dependency_hash: Sha256Digest


def validate_safe_fs_path(raw_path: str) -> Path:
    """Reject path traversal (`..`) and home-dir (`~`) expansion in CLI file arguments."""
    if not raw_path or not raw_path.strip():
        raise CliValidationError("File path must not be empty")
    normalized_raw = raw_path.strip()
    if normalized_raw.startswith("~"):
        raise CliValidationError(f"Home-relative paths are not allowed: {raw_path}")
    candidate = Path(normalized_raw)
    if ".." in candidate.parts:
        raise CliValidationError(f"Path traversal ('..') is not allowed: {raw_path}")
    return candidate


def read_safe_text_file(raw_path: str) -> tuple[Path, str]:
    """Validate path safety, existence, and max file size before reading UTF-8 text."""
    path = validate_safe_fs_path(raw_path)
    if not path.exists() or not path.is_file():
        raise CliValidationError(f"File not found: {path}")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise CliValidationError(f"File exceeds 10MB limit ({size} bytes): {path}")
    try:
        return path, path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliValidationError(f"Failed to read file {path}: {exc}") from exc


def validate_strict_uuid(raw_value: str, *, label: str = "ID") -> UUID:
    """Validate that a CLI argument is a canonical UUID without traversal characters."""
    if not raw_value or ".." in raw_value or "/" in raw_value or "\\" in raw_value:
        raise CliValidationError(f"Invalid {label}: {raw_value!r}")
    try:
        parsed = UUID(raw_value.strip())
    except (ValueError, AttributeError) as exc:
        raise CliValidationError(f"Invalid {label} UUID: {raw_value!r}") from exc
    if str(parsed) != raw_value.strip().lower():
        raise CliValidationError(f"Invalid canonical {label} UUID: {raw_value!r}")
    return parsed


def validate_contract_ref(raw_ref: str) -> str:
    """Validate a contract reference (UUID or SafeRef)."""
    ref = raw_ref.strip()
    if not ref:
        raise CliValidationError("Contract reference must not be empty")
    try:
        return str(validate_strict_uuid(ref, label="contract"))
    except CliValidationError:
        pass
    try:
        # Validate against SafeRef rules
        class _RefCheck(StrictModel):
            ref: SafeRef

        _RefCheck(ref=ref)
    except ValidationError as exc:
        raise CliValidationError(f"Invalid contract reference: {raw_ref!r}") from exc
    return ref


def validate_contract_file(raw_path: str) -> ContractSpecPayload:
    """Parse and validate a Risk Contract YAML/JSON file including AST invariants."""
    path, raw_text = read_safe_text_file(raw_path)
    fmt = "json" if path.suffix.lower() == ".json" else "yaml"
    try:
        spec = parse_contract_spec(raw_text, fmt=fmt)
        validated = ContractSpecPayload.model_validate(spec)
        for rule in validated.invariants:
            validate_invariant_expression(rule.expression)
    except (ContractParseError, InvariantValidationError, ValidationError) as exc:
        raise CliValidationError(f"Contract validation failed: {exc}") from exc
    return validated


def validate_candidate_file(raw_path: str) -> CandidateManifestPayload:
    """Parse and validate a CandidateManifest JSON/YAML file."""
    path, raw_text = read_safe_text_file(raw_path)
    try:
        if path.suffix.lower() in {".yaml", ".yml"}:
            data: Any = yaml.safe_load(raw_text)
        else:
            data = json.loads(raw_text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise CliValidationError(f"Candidate manifest parse failed: {exc}") from exc

    if not isinstance(data, dict):
        raise CliValidationError("Candidate manifest root must be a JSON/YAML object")

    try:
        return CandidateManifestPayload.model_validate(data)
    except ValidationError as exc:
        raise CliValidationError(f"Candidate manifest validation failed: {exc}") from exc

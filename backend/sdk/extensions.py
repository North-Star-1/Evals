"""Conformance protocol for operator-installed scalar diagnostic extensions."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, TypeAdapter, ValidationError

from backend.core.idempotency import compute_request_hash
from backend.schemas.entities import Sha256Digest, StrictModel
from backend.sdk.client import IntegrationError, read_file


Operation = Literal["describe", "estimate", "collect", "reduce", "verify"]
OPERATIONS = frozenset({"describe", "estimate", "collect", "reduce", "verify"})
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
Samples = Annotated[int, Field(strict=True, ge=1, le=512)]
Memory = Annotated[int, Field(strict=True, ge=1, le=64 * 1024 * 1024)]
PROTOCOL = "evals-extension.scalar.v1"


class ExtensionDescription(StrictModel):
    protocol: Literal["evals-extension.scalar.v1"]
    id: Name
    version: Name
    profiles: frozenset[Name] = Field(min_length=1, max_length=20)
    rights: frozenset[Operation] = Field(min_length=1)
    replay_tolerance: FiniteFloat = Field(ge=0, le=0.01)


class InstalledExtension(StrictModel):
    description: ExtensionDescription
    module: str = Field(min_length=1, max_length=256)
    module_digest: Sha256Digest
    granted: frozenset[Operation]
    timeout_seconds: float = Field(gt=0, le=30, allow_inf_nan=False)


class ExtensionBudget(StrictModel):
    samples: Samples
    memory_bytes: Memory


class ExtensionInput(StrictModel):
    profile: Name
    samples: list[FiniteFloat] = Field(min_length=1, max_length=512)
    budget: ExtensionBudget


class Observation(StrictModel):
    sample_index: Annotated[int, Field(strict=True, ge=0, lt=512)]
    value: FiniteFloat


class ObservationSet(StrictModel):
    observations: list[Observation] = Field(min_length=1, max_length=512)


class ExtensionResult(StrictModel):
    metric: Name
    value: FiniteFloat
    count: Samples


class VerificationInput(StrictModel):
    batch: ObservationSet
    result: ExtensionResult


class ExtensionVerification(StrictModel):
    verified: Annotated[bool, Field(strict=True)]


INPUTS = {"estimate": ExtensionInput, "collect": ExtensionInput, "reduce": ObservationSet, "verify": VerificationInput}
OUTPUTS = {"describe": ExtensionDescription, "estimate": ExtensionBudget, "collect": ObservationSet,
           "reduce": ExtensionResult, "verify": ExtensionVerification}


def module_source(path, digest):
    if path.suffix != ".py":
        raise IntegrationError("extension_module_type_denied")
    raw = read_file(path, 256 * 1024)
    if "sha256:" + sha256(raw).hexdigest() != digest:
        raise IntegrationError("extension_module_digest_mismatch")
    return raw


class DiagnosticExtension:
    def __init__(self, entry, path):
        self.entry, self.path = entry, path

    @classmethod
    def installed(cls, registry, identifier):
        entries = TypeAdapter(list[InstalledExtension]).validate_json(read_file(registry, 256 * 1024))
        matches = [entry for entry in entries if entry.description.id == identifier]
        if len(matches) != 1:
            raise IntegrationError("extension_not_allowlisted")
        entry, = matches
        root = Path(registry).resolve().parent
        path = (root / entry.module).resolve()
        if not path.is_relative_to(root):
            raise IntegrationError("extension_module_path_denied")
        module_source(path, entry.module_digest)
        return cls(entry, path)

    def invoke(self, op, payload):
        if op not in self.entry.granted or op not in self.entry.description.rights:
            raise IntegrationError("extension_operation_denied")
        if op == "describe" and payload != {}:
            raise IntegrationError("invalid_extension_input")
        try:
            parsed = INPUTS[op].model_validate(payload) if op in INPUTS else None
        except ValidationError as exc:
            raise IntegrationError("invalid_extension_input") from exc
        if isinstance(parsed, ExtensionInput) and parsed.profile not in self.entry.description.profiles:
            raise IntegrationError("extension_profile_unavailable")
        if op == "collect":
            estimate = self.invoke("estimate", parsed.model_dump(mode="json"))
            if (max(estimate.samples, len(parsed.samples)) > parsed.budget.samples
                    or estimate.memory_bytes > parsed.budget.memory_bytes):
                raise IntegrationError("extension_budget_exhausted")
        request = parsed.model_dump(mode="json") if parsed is not None else {}
        worker = Path(__file__).with_name("extension_worker.py")
        try:
            child = subprocess.run([sys.executable, "-I", str(worker), str(self.path), self.entry.module_digest, op],
                                   input=json.dumps(request, allow_nan=False), text=True, encoding="utf-8",
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=self.entry.timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            raise IntegrationError("extension_timeout") from exc
        if child.returncode or len(child.stdout) > 256 * 1024:
            raise IntegrationError("extension_execution_failed")
        try:
            result = OUTPUTS[op].model_validate_json(child.stdout)
        except ValidationError as exc:
            raise IntegrationError("invalid_extension_output") from exc
        if op == "describe" and result != self.entry.description:
            raise IntegrationError("extension_description_mismatch")
        if op == "collect" and [row.sample_index for row in result.observations] != list(range(len(parsed.samples))):
            raise IntegrationError("extension_observation_coverage_mismatch")
        return result


def expect_denied(extension, operation, payload, expected):
    try:
        extension.invoke(operation, payload)
    except IntegrationError as exc:
        if exc.code == expected:
            return
        raise
    raise IntegrationError("extension_conformance_refusal_missing")


def check_installed_extension(registry, identifier, fixture):
    extension = DiagnosticExtension.installed(registry, identifier)
    sample = ExtensionInput.model_validate_json(read_file(fixture, 256 * 1024))
    payload = sample.model_dump(mode="json")
    description = extension.invoke("describe", {})
    if description.rights != OPERATIONS:
        raise IntegrationError("extension_conformance_requires_all_operations")
    estimate = extension.invoke("estimate", payload)
    results = []
    for _ in range(2):
        batch = extension.invoke("collect", payload)
        result = extension.invoke("reduce", batch.model_dump(mode="json"))
        verified = extension.invoke("verify", VerificationInput(batch=batch, result=result).model_dump(mode="json"))
        if result.count != len(sample.samples) or not verified.verified:
            raise IntegrationError("extension_reduction_unverified")
        results.append((batch, result))
    (first, score), (repeated, rescore) = results
    if (score.metric != rescore.metric or abs(score.value - rescore.value) > description.replay_tolerance
            or any(abs(left.value - right.value) > description.replay_tolerance
                   for left, right in zip(first.observations, repeated.observations, strict=True))):
        raise IntegrationError("extension_replay_outside_tolerance")
    altered = score.model_copy(update={"value": 1.0 if score.value == 0 else 0.0, "count": 2 if score.count == 1 else 1})
    if extension.invoke("verify", VerificationInput(batch=first, result=altered).model_dump(mode="json")).verified:
        raise IntegrationError("extension_accepted_tampered_reduction")
    expect_denied(extension, "collect", {**payload, "samples": []}, "invalid_extension_input")
    unavailable = next(name for i in range(21) if (name := f"unavailable-{i}") not in description.profiles)
    expect_denied(extension, "collect", {**payload, "profile": unavailable}, "extension_profile_unavailable")
    # A two-row fixture must exhaust an at-most-one-row admission budget.
    if len(sample.samples) < 2:
        raise IntegrationError("extension_conformance_needs_two_samples")
    expect_denied(extension, "collect", {**payload, "budget": {**payload["budget"], "samples": 1}}, "extension_budget_exhausted")
    restricted = DiagnosticExtension(extension.entry.model_copy(update={"granted": extension.entry.granted - {"collect"}}), extension.path)
    expect_denied(restricted, "collect", payload, "extension_operation_denied")
    entry = extension.entry.model_dump(mode="json", exclude={"module", "description", "granted"})
    entry.update(description={**description.model_dump(mode="json"), "profiles": sorted(description.profiles),
                              "rights": sorted(description.rights)}, granted=sorted(extension.entry.granted))
    return {"schema_version": "extension-conformance.v1", "status": "passed",
            "plan": {"extension_digest": compute_request_hash(entry), "module_digest": extension.entry.module_digest,
                     "fixture_digest": compute_request_hash(payload), "registry_entry": entry},
            "resource_estimate": estimate.model_dump(mode="json"), "result": score.model_dump(mode="json"),
            "refusals": ["invalid_input", "unavailable_profile", "budget_exhausted", "denied_operation", "tampered_reduction"]}

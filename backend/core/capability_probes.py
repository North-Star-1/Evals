"""Bounded operation probes for registered checkpoint profiles."""

from datetime import datetime, timedelta
from importlib.resources import files
from math import isfinite
from multiprocessing import get_context
from os import environ
from pathlib import Path
import platform
import sys
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, FiniteFloat, PositiveInt, TypeAdapter, model_validator

from backend.core.evidence import _sha256_digest
from backend.core.fresh_inference import CACHE_POLICY, CacheUseError, observe_fresh_forwards
from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import (
    DEFAULT_ARCHITECTURES, ApprovedCheckpoint, CheckpointDtype, Operation, configured_checkpoint_cache,
    resolve_approved_checkpoint,
)
from backend.schemas.entities import Sha256Digest, StrictModel


_PROMPT = "The capital of Italy is"
_DONOR = "The capital of France is"
_COMPONENTS = ("residual", "attn", "mlp")
_FORWARD_BUDGET = {"behavioral": 2, "capture": 3, "intervention": 12}
_RIGHTS = {
    "behavioral": {"observe"},
    "capture": {"observe", "instrument"},
    "intervention": {"observe", "instrument", "intervene"},
}
_MAX_RESULT_BYTES = 32 * 1024


class CapabilityProfile(StrictModel):
    loader: str
    adapter_version: str
    device: Literal["cpu", "cuda"]
    dtype: CheckpointDtype
    hardware_digest: Sha256Digest
    worker_digest: Sha256Digest
    runtime_fingerprint: Sha256Digest | None
    dependencies: dict[str, str]
    hook_map: dict[str, str]
    cache_policy: Literal["bypass_measurements.v1"] = CACHE_POLICY

    @property
    def digest(self) -> str:
        return compute_request_hash(self.model_dump(mode="json"))


class ProbeMeasurements(StrictModel):
    forward_passes: PositiveInt
    vocabulary_size: PositiveInt
    prompt_tokens: PositiveInt
    layers: PositiveInt
    hidden_size: PositiveInt
    forward_hooks_restored: Literal[True]
    parity_error: FiniteFloat | None = None
    sham_error: FiniteFloat | None = None


class OperationProbe(StrictModel):
    status: Literal["eligible", "unavailable"]
    reason: str | None = None
    measurements: ProbeMeasurements | None = None

    @model_validator(mode="after")
    def require_evidence_or_reason(self):
        if self.status == "eligible" and (self.measurements is None or self.reason is not None):
            raise ValueError("Eligible operations require measurements")
        if self.status == "unavailable" and (not self.reason or self.measurements is not None):
            raise ValueError("Unavailable operations require a reason")
        return self


class CapabilityProof(OperationProbe):
    schema_version: Literal["capability-proof.v1"] = "capability-proof.v1"
    id: Sha256Digest
    tenant_id: UUID
    model_version_id: UUID
    registration_event_id: UUID
    artifact_digest: Sha256Digest
    operation: Operation
    profile: CapabilityProfile
    profile_digest: Sha256Digest
    execution_id: UUID
    completed_at: AwareDatetime

    @model_validator(mode="after")
    def verify_profile_binding(self):
        if (self.profile_digest != self.profile.digest
                or (self.status == "eligible" and not self.profile.runtime_fingerprint)):
            raise ValueError("The capability proof profile does not match its binding")
        if self.id != proof_digest(self.model_dump(mode="json")):
            raise ValueError("The capability proof fields do not match their digest")
        if self.status == "eligible":
            observed = self.measurements
            if (observed.forward_passes != _FORWARD_BUDGET[self.operation]
                    or (self.operation != "capture" and not _passed_error(observed.parity_error))
                    or (self.operation == "intervention" and not _passed_error(observed.sham_error))):
                raise ValueError("The operation lacks its required forward and parity evidence")
        return self


def _passed_error(value: float | None) -> bool:
    return value is not None and 0 <= value <= 1e-5


def proof_digest(payload: dict) -> str:
    return compute_request_hash({key: value for key, value in payload.items() if key != "id"})


def unavailable(reason: str) -> OperationProbe:
    return OperationProbe(status="unavailable", reason=reason)


def operation_is_approved(entry: ApprovedCheckpoint, operation: Operation) -> bool:
    return operation in entry.operations and _RIGHTS[operation] <= entry.rights


def device_unavailable_reason(entry: ApprovedCheckpoint) -> str | None:
    from backend.core import neutrino_runtime

    if entry.device != "cuda":
        return None
    if entry.adapter == neutrino_runtime.ADAPTER:
        return None if neutrino_runtime.accelerator_available() else "cuda_bfloat16_unavailable"
    try:
        import torch

        available = torch.cuda.is_available()
    except (ImportError, OSError, RuntimeError):
        available = False
    return "unverified_cuda_profile" if available else "cuda_unavailable"


def capability_profile(entry: ApprovedCheckpoint, runtime: dict | None) -> CapabilityProfile:
    from backend.core import neutrino_runtime
    from backend.core.forensics_adapter import TransformerForensicsAdapter

    source = files("backend.core")
    worker = {
        name: _sha256_digest(source.joinpath(name).read_bytes())
        for name in ("capability_probes.py", "fresh_inference.py", "forensics_adapter.py",
                     "model_registry.py", "paired_inference.py")
    }
    worker["python"] = sys.version
    worker["threads"] = [environ.get(name) for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS")]
    if entry.adapter == neutrino_runtime.ADAPTER:
        worker["neutrino_runtime.py"] = _sha256_digest(source.joinpath("neutrino_runtime.py").read_bytes())
    architecture = DEFAULT_ARCHITECTURES[runtime["architecture"]["family"]] if runtime else None
    hooks = {"residual": architecture.block_path, "attn": architecture.attention_attr,
             "mlp": architecture.mlp_attr} if architecture else {}
    return CapabilityProfile(
        loader=entry.adapter, adapter_version=TransformerForensicsAdapter.adapter_version,
        device=entry.device, dtype=entry.dtype or "float32",
        hardware_digest=compute_request_hash([platform.node(), platform.system(), platform.machine(), platform.processor()]),
        worker_digest=compute_request_hash(worker), runtime_fingerprint=(runtime or {}).get("fingerprint"),
        dependencies=(runtime or {}).get("dependencies", {}), hook_map=hooks,
    )


def probe_registration(model, event_id: UUID, clock) -> tuple[list[CapabilityProof], str | None]:
    from backend.core.forensics_adapter import TransformerForensicsAdapter
    from backend.core.registration_dispatch import RegistrationError, resolve_registration_entry

    try:
        entry = resolve_registration_entry(model)
    except RegistrationError as exc:
        return [], exc.code
    cache = configured_checkpoint_cache()
    runtime = None
    reason = device_unavailable_reason(entry)
    composition_reason = entry.execution_unavailable_reason
    if composition_reason != "unverified_derived_checkpoint":
        reason = reason or composition_reason
    elif not entry.supports_derived_profile:
        reason = reason or "unverified_execution_profile"
    if reason is None:
        try:
            _, runtime = resolve_approved_checkpoint(
                entry, cache, TransformerForensicsAdapter.adapter_version, allow_derived=True,
            )
        except (OSError, RuntimeError, ValueError):
            reason = "checkpoint_integrity_unavailable"
    profile = capability_profile(entry, runtime)
    remaining = entry.caps.max_forward_passes
    outcomes = {}
    operations = []
    for operation in sorted(entry.operations):
        if reason:
            outcomes[operation] = unavailable(reason)
        elif not operation_is_approved(entry, operation):
            outcomes[operation] = unavailable("checkpoint_rights_unavailable")
        elif (_FORWARD_BUDGET[operation] > remaining
              or (operation == "capture" and 3 * runtime["architecture"]["hidden_size"] > entry.caps.max_activation_elements)):
            outcomes[operation] = unavailable("probe_budget_unavailable")
        else:
            operations.append(operation)
            remaining -= _FORWARD_BUDGET[operation]
    execution_id = uuid4()
    if operations:
        outcomes.update(execute_probe(entry, cache, runtime, profile, operations))
    completed_at = clock()
    proofs = []
    for operation, outcome in sorted(outcomes.items()):
        payload = {
            **outcome.model_dump(mode="json"), "schema_version": "capability-proof.v1",
            "tenant_id": str(model.tenant_id), "model_version_id": str(model.id),
            "registration_event_id": str(event_id), "artifact_digest": model.artifact_digest,
            "operation": operation, "profile": profile.model_dump(mode="json"), "profile_digest": profile.digest,
            "execution_id": str(execution_id), "completed_at": completed_at.isoformat().replace("+00:00", "Z"),
        }
        proofs.append(CapabilityProof.model_validate({**payload, "id": proof_digest(payload)}))
    paired = outcomes.get("intervention")
    return proofs, (paired.reason if paired else "checkpoint_rights_unavailable")


def _test_operation(adapter, operation, position, token, torch):
    if operation == "capture":
        for component in _COMPONENTS:
            values = adapter.capture(layers=[0], token_indices=[position], component=component)["layer.0"]
            if len(values) != 1 or len(values[0]) != adapter.describe_architecture()["hidden_width"] or not all(map(isfinite, values[0])):
                raise ValueError("Invalid probe activation shape or values")
        return None, None

    score = adapter.executor(target_token=token)
    baseline = score(seed=7, intervention=None)["score"]
    if operation == "behavioral":
        with torch.inference_mode():
            logits = adapter.model(adapter.tokens, use_cache=False).logits
        if tuple(logits.shape[:2]) != tuple(adapter.tokens.shape) or not bool(torch.isfinite(logits).all()):
            raise ValueError("Invalid probe logit shape or values")
        token_id, = adapter.tokenizer.encode(token, add_special_tokens=False)
        if not 0 <= token_id < logits.shape[-1]:
            raise ValueError("Probe token is outside the vocabulary projection")
        error = abs(float(logits[0, -1].float().softmax(-1)[token_id]) - baseline)
        return error, None

    projected = adapter.inspect_prediction(layer=0, position=position, candidate=token)
    parity = projected.get("final_parity", {})
    if not parity.get("valid"):
        raise ValueError("Projection parity failed")
    errors = []
    for component in _COMPONENTS:
        site = {"layer": 0, "component": component, "token_index": position}
        sham = score(seed=7, intervention={**site, "kind": "sham"})["score"]
        patch = score(seed=7, intervention={**site, "kind": "patch", "donor_token_index": position})["score"]
        if not isfinite(patch) or not adapter.verify_cleanup()["forward_hooks_restored"]:
            raise ValueError("Probe hook measurement or teardown failed")
        errors.append(abs(sham - baseline))
    errors.append(abs(score(seed=7, intervention=None)["score"] - baseline))
    return parity["maximum_probability_error"], max(errors)


def _observe_operations(entry, cache, runtime, profile, operations):
    from backend.core.forensics_adapter import TransformerForensicsAdapter

    adapter = TransformerForensicsAdapter(
        model_id=entry.model_id, revision=entry.revision, prompt=_PROMPT, patch_prompt=_DONOR,
        checkpoint=entry, cache=cache, runtime_fingerprint=runtime["fingerprint"], allow_derived=True, device=entry.device,
    )
    try:
        architecture = adapter.describe_architecture()
        tokens = adapter.describe_inputs()
        recipient, donor = tokens["recipient"], tokens["donor"]
        position = next(index for index, (left, right) in enumerate(zip(recipient, donor))
                        if index < len(recipient) - 1 and left["id"] != right["id"]
                        and not left["special"] and not right["special"])
        tokenizer = adapter.tokenizer
        token = next(row["text"] for row in recipient if not row["special"]
                     and tokenizer.encode(row["text"], add_special_tokens=False) == [row["id"]])
        vocabulary = adapter.model.get_input_embeddings().num_embeddings
        expected = runtime["architecture"]
        if (adapter.tokens.device.type != profile.device or architecture["dtype"] != profile.dtype
                or architecture["component_sites"] != profile.hook_map
                or architecture["layer_count"] != expected["layers"] or architecture["hidden_width"] != expected["hidden_size"]
                or architecture["attention_heads"] != expected["attention_heads"] or vocabulary != expected["vocab_size"]
                or not all(0 <= row["id"] < vocabulary for row in recipient + donor)
                or not 0 <= position < architecture["supported_context_length"]):
            raise ValueError("The loaded model does not match the pinned profile")
        outcomes = {}
        for operation in operations:
            try:
                with observe_fresh_forwards(adapter.model) as forwards:
                    parity, sham = _test_operation(adapter, operation, position, token, adapter.torch)
                if (forwards.count != _FORWARD_BUDGET[operation]
                        or any(value is not None and (not isfinite(value) or value > 1e-5) for value in (parity, sham))
                        or not adapter.verify_cleanup()["forward_hooks_restored"]):
                    raise ValueError("Capability checks failed")
                outcomes[operation] = OperationProbe(status="eligible", measurements=ProbeMeasurements(
                    forward_passes=forwards.count, vocabulary_size=vocabulary, prompt_tokens=len(recipient),
                    layers=architecture["layer_count"], hidden_size=architecture["hidden_width"],
                    parity_error=parity, sham_error=sham, forward_hooks_restored=True,
                ))
            except CacheUseError:
                outcomes[operation] = unavailable("measurement_cache_reuse")
            except (AttributeError, RuntimeError, ValueError, KeyError, TypeError, IndexError):
                outcomes[operation] = unavailable("capability_check_failed")
            finally:
                adapter.clear_hooks()
        return outcomes
    finally:
        adapter.clear_hooks()


_RESULT = TypeAdapter(dict[Operation, OperationProbe])


def _probe_child(path, entry, cache, runtime, profile, operations):
    from backend.core import neutrino_runtime

    try:
        if capability_profile(entry, runtime).digest != profile.digest:
            raise ValueError("The probe worker does not match the frozen profile")
        if entry.adapter == neutrino_runtime.ADAPTER:
            neutrino_runtime.cap_worker_memory(entry.caps.max_memory_mb)
        results = _observe_operations(entry, cache, runtime, profile, operations)
    except Exception:
        results = {operation: unavailable("probe_model_load_or_profile_failed") for operation in operations}
    path.write_bytes(_RESULT.dump_json(results))


def execute_probe(entry, cache, runtime, profile, operations) -> dict[Operation, OperationProbe]:
    from backend.core import neutrino_runtime
    from backend.core.investigation_worker import supervise_inference, utcnow

    with TemporaryDirectory(prefix="evals-capability-") as directory:
        path = Path(directory) / "probe.json"
        child = get_context("spawn").Process(target=_probe_child, args=(path, entry, cache, runtime, profile, operations))
        child.start()
        try:
            timeout = 240 if entry.adapter == neutrino_runtime.ADAPTER else 60
            reason, _ = supervise_inference(child, utcnow() + timedelta(seconds=timeout), {
                "max_memory_mb": entry.caps.max_memory_mb,
            })
            if not reason and not child.exitcode and path.is_file():
                with path.open("rb") as stream:
                    raw = stream.read(_MAX_RESULT_BYTES + 1)
                if len(raw) <= _MAX_RESULT_BYTES:
                    try:
                        results = _RESULT.validate_json(raw)
                        if set(results) == set(operations):
                            return results
                    except ValueError:
                        pass
            return {operation: unavailable(reason or "probe_worker_failed") for operation in operations}
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()

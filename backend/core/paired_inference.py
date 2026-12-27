"""Production CPU executor for the signed capital verification protocol."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import json
from multiprocessing import get_context, parent_process
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import uuid4

from backend.core.checkpoint_compatibility import AlignmentError, frozen_capital_alignment, site_basis
from backend.core.comparison_budget import ComparisonLimits, ResourceShape, exceeded_limits, total_cost
from backend.core.diagnostic_experiments import DiagnosticPlan, SweepInput, planned_sweep_cells
from backend.core.evidence import _sha256_digest
from backend.core.forensics_adapter import TransformerForensicsAdapter, classify_intervention_site
from backend.core.forensics_budget import estimate_run_budget
from backend.core.fresh_inference import CACHE_POLICY, CacheUseError, observe_fresh_forwards
from backend.core.investigation_worker import supervise_inference, utcnow
from backend.core.model_registry import ApprovedCheckpoint
from backend.core.paired_inference_results import (
    CapitalArmScores, MeasurementProvenance, PairedBranch, PairedCell, PairedInferenceError,
    PairedInferenceResult,
)
from backend.core.paired_plan import BranchRole, join_paired_cells, reduce_paired_measurements, scoring_event
from backend.core.registration_dispatch import (
    PairedVerificationClaim, RegistrationError, checkpoint_registration_digest, operator_checkpoint_registry, resolve_operator_checkpoint,
    resolve_registered_checkpoint,
)
from backend.core.source_eligibility import CapitalControl


_MAX_DONOR_BYTES = 4 * 8192
_MAX_RESULT_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class LocalCheckpoint:
    entry: ApprovedCheckpoint
    cache: Path
    snapshot: Path
    profile: dict


def configured_paired_executor() -> ProductionPairedExecutor | None:
    root = os.environ.get("EVALS_PAIRED_CONTROL_DIR")
    return ProductionPairedExecutor(Path(root)) if root else None


class ProductionPairedExecutor:
    def __init__(self, control_root: Path):
        self.control_root = control_root.resolve()

    def __call__(self, claim: PairedVerificationClaim) -> PairedInferenceResult:
        return self._execute(claim)

    def execute_with_recovery(self, claim: PairedVerificationClaim, journal) -> PairedInferenceResult:
        return self._execute(claim, journal)

    def _execute(self, claim: PairedVerificationClaim, journal=None) -> PairedInferenceResult:
        reference, candidate = _resolve_pair(claim)
        donors = {
            item_id: self._read_donor(str(claim.run.tenant_id), control.unrelated_donor_digest)
            for item_id, control in claim.matched_controls.items()
        }
        limits = _preflight(
            claim.plan, claim.matched_controls, donors, reference, candidate,
            shared_artifacts=_reference_basis(claim, candidate),
            paired_activation_limit=claim.frozen_plan.paired_activation_limit,
        )
        if journal is not None and journal.cancelled():
            raise PairedInferenceError("cancelled")
        result = _isolated_pair(claim, donors, reference, candidate, limits, journal)
        current_reference = next((entry for entry in operator_checkpoint_registry()
                                  if entry.tenant_id == reference.entry.tenant_id
                                  and entry.target_id == reference.entry.target_id), None)
        if current_reference is None:
            raise PairedInferenceError("reference_checkpoint_unavailable")
        try:
            _, _, current_profile = resolve_operator_checkpoint(
                current_reference, allow_derived=claim.frozen_plan.reference.model_version_id is not None,
            )
        except RegistrationError as exc:
            raise PairedInferenceError(exc.code) from exc
        if (checkpoint_registration_digest(current_reference) != claim.frozen_plan.reference.registration_digest
                or current_profile["fingerprint"] != reference.profile["fingerprint"]):
            raise PairedInferenceError("reference_checkpoint_changed")
        if journal is not None:
            roles = {child.id: child.role for child in claim.children}
            accepted = journal.accepted()
            branches = tuple(branch.model_copy(update={
                "cells": [row.cell for row in accepted if roles[row.child_id] == branch.role],
            }) for branch in result.branches)
            result = _summarize(claim, branches, limits)
        return result

    def _read_donor(self, tenant_id: str, digest: str) -> str:
        directory = self.control_root / tenant_id
        try:
            path = (directory / f"{digest.removeprefix('sha256:')}.txt").resolve()
            if not path.is_relative_to(directory) or not path.is_file():
                raise PairedInferenceError("matched_donor_unavailable")
            with path.open("rb") as stream:
                raw = stream.read(_MAX_DONOR_BYTES + 1)
            if not 0 < len(raw) <= _MAX_DONOR_BYTES or _sha256_digest(raw) != digest:
                raise PairedInferenceError("matched_donor_integrity_error")
            prompt = raw.decode("utf-8")
            if not 0 < len(prompt) <= 8192:
                raise PairedInferenceError("matched_donor_integrity_error")
            return prompt
        except OSError as exc:
            raise PairedInferenceError("matched_donor_unavailable") from exc
        except UnicodeDecodeError as exc:
            raise PairedInferenceError("matched_donor_integrity_error") from exc


def _resolve_pair(claim: PairedVerificationClaim) -> tuple[LocalCheckpoint, LocalCheckpoint]:
    try:
        registry = operator_checkpoint_registry()
        candidate = LocalCheckpoint(*resolve_registered_checkpoint(claim.candidate, entries=registry))
        frozen = claim.frozen_plan.reference
        if frozen.unavailable_reason:
            raise PairedInferenceError(frozen.unavailable_reason)
        entry = next((entry for entry in registry if entry.tenant_id == claim.run.tenant_id
                      and entry.target_id == frozen.target_id), None)
        if entry is None:
            raise PairedInferenceError("reference_checkpoint_unavailable")
        if checkpoint_registration_digest(entry) != frozen.registration_digest:
            raise PairedInferenceError("reference_checkpoint_changed")
        reference = LocalCheckpoint(entry, *resolve_operator_checkpoint(entry, allow_derived=frozen.model_version_id is not None))
    except RegistrationError as exc:
        raise PairedInferenceError(exc.code) from exc

    if (
        candidate.profile["fingerprint"] != claim.run.runtime_fingerprint
        or candidate.entry.artifact_digest != claim.run.candidate_artifact_digest
    ):
        raise PairedInferenceError("checkpoint_runtime_changed")
    if (reference.profile["architecture"]["layers"] != claim.reference_num_layers
            or reference.profile["fingerprint"] != frozen.runtime_fingerprint):
        raise PairedInferenceError("reference_checkpoint_mismatch")
    try:
        site_basis(reference, candidate, _reference_basis(claim, candidate))
    except AlignmentError as exc:
        raise PairedInferenceError("incompatible_checkpoint_pair") from exc
    return reference, candidate


def _reference_basis(claim: PairedVerificationClaim, candidate: LocalCheckpoint) -> set[str]:
    ancestors = claim.candidate_ancestor_artifacts | {candidate.entry.artifact_digest}
    return {claim.reference_checkpoint_digest} & ancestors


def _preflight(
    plan: DiagnosticPlan, controls: dict[str, CapitalControl], donors: dict[str, str],
    reference: LocalCheckpoint, candidate: LocalCheckpoint | None = None,
    *, shared_artifacts: set[str] | None = None, paired_activation_limit: int | None = None,
) -> dict:
    if plan.mode != "validation" or plan.dataset is None or plan.frozen_hypothesis is None:
        raise PairedInferenceError("paired_plan_unavailable")
    cell_count = len(planned_sweep_cells(plan))
    limits = plan.resource_limit.model_dump(exclude_none=True)
    score_passes = 2 if plan.metric.name == "sequence_contrast" else 1
    checkpoints = (reference, candidate) if candidate else (reference,)
    total_passes = (3 if candidate else 1) * cell_count * (8 * score_passes + 4)
    limits["max_memory_mb"] = min(
        limits.get("max_memory_mb", reference.entry.caps.max_memory_mb),
        *(checkpoint.entry.caps.max_memory_mb for checkpoint in checkpoints),
    )
    if any(total_passes > checkpoint.entry.caps.max_forward_passes for checkpoint in checkpoints):
        raise PairedInferenceError("paired_budget_unavailable")
    if candidate is not None:
        try:
            alignment_digest, lengths = frozen_capital_alignment(
                plan, controls, donors, reference, candidate, shared_artifacts or set(),
            )
            branches = [
                ResourceShape.read(checkpoint.snapshot, checkpoint.profile).estimate(
                    "intervention_dependency", lengths=branch_lengths, repeats=len(plan.seeds), sites=1,
                    heads=0, generation_tokens=0, score_passes=score_passes,
                ) for checkpoint, branch_lengths in zip(checkpoints, lengths, strict=True)
            ]
        except AlignmentError as exc:
            raise PairedInferenceError("incompatible_checkpoint_pair") from exc
        except (OSError, ValueError, RuntimeError, KeyError, AttributeError, TypeError) as exc:
            raise PairedInferenceError("paired_budget_unavailable") from exc
        estimate = total_cost([(branches[0], branches[1], 0)])
        bounds = ComparisonLimits(
            max_forward_passes=min(checkpoint.entry.caps.max_forward_passes for checkpoint in checkpoints),
            max_activation_elements=min(paired_activation_limit or plan.resource_limit.max_activation_elements,
                                        *(checkpoint.entry.caps.max_activation_elements for checkpoint in checkpoints)),
            max_memory_mb=limits["max_memory_mb"],
        )
        if exceeded_limits(estimate, bounds):
            raise PairedInferenceError("paired_budget_unavailable")
        limits.update(max_activation_elements=bounds.max_activation_elements,
                      device=reference.profile["device"], dtype=reference.profile["dtype"],
                      alignment_digest=alignment_digest, resource_estimate=estimate)
        return limits

    # The authenticated reference collection still reads the original single-checkpoint plan.
    selected = plan.model_dump(mode="json")
    matched = {**selected, "inputs": []}
    for item, row in zip(plan.inputs, selected["inputs"], strict=True):
        metric = scoring_event(plan, item)
        row.update(target_token=metric["target_token"], foil_token=metric["foil_token"])
        matched["inputs"].append({
            **row, "donor_prompt": donors[item.id], "donor_token_index": controls[item.id].unrelated_donor_token_index,
        })
    caps = {**reference.entry.caps.model_dump(), "max_memory_mb": limits["max_memory_mb"]}
    for inputs in (selected, matched):
        try:
            estimate_run_budget(
                inputs, snapshot=reference.snapshot, profile=reference.profile,
                file_digests=reference.entry.files, caps=caps,
            )
        except ValueError as exc:
            raise PairedInferenceError("paired_budget_unavailable") from exc
    return limits


def _score_cell(
    adapter: TransformerForensicsAdapter, plan: DiagnosticPlan, example: SweepInput,
    cell: dict, control: CapitalControl, unrelated_donor: str,
) -> CapitalArmScores:
    layer, component = cell["layer"], cell["component"]
    recipient_pos, donor_pos = cell["token_index"], cell["donor_token_index"]
    matched_pos = control.unrelated_donor_token_index
    metric = scoring_event(plan, example)
    blocks = adapter.describe_architecture()["layer_count"]

    def execute(prompt, patch_prompt, position, *interventions, expected_tokens=None):
        adapter.set_inputs(prompt=prompt, patch_prompt=patch_prompt)
        inputs = adapter.describe_inputs()
        recipient, donor = inputs["recipient"], inputs["donor"]
        if (
            position >= len(recipient) or recipient[position]["special"]
            or (expected_tokens is not None and len(recipient) != expected_tokens)
            or classify_intervention_site(
                layer=layer, num_layers=blocks, token_index=position, prompt_len=len(recipient), component=component,
            )["trivial_output_restoration"]
        ):
            raise PairedInferenceError("invalid_paired_alignment")
        score = adapter.executor(**metric)
        values = []
        for kind, donor_index, scale in interventions:
            if kind == "patch" and (not donor or donor_index >= len(donor) or donor[donor_index]["special"]):
                raise PairedInferenceError("invalid_paired_alignment")
            site = {"kind": kind, "layer": layer, "component": component, "token_index": position}
            if kind == "patch":
                site.update(donor_token_index=donor_index, scale=scale)
            values.append(score(seed=cell["seed"], intervention=site if kind else None)["score"])
        return values

    clean, clean_sham, reverse = execute(
        example.donor_prompt, example.prompt, donor_pos,
        (None, None, None), ("sham", None, None), ("patch", recipient_pos, 1.0),
    )
    changed, changed_sham, patched, half_strength = execute(
        example.prompt, example.donor_prompt, recipient_pos,
        (None, None, None), ("sham", None, None), ("patch", donor_pos, 1.0), ("patch", donor_pos, 0.5),
        expected_tokens=control.recipient_prompt_tokens,
    )
    matched_control, = execute(
        example.prompt, unrelated_donor, recipient_pos, ("patch", matched_pos, 1.0),
        expected_tokens=control.recipient_prompt_tokens,
    )
    return CapitalArmScores(
        clean=clean, changed=changed, clean_sham=clean_sham, changed_sham=changed_sham, patched=patched,
        matched_control=matched_control, reverse=reverse, half_strength=half_strength,
    )


def collect_capital_cells(
    checkpoint: LocalCheckpoint, plan: DiagnosticPlan, controls: dict[str, CapitalControl], donors: dict[str, str],
) -> list[PairedCell]:
    return _measure_capital_cells(_capital_adapter(checkpoint, plan), plan, controls, donors)


def _capital_adapter(checkpoint: LocalCheckpoint, plan: DiagnosticPlan, *, allow_derived: bool = False):
    entry = checkpoint.entry
    return TransformerForensicsAdapter(
        model_id=entry.model_id, revision=entry.revision, prompt=plan.inputs[0].prompt,
        checkpoint=entry, cache=checkpoint.cache, runtime_fingerprint=checkpoint.profile["fingerprint"], device=entry.device,
        **({"allow_derived": True} if allow_derived else {}),
    )


def _measure_capital_cells(adapter, plan, controls, donors, *, forwards=None, locators=None,
                           before_cell=None, after_cell=None) -> list[PairedCell]:
    examples = {example.id: example for example in plan.inputs}
    cells = []
    try:
        for cell in planned_sweep_cells(plan) if locators is None else locators:
            if before_cell is not None:
                before_cell(cell["cell_id"])
            item_id = cell["input_id"]
            before = forwards.count if forwards is not None else 0
            scores = _score_cell(adapter, plan, examples[item_id], cell, controls[item_id], donors[item_id])
            if forwards is not None and forwards.count - before != (20 if plan.metric.name == "sequence_contrast" else 12):
                raise PairedInferenceError("measurement_cache_reuse")
            measurement = PairedCell(
                cell_id=cell["cell_id"], group_id=cell["group_id"], input_id=item_id,
                repetition=cell["repetition"], seed=cell["seed"], scores=scores,
            )
            if after_cell is not None:
                if not adapter.verify_cleanup()["forward_hooks_restored"]:
                    raise PairedInferenceError("capital_hooks_not_restored")
                after_cell(measurement, forwards.count - before)
            cells.append(measurement)
    finally:
        adapter.clear_hooks()
    if not adapter.verify_cleanup()["forward_hooks_restored"]:
        raise PairedInferenceError("capital_hooks_not_restored")
    return cells


def _collect_branch(
    role: BranchRole, checkpoint: LocalCheckpoint, claim: PairedVerificationClaim, donors: dict[str, str], channel=None,
) -> PairedBranch:
    entry = checkpoint.entry
    checkpoint_binding = claim.frozen_plan.candidate if role == "candidate" else claim.frozen_plan.reference
    locators = {row["cell_id"]: row for row in planned_sweep_cells(claim.plan)}
    ownership = {cell_id: child.id for child in claim.children if child.role == role for cell_id in child.cell_ids}
    accepted = {row.cell.cell_id: row for row in claim.accepted_cells if ownership.get(row.cell.cell_id) == row.child_id}
    remaining = [locators[cell_id] for cell_id in ownership if cell_id not in accepted]
    cells = {cell_id: row.cell for cell_id, row in accepted.items()}
    forward_passes = sum(row.forward_passes for row in accepted.values())

    def send(operation, child_id, *args):
        try:
            channel.send((operation, child_id, *args))
            if channel.recv() is not True:
                raise PairedInferenceError("cancelled")
        except (EOFError, OSError) as exc:
            raise PairedInferenceError("paired_delivery_unavailable") from exc

    if remaining:
        adapter = _capital_adapter(checkpoint, claim.plan, allow_derived=checkpoint_binding.capability_proof_id is not None)
        try:
            with observe_fresh_forwards(adapter.model) as forwards:
                fresh = _measure_capital_cells(
                    adapter, claim.plan, claim.matched_controls, donors, forwards=forwards, locators=remaining,
                    before_cell=(lambda cell_id: send("begin", ownership[cell_id], cell_id)) if channel else None,
                    after_cell=(lambda cell, count: send("commit", ownership[cell.cell_id], cell, count)) if channel else None,
                )
        except CacheUseError as exc:
            raise PairedInferenceError("measurement_cache_reuse") from exc
        finally:
            if entry.device == "cuda":
                from gc import collect

                torch = adapter.torch
                adapter.clear_hooks()
                del adapter
                collect()
                torch.cuda.empty_cache()
        cells.update((cell.cell_id, cell) for cell in fresh)
        forward_passes += forwards.count
    return PairedBranch(
        role=role, worker_receipt_id=uuid4(), target_id=entry.target_id, revision=entry.revision,
        artifact_digest=entry.artifact_digest, runtime_fingerprint=checkpoint.profile["fingerprint"],
        provenance=MeasurementProvenance(
            cache_policy=CACHE_POLICY, execution_id=claim.execution.id,
            forward_passes=forward_passes, scored_arms=8 * len(cells),
            response_cache_hits=0, activation_cache_hits=0, score_cache_hits=0, kv_cache_hits=0,
            capability_proof_id=checkpoint_binding.capability_proof_id,
        ),
        cells=[cells[cell_id] for cell_id in ownership],
    )


def _summarize(
    claim: PairedVerificationClaim, branches: tuple[PairedBranch, PairedBranch, PairedBranch],
    limits: dict,
) -> PairedInferenceResult:
    plan = claim.plan
    branches = join_paired_cells(claim.frozen_plan, branches)
    return PairedInferenceResult(
        execution_id=claim.execution.id, plan_digest=claim.frozen_plan.digest, source_manifest_digest=claim.source_manifest_digest,
        dataset_digest=plan.dataset.dataset_digest, metric=plan.metric.name, units=plan.metric.units,
        device=limits.get("device", "cpu"), dtype=limits.get("dtype", "float32"),
        branches=branches, **reduce_paired_measurements(claim.frozen_plan, branches, plan),
        alignment_digest=limits["alignment_digest"], resource_estimate=limits["resource_estimate"],
    )


def _watch_verification_parent() -> Event:
    owner = parent_process()
    finished = Event()

    def watch_owner():
        while not finished.wait(0.25):
            if not owner.is_alive():
                os._exit(1)

    if owner is not None:
        Thread(target=watch_owner, name="verification-parent-watch", daemon=True).start()
    return finished


def _pair_child(path, claim, donors, reference, candidate, limits, channel=None):
    from backend.core import neutrino_runtime

    finished = _watch_verification_parent()
    try:
        if reference.entry.adapter == neutrino_runtime.ADAPTER:
            neutrino_runtime.cap_worker_memory(limits["max_memory_mb"])
        result = _summarize(claim, (
            _collect_branch("reference", reference, claim, donors, channel),
            _collect_branch("reference_repeat", reference, claim, donors, channel),
            _collect_branch("candidate", candidate, claim, donors, channel),
        ), limits)
    except PairedInferenceError as exc:
        path.write_text(json.dumps({"error": exc.code}), encoding="utf-8")
    except Exception:
        path.write_text(json.dumps({"error": "paired_measurement_failed"}), encoding="utf-8")
    else:
        path.write_text(result.model_dump_json(), encoding="utf-8")
    finally:
        finished.set()
        if channel is not None:
            channel.close()


def _isolated_pair(claim, donors, reference, candidate, limits, journal=None) -> PairedInferenceResult:
    with TemporaryDirectory(prefix="evals-paired-") as directory:
        path = Path(directory) / "paired.json"
        context = get_context("spawn")
        progress, channel = context.Pipe() if journal is not None else (None, None)
        child = context.Process(target=_pair_child, args=(path, claim, donors, reference, candidate, limits, channel))
        channel_open = progress is not None
        delivery_error = None

        def poll_progress():
            nonlocal channel_open, delivery_error
            if journal.cancelled():
                return True
            if channel_open and read_ready():
                try:
                    operation, child_id, *args = progress.recv()
                except (EOFError, OSError):
                    channel_open = False
                    return False
                try:
                    if operation == "begin":
                        accepted = journal.begin(child_id, *args)
                    elif operation == "commit":
                        accepted = journal.commit(child_id, *args)
                    else:
                        raise PairedInferenceError("verification_journal_protocol_invalid")
                    progress.send(accepted)
                except PairedInferenceError as exc:
                    delivery_error = exc.code
                    return True
                except Exception:
                    delivery_error = "paired_delivery_unavailable"
                    return True
            return False

        def read_ready(timeout=0):
            nonlocal channel_open
            try:
                return progress.poll(timeout)
            except (EOFError, OSError):
                channel_open = False
                return False

        def wait_for_activity(timeout):
            if channel_open:
                read_ready(timeout)
            else:
                child.join(timeout=timeout)

        try:
            remaining = limits["max_runtime_seconds"] - claim.prior_runtime_seconds
            if remaining <= 0:
                raise PairedInferenceError("runtime_budget_exhausted")
            try:
                child.start()
            except (OSError, RuntimeError) as exc:
                raise PairedInferenceError("paired_delivery_unavailable") from exc
            if channel is not None:
                channel.close()
            deadline = utcnow() + timedelta(seconds=remaining)
            reason, _ = supervise_inference(
                child, deadline, limits, cancelled=poll_progress if journal else None,
                wait_for_activity=wait_for_activity if journal else None,
            )
            if delivery_error:
                raise PairedInferenceError(delivery_error)
            if reason:
                raise PairedInferenceError(reason)
            if child.exitcode or not path.is_file():
                raise PairedInferenceError("paired_worker_process_failed")
            with path.open("rb") as stream:
                data = stream.read(_MAX_RESULT_BYTES + 1)
            if len(data) > _MAX_RESULT_BYTES:
                raise PairedInferenceError("paired_result_too_large")
            payload = json.loads(data)
            if "error" in payload:
                raise PairedInferenceError(payload["error"])
            return PairedInferenceResult.model_validate(payload)
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()
            if channel is not None:
                channel.close()
                progress.close()

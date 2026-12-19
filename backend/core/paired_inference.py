"""Production CPU executor for the signed capital verification protocol."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
import json
from multiprocessing import get_context
import os
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from backend.core.diagnostic_experiments import DiagnosticPlan, SweepInput, planned_sweep_cells
from backend.core.evidence import _sha256_digest
from backend.core.forensics_adapter import TransformerForensicsAdapter, classify_intervention_site
from backend.core.forensics_budget import estimate_run_budget
from backend.core.idempotency import compute_request_hash
from backend.core.investigation_worker import supervise_inference, utcnow
from backend.core.model_registry import ApprovedCheckpoint
from backend.core.paired_inference_results import (
    CapitalArmScores, PairedBranch, PairedCell, PairedGroupEffect, PairedInferenceError, PairedInferenceResult,
)
from backend.core.registration_dispatch import (
    PairedVerificationClaim, RegistrationError, operator_checkpoint_registry, resolve_operator_checkpoint,
    resolve_registered_checkpoint,
)
from backend.core.source_eligibility import CapitalControl


_MAX_DONOR_BYTES = 4 * 8192
_MAX_RESULT_BYTES = 4 * 1024 * 1024
BranchRole = Literal["reference", "reference_repeat", "candidate"]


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
        reference, candidate = _resolve_pair(claim)
        donors = {
            item_id: self._read_donor(str(claim.run.tenant_id), control.unrelated_donor_digest)
            for item_id, control in claim.matched_controls.items()
        }
        limits = _preflight(claim.plan, claim.matched_controls, donors, reference, candidate)
        return _isolated_pair(claim, donors, reference, candidate, limits)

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
        same_artifact = [
            entry for entry in registry
            if entry.tenant_id == claim.run.tenant_id and entry.family_id == claim.candidate.family_id
            and compute_request_hash(entry.files) == claim.reference_checkpoint_digest
        ]
        # Prefer a separate approved reference target for a same-bytes candidate.
        references = [entry for entry in same_artifact if entry.target_id != candidate.entry.target_id] or same_artifact
        if len(references) != 1:
            raise PairedInferenceError("reference_checkpoint_ambiguous" if references else "reference_checkpoint_unavailable")
        reference = LocalCheckpoint(references[0], *resolve_operator_checkpoint(references[0]))
    except RegistrationError as exc:
        raise PairedInferenceError(exc.code) from exc

    if (
        candidate.profile["fingerprint"] != claim.run.runtime_fingerprint
        or compute_request_hash(candidate.entry.files) != claim.run.candidate_artifact_digest
    ):
        raise PairedInferenceError("checkpoint_runtime_changed")
    if reference.profile["architecture"]["layers"] != claim.reference_num_layers:
        raise PairedInferenceError("reference_checkpoint_mismatch")
    # The signed plan contains a single internal site and fixed token indices.
    # Exact configuration and tokenizer files establish this narrow compatibility profile.
    excluded = {"generation_config.json", "model.safetensors"}
    reference_files = reference.entry.files.keys() - excluded
    candidate_files = candidate.entry.files.keys() - excluded
    if reference_files != candidate_files or any(
        reference.entry.files[name] != candidate.entry.files[name] for name in reference_files
    ):
        raise PairedInferenceError("incompatible_checkpoint_pair")
    return reference, candidate


def _metric(plan: DiagnosticPlan, example: SweepInput) -> dict:
    return {
        "target_token": example.target_token or plan.metric.target_token,
        "foil_token": example.foil_token or plan.metric.foil_token,
        "metric": plan.metric.name,
        "reduction": plan.metric.reduction,
    }


def _preflight(
    plan: DiagnosticPlan, controls: dict[str, CapitalControl], donors: dict[str, str],
    reference: LocalCheckpoint, candidate: LocalCheckpoint,
) -> dict:
    if plan.mode != "validation" or plan.dataset is None or plan.frozen_hypothesis is None:
        raise PairedInferenceError("paired_plan_unavailable")
    cell_count = len(planned_sweep_cells(plan))
    limits = plan.resource_limit.model_dump(exclude_none=True)
    score_passes = 2 if plan.metric.name == "sequence_contrast" else 1
    total_passes = 3 * cell_count * (8 * score_passes + 4)
    selected = plan.model_dump(mode="json")
    matched = selected.copy()
    matched["inputs"] = []
    for item, row in zip(plan.inputs, selected["inputs"], strict=True):
        metric = _metric(plan, item)
        row.update(target_token=metric["target_token"], foil_token=metric["foil_token"])
        matched["inputs"].append({
            **row, "donor_prompt": donors[item.id], "donor_token_index": controls[item.id].unrelated_donor_token_index,
        })
    limits["max_memory_mb"] = min(
        limits.get("max_memory_mb", reference.entry.caps.max_memory_mb),
        reference.entry.caps.max_memory_mb, candidate.entry.caps.max_memory_mb,
    )
    for checkpoint in (reference, candidate):
        caps = checkpoint.entry.caps.model_dump()
        if total_passes > caps["max_forward_passes"]:
            raise PairedInferenceError("paired_budget_unavailable")
        for inputs in (selected, matched):
            try:
                estimate_run_budget(
                    inputs, snapshot=checkpoint.snapshot, profile=checkpoint.profile,
                    file_digests=checkpoint.entry.files, caps={**caps, "max_memory_mb": limits["max_memory_mb"]},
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
    metric = _metric(plan, example)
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


def _collect_branch(
    role: BranchRole, checkpoint: LocalCheckpoint, claim: PairedVerificationClaim, donors: dict[str, str],
) -> PairedBranch:
    plan = claim.plan
    entry = checkpoint.entry
    adapter = TransformerForensicsAdapter(
        model_id=entry.model_id, revision=entry.revision, prompt=plan.inputs[0].prompt,
        checkpoint=entry, cache=checkpoint.cache, runtime_fingerprint=checkpoint.profile["fingerprint"],
    )
    examples = {example.id: example for example in plan.inputs}
    cells = []
    try:
        for cell in planned_sweep_cells(plan):
            item_id = cell["input_id"]
            scores = _score_cell(adapter, plan, examples[item_id], cell, claim.matched_controls[item_id], donors[item_id])
            cells.append(PairedCell(
                cell_id=cell["cell_id"], group_id=cell["group_id"], input_id=item_id,
                repetition=cell["repetition"], seed=cell["seed"], scores=scores,
            ))
    finally:
        adapter.clear_hooks()
    return PairedBranch(
        role=role, worker_receipt_id=uuid4(), target_id=entry.target_id, revision=entry.revision,
        artifact_digest=compute_request_hash(entry.files), runtime_fingerprint=checkpoint.profile["fingerprint"],
        forward_hooks_restored=adapter.verify_cleanup()["forward_hooks_restored"], cells=cells,
    )


def _summarize(
    claim: PairedVerificationClaim, branches: tuple[PairedBranch, PairedBranch, PairedBranch],
) -> PairedInferenceResult:
    plan = claim.plan
    tolerance = plan.absolute_tolerance
    reference, repeat, candidate = branches
    expected = [(cell["cell_id"], cell["group_id"]) for cell in planned_sweep_cells(plan)]
    if any([(cell.cell_id, cell.group_id) for cell in branch.cells] != expected for branch in branches):
        raise PairedInferenceError("incomplete_paired_measurements")
    repeated = all(
        abs(score - repeated_score) <= tolerance
        for left, right in zip(reference.cells, repeat.cells, strict=True)
        for score, repeated_score in zip(left.scores.model_dump().values(), right.scores.model_dump().values(), strict=True)
    )
    shams = all(
        abs(cell.scores.clean - cell.scores.clean_sham) <= tolerance
        and abs(cell.scores.changed - cell.scores.changed_sham) <= tolerance
        for branch in branches for cell in branch.cells
    )
    sign = 1 if plan.frozen_hypothesis.predicted_direction == "increase" else -1

    def group_effects(branch):
        by_group = defaultdict(lambda: defaultdict(list))
        for cell in branch.cells:
            by_group[cell.group_id][cell.input_id].append(sign * (cell.scores.patched - cell.scores.matched_control))
        return {group_id: fmean(fmean(values) for values in inputs.values()) for group_id, inputs in by_group.items()}

    base_effect, repeat_effect, candidate_effect = map(group_effects, (reference, repeat, candidate))
    groups = [
        PairedGroupEffect(
            group_id=group, reference=base_effect[group], reference_repeat=repeat_effect[group],
            candidate=candidate_effect[group], loss=base_effect[group] - candidate_effect[group],
        )
        for group in sorted(base_effect)
    ]
    return PairedInferenceResult(
        execution_id=claim.execution.id, source_manifest_digest=claim.source_manifest_digest,
        dataset_digest=plan.dataset.dataset_digest, metric=plan.metric.name, units=plan.metric.units,
        branches=branches, groups=groups, reference_repeat_within_tolerance=repeated, shams_within_tolerance=shams,
    )


def _pair_child(path, claim, donors, reference, candidate):
    try:
        result = _summarize(claim, (
            _collect_branch("reference", reference, claim, donors),
            _collect_branch("reference_repeat", reference, claim, donors),
            _collect_branch("candidate", candidate, claim, donors),
        ))
    except PairedInferenceError as exc:
        path.write_text(json.dumps({"error": exc.code}), encoding="utf-8")
    except Exception:
        path.write_text(json.dumps({"error": "paired_measurement_failed"}), encoding="utf-8")
    else:
        path.write_text(result.model_dump_json(), encoding="utf-8")


def _isolated_pair(claim, donors, reference, candidate, limits) -> PairedInferenceResult:
    with TemporaryDirectory(prefix="evals-paired-") as directory:
        path = Path(directory) / "paired.json"
        child = get_context("spawn").Process(target=_pair_child, args=(path, claim, donors, reference, candidate))
        child.start()
        try:
            deadline = utcnow() + timedelta(seconds=limits["max_runtime_seconds"])
            reason, _ = supervise_inference(child, deadline, limits)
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

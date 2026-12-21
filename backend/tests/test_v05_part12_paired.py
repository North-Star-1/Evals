"""A12 checks paired evidence coverage and publication from complete score arms."""

from contextlib import closing
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.core.comparison_budget import BranchCost, total_cost
from backend.core.fresh_inference import CACHE_POLICY
from backend.core.idempotency import compute_request_hash
from backend.core.model_composition import FineTuneComposition, composition_artifact_digest
from backend.core.model_registry import file_digest
from backend.core.paired_inference import _summarize
from backend.core.paired_inference_results import (
    CapitalArmScores, MeasurementProvenance, PairedBranch, PairedCell, PairedInferenceError, PairedInferenceResult,
)
from backend.core.paired_plan import ROLES, join_paired_cells
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_postgres_queue import postgres
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part02_lineage import parent
from backend.tests.test_v05_part04_capabilities import tiny_checkpoint
from backend.tests.test_v05_part06_submission import grouped_source
from backend.tests.test_v05_part11_compiler import approve_mechanistic_review, compiler_source, submit_mechanistic_review
from backend.tests.test_v05_paired_verification_worker import worker_for
from backend.tests.test_v05_production_paired_inference import enqueue_pair, execute_queued, set_operator_inputs
from backend.tests.test_v05_registration_dispatch import checkpoint


IDENTITY = {"cell_id", "group_id", "input_id", "repetition", "seed"}


def score(effect=0.0, *, gap=0.0):
    return CapitalArmScores(
        clean=gap, changed=0, clean_sham=gap, changed_sham=0, patched=effect, matched_control=0,
        reverse=-effect, half_strength=effect / 2,
    )


def result_arguments(claim, scores):
    plan = claim.frozen_plan
    branches = []
    for role in ROLES:
        target = plan.candidate if role == "candidate" else plan.reference
        cells = [
            PairedCell(**cell.model_dump(include=IDENTITY), scores=scores(role, cell))
            for group in plan.groups for cell in group.cells
        ]
        branches.append(PairedBranch(
            role=role, worker_receipt_id=uuid4(), target_id=target.target_id, revision=target.revision,
            artifact_digest=target.artifact_digest, runtime_fingerprint=target.runtime_fingerprint, cells=cells,
            provenance=MeasurementProvenance(
                cache_policy=CACHE_POLICY, execution_id=claim.execution.id, forward_passes=12 * len(cells),
                scored_arms=8 * len(cells), response_cache_hits=0, activation_cache_hits=0, score_cache_hits=0,
                kv_cache_hits=0, capability_proof_id=target.capability_proof_id,
            ),
        ))
    cost = BranchCost(
        forward_passes=branches[0].provenance.forward_passes, activation_elements=0,
        attention_elements=0, projection_elements=0, peak_tokens=1, working_bytes=0, retained_bytes=0,
    )
    limits = {"alignment_digest": compute_request_hash("a12-alignment"), "resource_estimate": total_cost([(cost, cost, 0)])}
    return tuple(branches), limits


@pytest.fixture
def scope(compiler_source, checkpoint, tmp_path, monkeypatch):
    case = compiler_source
    reference, _, _ = checkpoint
    candidate = {**reference, "target_id": "a12-candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    # Keep two groups, two inputs in the first group and distinct repetitions in every input.
    install = case.install_package

    def install_grouped(*, edit_records, **kwargs):
        def edit(records):
            edit_records(records)
            grouped_source(records)
        install(edit_records=edit, **kwargs)

    case.install_package = install_grouped
    return case, enqueue_pair(case, reference, 2, candidate)


@pytest.fixture
def claim(scope):
    case, run_id = scope
    with closing(ControlPlaneStore(case.database)) as store:
        return store.claim_verification_execution(
            case.tenant, run_id, clock=lambda: case.clock.current, memory_review=lambda _: None,
        )


def test_a12_signed_reversals_and_nulls_survive_zero_clean_gaps_and_nested_averaging(claim):
    def values(role, cell):
        if role != "candidate" or cell.group_id != "italy-france":
            return score()
        effect = -6 if cell.input_id.endswith("-alt") else (-2 if cell.repetition == 1 else 0)
        return score(effect)

    result = _summarize(claim, *result_arguments(claim, values))
    assert result.assessment.complete_group_coverage
    assert result.assessment.planned_groups == result.assessment.eligible_groups == 2
    assert [group.candidate for group in result.groups] == [-3.5, 0.0]
    assert [group.loss for group in result.groups] == [3.5, 0.0]
    assert result.assessment.mean_loss == 1.75
    assert all(check.near_zero_clean_gap == list(ROLES) for check in result.assessment.cells)
    assert all(check.clean_gaps == dict.fromkeys(ROLES, 0.0) for check in result.assessment.cells)


def test_a12_failed_sham_and_reference_control_exclude_the_whole_common_group(claim):
    def values(role, cell):
        scores = score(-2 if role == "candidate" else 0, gap=0.0001)
        if cell.group_id != "italy-france":
            return scores
        if role == "candidate":
            return scores.model_copy(update={"changed_sham": 1.0})
        if role == "reference_repeat":
            return scores.model_copy(update={"matched_control": 1.0})
        return scores

    result = _summarize(claim, *result_arguments(claim, values))
    assert not result.shams_within_tolerance and not result.reference_repeat_within_tolerance
    assert result.assessment.planned_groups == 2 and result.assessment.eligible_groups == 1
    assert not result.assessment.complete_group_coverage
    excluded, = result.assessment.exclusions
    assert excluded.group_id == "italy-france"
    assert set(excluded.reasons) == {"sham_outside_tolerance", "reference_repeat_outside_tolerance"}
    assert result.assessment.mean_candidate_effect == -2
    assert len(result.groups) == 1 and result.groups[0].group_id != excluded.group_id
    assert all(len(branch.cells) == 6 for branch in result.branches)


def test_a12_decreasing_direction_and_inclusive_tolerance_preserve_valid_negative_effects(claim):
    hypothesis = claim.plan.frozen_hypothesis.model_copy(update={"predicted_direction": "decrease"})
    plan = claim.plan.model_copy(update={"frozen_hypothesis": hypothesis, "absolute_tolerance": 0.125})

    def values(role, cell):
        scores = score(2 if role == "candidate" else -1)
        if role == "reference_repeat":
            return scores.model_copy(update={"half_strength": scores.half_strength + 0.125})
        if role == "candidate":
            return scores.model_copy(update={"clean_sham": 0.125})
        return scores

    result = _summarize(replace(claim, plan=plan), *result_arguments(claim, values))
    assert result.shams_within_tolerance and result.reference_repeat_within_tolerance
    assert result.assessment.complete_group_coverage
    assert result.assessment.predicted_direction == "decrease"
    assert result.assessment.mean_reference_effect == 1
    assert result.assessment.mean_candidate_effect == -2 and result.assessment.mean_loss == 3


def test_a12_compiler_declines_duplicate_seeds_in_a_signed_plan(compiler_source):
    case = compiler_source
    case.install_package(reviewed=True, edit_records=lambda records: records["plan.json"].update(seeds=[7, 7], repetitions=2))
    denied = body(post(case.client, case.url, case.request), 409)
    assert denied["error"] == "duplicate_repetition_seed"


def test_a12_duplicate_seed_and_missing_control_cannot_fill_coverage(claim):
    branches, _ = result_arguments(claim, lambda *_: score())
    first, second, *rest = branches[-1].cells
    duplicate = second.model_copy(update={"seed": first.seed})
    incomplete = first.model_dump()
    del incomplete["scores"]["matched_control"]
    with pytest.raises(ValidationError, match="matched_control"):
        PairedCell.model_validate(incomplete)
    corrupted = first.model_copy(update={"scores": incomplete["scores"]})
    for rows in ([corrupted, duplicate, *rest], [first, duplicate, *rest], [first, second]):
        with pytest.raises(PairedInferenceError, match="incomplete_paired_measurements"):
            join_paired_cells(claim.frozen_plan, (*branches[:2], branches[-1].model_copy(update={"cells": rows})))
    with pytest.raises(PairedInferenceError, match="incomplete_paired_measurements"):
        join_paired_cells(claim.frozen_plan, (*branches[:2], branches[-1].model_copy(update={"cells": [corrupted, second, *rest]})))


@pytest.mark.parametrize("compiler_source", [True, (True, "postgres")], indirect=True)
@pytest.mark.parametrize("variant", ["forged", "all-excluded"])
def test_a12_publication_verifies_effects_and_preserves_empty_eligible_coverage(scope, variant):
    case, run_id = scope

    def measure(claim):
        def values(role, _):
            return score().model_copy(update={"changed_sham": 1.0}) if role == "candidate" and variant == "all-excluded" else score()

        result = _summarize(claim, *result_arguments(claim, values))
        if variant == "all-excluded":
            return result
        altered = result.groups[0].model_copy(update={"candidate": 99.0, "loss": -99.0})
        return result.model_copy(update={"groups": [altered, *result.groups[1:]]})

    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, measure).execute(case.tenant, run_id)
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    if variant == "forged":
        assert run["status"] == "failed" and run["reason"] == "paired_summary_mismatch"
        assert "paired_result" not in run
    else:
        assert run["status"] == "succeeded"
        result = run["paired_result"]
        assert result["groups"] == [] and result["assessment"]["eligible_groups"] == 0
        assert PairedInferenceResult.model_validate(result).assessment.mean_loss is None
        assert len(result["assessment"]["exclusions"]) == 2
        assert all(len(branch["cells"]) == 6 for branch in result["branches"])


def test_a12_live_registered_reference_repeat_and_fine_tuned_candidate(
    compiler_source, tiny_checkpoint, tmp_path, monkeypatch,
):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    case = compiler_source
    reference, snapshot = tiny_checkpoint
    tokenizer = AutoTokenizer.from_pretrained(snapshot, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(snapshot, local_files_only=True)
    training = torch.tensor([tokenizer.encode("The capital of Italy is Rome")])
    optimizer = torch.optim.SGD(model.parameters(), lr=0.15)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(79)
        model.train()
        for _ in range(4):
            optimizer.zero_grad()
            model(training, labels=training, use_cache=False).loss.backward()
            optimizer.step()
    staging = snapshot.parent / "a12-staging"
    model.save_pretrained(staging)
    (staging / "tokenizer.json").write_bytes((snapshot / "tokenizer.json").read_bytes())
    hashes = {**reference["files"], "model.safetensors": file_digest(staging / "model.safetensors")}
    for name in hashes.keys() - {"model.safetensors", "tokenizer.json"}:
        (staging / name).write_bytes((snapshot / name).read_bytes())
    artifact = compute_request_hash(reference["files"])
    composition = FineTuneComposition(
        kind="fine_tune", base_artifact_digest=artifact, recipe_digest=compute_request_hash(["a12", 4, 0.15, 79]),
    )
    revision = "local-sha256-" + composition_artifact_digest(hashes, composition)[7:]
    staging.rename(snapshot.parent / revision)
    candidate = {**reference, "target_id": "a12-trained-derivative", "revision": revision, "files": hashes,
                 "composition": composition.model_dump(mode="json")}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    pinned = body(post(case.client, "/v1/model-versions", {
        "project_id": str(case.finding.project_id), "target_id": reference["target_id"],
    }), 202)
    version = pinned["model_version"]
    case.request["reference_version_id"] = version["id"]
    install = case.install_package

    def install_pinned(**kwargs):
        def edit(records):
            records["plan.json"]["resource_limit"]["max_runtime_seconds"] = 140
            records["source_eligibility.json"].update(checkpoint_digest=artifact, num_layers=2)
            for name in ("model_identity.json", "run.json", "rerun.json"):
                records[name]["checkpoint_digest"] = artifact
        return install(edit_records=edit, **kwargs)

    case.install_package = install_pinned
    draft, target, expected = submit_mechanistic_review(case)
    approve_mechanistic_review(case, target, expected)
    body(post(case.client, target + "/activate", expected, headers=case.reviewer_auth), 200)
    changed = body(post(case.client, "/v1/model-versions", {
        "project_id": str(case.finding.project_id), "target_id": candidate["target_id"],
        "parents": [parent(version)],
    }), 202)["model_version"]
    receipt = body(post(case.client, "/v1/verifications", {
        "contract_id": draft["id"], "contract_version": draft["version"], "contract_digest": draft["contract_digest"],
        "candidate_version_id": changed["id"],
    }), 202)
    run = execute_queued(case, UUID(receipt["run_id"]))
    assert run["status"] == "succeeded", run.get("reason")
    output = run["paired_result"]
    reference_branch, repeat, derivative = output["branches"]
    assert reference_branch["artifact_digest"] == repeat["artifact_digest"] != derivative["artifact_digest"]
    proof = draft["execution"]["reference"]["capability_proof_id"]
    assert reference_branch["provenance"]["capability_proof_id"] == repeat["provenance"]["capability_proof_id"] == proof
    reference_arm, = reference_branch["cells"]
    candidate_arm, = derivative["cells"]
    assert reference_branch["cells"] == repeat["cells"]
    assert set(candidate_arm["scores"]) == set(CapitalArmScores.model_fields)
    assert candidate_arm["scores"]["clean"] != pytest.approx(reference_arm["scores"]["clean"])
    assert output["assessment"]["complete_group_coverage"]
    group, = output["groups"]
    assert group["candidate"] == pytest.approx(candidate_arm["scores"]["patched"] - candidate_arm["scores"]["matched_control"])

"""v0.3 Part 15. Frozen controls, matched scores and reviewable intervention evidence."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.core.auth import Role
from backend.core.intervention_experiments import InterventionPlan
from backend.tests.test_investigation_interventions import (
    REVISION, ControlledAdapter, execute, internal_plan, new_investigation, open_workspace,
)
from backend.tests.test_investigations_api import save_plan


@pytest.mark.parametrize(("field", "invalid"), [
    ("metric.name", "exact_match"),
    ("metric.target_token", ""),
    ("metric.units", "logits"),
    ("expected_direction", "unknown"),
    ("absolute_tolerance", -0.01),
    ("absolute_tolerance", float("nan")),
    ("intervention.layer", -1),
    ("intervention.kind", "sham"),
    ("inputs.1.group", "training"),
    ("inputs.1.id", "repeat"),
    ("inputs.1.prompt", "The capital of France is"),
    ("inputs.1.donor_prompt", None),
    ("inputs.1.token_alignment.rule", "implicit"),
    ("inputs.1.token_alignment.donor_token_index", None),
    ("inputs.1.token_alignment.recipient_token_index", -1),
    ("seeds", [7]),
])
def test_invalid_protocol_rejected_before_execution(internal_plan, field, invalid):
    InterventionPlan.model_validate(internal_plan)
    *path, name = field.split(".")
    parent = internal_plan
    for key in path:
        parent = parent[int(key) if key.isdigit() else key]
    parent[name] = invalid
    with pytest.raises(ValidationError):
        InterventionPlan.model_validate(internal_plan)


@pytest.mark.parametrize("kind", ["patch", "ablate"])
def test_each_seed_uses_the_frozen_control_and_selection(open_workspace, internal_plan, kind):
    calls = []

    class RecordingAdapter(ControlledAdapter):
        def executor(self, *, target_token):
            def score(*, seed, intervention):
                calls.append((self.prompt, self.patch_prompt, target_token, seed, intervention))
                baseline = 0.5 if seed == 7 else 0.75
                return {"score": baseline - (0.25 if intervention and intervention["kind"] == kind else 0)}
            return score

    internal_plan["intervention"]["kind"] = kind
    internal_plan["expected_direction"] = "decrease"
    if kind == "ablate":
        with pytest.raises(ValidationError, match="Ablation"):
            InterventionPlan.model_validate(internal_plan)
        for item in internal_plan["inputs"]:
            del item["donor_prompt"], item["token_alignment"]["donor_token_index"]

    with open_workspace(RecordingAdapter) as (client, _):
        investigation = new_investigation(client)
        frozen = save_plan(client, investigation, internal_plan)
        save_plan(client, investigation, {**internal_plan, "intervention": {"kind": kind, "layer": 7}})
        run = execute(client, investigation, frozen["version"])

    expected = []
    for item in internal_plan["inputs"]:
        alignment = item["token_alignment"]
        selection = {"layer": 3, "token_index": alignment["recipient_token_index"]}
        change = {**selection, "kind": kind}
        if kind == "patch":
            change["donor_token_index"] = alignment["donor_token_index"]
        for seed in internal_plan["seeds"]:
            for arm in (None, {**selection, "kind": "sham"}, change):
                expected.append((item["prompt"], item.get("donor_prompt"), " Paris", seed, arm))
        assert run["execution"]["inputs"][item["id"]]["device"] == "cpu"
    assert calls == expected
    assert run["planned_pairs"] == run["scored_pairs"] == len(run["pairs"]) == 4
    assert {pair["group"] for pair in run["pairs"]} == {"repeatability", "held_out"}
    for pair in run["pairs"]:
        assert pair["effect"] == -0.25 and pair["sham_effect"] == 0
        assert pair["control_passed"] is True and pair["counterexample"] is False


@pytest.mark.parametrize(("direction", "delta", "outcome", "counterexample"), [
    ("increase", 0.125, "null_effect", None),
    ("decrease", -0.125, "null_effect", None),
    ("no_change", -0.125, "null_effect", False),
    ("no_change", 0.25, "measured_effect", True),
    ("increase", -0.25, "measured_effect", True),
    ("increase", 0, "null_effect", None),
    ("decrease", 0.25, "measured_effect", True),
    ("increase", 0.25, "measured_effect", False),
])
def test_tolerance_boundary_and_counterexamples(
    open_workspace, internal_plan, direction, delta, outcome, counterexample,
):
    class BoundaryAdapter(ControlledAdapter):
        def executor(self, *, target_token):
            def score(*, seed, intervention):
                offset = 0 if intervention is None else (0.125 if intervention["kind"] == "sham" else delta)
                return {"score": 0.5 + offset}
            return score

    internal_plan.update(inputs=internal_plan["inputs"][1:], repetitions=1, seeds=[7],
                         absolute_tolerance=0.125, expected_direction=direction)
    with open_workspace(BoundaryAdapter) as (client, _):
        investigation = new_investigation(client)
        plan = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, plan["version"])
    pair, = run["pairs"]
    assert pair["control_passed"] is True
    assert pair["sham_effect"] == 0.125
    assert pair["effect"] == delta
    assert pair["counterexample"] is counterexample
    assert pair["hypothesis_status"] == {None: "inconclusive", False: "supported", True: "contradicted"}[counterexample]
    assert run["outcome"] == outcome


@pytest.mark.parametrize("failure", ["sham", "alignment", "invalid_probability"])
def test_bad_held_out_pair_cannot_bias_mean(open_workspace, internal_plan, failure):
    class MixedAdapter(ControlledAdapter):
        def executor(self, *, target_token):
            def score(*, seed, intervention):
                held_out = self.prompt == internal_plan["inputs"][1]["prompt"]
                if intervention is None:
                    return {"score": 0.25}
                if intervention["kind"] == "sham":
                    return {"score": 0.5 if held_out and failure == "sham" else 0.25}
                if held_out and failure == "alignment":
                    raise ValueError("Donor alignment unavailable")
                if held_out and failure == "invalid_probability":
                    return {"score": 1.01}
                return {"score": 0 if held_out else 0.75}
            return score

    internal_plan.update(repetitions=1, seeds=[7])
    with open_workspace(MixedAdapter) as (client, _):
        investigation = new_investigation(client)
        plan = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, plan["version"])
    assert run["outcome"] == "inconclusive"
    assert run["planned_pairs"] == 2 and run["scored_pairs"] == 1
    assert run["mean_effect"] == 0.5
    assert run["groups"]["repeatability"] == {"planned_pairs": 1, "scored_pairs": 1, "mean_effect": 0.5}
    assert run["groups"]["held_out"] == {"planned_pairs": 1, "scored_pairs": 0, "mean_effect": None}
    pair, = [p for p in run["pairs"] if p["group"] == "held_out"]
    assert pair["counterexample"] is None
    arms = {a["condition"]: a for a in run["observations"] if a["input_id"] == "held-out"}
    assert arms["baseline"]["score"] == 0.25
    if failure == "sham":
        assert pair["control_passed"] is False
        assert pair["effect"] == -0.25 and pair["sham_effect"] == 0.25
    else:
        assert arms["sham"]["score"] == 0.25
        assert pair["effect"] is None and arms["intervention"]["score"] is None
        assert arms["intervention"]["missing_reason"]
        if failure == "alignment":
            assert "align" in arms["intervention"]["missing_reason"].lower()


@pytest.mark.parametrize("failed_sham", [False, True])
def test_reviewer_reconstructs_scoped_claim_from_matched_artifacts(open_workspace, internal_plan, failed_sham):
    class ReviewAdapter(ControlledAdapter):
        sham_offset = 0.1 if failed_sham else 0

    with open_workspace(ReviewAdapter) as (client, _):
        investigation = new_investigation(client)
        plan = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, plan["version"])
        digests = {ref["id"]: ref["digest"] for ref in run["artifacts"]}
        assert run["evidence_assessment"]["level"] == ("L0" if failed_sham else "L3")
        citations = [{
            **{key: arm[key] for key in ("input_id", "repetition", "seed", "condition")},
            "artifact_digest": digests[arm["artifact_id"]],
        } for arm in run["observations"] if arm["input_id"] == "repeat" and arm["seed"] == 7]
        finding = {
            "id": str(uuid4()), "tenant_id": client.get("/session").json()["tenant_id"],
            "revision": 1, "investigation_id": investigation, "target_version": REVISION,
            "claim_kind": "mechanism_hypothesis",
            "access_mode": "white_box", "scope": "capital-prompts-v1",
            "hypothesis": "The selected patch raises the Paris probability on the repeat input.",
            "interpretation": "supported", "severity": "low", "validation_status": "draft",
            "confidence_rationale": "The matched sham leaves the score unchanged.",
            "limitations": ["Only the pinned checkpoint and cited input were tested in this claim."],
            "created_at": datetime.now(timezone.utc).isoformat(), "evidence_refs": [],
        }

        def submit(rows, **changes):
            return client.post("/findings", headers={"Idempotency-Key": str(uuid4())}, json={
                **finding, **changes, "claims": [{
                    "id": "patch", "statement": "The layer 3 patch increased the score.",
                    "run_id": run["run_id"], "plan_version": plan["version"], "observations": rows,
                }],
            })

        controls = [row for row in citations if row["condition"] != "intervention"]
        changed, = [row for row in citations if row["condition"] == "intervention"]
        baseline, = [row for row in controls if row["condition"] == "baseline"]
        for denied in (submit([baseline, changed]), submit(controls), submit([*controls, {**changed, "seed": 17, "repetition": 2}]),
                       submit(citations, target_version="b" * 40)):
            assert denied.status_code == 422, denied.text
            assert denied.json()["error"] == "invalid_finding_evidence"
        accepted = submit(citations)
        if failed_sham:
            assert accepted.status_code == 422
            assert "passing sham" in accepted.text
            observation = submit(citations, claim_kind="observation", interpretation="inconclusive")
            assert observation.status_code == 201
            return
        assert accepted.status_code == 201, accepted.text
        url = accepted.json()["evidence_url"]

    with open_workspace(role=Role.REVIEWER) as (client, _):
        claim, = client.get(url).json()["claims"]
        assert claim["evidence_assessment"]["level"] == "L3"
        assert claim["evidence_assessment"]["coverage"] == {"selected": 3, "retained": 3, "tested_pairs": 1}
        scope = claim["intervention"]
        assert (scope["revision"], scope["input_id"], scope["seed"]) == (REVISION, "repeat", 7)
        assert scope["layer"] == 3 and scope["token_alignment"] == internal_plan["inputs"][0]["token_alignment"]
        assert scope["effect"] == 0.375 and scope["sham_effect"] == 0
        scores = {item["condition"]: item["output"]["score"] for item in claim["measurements"]}
        reopened = client.get(claim["run_url"]).json()
        pair, = [p for p in reopened["pairs"] if p["input_id"] == "repeat" and p["seed"] == 7]
        assert pair["effect"] == scores["intervention"] - scores["baseline"] == 0.375
        assert pair["sham_effect"] == scores["sham"] - scores["baseline"] == 0
        assert pair["control_passed"] is True

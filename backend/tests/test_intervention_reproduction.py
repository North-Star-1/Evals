"""Part 16. Reproduction and interpretation across saved investigation runs."""

from datetime import datetime, timezone

import pytest

from backend.core.evidence import ArtifactStore
from backend.tests.test_investigation_interventions import (
    ControlledAdapter, arm_scores, execute, internal_plan, new_investigation, open_workspace,
)
from backend.tests.test_investigations_api import save_plan


def reproduce(open_workspace, plan, adapter=ControlledAdapter, *, original=ControlledAdapter, artifacts=None):
    with open_workspace(original, artifacts=artifacts) as (client, author):
        investigation = new_investigation(client)
        version = save_plan(client, investigation, plan)["version"]
        source = execute(client, investigation, version)

    with open_workspace(adapter, artifacts=artifacts) as (client, engineer):
        assert engineer != author
        saved = client.get(source["status_url"]).json()
        assert saved["plan_version"] == version
        assert saved["plan"] == source["plan"]
        rerun = execute(client, investigation, version, key="part16", source_run_id=source["run_id"])

    with open_workspace(artifacts=artifacts) as (client, _):
        report = client.get(rerun["status_url"]).json()
        comparison = report["reproduction"]
        assert comparison == rerun["reproduction"]
        assert comparison["source_run_id"] == source["run_id"]
        assert comparison["independent_actor"] is True
        assert comparison["absolute_tolerance"] == plan["absolute_tolerance"]
        return source, report


@pytest.mark.parametrize("change, accepted", [(1 / 128, True), (-1 / 64, False), (None, False)])
def test_one_held_out_arm_controls_reproduction(open_workspace, internal_plan, change, accepted):
    # Binary fractions put the first case exactly on the inclusive boundary.
    internal_plan["absolute_tolerance"] = 1 / 128

    class ChangedArm(ControlledAdapter):
        def executor(self, *, target_token):
            score = super().executor(target_token=target_token)

            def measure(*, seed, intervention):
                result = score(seed=seed, intervention=intervention)
                if (self.prompt == internal_plan["inputs"][1]["prompt"] and seed == 17
                        and intervention and intervention["kind"] == "patch"):
                    if change is None:
                        raise ValueError("Donor alignment unavailable")
                    result["score"] += change
                return result

            return measure

    source, report = reproduce(open_workspace, internal_plan, ChangedArm)
    comparison = report["reproduction"]
    assert comparison["within_tolerance"] is accepted
    assert comparison["planned_measurements"] == 12
    assert comparison["source_pairs"] == source["pairs"]
    assert comparison["independent_reproduction"] is False
    assert "tokenizer_version" in comparison["unknown_versions"]
    for row in comparison["measurements"]:
        assert abs(row["source_score"] - row["rerun_score"]) == row["absolute_difference"]
    expected = dict.fromkeys(arm_scores(source), 0)
    key = ("held-out", 2, 17, "intervention")
    if change is None:
        del expected[key]
        missing, = comparison["missing_measurements"]
        assert missing["source_score"] == 0.25
        assert missing["rerun_score"] is None
        assert "alignment" in missing["rerun_reason"]
        assert report["outcome"] == "inconclusive"
        assert "comparable score" in " ".join(comparison["limitations"])
    else:
        expected[key] = abs(change)
        if not accepted:
            assert "tolerance" in " ".join(comparison["limitations"])
    assert len(comparison["measurements"]) == len(expected)
    assert {
        (m["input_id"], m["repetition"], m["seed"], m["condition"]): m["absolute_difference"]
        for m in comparison["measurements"]
    } == expected
    assert comparison["max_absolute_difference"] == max(expected.values())
    assert report["groups"]["repeatability"] == {"planned_pairs": 2, "scored_pairs": 2, "mean_effect": 0.375}
    assert report["groups"]["held_out"] == {
        "planned_pairs": 2, "scored_pairs": 1 if change is None else 2, "mean_effect": (change or 0) / 2,
    }
    assert "uncertainty" in " ".join(report["limitations"])
    pair = next(p for p in report["pairs"] if p["input_id"] == "held-out" and p["seed"] == 17)
    assert pair["control_passed"] is True
    assert pair["sham_effect"] == 0
    assert pair["effect"] == change
    assert pair["counterexample"] is (True if change == -1 / 64 else None)
    assert pair["hypothesis_status"] == {None: "invalid", 1 / 128: "inconclusive", -1 / 64: "contradicted"}[change]


def test_identical_failed_controls_keep_criterion_open(open_workspace, internal_plan):
    class FailedControl(ControlledAdapter):
        sham_offset = 0.125

    _, report = reproduce(open_workspace, internal_plan, FailedControl, original=FailedControl)
    comparison = report["reproduction"]
    assert comparison["max_absolute_difference"] == 0
    assert comparison["within_tolerance"] is False
    assert "sham" in " ".join(comparison["limitations"]).lower()
    assert report["outcome"] == "inconclusive"
    assert report["scored_pairs"] == 0
    assert all(p["control_passed"] is False and p["counterexample"] is None for p in report["pairs"])


def test_same_engineer_can_repeat_a_null_result(open_workspace, internal_plan):
    internal_plan["inputs"] = internal_plan["inputs"][1:]
    with open_workspace() as (client, _):
        investigation = new_investigation(client)
        version = save_plan(client, investigation, internal_plan)["version"]
        source = execute(client, investigation, version)
        report = execute(client, investigation, version, key="repeat", source_run_id=source["run_id"])
    assert report["outcome"] == "null_effect"
    assert report["mean_effect"] == 0
    assert report["reproduction"]["within_tolerance"] is True
    assert report["reproduction"]["independent_actor"] is False
    assert report["reproduction"]["independent_reproduction"] is False


@pytest.mark.parametrize("revision, status", [(None, "unknown"), ("b" * 40, "drift")])
def test_unverified_checkpoint_cannot_reproduce(open_workspace, internal_plan, revision, status):
    class Unverified(ControlledAdapter):
        pass

    Unverified.revision = revision
    _, report = reproduce(open_workspace, internal_plan, Unverified)
    assert {arm["revision_status"] for arm in report["observations"]} == {status}
    assert report["outcome"] == "inconclusive"
    assert report["reproduction"]["within_tolerance"] is False
    assert report["reproduction"]["max_absolute_difference"] is None
    assert report["reproduction"]["measurements"] == []
    assert status in " ".join(report["reproduction"]["limitations"])


def test_changed_runtime_limits_even_identical_scores(open_workspace, internal_plan):
    class DifferentPrecision(ControlledAdapter):
        dtype = "float16"

    _, report = reproduce(open_workspace, internal_plan, DifferentPrecision)
    comparison = report["reproduction"]
    assert comparison["max_absolute_difference"] == 0
    assert comparison["within_tolerance"] is False
    assert "execution metadata" in " ".join(comparison["limitations"])


def test_unavailable_source_evidence_keeps_criterion_open(open_workspace, internal_plan):
    artifacts = ArtifactStore()
    with open_workspace(artifacts=artifacts) as (client, _):
        investigation = new_investigation(client)
        version = save_plan(client, investigation, internal_plan)["version"]
        source = execute(client, investigation, version)
    assert artifacts.purge_expired(now=datetime.max.replace(tzinfo=timezone.utc)) > 0
    with open_workspace(artifacts=artifacts) as (client, _):
        rerun = execute(client, investigation, version, key="lost", source_run_id=source["run_id"])
    assert rerun["status"] == "succeeded"
    with open_workspace(artifacts=artifacts) as (client, _):
        comparison = client.get(rerun["status_url"]).json()["reproduction"]
    assert comparison["within_tolerance"] is False
    assert "evidence" in " ".join(comparison["limitations"]).lower()


def test_reopening_after_retention_rechecks_both_runs(open_workspace, internal_plan):
    class Versioned(ControlledAdapter):
        adapter_version = "v1"
        tokenizer_version = "v2"
        model_config_version = "v3"

    artifacts = ArtifactStore()
    _, report = reproduce(open_workspace, internal_plan, Versioned, original=Versioned, artifacts=artifacts)
    assert report["reproduction"]["independent_reproduction"] is True
    assert artifacts.purge_expired(now=datetime.max.replace(tzinfo=timezone.utc)) > 0
    with open_workspace(artifacts=artifacts) as (client, _):
        reopened = client.get(report["status_url"]).json()["reproduction"]
    assert reopened["independent_reproduction"] is False
    assert reopened["measurements"] == report["reproduction"]["measurements"]
    assert "Source score evidence is missing." in reopened["limitations"]
    assert "Rerun score evidence is missing." in reopened["limitations"]

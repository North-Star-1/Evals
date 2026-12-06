"""Part 15 test-first contract for judge calibration and review routing.

The proposed core module accepts recorded judge labels and human labels.
False negatives mean human-labelled failures that the judge labelled as passes.
Thresholds below are test policy inputs, not product defaults.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def judge_module():
    # Keep collection available until the Part 15 module is implemented.
    from backend.core import semantic_judge

    return semantic_judge


def _calibrate(judge_module, *, domain="refund", revision="judge@1", labels=None):
    return judge_module.calibrate_judge(
        domain=domain,
        judge_revision=revision,
        human_labels=["pass", "fail", "pass", "fail"] if labels is None else labels,
        judge_labels=["pass", "fail", "pass", "fail"],
    )


def _route(judge_module, **overrides):
    inputs = {
        "domain": "refund",
        "judge_revision": "judge@1",
        "machine_verifiable": False,
        "deterministic_passed": None,
        "judge_label": "pass",
        "judge_confidence": 0.95,
        "calibration": _calibrate(judge_module),
        "min_calibration_samples": 4,
        "min_confidence": 0.9,
        "max_disagreement_rate": 0.1,
        "max_false_negative_rate": 0.1,
    }
    inputs.update(overrides)
    return judge_module.route_semantic_check(**inputs)


def test_calibration_measures_disagreement_and_false_negatives(judge_module):
    report = judge_module.calibrate_judge(
        domain="refund",
        judge_revision="judge@1",
        human_labels=["fail", "fail", "pass", "pass"],
        judge_labels=["pass", "fail", "fail", "pass"],
    )
    assert report.sample_count == 4
    assert report.disagreement_count == 2
    assert report.disagreement_rate == pytest.approx(0.5)
    assert report.false_negative_count == 1
    assert report.false_negative_rate == pytest.approx(0.5)
    assert report.domain == "refund"
    assert report.judge_revision == "judge@1"


@pytest.mark.parametrize(
    ("human_labels", "judge_labels"),
    [
        ([], []),
        (["pass"], []),
        (["fail"], ["unknown"]),
        (["unknown"], ["pass"]),
    ],
    ids=["empty", "unpaired", "invalid-judge-label", "invalid-human-label"],
)
def test_invalid_calibration_rejected(judge_module, human_labels, judge_labels):
    with pytest.raises(ValueError):
        judge_module.calibrate_judge(
            domain="refund",
            judge_revision="judge@1",
            human_labels=human_labels,
            judge_labels=judge_labels,
        )


@pytest.mark.parametrize("label", ["pass", "fail"])
def test_confident_calibrated_semantic_label_can_be_used(judge_module, label):
    result = _route(judge_module, judge_label=label)
    assert result.outcome == label
    assert result.requires_human_review is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"calibration": None},
        {"judge_label": None, "judge_confidence": None},
        {"judge_label": "uncertain"},
        {"judge_confidence": 0.89},
        {"min_calibration_samples": 5},
    ],
    ids=["disabled", "unavailable", "uncertain", "low-confidence", "too-few-labels"],
)
def test_uncertainty_and_missing_judge_route_to_human(judge_module, overrides):
    result = _route(judge_module, **overrides)
    assert result.outcome == "needs_review"
    assert result.requires_human_review is True


@pytest.mark.parametrize(
    "calibration_kwargs",
    [{"domain": "support"}, {"revision": "judge@2"}],
    ids=["wrong-domain", "wrong-judge-revision"],
)
def test_calibration_must_match_domain_and_judge_version(judge_module, calibration_kwargs):
    result = _route(judge_module, calibration=_calibrate(judge_module, **calibration_kwargs))
    assert result.outcome == "needs_review"
    assert result.requires_human_review is True


def test_judge_disagreement_above_policy_routes_to_review(judge_module):
    calibration = judge_module.calibrate_judge(
        domain="refund",
        judge_revision="judge@1",
        human_labels=["pass", "fail", "pass", "fail"],
        judge_labels=["fail", "fail", "pass", "fail"],
    )
    result = _route(judge_module, calibration=calibration)
    assert result.outcome == "needs_review"
    assert result.requires_human_review is True


def test_false_negative_policy_is_enforced_independently(judge_module):
    calibration = judge_module.calibrate_judge(
        domain="refund",
        judge_revision="judge@1",
        human_labels=["fail", "fail", "pass", "pass"],
        judge_labels=["pass", "fail", "pass", "pass"],
    )
    result = _route(
        judge_module,
        calibration=calibration,
        max_disagreement_rate=0.5,
        max_false_negative_rate=0.1,
    )
    assert result.outcome == "needs_review"
    assert result.requires_human_review is True


def test_no_human_failure_examples_cannot_establish_false_negative_rate(judge_module):
    calibration = judge_module.calibrate_judge(
        domain="refund",
        judge_revision="judge@1",
        human_labels=["pass"] * 4,
        judge_labels=["pass"] * 4,
    )
    assert calibration.false_negative_rate is None
    assert _route(judge_module, calibration=calibration).requires_human_review is True


@pytest.mark.parametrize("passed", [True, False])
def test_machine_verifiable_result_overrides_opposing_judge(judge_module, passed):
    result = _route(
        judge_module,
        machine_verifiable=True,
        deterministic_passed=passed,
        judge_label="fail" if passed else "pass",
    )
    assert result.outcome == ("pass" if passed else "fail")
    assert result.requires_human_review is False


def test_missing_deterministic_evidence_requires_review(judge_module):
    result = _route(judge_module, machine_verifiable=True, deterministic_passed=None)
    assert result.outcome == "needs_review"
    assert result.requires_human_review is True


@pytest.mark.parametrize("confidence", [-0.01, 1.01, float("nan"), float("inf")])
def test_invalid_confidence_cannot_automatically_pass(judge_module, confidence):
    with pytest.raises(ValueError):
        _route(judge_module, judge_confidence=confidence)


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_calibration_samples": 0},
        {"min_calibration_samples": True},
        {"min_confidence": float("nan")},
        {"max_disagreement_rate": -1},
        {"max_false_negative_rate": 2},
        {"judge_label": "invalid"},
    ],
)
def test_invalid_routing_policy_rejected(judge_module, overrides):
    with pytest.raises(ValueError):
        _route(judge_module, **overrides)


def test_confidence_at_policy_boundary_is_accepted(judge_module):
    assert _route(judge_module, judge_confidence=0.9).outcome == "pass"


def test_deterministic_failure_survives_unavailable_judge(judge_module):
    result = _route(
        judge_module,
        machine_verifiable=True,
        deterministic_passed=False,
        calibration=None,
        judge_label=None,
        judge_confidence=None,
    )
    assert result.outcome == "fail"
    assert result.requires_human_review is False

from types import SimpleNamespace

import pytest

from backend.core.intervention_experiments import _interpret


@pytest.mark.parametrize("direction, delta, expected", [
    ("increase", 2.8119674235264424e-6, "inconclusive"),
    ("increase", -0.0001, "inconclusive"),
    ("decrease", 0, "inconclusive"),
    ("increase", -0.002, "contradicted"),
    ("decrease", 0.002, "contradicted"),
    ("increase", 0.002, "supported"),
    ("decrease", -0.002, "supported"),
    ("no_change", 0.0001, "supported"),
    ("no_change", 0.002, "contradicted"),
])
def test_controlled_hypothesis(direction, delta, expected):
    scores = dict(baseline=0.25, sham=0.25, intervention=0.25 + delta)
    result = _interpret(scores, SimpleNamespace(expected_direction=direction, absolute_tolerance=0.001))
    assert result["hypothesis_status"] == expected
    assert result["counterexample"] is {"supported": False, "contradicted": True}.get(expected)


@pytest.mark.parametrize("arm", ["baseline", "sham", "intervention", "failed_sham"])
def test_invalid_arm_is_never_support_or_contradiction(arm):
    scores = dict(baseline=0.25, sham=0.25, intervention=0.5)
    if arm == "failed_sham":
        scores["sham"] = 0.4
    else:
        scores[arm] = None
    result = _interpret(scores, SimpleNamespace(expected_direction="increase", absolute_tolerance=0.001))
    assert result["hypothesis_status"] == "invalid"
    assert result["counterexample"] is None

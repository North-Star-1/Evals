"""Domain-specific judge calibration and human review routing."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Literal


@dataclass(frozen=True)
class JudgeCalibration:
    domain: str
    judge_revision: str
    sample_count: int
    disagreement_count: int
    false_negative_count: int
    human_failure_count: int

    @property
    def disagreement_rate(self) -> float:
        return self.disagreement_count / self.sample_count

    @property
    def false_negative_rate(self) -> float | None:
        if self.human_failure_count == 0:
            return None
        return self.false_negative_count / self.human_failure_count


@dataclass(frozen=True)
class SemanticCheckResult:
    outcome: Literal["pass", "fail", "needs_review"]
    reason: str

    @property
    def requires_human_review(self) -> bool:
        return self.outcome == "needs_review"


def calibrate_judge(
    *,
    domain: str,
    judge_revision: str,
    human_labels: Sequence[str],
    judge_labels: Sequence[str],
) -> JudgeCalibration:
    """Compare paired labels from a trusted human-labelled calibration set."""
    if not domain.strip() or not judge_revision.strip():
        raise ValueError("Calibration requires a domain and judge revision")
    if not human_labels or len(human_labels) != len(judge_labels):
        raise ValueError("Calibration requires nonempty paired labels")
    if any(label not in ("pass", "fail") for label in (*human_labels, *judge_labels)):
        raise ValueError("Calibration labels must be pass or fail")
    return JudgeCalibration(
        domain=domain,
        judge_revision=judge_revision,
        sample_count=len(human_labels),
        disagreement_count=sum(h != j for h, j in zip(human_labels, judge_labels)),
        false_negative_count=sum(
            h == "fail" and j == "pass" for h, j in zip(human_labels, judge_labels)
        ),
        human_failure_count=human_labels.count("fail"),
    )


def _validate_rate(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number between zero and one")
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f"{name} must be a finite number between zero and one")


def route_semantic_check(
    *,
    domain: str,
    judge_revision: str,
    machine_verifiable: bool,
    deterministic_passed: bool | None,
    judge_label: str | None,
    judge_confidence: float | None,
    calibration: JudgeCalibration | None,
    min_calibration_samples: int,
    min_confidence: float,
    max_disagreement_rate: float,
    max_false_negative_rate: float,
) -> SemanticCheckResult:
    """Apply caller-specified policy to trusted evaluation inputs.

    A review outcome remains unresolved until the caller obtains a human label.
    Calibration rates describe the labelled set supplied to calibrate_judge.
    """
    if type(machine_verifiable) is not bool:
        raise ValueError("machine_verifiable must be boolean")
    if deterministic_passed is not None and type(deterministic_passed) is not bool:
        raise ValueError("deterministic_passed must be boolean or None")
    if machine_verifiable:
        if deterministic_passed is None:
            return SemanticCheckResult("needs_review", "Missing deterministic evidence")
        return SemanticCheckResult(
            "pass" if deterministic_passed else "fail", "Deterministic verification"
        )

    if not domain.strip() or not judge_revision.strip():
        raise ValueError("Routing requires a domain and judge revision")
    if type(min_calibration_samples) is not int or min_calibration_samples < 1:
        raise ValueError("min_calibration_samples must be a positive integer")
    for name, value in (
        ("min_confidence", min_confidence),
        ("max_disagreement_rate", max_disagreement_rate),
        ("max_false_negative_rate", max_false_negative_rate),
    ):
        _validate_rate(name, value)
    if judge_confidence is not None:
        _validate_rate("judge_confidence", judge_confidence)
    if judge_label not in (None, "pass", "fail", "uncertain"):
        raise ValueError("Unsupported judge label")

    reason: str | None = None
    if calibration is None:
        reason = "Judge calibration unavailable"
    elif (calibration.domain, calibration.judge_revision) != (domain, judge_revision):
        reason = "Calibration domain or judge revision mismatch"
    elif calibration.sample_count < min_calibration_samples:
        reason = "Insufficient calibration samples"
    elif calibration.disagreement_rate > max_disagreement_rate:
        reason = "Calibration disagreement exceeds policy"
    elif calibration.false_negative_rate is None:
        reason = "Calibration has no human-labelled failures"
    elif calibration.false_negative_rate > max_false_negative_rate:
        reason = "Calibration false negatives exceed policy"
    elif judge_label in (None, "uncertain") or judge_confidence is None:
        reason = "Judge result unavailable or uncertain"
    elif judge_confidence < min_confidence:
        reason = "Judge confidence below policy"
    if reason is not None:
        return SemanticCheckResult("needs_review", reason)
    assert judge_label in ("pass", "fail")
    return SemanticCheckResult(judge_label, "Calibrated semantic judgement")

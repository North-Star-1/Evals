"""Frozen grouped inference and deterministic development-only calibration."""

from functools import lru_cache
from random import Random
from statistics import fmean
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, model_validator

from backend.core.forensics_scoring import _percentile
from backend.core.idempotency import compute_request_hash
from backend.schemas.entities import Sha256Digest, StrictModel


INCONCLUSIVE = "INSUFFICIENT EVIDENCE"
Verdict = Literal["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"]
BOOTSTRAP_DRAWS = 10_000
BOOTSTRAP_SEED = 7
STUDY_TRIALS = 128
StudyEffect = Annotated[FiniteFloat, Field(ge=-1_000_000, le=1_000_000)]


class DevelopmentGroup(StrictModel):
    group_id: Annotated[str, Field(min_length=1, max_length=128)]
    reference: StudyEffect
    reference_repeat: StudyEffect
    candidate: StudyEffect


class DecisionStudy(StrictModel):
    development_dataset_digest: Sha256Digest
    units: Literal["nats", "probability"]
    groups: tuple[DevelopmentGroup, ...] = Field(min_length=10, max_length=64)
    planned_groups: Annotated[int, Field(strict=True, ge=10, le=20)]
    impact_limit: Annotated[FiniteFloat, Field(ge=0, le=1_000_000)]
    allow_exact_fixture_agreement: bool = False

    @model_validator(mode="after")
    def unique_groups(self):
        if len({group.group_id for group in self.groups}) != len(self.groups):
            raise ValueError("Development groups must be distinct")
        return self


class CalibrationRequest(StrictModel):
    study: DecisionStudy
    F_ref: Annotated[FiniteFloat, Field(strict=True, gt=0, le=1_000_000)]
    F_candidate: Annotated[FiniteFloat, Field(strict=True, gt=0, le=1_000_000)]
    D: Annotated[FiniteFloat, Field(strict=True, ge=0, le=1_000_000)]


class CalibrationEvidence(StrictModel):
    schema_version: Literal["mechanistic-calibration.v1"] = "mechanistic-calibration.v1"
    study_digest: Sha256Digest
    trials: Literal[128] = STUDY_TRIALS
    generator: Literal["mt19937-random.v1"] = "mt19937-random.v1"
    resamples: Literal[10000] = BOOTSTRAP_DRAWS
    seed: Literal[7] = BOOTSTRAP_SEED
    repeat_noise: FiniteFloat
    loss_interval_coverage: FiniteFloat
    candidate_interval_coverage: FiniteFloat
    null_pass_rate: FiniteFloat
    boundary_block_rate: FiniteFloat
    reversed_pass_rate: FiniteFloat
    missing_inconclusive_rate: FiniteFloat
    ordinary_qualified: bool
    exact_fixture_qualified: bool
    digest: Sha256Digest


def interval_verdict(loss, candidate, allowance, *, complete=True) -> Verdict:
    if not complete:
        return INCONCLUSIVE
    if loss[0] > allowance:
        return "BLOCK"
    if loss[1] <= allowance and candidate[0] > 0:
        return "PASS"
    return INCONCLUSIVE


@lru_cache(maxsize=11)
def _group_draws(size: int):
    random = Random(BOOTSTRAP_SEED)
    return tuple(tuple(random.choices(range(size), k=size)) for _ in range(BOOTSTRAP_DRAWS))


def paired_intervals(values: list[tuple[float, float]]):
    """Compute percentile intervals for loss and candidate effect on shared group draws."""
    losses, effects = zip(*values, strict=True)
    sampled_losses, sampled_effects = [], []
    for draw in _group_draws(len(values)):
        sampled_losses.append(fmean(losses[index] for index in draw))
        sampled_effects.append(fmean(effects[index] for index in draw))
    return tuple(
        (_percentile(sorted_samples, 0.025), _percentile(sorted_samples, 0.975))
        for sorted_samples in (sorted(sampled_losses), sorted(sampled_effects))
    )


def calibrate_decision(payload: CalibrationRequest) -> CalibrationEvidence:
    return CalibrationEvidence.model_validate_json(_calibrate(payload.model_dump_json()))


@lru_cache(maxsize=24)
def _calibrate(payload_json: str) -> str:
    """Simulate correlated residuals drawn from development groups under fixed scenarios."""
    request = CalibrationRequest.model_validate_json(payload_json)
    study, margin = request.study, request.D
    loss = [row.reference - row.candidate for row in study.groups]
    effect = [row.candidate for row in study.groups]
    mean_loss, mean_effect = fmean(loss), fmean(effect)
    residuals = [(left - mean_loss, right - mean_effect) for left, right in zip(loss, effect, strict=True)]
    random = Random(1707)
    loss_cover = effect_cover = null_pass = boundary_block = reversed_pass = missing = 0
    for _ in range(STUDY_TRIALS):
        sampled = random.choices(residuals, k=study.planned_groups)
        loss_ci, candidate_ci = paired_intervals(sampled)
        positive = tuple(bound + request.F_candidate for bound in candidate_ci)
        boundary = tuple(bound + margin for bound in loss_ci)
        reversed_ci = tuple(bound - request.F_candidate for bound in candidate_ci)
        loss_cover += loss_ci[0] <= 0 <= loss_ci[1]
        effect_cover += candidate_ci[0] <= 0 <= candidate_ci[1]
        null_pass += interval_verdict(loss_ci, positive, margin) == "PASS"
        boundary_block += interval_verdict(boundary, positive, margin) == "BLOCK"
        reversed_pass += interval_verdict(loss_ci, reversed_ci, margin) == "PASS"
        missing += interval_verdict(
            loss_ci, positive, margin, complete=len(sampled[:-1]) == study.planned_groups,
        ) == INCONCLUSIVE

    repeat_noise = max(abs(row.reference - row.reference_repeat) for row in study.groups)
    margin_supported = repeat_noise <= margin <= study.impact_limit
    evidence = dict(
        schema_version="mechanistic-calibration.v1", study_digest=compute_request_hash(request.model_dump(mode="json")),
        trials=STUDY_TRIALS, generator="mt19937-random.v1", resamples=BOOTSTRAP_DRAWS, seed=BOOTSTRAP_SEED,
        repeat_noise=repeat_noise, loss_interval_coverage=loss_cover / STUDY_TRIALS,
        candidate_interval_coverage=effect_cover / STUDY_TRIALS, null_pass_rate=null_pass / STUDY_TRIALS,
        boundary_block_rate=boundary_block / STUDY_TRIALS, reversed_pass_rate=reversed_pass / STUDY_TRIALS,
        missing_inconclusive_rate=missing / STUDY_TRIALS,
        ordinary_qualified=(
            margin_supported and len(set(loss)) > 1 and len(set(effect)) > 1
            and min(loss_cover, effect_cover) / STUDY_TRIALS >= 0.85
            and null_pass / STUDY_TRIALS >= 0.80 and max(boundary_block, reversed_pass) / STUDY_TRIALS <= 0.10
            and missing == STUDY_TRIALS
        ),
        exact_fixture_qualified=margin_supported and study.allow_exact_fixture_agreement,
    )
    return CalibrationEvidence(**evidence, digest=compute_request_hash(evidence)).model_dump_json()

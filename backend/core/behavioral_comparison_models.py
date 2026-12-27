"""Public records for exploratory checkpoint comparison runs."""

from typing import Annotated, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, Field, FiniteFloat, NonNegativeInt, model_serializer, model_validator

from backend.core.checkpoint_compatibility import ComparisonPreflight, MetricName
from backend.schemas.entities import Sha256Digest, StrictModel


BehavioralMetric = Literal[
    "decoded_text", "next_token_probability", "token_distribution", "candidate_margin",
    "sequence_log_probability", "sequence_contrast", "prediction_trajectory",
]
ComparisonMetric = Literal[BehavioralMetric, "activation_cosine", "linear_cka", "attention"]
COMPARISON_METRICS = frozenset(get_args(ComparisonMetric))
REPRESENTATION_METRICS = {"activation_cosine", "linear_cka", "attention"}
SITE_METRICS = REPRESENTATION_METRICS | {"prediction_trajectory"}
BEHAVIORAL_COMPARISON_REPORT_VERSION = "behavioral-comparison.v1"
COMPARISON_RUNTIME_SECONDS = 240
FINAL_PROBABILITY_TOLERANCE = 1e-5
FINAL_LOGIT_TOLERANCE = 1e-4


class ComparisonReceipt(StrictModel):
    run_id: UUID
    status_url: str
    preflight_digest: Sha256Digest


class BehavioralObservation(StrictModel):
    values: dict | None = None
    unavailable_reason: str | None = None


class BehavioralComparisonRow(StrictModel):
    ordinal: NonNegativeInt
    metric: ComparisonMetric
    units: Literal["text", "probability", "nats", "unitless"]
    example_id: str
    group_id: str
    seed: int
    repetition: int
    site_index: NonNegativeInt | None = None
    input_digest: Sha256Digest
    alignment_digest: Sha256Digest
    reference: BehavioralObservation
    reference_repeat: BehavioralObservation
    candidate: BehavioralObservation
    candidate_minus_reference: dict[str, FiniteFloat]
    reference_repeat_minus_reference: dict[str, FiniteFloat]
    candidate_js_nats: FiniteFloat | None = None
    reference_repeat_js_nats: FiniteFloat | None = None
    row_digest: Sha256Digest


class ComparisonRowsPage(StrictModel):
    run_id: UUID
    rows: list[BehavioralComparisonRow]
    next_after: NonNegativeInt | None = None


class MetricAvailability(StrictModel):
    name: MetricName
    required: bool
    status: Literal["measured", "partial", "unavailable"]
    measured_rows: NonNegativeInt
    planned_rows: NonNegativeInt
    reasons: list[str]


class AccuracyDelta(StrictModel):
    scoring: Literal["exact_utf8"] = "exact_utf8"
    total_examples: NonNegativeInt
    labeled_examples: NonNegativeInt
    eligible_examples: NonNegativeInt
    reference_accuracy: FiniteFloat | None
    reference_repeat_accuracy: FiniteFloat | None
    candidate_accuracy: FiniteFloat | None
    candidate_minus_reference_accuracy: FiniteFloat | None
    wrong_to_correct: NonNegativeInt
    correct_to_wrong: NonNegativeInt


CKASimilarity = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class CKAPoint(StrictModel):
    independent_groups: NonNegativeInt
    samples: NonNegativeInt
    candidate_cka: CKASimilarity | None = None
    reference_repeat_cka: CKASimilarity | None = None
    shuffled_candidate_cka: CKASimilarity | None = None
    shuffle_indices: list[NonNegativeInt] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    unavailable_reason: str | None = None

    @model_validator(mode="after")
    def complete_point(self):
        complete = all(value is not None for value in (self.candidate_cka, self.reference_repeat_cka, self.shuffled_candidate_cka))
        if complete == bool(self.unavailable_reason):
            raise ValueError("Incomplete CKA points require an unavailable reason")
        return self


class CKASiteReport(StrictModel):
    site_index: NonNegativeInt
    alignment_digest: Sha256Digest
    reference_layer: NonNegativeInt
    candidate_layer: NonNegativeInt
    component: Literal["residual", "attn", "mlp"]
    token_role: str
    sample_order_digest: Sha256Digest
    feature_widths: tuple[NonNegativeInt, NonNegativeInt, NonNegativeInt] | None = None
    usable_group_range: tuple[NonNegativeInt, NonNegativeInt] | None = None
    points: list[CKAPoint] = Field(default_factory=list)
    unavailable_reason: str | None = None


class BehavioralComparisonReport(StrictModel):
    schema_version: Literal["behavioral-comparison.v1", "checkpoint-comparison.v2"] = BEHAVIORAL_COMPARISON_REPORT_VERSION
    preflight_digest: Sha256Digest
    metrics: list[MetricAvailability]
    row_count: NonNegativeInt
    rows_digest: Sha256Digest
    forward_passes: dict[str, NonNegativeInt]
    accuracy: AccuracyDelta | None
    cka_sites: list[CKASiteReport] = Field(default_factory=list)
    required_outcome: Literal["INSUFFICIENT EVIDENCE"] | None
    report_digest: Sha256Digest

    @model_serializer(mode="wrap")
    def preserve_behavioral_report(self, serialize):
        data = serialize(self)
        if self.schema_version == BEHAVIORAL_COMPARISON_REPORT_VERSION:
            data.pop("cka_sites", None)
        return data


class ActivationCalibrationBinding(StrictModel):
    run_id: UUID
    report_digest: Sha256Digest
    threshold: FiniteFloat = Field(gt=0)


class ComparisonBenchmarkBinding(StrictModel):
    id: Literal["AD3", "AD1", "BE3", "BE1"] = "AD3"
    version: int
    spec_digest: Sha256Digest
    source_run_id: UUID | None = None
    calibration: ActivationCalibrationBinding | None = None

    @model_serializer(mode="wrap")
    def omit_unused_calibration(self, serialize):
        data = serialize(self)
        if self.calibration is None:
            data.pop("calibration", None)
        return data


class CheckpointComparisonRun(StrictModel):
    id: UUID
    project_id: UUID
    requested_by: UUID
    submitted_at: AwareDatetime
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    status: Literal["queued", "running", "succeeded", "inconclusive", "failed", "interrupted"] = "queued"
    reason: str | None = None
    preflight: ComparisonPreflight
    max_runtime_seconds: int = COMPARISON_RUNTIME_SECONDS
    report: BehavioralComparisonReport | None = None
    benchmark: ComparisonBenchmarkBinding | None = None

    @model_serializer(mode="wrap")
    def preserve_exploratory_run(self, serialize):
        data = serialize(self)
        if self.benchmark is None:
            data.pop("benchmark", None)
        return data

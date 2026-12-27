"""OB4 timing and attributable charges for local token streams."""

from decimal import Decimal
from time import perf_counter_ns
from typing import Annotated, Literal

from pydantic import Field, model_validator

from backend.core.idempotency import compute_request_hash
from backend.core.investigations import Label
from backend.core.reference_metrics import percentile
from backend.schemas.entities import Sha256Digest, StrictModel


Count = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Rate = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=8, allow_inf_nan=False)]


class Tariff(StrictModel):
    id: Label
    version: Label
    source: Label
    basis: Literal["operator_rate_card", "benchmark_fixture"]
    model_id: str
    revision: str
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    uncached_input_per_million: Rate
    cached_input_per_million: Rate | None = None
    output_per_million: Rate


class StreamCall(StrictModel):
    id: str = Field(min_length=1, max_length=160)
    warmup: bool
    request_ns: Count
    emissions_ns: list[Count] = Field(min_length=1, max_length=32)
    completion_ns: Count
    input_tokens: Annotated[int, Field(strict=True, ge=1, le=512)]
    cached_input_tokens: Annotated[int, Field(strict=True, ge=0, le=512)]
    output_token_ids: list[Count] = Field(min_length=1, max_length=32)
    output_tokens: Annotated[int, Field(strict=True, ge=1, le=32)]

    @model_validator(mode="after")
    def validate_call(self):
        times = [self.request_ns, *self.emissions_ns, self.completion_ns]
        if any(left > right for left, right in zip(times, times[1:])):
            raise ValueError("Stream timestamps must stay in monotonic order")
        if len(self.emissions_ns) != self.output_tokens or len(self.output_token_ids) != self.output_tokens:
            raise ValueError("Each output token requires an emission and a token ID")
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("Cached tokens must be a subset of input tokens")
        return self


def currency_units(units):
    return format(units, "f")


def charge(call, tariff):
    if tariff is None or (call.cached_input_tokens and tariff.cached_input_per_million is None):
        return None
    return ((call.input_tokens - call.cached_input_tokens) * tariff.uncached_input_per_million
            + call.cached_input_tokens * (tariff.cached_input_per_million or Decimal(0))
            + call.output_tokens * tariff.output_per_million) / Decimal(1_000_000)


def summarize_calls(calls, tariff):
    measured = [call for call in calls if not call.warmup]
    if not measured or len({call.id for call in calls}) != len(calls):
        raise ValueError("A timing report needs distinct calls and at least one measured request")
    if any(left.completion_ns > right.request_ns for left, right in zip(calls, calls[1:])):
        raise ValueError("The local streaming profile runs requests serially")
    if any(not left.warmup and right.warmup for left, right in zip(calls, calls[1:])):
        raise ValueError("Warm-up calls must precede measured requests")
    time_to_first = [row.emissions_ns[0] - row.request_ns for row in measured]
    durations = [row.completion_ns - row.request_ns for row in measured]
    gaps = [right - left for row in measured for left, right in zip(row.emissions_ns, row.emissions_ns[1:])]
    charges = {call.id: charge(call, tariff) for call in calls}
    measured_charges = [charges[call.id] for call in measured]
    total = sum(measured_charges, Decimal(0)) if all(value is not None for value in measured_charges) else None
    return {
        "sample_count": len(measured), "warmup_count": len(calls) - len(measured),
        "latency_ms": {name: {label: None if not values else percentile(values, fraction) / 1_000_000
                              for label, fraction in (("p50", 0.50), ("p95", 0.95))}
                       for name, values in (("time_to_first_token", time_to_first), ("request_duration", durations),
                                            ("inter_token_gap", gaps))},
        "usage": {key: sum(getattr(row, key) for row in measured)
                  for key in ("input_tokens", "cached_input_tokens", "output_tokens")},
        "cost": {"status": "priced" if total is not None else "unknown", "currency": tariff.currency if tariff else None,
                 "measured_total": currency_units(total) if total is not None else None,
                 "missing_measured_costs": sum(value is None for value in measured_charges),
                 "by_call": {key: currency_units(value) if value is not None else None for key, value in charges.items()}},
    }


class StreamReport(StrictModel):
    schema_version: Literal["ob4-local-stream.v1"] = "ob4-local-stream.v1"
    model_id: str
    revision: str
    runtime_fingerprint: Sha256Digest
    checkpoint_digest: Sha256Digest
    plan_digest: Sha256Digest
    threads: Annotated[int, Field(strict=True, ge=1, le=16)]
    excluded_model_load_ns: Count
    tariff: Tariff | None
    tariff_digest: Sha256Digest | None
    calls: list[StreamCall] = Field(min_length=1, max_length=200)
    summary: dict
    report_digest: Sha256Digest

    @model_validator(mode="after")
    def validate_report(self):
        if self.tariff and (self.tariff.model_id, self.tariff.revision) != (self.model_id, self.revision):
            raise ValueError("The tariff does not price the measured checkpoint")
        tariff_digest = compute_request_hash(self.tariff.model_dump(mode="json")) if self.tariff else None
        if self.tariff_digest != tariff_digest or self.summary != summarize_calls(self.calls, self.tariff):
            raise ValueError("The retained tariff, usage or timing summary does not agree with the observations")
        if self.report_digest != compute_request_hash(self.model_dump(mode="json", exclude={"report_digest"})):
            raise ValueError("The stream report digest does not match")
        return self


def measure_stream(adapter, entry, plan, tariff, model_load_ns, generate):
    if tariff is not None and (tariff.model_id, tariff.revision) != (entry.model_id, entry.revision):
        raise ValueError("The tariff does not price the measured checkpoint")
    origin = perf_counter_ns()
    calls = []
    for phase, repetitions in (("warmup", plan.warmup_repetitions), ("measured", plan.repetitions)):
        for repetition in range(1, repetitions + 1):
            for case in plan.cases:
                start = perf_counter_ns() - origin
                adapter.set_inputs(prompt=case.prompt)
                ids, timings = [], []
                for token in generate(adapter, plan.max_new_tokens):
                    timings.append(perf_counter_ns() - origin)
                    ids.append(token)
                adapter.tokenizer.decode(ids, skip_special_tokens=True, clean_up_tokenization_spaces=False)
                calls.append(StreamCall(
                    id=f"{phase}-{repetition}-{case.id}", warmup=phase == "warmup", request_ns=start,
                    emissions_ns=timings, completion_ns=perf_counter_ns() - origin,
                    input_tokens=adapter.tokens.shape[1], cached_input_tokens=0, output_token_ids=ids,
                    output_tokens=len(ids),
                ))
    raw = {"schema_version": "ob4-local-stream.v1", "model_id": entry.model_id, "revision": entry.revision,
           "runtime_fingerprint": adapter.runtime_fingerprint, "checkpoint_digest": entry.artifact_digest,
           "plan_digest": compute_request_hash(plan.model_dump(mode="json")), "threads": plan.threads,
           "excluded_model_load_ns": model_load_ns, "tariff": tariff.model_dump(mode="json") if tariff else None,
           "tariff_digest": compute_request_hash(tariff.model_dump(mode="json")) if tariff else None,
           "calls": [call.model_dump(mode="json") for call in calls], "summary": summarize_calls(calls, tariff)}
    return StreamReport.model_validate({**raw, "report_digest": compute_request_hash(raw)})

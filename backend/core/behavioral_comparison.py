"""Collect paired observations from approved local checkpoints."""

from __future__ import annotations

from base64 import b64encode
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from math import exp, log
from pathlib import Path
from typing import Any

from backend.core.behavioral_comparison_models import (
    AccuracyDelta, BEHAVIORAL_COMPARISON_REPORT_VERSION, COMPARISON_METRICS, REPRESENTATION_METRICS, SITE_METRICS,
    BehavioralComparisonReport, BehavioralComparisonRow, BehavioralObservation, FINAL_LOGIT_TOLERANCE,
    FINAL_PROBABILITY_TOLERANCE, MetricAvailability,
)
from backend.core.checkpoint_compatibility import ComparisonExample, ComparisonPreflight, ComparisonPreflightRequest
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.fresh_inference import observe_fresh_forwards
from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import ApprovedCheckpoint
from backend.core.representation_comparison import (
    ActivationSample, RepresentationUnavailable, aligned_cosine, cka_site_report, collect_attention,
    compare_attention_heads, vector_norm,
)


ROLES = ("reference", "reference_repeat", "candidate")


class BehavioralMeasurementError(ValueError):
    """A scoped metric has no usable measurement for this row."""


@dataclass(frozen=True)
class BehavioralCheckpoint:
    entry: ApprovedCheckpoint
    cache: Path
    runtime_fingerprint: str
    vocabulary_size: int


@dataclass(frozen=True)
class MeasurementSlot:
    metric: str
    example: ComparisonExample
    input_digest: str
    alignment_digest: str
    locators: dict
    site_index: int | None
    site: dict | None
    seed: int
    repetition: int
    reduction: str | None

    @property
    def sample_key(self) -> tuple[str, str, int, int]:
        return self.example.group_id, self.example.id, self.repetition, self.seed


@dataclass(frozen=True)
class Observation:
    evidence: BehavioralObservation
    scalars: dict[str, float]
    log_distribution: Any = None
    activation: ActivationSample | None = None


def planned_comparison_slots(payload: ComparisonPreflightRequest, preflight: ComparisonPreflight) -> list[MeasurementSlot]:
    slots = []
    for metric in preflight.metrics:
        if metric.name not in COMPARISON_METRICS or metric.name not in preflight.runnable_metrics:
            continue
        alignment = metric.alignment
        for example, row in zip(payload.examples, alignment["examples"], strict=True):
            if ((example.id, example.group_id) != (row["example_id"], row["group_id"])
                    or row["input_digest"] != compute_request_hash(example.model_dump(mode="json"))):
                raise BehavioralMeasurementError("frozen_example_mismatch")
            sites = list(enumerate(alignment["sites"])) if metric.name in SITE_METRICS else [(None, None)]
            for repetition, seed in enumerate(payload.seeds, start=1):
                for index, site in sites:
                    slots.append(MeasurementSlot(
                        metric.name, example, row["input_digest"], metric.alignment_digest, row,
                        index, site, seed, repetition, alignment["reduction"],
                    ))
    return slots


def _log_probability(logits, vocabulary_size):
    if logits.ndim != 1 or logits.shape[0] != vocabulary_size or not logits.isfinite().all().item():
        raise BehavioralMeasurementError("full_logit_vector_unavailable")
    result = logits.float().log_softmax(-1)
    if not result.isfinite().all().item():
        raise BehavioralMeasurementError("full_logit_vector_unavailable")
    return result


def distribution_js(left, right, vocabulary_size: int) -> float:
    """Compare complete aligned log distributions in nats."""
    if (left is None or right is None or left.shape != (vocabulary_size,) or right.shape != (vocabulary_size,)
            or not left.isfinite().all().item() or not right.isfinite().all().item()):
        raise BehavioralMeasurementError("full_distribution_required")
    left, right = left.double(), right.double()
    if any(abs(float(row.logsumexp(0))) > 1e-5 for row in (left, right)):
        raise BehavioralMeasurementError("full_distribution_required")
    midpoint = left.logaddexp(right) - log(2)
    divergence = 0.5 * ((left.exp() * (left - midpoint)).sum() + (right.exp() * (right - midpoint)).sum())
    return max(0.0, float(divergence))


def _prediction(logits, log_probs, token_id: int) -> dict:
    return {
        "token_id": token_id, "logit": float(logits[token_id]), "probability": exp(float(log_probs[token_id])),
        "rank": int((logits > logits[token_id]).sum()) + 1,
    }


def _events(adapter, example, locator, *, site_index: int | None = None):
    prompt = example.prompt
    prefix_ids = locator["prompt_token_ids"]
    events = locator["events"]
    if site_index is not None:
        site = locator["sites"][site_index]
        events = site["events"]
        prompt = prompt.encode()[:events[0]["start_byte"]].decode()
        prefix_ids = prefix_ids[:site["recipient"]["index"] + 1]
    labels = (example.target, example.foil)[:len(events)]
    for label, event in zip(labels, events, strict=True):
        if (compute_request_hash(label) != event["label_digest"]
                or adapter.tokenizer.encode(label, add_special_tokens=False) != event["token_ids"]
                or adapter.tokenizer.encode(prompt + label, add_special_tokens=False) != prefix_ids + event["token_ids"]):
            raise BehavioralMeasurementError("runtime_scoring_event_mismatch")
    return [{**event, "label": label} for label, event in zip(labels, events, strict=True)]


def _decoded_text(adapter, max_new_tokens: int, vocabulary_size: int, expected_answer: str | None) -> Observation:
    tokens = adapter.tokens
    config = getattr(adapter.model, "generation_config", adapter.model.config)
    eos = config.eos_token_id
    stop_ids = [] if eos is None else [eos] if isinstance(eos, int) else list(eos)
    generated = []
    reason = "max_new_tokens"
    with adapter.torch.inference_mode():
        for _ in range(max_new_tokens):
            logits = adapter.model(tokens, use_cache=False).logits[0, -1]
            if logits.shape != (vocabulary_size,) or not logits.isfinite().all().item():
                raise BehavioralMeasurementError("full_logit_vector_unavailable")
            token = int(logits.argmax())
            generated.append(token)
            if token in stop_ids:
                reason = "eos"
                break
            tokens = adapter.torch.cat((tokens, tokens.new_tensor([[token]])), dim=1)
    text = adapter.tokenizer.decode(generated, skip_special_tokens=True, clean_up_tokenization_spaces=False)
    return Observation(BehavioralObservation(values={
        "text": text, "token_ids": generated, "stop_reason": reason, "eos_token_ids": stop_ids,
        "decoding": {"strategy": "greedy", "max_new_tokens": max_new_tokens, "tie_break": "lowest_token_id"},
        "expected_answer": expected_answer, "exact_match": text == expected_answer if expected_answer is not None else None,
    }), {})


def _next_token(adapter, metric, events, vocabulary_size):
    with adapter.torch.inference_mode():
        logits = adapter.model(adapter.tokens, use_cache=False).logits[0, -1].float()
    log_probs = _log_probability(logits, vocabulary_size)
    if metric == "token_distribution":
        top = int(logits.argmax())
        return Observation(BehavioralObservation(values={
            "coverage": "full", "vocabulary_size": vocabulary_size, "top_token_id": top,
            "top_probability": exp(float(log_probs[top])),
            "log_distribution_digest": "sha256:" + sha256(log_probs.cpu().numpy().astype("<f4", copy=False).tobytes()).hexdigest(),
        }), {}, log_probs)
    target = {**events[0], **_prediction(logits, log_probs, events[0]["token_ids"][0])}
    if metric == "next_token_probability":
        score = {"probability": target["probability"]}
        return Observation(BehavioralObservation(values={**score, "target": target}), score)
    foil = {**events[1], **_prediction(logits, log_probs, events[1]["token_ids"][0])}
    score = {"margin_nats": target["logit"] - foil["logit"]}
    return Observation(BehavioralObservation(values={**score, "target": target, "foil": foil}), score)


def _sequence(adapter, metric, events, vocabulary_size, reduction):
    scored = []
    for event in events:
        ids = event["token_ids"]
        logits = adapter.continuation_logits(ids)
        conditionals = [float(_log_probability(row, vocabulary_size)[token]) for row, token in zip(logits, ids, strict=True)]
        total = sum(conditionals)
        scored.append({**event, "conditional_log_probabilities_nats": conditionals,
                       "log_probability_nats": total, "mean_log_probability_nats": total / len(ids)})
    if metric == "sequence_log_probability":
        key = "log_probability_nats" if reduction == "sum" else "mean_log_probability_nats"
        score = {key: scored[0][key]}
        return Observation(BehavioralObservation(values={**score, "target": scored[0], "reduction": reduction}), score)
    key = "log_probability_nats" if reduction == "sum" else "mean_log_probability_nats"
    score = {"contrast_nats": scored[0][key] - scored[1][key]}
    return Observation(BehavioralObservation(values={**score, "target": scored[0], "foil": scored[1], "reduction": reduction}), score)


def _trajectory(adapter, slot, locator, events, vocabulary_size, side):
    recipient = locator["sites"][slot.site_index]["recipient"]
    layer, position = slot.site[f"{side}_layer"], recipient["index"]
    projections = adapter.prediction_projections(layer=layer, position=position)
    if projections is None:
        raise BehavioralMeasurementError("projection_unavailable")
    selected, final, direct = projections
    selected_p, final_p, direct_p = (_log_probability(vector, vocabulary_size) for vector in projections)
    probability_error = float((final_p.exp() - direct_p.exp()).abs().max())
    logit_error = float((final - direct).abs().max())
    if (int(final.argmax()) != int(direct.argmax()) or probability_error > FINAL_PROBABILITY_TOLERANCE
            or logit_error > FINAL_LOGIT_TOLERANCE):
        raise BehavioralMeasurementError("final_projection_parity_failed")
    projected = {key: {**event, **_prediction(selected, selected_p, event["token_ids"][0])}
                 for key, event in zip(("target", "foil"), events, strict=True)}
    baseline = {key: _prediction(direct, direct_p, event["token_ids"][0])
                for key, event in zip(("target", "foil"), events, strict=True)}
    score = {"margin_nats": projected["target"]["logit"] - projected["foil"]["logit"]}
    score.update({f"{label}_{field}": value[field]
                  for label, value in projected.items() for field in ("probability", "rank")})
    return Observation(BehavioralObservation(values={
        **score, **projected, "direct": baseline, "layer": layer, "position": recipient,
        "final_parity": {"valid": True, "maximum_probability_error": probability_error, "maximum_logit_error": logit_error,
                         "probability_tolerance": FINAL_PROBABILITY_TOLERANCE, "logit_tolerance": FINAL_LOGIT_TOLERANCE},
    }), score)


def _collect_slot(adapter, slot, side, vocabulary_size, max_new_tokens):
    locator = slot.locators[side]
    adapter.set_inputs(prompt=slot.example.prompt)
    if adapter.tokens[0].tolist() != locator["prompt_token_ids"]:
        raise BehavioralMeasurementError("runtime_prompt_tokenization_mismatch")
    if slot.metric in REPRESENTATION_METRICS:
        return _collect_representation(adapter, slot, locator["sites"][slot.site_index], side)
    if slot.metric == "decoded_text":
        return _decoded_text(adapter, max_new_tokens, vocabulary_size, slot.example.expected_answer)
    events = _events(adapter, slot.example, locator, site_index=slot.site_index)
    if slot.metric in {"sequence_log_probability", "sequence_contrast"}:
        return _sequence(adapter, slot.metric, events, vocabulary_size, slot.reduction)
    if slot.metric == "prediction_trajectory":
        return _trajectory(adapter, slot, locator, events, vocabulary_size, side)
    return _next_token(adapter, slot.metric, events, vocabulary_size)


def _collect_representation(adapter, slot, locator, side):
    layer = slot.site[f"{side}_layer"]
    if slot.metric == "attention":
        values = collect_attention(adapter, layer=layer, site=locator, heads=slot.site["heads"], side=side)
        reason = next((head["unavailable_reason"] for head in values["heads"] if "unavailable_reason" in head), None)
        return Observation(BehavioralObservation(values=values, unavailable_reason=reason), {})
    position = locator["recipient"]
    captured = adapter.capture_vectors(layers=[layer], token_indices=[position["index"]], component=slot.site["component"])
    sampled = captured.get(f"layer.{layer}")
    if sampled is None or sampled.ndim != 2 or sampled.shape[0] != 1:
        raise RepresentationUnavailable("activation_unavailable")
    vector = sampled[0].float()
    norm = vector_norm(vector)
    score = {"l2_norm": norm}
    evidence = BehavioralObservation(values={
        **score, "layer": layer, "component": slot.site["component"], "position": position, "width": vector.numel(),
        "vector_digest": "sha256:" + sha256(vector.numpy().astype("<f4", copy=False).tobytes()).hexdigest(),
    }, unavailable_reason="zero_activation_norm" if slot.metric == "activation_cosine" and not norm else None)
    return Observation(evidence, score, activation=ActivationSample(slot.sample_key, vector))


def _collect_branch(checkpoint, slots, side, budget, max_new_tokens):
    adapter = TransformerForensicsAdapter(
        model_id=checkpoint.entry.model_id, revision=checkpoint.entry.revision, prompt=slots[0].example.prompt,
        checkpoint=checkpoint.entry, cache=checkpoint.cache, runtime_fingerprint=checkpoint.runtime_fingerprint,
        allow_derived=True,
    )
    output = []
    with observe_fresh_forwards(adapter.model) as forwards:
        for slot in slots:
            try:
                with adapter.torch.random.fork_rng(devices=[]):
                    adapter.torch.manual_seed(slot.seed)
                    observation = _collect_slot(adapter, slot, side, checkpoint.vocabulary_size, max_new_tokens)
            except (BehavioralMeasurementError, RepresentationUnavailable) as exc:
                observation = Observation(BehavioralObservation(unavailable_reason=str(exc)), {})
            output.append(observation)
            if forwards.count > budget.forward_passes:
                raise BehavioralMeasurementError("comparison_forward_budget_exceeded")
    if not adapter.verify_cleanup()["forward_hooks_restored"]:
        raise BehavioralMeasurementError("comparison_hooks_not_restored")
    return output, forwards.count


def _difference(reference: Observation, comparison: Observation) -> dict:
    return {key: comparison.scalars[key] - value for key, value in reference.scalars.items() if key in comparison.scalars}


def _paired_representation(metric, reference, other):
    evidence = other.evidence
    if not evidence.values:
        return evidence
    values = dict(evidence.values)
    reason = evidence.unavailable_reason
    if not reference.evidence.values:
        reason = reference.evidence.unavailable_reason
    elif metric == "activation_cosine":
        try:
            values["cosine_to_reference"] = aligned_cosine(reference.activation.vector, other.activation.vector)
        except RepresentationUnavailable as exc:
            reason = str(exc)
    elif metric == "attention":
        values["heads"] = compare_attention_heads(reference.evidence.values["heads"], evidence.values["heads"])
        reason = next((head["unavailable_reason"] for head in values["heads"] if "unavailable_reason" in head), None)
    return BehavioralObservation(values=values, unavailable_reason=reason)


def _row(ordinal, slot, reference, repeat, candidate, vocabulary_size, *, retain_cka_vectors=False):
    def js(other):
        distribution_left = reference.log_distribution
        distribution_right = other.log_distribution
        if distribution_left is None or distribution_right is None:
            return None
        return distribution_js(distribution_left, distribution_right, vocabulary_size)

    result = BehavioralComparisonRow(
        ordinal=ordinal, metric=slot.metric, example_id=slot.example.id, group_id=slot.example.group_id,
        units={"decoded_text": "text", "next_token_probability": "probability", "activation_cosine": "unitless",
               "linear_cka": "unitless"}.get(slot.metric, "nats"),
        seed=slot.seed, repetition=slot.repetition, site_index=slot.site_index, input_digest=slot.input_digest,
        alignment_digest=slot.alignment_digest, reference=reference.evidence,
        reference_repeat=_paired_representation(slot.metric, reference, repeat) if slot.metric in REPRESENTATION_METRICS else repeat.evidence,
        candidate=_paired_representation(slot.metric, reference, candidate) if slot.metric in REPRESENTATION_METRICS else candidate.evidence,
        candidate_minus_reference=_difference(reference, candidate),
        reference_repeat_minus_reference=_difference(reference, repeat), candidate_js_nats=js(candidate),
        reference_repeat_js_nats=js(repeat), row_digest=slot.alignment_digest,
    )
    if retain_cka_vectors and slot.metric == "linear_cka":
        for role, observation in zip(ROLES, (reference, repeat, candidate), strict=True):
            if observation.activation is not None:
                values = getattr(result, role).values
                raw = observation.activation.vector.numpy().astype("<f4", copy=False).tobytes()
                values["vector_f32le"] = b64encode(raw).decode("ascii")
    return result.model_copy(update={"row_digest": compute_request_hash(result.model_dump(mode="json", exclude={"row_digest"}))})


def behavioral_accuracy(examples, rows) -> AccuracyDelta:
    grouped = defaultdict(list)
    for row in rows:
        if row.metric == "decoded_text":
            grouped[row.example_id].append(row)
    labeled, paired = 0, []
    for example in examples:
        if example.expected_answer is None:
            continue
        labeled += 1
        repeats = grouped[example.id]
        outcomes = [{observation.values["text"] for row in repeats
                     if (observation := getattr(row, role)).values is not None} for role in ROLES]
        if (not all(len(texts) == 1 for texts in outcomes)
                or any(getattr(row, role).values is None for row in repeats for role in ROLES)):
            continue
        paired.append(tuple(example.expected_answer in texts for texts in outcomes))
    count = len(paired)
    ref, repeat, candidate = (sum(row[index] for row in paired) / count if count else None for index in range(3))
    return AccuracyDelta(
        total_examples=len(examples), labeled_examples=labeled, eligible_examples=count, reference_accuracy=ref,
        reference_repeat_accuracy=repeat, candidate_accuracy=candidate,
        candidate_minus_reference_accuracy=(candidate - ref) if count else None,
        wrong_to_correct=sum(not left and right for left, _, right in paired),
        correct_to_wrong=sum(left and not right for left, _, right in paired),
    )


def summarize_comparison(payload, preflight, rows, forwards, *, cka_sites=()) -> BehavioralComparisonReport:
    by_metric = defaultdict(list)
    for row in rows:
        by_metric[row.metric].append(row)
    metrics = []
    requested = {item.name: item for item in payload.metrics}
    cka_by_site = {site.site_index: site for site in cka_sites}
    for planned in preflight.metrics:
        collected = by_metric[planned.name]
        reasons = list(planned.reasons)
        for row in collected:
            reasons.extend(getattr(row, role).unavailable_reason for role in ROLES if getattr(row, role).unavailable_reason)
        if planned.name == "linear_cka":
            reasons.extend(site.unavailable_reason for site in cka_sites if site.unavailable_reason)
        if planned.name not in COMPARISON_METRICS:
            reasons.append("behavioral_collector_unavailable")
        if planned.status == "eligible" and planned.name not in preflight.runnable_metrics:
            reasons.extend(preflight.budget_reasons)
        measured = sum(
            all(getattr(row, role).values is not None and not getattr(row, role).unavailable_reason for role in ROLES)
            and (row.metric != "linear_cka" or row.site_index in cka_by_site and not cka_by_site[row.site_index].unavailable_reason)
            for row in collected
        )
        partial_attention = planned.name == "attention" and any(
            "js_to_reference_nats" in head for row in collected for role in ("reference_repeat", "candidate")
            for head in (getattr(row, role).values or {}).get("heads", ())
        )
        status = "measured" if measured and measured == len(collected) else "partial" if measured or partial_attention else "unavailable"
        metrics.append(MetricAvailability(
            name=planned.name, required=planned.required, status=status, measured_rows=measured,
            planned_rows=len(payload.examples) * len(payload.seeds) * (
                max(len(requested[planned.name].sites), 1) if planned.name in SITE_METRICS else 1
            ), reasons=list(dict.fromkeys(reasons)),
        ))
    report = BehavioralComparisonReport(
        schema_version="checkpoint-comparison.v2" if REPRESENTATION_METRICS.intersection(requested) else BEHAVIORAL_COMPARISON_REPORT_VERSION,
        preflight_digest=preflight.preflight_digest, metrics=metrics, row_count=len(rows),
        rows_digest=compute_request_hash([row.row_digest for row in rows]), forward_passes=dict(zip(ROLES, forwards, strict=True)),
        accuracy=behavioral_accuracy(payload.examples, rows) if "decoded_text" in by_metric else None,
        cka_sites=list(cka_sites),
        required_outcome="INSUFFICIENT EVIDENCE" if preflight.required_outcome or not any(item.measured_rows for item in metrics) or any(
            item.required and item.status != "measured" for item in metrics
        ) else None, report_digest=preflight.preflight_digest,
    )
    return report.model_copy(update={"report_digest": compute_request_hash(report.model_dump(mode="json", exclude={"report_digest"}))})


def cka_slots(slots):
    sites = defaultdict(list)
    for index, slot in enumerate(slots):
        if slot.metric == "linear_cka":
            sites[slot.site_index].append((index, slot))
    return sites


def measure_checkpoint_comparison(payload, preflight, checkpoints, *, retain_cka_vectors=False):
    slots = planned_comparison_slots(payload, preflight)
    if not slots:
        return summarize_comparison(payload, preflight, [], (0, 0, 0)), []
    reference, candidate = checkpoints
    budgets = preflight.aggregate
    ref, ref_count = _collect_branch(reference, slots, "reference", budgets.reference, payload.max_new_tokens)
    repeat, repeat_count = _collect_branch(reference, slots, "reference", budgets.reference_repeat, payload.max_new_tokens)
    cand, cand_count = _collect_branch(candidate, slots, "candidate", budgets.candidate, payload.max_new_tokens)
    rows = [_row(index, slot, left, copy, right, reference.vocabulary_size, retain_cka_vectors=retain_cka_vectors)
            for index, (slot, left, copy, right) in enumerate(zip(slots, ref, repeat, cand, strict=True))]
    cka_sites = []
    for site_index, samples in cka_slots(slots).items():
        first = samples[0][1]
        cka_sites.append(cka_site_report(
            site_index, first.site, first.alignment_digest, tuple(slot.sample_key for _, slot in samples),
            tuple([branch[index].activation for index, _ in samples] for branch in (ref, repeat, cand)),
        ))
    return summarize_comparison(payload, preflight, rows, (ref_count, repeat_count, cand_count), cka_sites=cka_sites), rows

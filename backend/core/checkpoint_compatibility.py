"""Metadata-only compatibility planning for registered checkpoints."""

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from backend.core.capability_probes import capability_profile, device_unavailable_reason, operation_is_approved
from backend.core.comparison_budget import ComparisonCost, ComparisonLimits, ResourceShape, exceeded_limits, total_cost
from backend.core.forensics_adapter import TransformerForensicsAdapter, classify_intervention_site
from backend.core.forensics_budget import _load_tokenizer
from backend.core.idempotency import compute_request_hash
from backend.core.investigations import Label, Prompt
from backend.core.model_registry import ApprovedCheckpoint, configured_checkpoint_cache, resolve_approved_checkpoint
from backend.core.registration_dispatch import RegistrationError, operator_checkpoint_registry, resolve_registration_entry
from backend.schemas.entities import Sha256Digest, StrictModel


MetricName = Literal[
    "decoded_text", "next_token_probability", "token_distribution", "candidate_margin",
    "sequence_log_probability", "sequence_contrast", "prediction_trajectory", "activation_cosine",
    "linear_cka", "attention", "intervention_dependency",
]
_TOKENIZER_FILES = {
    "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "added_tokens.json",
    "merges.txt", "vocab.json", "chat_template.jinja",
}
_INTERNAL = {"prediction_trajectory", "activation_cosine", "linear_cka", "attention", "intervention_dependency"}
_TOKEN_EVENTS = {"next_token_probability", "token_distribution", "candidate_margin", "prediction_trajectory"}


class TokenRoleSpan(StrictModel):
    token_role: Label
    start_byte: Annotated[int, Field(strict=True, ge=0)]
    end_byte: Annotated[int, Field(strict=True, gt=0)]

    @model_validator(mode="after")
    def ordered_span(self):
        if self.end_byte <= self.start_byte:
            raise ValueError("A role needs a nonempty UTF-8 byte span")
        return self


class RoleInput(StrictModel):
    prompt: Prompt
    roles: list[TokenRoleSpan] = Field(default_factory=list, max_length=16)


class ComparisonExample(RoleInput):
    id: Label
    group_id: Label
    target: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    foil: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    expected_answer: Annotated[str, Field(max_length=8192)] | None = None
    padding_positions: list[Annotated[int, Field(strict=True, ge=0, lt=128)]] = Field(default_factory=list, max_length=128)
    donor: RoleInput | None = None
    matched_control: RoleInput | None = None

    @model_serializer(mode="wrap")
    def preserve_unlabeled_example(self, serialize):
        value = serialize(self)
        if self.expected_answer is None:
            value.pop("expected_answer", None)
        if not self.padding_positions:
            value.pop("padding_positions", None)
        return value


class HeadPair(StrictModel):
    reference: Annotated[int, Field(strict=True, ge=0)]
    candidate: Annotated[int, Field(strict=True, ge=0)]


class SitePair(StrictModel):
    reference_layer: Annotated[int, Field(strict=True, ge=0)]
    candidate_layer: Annotated[int, Field(strict=True, ge=0)]
    component: Literal["residual", "attn", "mlp"]
    token_role: Label
    heads: list[HeadPair] = Field(default_factory=list, max_length=128)


class MetricRequest(StrictModel):
    name: MetricName
    required: bool = True
    sites: list[SitePair] = Field(default_factory=list, max_length=16)
    reduction: Literal["sum", "mean"] = "sum"
    intervention_metric: Literal["candidate_margin", "sequence_contrast"] = "candidate_margin"

    @model_validator(mode="after")
    def unique_sites(self):
        identities = {(site.reference_layer, site.candidate_layer, site.component, site.token_role) for site in self.sites}
        if len(identities) != len(self.sites):
            raise ValueError("Metric site pairs must be distinct")
        return self


class ComparisonPreflightRequest(StrictModel):
    project_id: UUID
    reference_version_id: UUID
    candidate_version_id: UUID
    examples: list[ComparisonExample] = Field(min_length=1, max_length=20)
    metrics: list[MetricRequest] = Field(min_length=1, max_length=11)
    seeds: list[Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]] = Field(min_length=1, max_length=16)
    max_new_tokens: Annotated[int, Field(strict=True, ge=1, le=32)] = 32
    limits: ComparisonLimits = Field(default_factory=ComparisonLimits)

    @model_validator(mode="after")
    def unique_plan_keys(self):
        if (len({sample.id for sample in self.examples}) != len(self.examples)
                or len({metric.name for metric in self.metrics}) != len(self.metrics)
                or len(set(self.seeds)) != len(self.seeds)):
            raise ValueError("Example IDs, metrics and seeds must each be distinct")
        return self


class MetricPreflight(StrictModel):
    name: MetricName
    required: bool
    status: Literal["eligible", "unavailable"]
    reasons: list[str]
    alignment: dict | None = None
    alignment_digest: Sha256Digest | None = None
    estimate: ComparisonCost | None = None


class ComparisonPreflight(StrictModel):
    schema_version: Literal["comparison-preflight.v1"] = "comparison-preflight.v1"
    protocol_digest: Sha256Digest
    reference: dict
    candidate: dict
    metrics: list[MetricPreflight]
    limits: ComparisonLimits
    aggregate: ComparisonCost | None
    budget_reasons: list[str]
    runnable_metrics: list[MetricName]
    required_outcome: Literal["INSUFFICIENT EVIDENCE"] | None
    preflight_digest: Sha256Digest


class AlignmentError(ValueError):
    pass


@dataclass
class CheckpointFacts:
    identity: dict
    entry: ApprovedCheckpoint | None = None
    profile: dict | None = None
    snapshot: Path | None = None
    tokenizer: object = None
    proof_ids: dict | None = None
    operation_errors: dict | None = None
    error: str | None = None


def _tokenizer_inventory(entry):
    return {key: entry.files[key] for key in sorted(entry.files.keys() & _TOKENIZER_FILES)}


def site_basis(reference, candidate, shared_artifacts: set[str]) -> dict:
    """First scope supports identity mappings backed by a shared, verified checkpoint basis."""
    left, right = reference.profile, candidate.profile
    if left["architecture"] != right["architecture"]:
        raise AlignmentError("architecture_mismatch")
    if (left.get("device"), left.get("dtype")) != (right.get("device"), right.get("dtype")):
        raise AlignmentError("execution_profile_mismatch")
    if (reference.entry.files["config.json"] != candidate.entry.files["config.json"]
            or left["inference_settings"] != right["inference_settings"]):
        raise AlignmentError("site_semantics_unverified")
    if not shared_artifacts:
        raise AlignmentError("shared_layer_basis_unverified")
    return {
        "shared_artifact": sorted(shared_artifacts)[0],
        "configuration_digest": reference.entry.files["config.json"],
        "architecture": left["architecture"],
        "normalization": "transformer.ln_f" if left["architecture"]["family"] == "gpt2" else "model.norm",
        "position_policy": "absolute_input_token_order",
        "inference_settings": left["inference_settings"],
    }


def _span_at(prompt, encoding, index):
    if not 0 <= index < len(encoding.ids) or encoding.special_tokens_mask[index]:
        raise AlignmentError("ambiguous_token_role")
    start, end = encoding.offsets[index]
    if not 0 <= start < end <= len(prompt):
        raise AlignmentError("ambiguous_token_role")
    # ByteLevel tokenizers can include preceding whitespace in offsets.
    while start < end and prompt[start].isspace():
        start += 1
    while end > start and prompt[end - 1].isspace():
        end -= 1
    if start == end:
        raise AlignmentError("ambiguous_token_role")
    return len(prompt[:start].encode()), len(prompt[:end].encode())


def _role_mapping(tokenizer, value: RoleInput, name):
    roles = [role for role in value.roles if role.token_role == name]
    if len(roles) != 1:
        raise AlignmentError("ambiguous_token_role")
    role, = roles
    encoded = tokenizer.encode(value.prompt)
    matches = []
    for index, (start, end) in enumerate(encoded.offsets):
        if start == end or encoded.special_tokens_mask[index]:
            continue
        try:
            span = _span_at(value.prompt, encoded, index)
        except AlignmentError:
            continue
        if span == (role.start_byte, role.end_byte):
            matches.append({"index": index, "token_id": encoded.ids[index], "start_byte": span[0], "end_byte": span[1]})
    if len(matches) != 1:
        raise AlignmentError("ambiguous_token_role")
    return matches[0]


def _conditioned_event(tokenizer, prompt, label, *, single):
    if not label:
        raise AlignmentError("missing_scoring_label")
    prefix = tokenizer.encode(prompt).ids
    tail = tokenizer.encode(label, add_special_tokens=False).ids
    if not tail or (single and len(tail) != 1) or tokenizer.encode(prompt + label, add_special_tokens=False).ids != prefix + tail:
        raise AlignmentError("scoring_token_boundary_mismatch")
    unknown = getattr(tokenizer.model, "unk_token", None)
    if unknown and tokenizer.token_to_id(unknown) in tail:
        raise AlignmentError("unknown_scoring_token")
    return {"label_digest": compute_request_hash(label), "token_ids": tail}


def _comparison_event(tokenizer, prompt, label, *, single):
    event = _conditioned_event(tokenizer, prompt, label, single=single)
    joined = tokenizer.encode(prompt + label, add_special_tokens=False)
    event["start_byte"] = len(prompt.encode())
    event["end_byte"] = len((prompt + label).encode())
    text = prompt + label
    event["token_byte_spans"] = [
        [len(text[:start].encode()), len(text[:end].encode())]
        for start, end in joined.offsets[-len(event["token_ids"]):]
    ]
    return event


def _comparison_tokenizer(snapshot, digest):
    tokenizer = _load_tokenizer(snapshot / "tokenizer.json", digest)
    if tokenizer.padding is not None or tokenizer.truncation is not None:
        raise AlignmentError("tokenizer_padding_or_truncation_unverified")
    return tokenizer


def frozen_capital_alignment(plan, controls, donors, reference, candidate, shared):
    """Verify the signed token indices and scoring events before capital inference."""
    basis = site_basis(reference, candidate, shared)
    if _tokenizer_inventory(reference.entry) != _tokenizer_inventory(candidate.entry):
        raise AlignmentError("tokenizer_mapping_unverified")
    tokenizers = [_comparison_tokenizer(branch.snapshot, branch.entry.files["tokenizer.json"])
                  for branch in (reference, candidate)]
    lengths = [[], []]
    rows = []
    for item in plan.inputs:
        control = controls[item.id]
        prompts = (("recipient", item.prompt, item.recipient_token_index),
                   ("donor", item.donor_prompt, item.donor_token_index),
                   ("matched_control", donors[item.id], control.unrelated_donor_token_index))
        labels = [item.target_token or plan.metric.target_token, item.foil_token or plan.metric.foil_token]
        labels = [label for label in labels if label is not None]
        locators = []
        for side, tokenizer in enumerate(tokenizers):
            branch = {}
            peak = 0
            for name, text, index in prompts:
                encoded = tokenizer.encode(text)
                if name == "recipient" and len(encoded.ids) != control.recipient_prompt_tokens:
                    raise AlignmentError("signed_recipient_token_count_changed")
                start, end = _span_at(text, encoded, index)
                if name != "matched_control" and classify_intervention_site(
                    layer=plan.selection.layers[0], num_layers=basis["architecture"]["layers"],
                    component=plan.selection.components[0], token_index=index, prompt_len=len(encoded.ids),
                )["trivial_output_restoration"]:
                    raise AlignmentError("direct_readout_replacement")
                events = ([_conditioned_event(tokenizer, text, label, single=plan.metric.name in
                                              {"candidate_margin", "next_token_probability"}) for label in labels]
                          if name != "matched_control" else [])
                if len(events) == 2 and events[0]["token_ids"] == events[1]["token_ids"]:
                    raise AlignmentError("scoring_labels_not_distinct")
                peak = max(peak, len(encoded.ids) + max((len(event["token_ids"]) - 1 for event in events), default=0))
                branch[name] = {"prompt_digest": compute_request_hash(text), "token_id": encoded.ids[index],
                                "start_byte": start, "end_byte": end, "index": index, "events": events}
            if peak > min(basis["architecture"]["context_length"], 512):
                raise AlignmentError("context_limit_exceeded")
            lengths[side].append(peak)
            locators.append(branch)
        if locators[0] != locators[1]:
            raise AlignmentError("scoring_or_role_mapping_mismatch")
        rows.append({"id": item.id, "group_id": item.group_id, "token_role": control.token_role,
                     "reference": locators[0], "candidate": locators[1]})
    alignment = {
        "dataset_digest": plan.dataset.dataset_digest,
        "site": {"layer": plan.selection.layers[0], "component": plan.selection.components[0]},
        "metric": plan.metric.model_dump(mode="json"), "basis": basis, "rows": rows, "seeds": plan.seeds,
        "checkpoints": [{"artifact_digest": branch.entry.artifact_digest, "runtime_fingerprint": branch.profile["fingerprint"]}
                        for branch in (reference, candidate)],
    }
    return compute_request_hash(alignment), lengths


def _check_sites(metric, ref, cand, shared):
    if not metric.sites:
        raise AlignmentError("site_mapping_required")
    basis = site_basis(ref, cand, shared)
    arch = basis["architecture"]
    if metric.name == "attention" and arch["family"] not in {"gpt2", "qwen2"}:
        raise AlignmentError("attention_profile_unqualified")
    for site in metric.sites:
        if site.reference_layer != site.candidate_layer or site.reference_layer >= arch["layers"]:
            raise AlignmentError("unmapped_layer")
        expected = {"prediction_trajectory": "residual", "activation_cosine": "residual", "attention": "attn"}.get(metric.name)
        if expected and expected != site.component:
            raise AlignmentError("site_component_mismatch")
        if metric.name == "attention":
            if (not site.heads or len({head.reference for head in site.heads}) != len(site.heads)
                    or any(head.reference != head.candidate or head.reference >= arch["attention_heads"] for head in site.heads)):
                raise AlignmentError("unmapped_attention_heads")
    return basis


def _attention_keys(facts, example, prompt_ids, query):
    pads = sorted(example.padding_positions)
    if pads:
        if len(set(pads)) != len(pads) or pads[-1] >= len(prompt_ids) or query in pads:
            raise AlignmentError("invalid_attention_padding")
        pad_token = None
        for filename in ("tokenizer_config.json", "special_tokens_map.json"):
            if filename in facts.entry.files:
                pad_token = json.loads((facts.snapshot / filename).read_bytes()).get("pad_token")
                if pad_token is not None:
                    break
        if isinstance(pad_token, dict):
            pad_token = pad_token.get("content")
        pad_id = facts.tokenizer.token_to_id(pad_token) if isinstance(pad_token, str) else None
        if pad_id is None or any(prompt_ids[index] != pad_id for index in pads):
            raise AlignmentError("invalid_attention_padding")
    return {
        "padding_positions": pads,
        "keys": [{"index": index, "token_id": token_id} for index, token_id in enumerate(prompt_ids[:query + 1])
                 if index not in pads],
    }


def _measure_alignment(metric, payload, ref, cand, shared):
    name = metric.name
    sites = metric.sites
    intervention = name == "intervention_dependency"
    internal = name in _INTERNAL
    sequence = name in {"sequence_log_probability", "sequence_contrast"} or (intervention and metric.intervention_metric == "sequence_contrast")
    two_events = name in {"candidate_margin", "sequence_contrast", "prediction_trajectory", "intervention_dependency"}
    labeled = two_events or name in {"next_token_probability", "sequence_log_probability"}
    if name == "linear_cka" and len({row.group_id for row in payload.examples}) < 2:
        raise AlignmentError("insufficient_common_groups")
    if name in _TOKEN_EVENTS and _tokenizer_inventory(ref.entry) != _tokenizer_inventory(cand.entry):
        raise AlignmentError("tokenizer_mapping_unverified")
    if name in _TOKEN_EVENTS and ref.profile["architecture"]["vocab_size"] != cand.profile["architecture"]["vocab_size"]:
        raise AlignmentError("vocabulary_shape_mismatch")
    basis = _check_sites(metric, ref, cand, shared) if internal else None
    lengths = [[], []]
    rows = []
    for example in payload.examples:
        locators = []
        for side, facts in enumerate((ref, cand)):
            tokenizer = facts.tokenizer
            encoded = tokenizer.encode(example.prompt)
            prompt_ids = encoded.ids
            locator = {"prompt_token_ids": prompt_ids, "events": [], "sites": []}
            length = len(prompt_ids)
            if labeled or name == "token_distribution":
                try:
                    start, end = _span_at(example.prompt, encoded, length - 1)
                except AlignmentError as exc:
                    raise AlignmentError("scoring_position_unmapped") from exc
                locator["scored_position"] = {"index": length - 1, "start_byte": start, "end_byte": end}
            if labeled:
                events = [_comparison_event(tokenizer, example.prompt, example.target, single=not sequence)]
                if two_events:
                    events.append(_comparison_event(tokenizer, example.prompt, example.foil, single=not sequence))
                    if events[0]["token_ids"] == events[1]["token_ids"]:
                        raise AlignmentError("scoring_labels_not_distinct")
                locator["events"] = events
                length += max(len(event["token_ids"]) for event in events) - 1
            elif name == "decoded_text":
                length += payload.max_new_tokens
            for site in sites if internal else ():
                recipient = _role_mapping(tokenizer, example, site.token_role)
                selected = {"recipient": recipient}
                if name == "attention":
                    selected["attention"] = _attention_keys(facts, example, prompt_ids, recipient["index"])
                if name == "prediction_trajectory":
                    index = recipient["index"]
                    prefix = example.prompt[:encoded.offsets[index][1]]
                    if tokenizer.encode(prefix).ids != prompt_ids[:index + 1]:
                        raise AlignmentError("scoring_position_unmapped")
                    selected["events"] = [_comparison_event(tokenizer, prefix, label, single=True)
                                          for label in (example.target, example.foil)]
                    if selected["events"][0]["token_ids"] == selected["events"][1]["token_ids"]:
                        raise AlignmentError("scoring_labels_not_distinct")
                if intervention:
                    if not example.donor or not example.matched_control:
                        raise AlignmentError("missing_intervention_control")
                    if len({example.prompt, example.donor.prompt, example.matched_control.prompt}) != 3:
                        raise AlignmentError("invalid_intervention_control")
                    layer = site.reference_layer if side == 0 else site.candidate_layer
                    if classify_intervention_site(
                        layer=layer, num_layers=facts.profile["architecture"]["layers"], component=site.component,
                        token_index=recipient["index"], prompt_len=len(prompt_ids),
                    )["trivial_output_restoration"]:
                        raise AlignmentError("direct_readout_replacement")
                    for key, item in (("donor", example.donor), ("matched_control", example.matched_control)):
                        selected[key] = _role_mapping(tokenizer, item, site.token_role)
                        length = max(length, len(tokenizer.encode(item.prompt).ids)
                                     + max(len(event["token_ids"]) - 1 for event in locator["events"]))
                    # The reverse patch scores the donor as recipient.
                    if classify_intervention_site(
                        layer=layer, num_layers=facts.profile["architecture"]["layers"], component=site.component,
                        token_index=selected["donor"]["index"], prompt_len=len(tokenizer.encode(example.donor.prompt).ids),
                    )["trivial_output_restoration"]:
                        raise AlignmentError("direct_readout_replacement")
                    if selected["matched_control"]["token_id"] in {recipient["token_id"], selected["donor"]["token_id"]}:
                        raise AlignmentError("invalid_intervention_control")
                    for label in (example.target, example.foil):
                        _conditioned_event(tokenizer, example.donor.prompt, label, single=not sequence)
                locator["sites"].append(selected)
            context_cap = min(facts.profile["architecture"]["context_length"], 512)
            if not prompt_ids or length > context_cap or (name == "attention" and length > 128):
                raise AlignmentError("context_limit_exceeded")
            lengths[side].append(length)
            locators.append(locator)
        if internal and _tokenizer_inventory(ref.entry) != _tokenizer_inventory(cand.entry):
            raise AlignmentError("tokenizer_mapping_unverified")
        if (name in _TOKEN_EVENTS or internal) and locators[0] != locators[1]:
            raise AlignmentError("scoring_or_role_mapping_mismatch")
        rows.append({"example_id": example.id, "group_id": example.group_id,
                     "input_digest": compute_request_hash(example.model_dump(mode="json")),
                     "reference": locators[0], "candidate": locators[1]})
    return {
        "metric": name, "basis": basis, "sites": [site.model_dump(mode="json") for site in sites] if internal else [],
        "examples": rows, "seeds": payload.seeds,
        "reduction": metric.reduction if sequence else None,
        "decoding": {"strategy": "greedy", "max_new_tokens": payload.max_new_tokens} if name == "decoded_text" else None,
    }, lengths, 2 if two_events and sequence else 1


def _read_checkpoint(model, proofs, entries):
    identity = {"version_id": str(model.id), "artifact_digest": model.artifact_digest, "revision": model.revision}
    facts = CheckpointFacts(identity=identity)
    try:
        facts.entry = resolve_registration_entry(model, entries=entries)
    except RegistrationError as exc:
        facts.error = exc.code
        return facts
    reason = device_unavailable_reason(facts.entry)
    if reason:
        facts.error = reason
        return facts
    try:
        facts.snapshot, facts.profile = resolve_approved_checkpoint(
            facts.entry, configured_checkpoint_cache(), TransformerForensicsAdapter.adapter_version, allow_derived=True,
        )
        facts.tokenizer = _comparison_tokenizer(facts.snapshot, facts.entry.files["tokenizer.json"])
    except AlignmentError as exc:
        facts.error = str(exc)
        return facts
    except (OSError, RuntimeError, KeyError, ValueError) as exc:
        facts.error = (facts.entry.execution_unavailable_reason or "checkpoint_metadata_unavailable"
                       if facts.profile is None else "tokenizer_unavailable")
        return facts
    verified_profile = capability_profile(facts.entry, facts.profile)
    facts.identity.update(runtime_fingerprint=facts.profile["fingerprint"], profile_digest=verified_profile.digest)
    facts.proof_ids, facts.operation_errors = {}, {}
    for operation in ("behavioral", "capture", "intervention"):
        proof = next((record for record in proofs if record.operation == operation), None)
        if not operation_is_approved(facts.entry, operation):
            facts.operation_errors[operation] = "checkpoint_rights_unavailable"
        elif proof is None:
            facts.operation_errors[operation] = "capability_proof_missing"
        elif proof.status != "eligible":
            facts.operation_errors[operation] = proof.reason
        elif proof.artifact_digest != model.artifact_digest or proof.profile_digest != verified_profile.digest:
            facts.operation_errors[operation] = "capability_profile_changed"
        else:
            facts.proof_ids[operation] = proof.id
    return facts


def prepare_registered_pair(store, tenant_id, payload: ComparisonPreflightRequest) -> tuple[ComparisonPreflight, tuple[CheckpointFacts, CheckpointFacts]]:
    models = [store.model_version_lineage(tenant_id, identifier)
              for identifier in (payload.reference_version_id, payload.candidate_version_id)]
    if any(model is None or model.project_id != payload.project_id for model in models):
        raise RegistrationError("comparison_version_not_found", "A model version was not found in this project", 404)
    entries = operator_checkpoint_registry()
    sides = []
    for model in models:
        try:
            proofs = store.model_capability_proofs(tenant_id, model.id)
        except ValueError:
            facts = _read_checkpoint(model, [], entries)
            facts.error = "capability_proof_invalid"
        else:
            facts = _read_checkpoint(model, proofs, entries)
        sides.append(facts)
    ref, cand = sides
    shared = (store.model_ancestor_artifacts(tenant_id, payload.project_id, models[0].id)
              & store.model_ancestor_artifacts(tenant_id, payload.project_id, models[1].id))
    bounds = payload.limits.model_dump()
    for facts in (ref, cand):
        if facts.entry is not None:
            caps = facts.entry.caps.model_dump()
            bounds = {key: min(value, caps[key]) for key, value in bounds.items()}
    limits = ComparisonLimits.model_validate(bounds)
    costs, metrics = [], []
    shapes = None
    for metric in payload.metrics:
        operation = ("intervention" if metric.name in {"prediction_trajectory", "intervention_dependency"} else
                     "capture" if metric.name in _INTERNAL else "behavioral")
        reasons = [f"{side}:{error}" for side, facts in (("reference", ref), ("candidate", cand))
                   if (error := facts.error or (facts.operation_errors or {}).get(operation))]
        alignment = estimate = digest = None
        if not reasons:
            try:
                alignment, lengths, score_passes = _measure_alignment(metric, payload, ref, cand, shared)
                alignment["checkpoints"] = [
                    {**facts.identity, "operation_proof_id": facts.proof_ids[operation]} for facts in (ref, cand)
                ]
                digest = compute_request_hash(alignment)
                if shapes is None:
                    shapes = [ResourceShape.read(facts.snapshot, facts.profile) for facts in (ref, cand)]
                branches = [
                    shape.estimate(
                        metric.name, lengths=branch_lengths, repeats=len(payload.seeds), sites=len(metric.sites),
                        heads=sum(len(site.heads) for site in metric.sites), generation_tokens=payload.max_new_tokens,
                        score_passes=score_passes,
                    ) for shape, branch_lengths in zip(shapes, lengths, strict=True)
                ]
                gram = 4 * 8 * (len(payload.examples) * len(payload.seeds)) ** 2 if metric.name == "linear_cka" else 0
                cost = (branches[0], branches[1], gram)
                estimate = total_cost([cost])
                reasons = exceeded_limits(estimate, limits)
                if not reasons:
                    costs.append(cost)
            except AlignmentError as exc:
                reasons = [str(exc)]
            except (OSError, ValueError, KeyError, RuntimeError, TypeError, AttributeError):
                reasons = ["resource_metadata_unavailable" if alignment else "tokenization_unavailable"]
        metrics.append(MetricPreflight(
            name=metric.name, required=metric.required, status="unavailable" if reasons else "eligible",
            reasons=reasons, alignment=alignment, alignment_digest=digest, estimate=estimate,
        ))
    aggregate = total_cost(costs)
    violations = exceeded_limits(aggregate, limits) if aggregate else []
    report = {
        "schema_version": "comparison-preflight.v1", "protocol_digest": compute_request_hash(payload.model_dump(mode="json")),
        "reference": ref.identity, "candidate": cand.identity, "metrics": [item.model_dump(mode="json") for item in metrics],
        "aggregate": aggregate.model_dump(mode="json") if aggregate else None, "limits": limits.model_dump(mode="json"),
        "budget_reasons": violations, "runnable_metrics": [item.name for item in metrics if item.status == "eligible" and not violations],
        "required_outcome": ("INSUFFICIENT EVIDENCE" if any(item.required and item.status == "unavailable" for item in metrics)
                             or violations else None),
    }
    return ComparisonPreflight.model_validate({**report, "preflight_digest": compute_request_hash(report)}), (ref, cand)


def preflight_registered_pair(store, tenant_id, payload: ComparisonPreflightRequest) -> ComparisonPreflight:
    return prepare_registered_pair(store, tenant_id, payload)[0]

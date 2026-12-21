"""Frozen diagnostic sweep plans and cell measurements."""

from itertools import product
import json
from math import ceil, fsum, isfinite, sqrt
from random import Random
from statistics import median
from threading import Event, Thread
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator
import psutil

from backend.core.idempotency import compute_request_hash
from backend.core.intervention_experiments import InterventionBudget
from backend.core.investigations import ComparisonPlanSettings, Label, Prompt
from backend.core.forensics_adapter import classify_intervention_site
from backend.core.forensics_scoring import summarize_validation
from backend.schemas.entities import StrictModel


class SweepInput(StrictModel):
    id: Label
    group_id: Label
    prompt: Prompt
    donor_prompt: Prompt | None = None
    token_mapping: dict[int, Annotated[int, Field(strict=True, ge=0, le=4095)]] | None = None
    token_role: Label | None = None
    recipient_token_index: Annotated[int, Field(strict=True, ge=0, le=4095)] | None = None
    donor_token_index: Annotated[int, Field(strict=True, ge=0, le=4095)] | None = None
    target_token: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    foil_token: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    expected_token: Annotated[str, Field(min_length=1, max_length=128)] | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_fields(self, serialize):
        return {key: value for key, value in serialize(self).items() if key == "donor_prompt" or value is not None}


class DiagnosticMetric(StrictModel):
    name: Literal["next_token_probability", "candidate_margin", "sequence_log_probability", "sequence_contrast"]
    units: Literal["probability", "nats"]
    target_token: Annotated[str, Field(min_length=1, max_length=128)]
    foil_token: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    reduction: Literal["sum", "mean"] | None = None

    @model_validator(mode="after")
    def validate_metric(self):
        if self.units != ("probability" if self.name == "next_token_probability" else "nats"):
            raise ValueError("Metric units do not match the selected diagnostic score")
        needs_foil = self.name in {"candidate_margin", "sequence_contrast"}
        if bool(self.foil_token) != needs_foil or self.foil_token == self.target_token:
            raise ValueError("This metric requires its own distinct target and foil where applicable")
        if (self.name == "sequence_contrast") != bool(self.reduction):
            raise ValueError("Sequence contrast must specify sum or mean reduction")
        return self

    @model_serializer(mode="wrap")
    def preserve_legacy_fields(self, serialize):
        return {key: value for key, value in serialize(self).items() if value is not None}


class ValidationControls(StrictModel):
    random_layer: Annotated[int, Field(strict=True, ge=0, le=255)]
    random_component: Literal["residual", "attn", "mlp"]
    random_seed: Annotated[int, Field(strict=True, ge=0, le=2**32 - 1)] = 7
    restoration_epsilon: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 0.001
    bidirectional: bool = False
    sensitivity_scales: list[Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]] = Field(
        default_factory=list, max_length=10,
    )

    @model_serializer(mode="wrap")
    def preserve_legacy_controls(self, serialize):
        data = serialize(self)
        if not data.get("bidirectional"):
            data.pop("bidirectional", None)
        if not data.get("sensitivity_scales"):
            data.pop("sensitivity_scales", None)
        return data


class DiscoverySource(StrictModel):
    run_id: UUID
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    cell_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    artifact_digest: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    discovery_search_size: Annotated[int, Field(strict=True, ge=1)] | None = None
    selection_history: list[dict] | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_discovery(self, serialize):
        return {key: value for key, value in serialize(self).items() if value is not None}


class FrozenHypothesis(StrictModel):
    predicted_direction: Literal["increase", "decrease"]
    primary_site: Annotated[str, Field(min_length=1, max_length=64)]
    minimum_absolute_effect: Annotated[float, Field(ge=0.0, allow_inf_nan=False)] = 0.0
    stopping_rule: Literal["fixed_n_groups", "sequential_alpha_spending"] = "fixed_n_groups"
    planned_groups: Annotated[int, Field(strict=True, ge=1)] = 10
    alpha: Annotated[float, Field(gt=0.0, lt=1.0, allow_inf_nan=False)] = 0.05


class DatasetBinding(StrictModel):
    dataset_id: Label
    dataset_version: Annotated[int, Field(strict=True, ge=1)]
    dataset_digest: Label
    split: Literal["validation"] = "validation"
    sample_seed: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
    sample_ids: list[Label] = Field(min_length=1, max_length=20)
    template_id: Label | None = None
    template_version: Annotated[int, Field(strict=True, ge=1)] | None = None
    template_digest: Label | None = None
    analysis_role: Literal["sensitivity"] | None = None

    @model_serializer(mode="wrap")
    def preserve_primary_binding(self, serialize):
        data = serialize(self)
        if data.get("analysis_role") is None:
            data.pop("analysis_role", None)
        return data


class FollowUpRequest(StrictModel):
    cell_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    token_role: Label
    dataset_id: Label | None = None
    dataset_version: Annotated[int, Field(strict=True, ge=1)] | None = None
    template_id: Label | None = None
    template_version: Annotated[int, Field(strict=True, ge=1)] | None = None
    sample_seed: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)] = 7
    limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 10

    @model_validator(mode="after")
    def require_versions(self):
        if bool(self.dataset_id) != bool(self.dataset_version) or bool(self.template_id) != bool(self.template_version):
            raise ValueError("Dataset and template selections require an exact version")
        return self


class SweepSelection(StrictModel):
    kind: Literal["patch", "ablate", "inspect"]
    layers: list[Annotated[int, Field(strict=True, ge=0, le=255)]] = Field(min_length=1, max_length=64)
    positions: list[Annotated[int, Field(strict=True, ge=0, le=4095)]] = Field(min_length=1, max_length=64)
    components: list[Literal["residual", "attn", "mlp"]] = Field(min_length=1, max_length=3)
    donor_positions: dict[int, Annotated[int, Field(strict=True, ge=0, le=4095)]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_axes(self):
        if any(len(values) != len(set(values)) for values in (self.layers, self.positions, self.components)):
            raise ValueError("Sweep axes must contain distinct locations")
        if self.kind == "patch" and set(self.donor_positions) != set(self.positions):
            raise ValueError("A patch requires an explicit donor position for each selected position")
        if self.kind == "ablate" and self.donor_positions:
            raise ValueError("Ablation does not use donor positions")
        if self.kind == "inspect" and not self.donor_positions.keys() <= set(self.positions):
            raise ValueError("Inspection donor mappings must reference selected recipient positions")
        return self


class DiagnosticPlan(ComparisonPlanSettings):
    operation: Literal["diagnostic"]
    protocol_version: Literal["sweep-v1", "diagnostic-v2"] = "sweep-v1"
    mode: Literal["sweep", "inspection", "validation", "overhead"] = "sweep"
    inputs: list[SweepInput] = Field(min_length=1, max_length=20)
    selection: SweepSelection
    metric: DiagnosticMetric
    controls: ValidationControls | None = None
    discovery: DiscoverySource | None = None
    dataset: DatasetBinding | None = None
    frozen_hypothesis: FrozenHypothesis | None = None
    absolute_tolerance: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.001
    resource_limit: InterventionBudget

    @model_validator(mode="after")
    def validate_grid(self):
        if self.mode != "inspection" and any(bool(item.donor_prompt) != (self.selection.kind == "patch") for item in self.inputs):
            raise ValueError("Donor prompts are required for patching and omitted for ablation")
        if self.protocol_version == "sweep-v1" and (self.mode != "sweep" or self.metric.name != "next_token_probability"
                                                  or any(item.token_mapping is not None for item in self.inputs)):
            raise ValueError("Use diagnostic-v2 for inspection, validation or additional metrics and mappings")
        if (self.mode in {"inspection", "overhead"}) != (self.selection.kind == "inspect"):
            raise ValueError("The inspection operation requires an inspect selection")
        if self.mode == "overhead" and (len(self.inputs) != 1 or len(self.seeds) != 1
                or any(len(axis) != 1 for axis in (self.selection.layers, self.selection.positions, self.selection.components))
                or self.metric.name != "next_token_probability"):
            raise ValueError("Overhead measurement requires one frozen input, seed, token, and component")
        if self.mode == "validation" and (not self.controls or not self.discovery or not self.dataset):
            raise ValueError("Validation freezes a discovery source, dataset and matched control")
        if self.mode == "validation" and (self.selection.kind != "patch"
                or any(len(axis) != 1 for axis in (self.selection.layers, self.selection.components))
                or any(item.recipient_token_index is None or item.donor_token_index is None or not item.token_role
                       for item in self.inputs)):
            raise ValueError("Validation requires one frozen component and layer and explicit aligned token roles")
        if self.mode != "validation" and (self.controls or self.discovery or self.dataset):
            raise ValueError("Only validation plans declare discovery and matched control")
        for item in self.inputs:
            if item.token_mapping is not None and (not item.donor_prompt or (
                set(item.token_mapping) != set(self.selection.positions) if self.selection.kind == "patch"
                else not item.token_mapping.keys() <= set(self.selection.positions)
            )):
                raise ValueError("Token mappings require a donor prompt and matching recipient positions")
            if self.selection.kind == "inspect" and self.selection.donor_positions and not item.donor_prompt:
                raise ValueError("Inspection donor positions require a donor prompt")
        if len(self.inputs) * len(self.seeds) * len(self.selection.layers) * len(self.selection.positions) * len(self.selection.components) > 384:
            raise ValueError("The sweep exceeds the 384-cell limit")
        return self

    @model_serializer(mode="wrap")
    def preserve_version_defaults(self, serialize):
        data = serialize(self)
        if self.protocol_version == "sweep-v1":
            data.pop("mode", None)
        return {key: value for key, value in data.items()
                if key not in {"controls", "discovery", "dataset", "frozen_hypothesis", "runtime_fingerprint"} or value is not None}


def planned_sweep_cells(plan: DiagnosticPlan) -> list[dict]:
    selection = plan.selection
    cells = []
    for example, (repetition, seed), component, layer, token_index in product(
        plan.inputs, enumerate(plan.seeds, start=1), selection.components, selection.layers, selection.positions,
    ):
        mapping = example.token_mapping if example.token_mapping is not None else selection.donor_positions
        if plan.mode == "validation":
            token_index = example.recipient_token_index
            mapping = {token_index: example.donor_token_index}
        locator = {"input_id": example.id, "group_id": example.group_id, "repetition": repetition, "seed": seed,
                   "component": component, "layer": layer, "token_index": token_index,
                   "donor_token_index": mapping.get(token_index)}
        cells.append({"cell_id": compute_request_hash(locator), **locator})
    return cells


def validation_plan(source, cell, token_role, sample, template=None):
    previous = source["plan"]
    discovered_groups = {item["group_id"] for item in previous["inputs"]}
    discovered_prompts = {item[key] for item in previous["inputs"] for key in ("prompt", "donor_prompt") if item.get(key)}
    items = []
    foil_required = previous["metric"]["name"] in {"candidate_margin", "sequence_contrast"}
    for row in sample["items"]:
        if (row.get("split") != "validation" or not row.get("group_id") or row["group_id"] in discovered_groups
                or row["prompt"] in discovered_prompts or row.get("patch_prompt") in discovered_prompts):
            raise ValueError("Validation inputs must use untouched, explicitly identified groups")
        if (row.get("token_role") != token_role or row.get("recipient_token_index") is None
                or row.get("donor_token_index") is None or not row.get("patch_prompt")
                or not row.get("expected_output") or not row.get("target_token") or (foil_required and not row.get("foil_token"))):
            raise ValueError("Validation examples require labels, candidate strings and explicit token-role positions")
        items.append({"id": row["item_id"], "group_id": row["group_id"], "prompt": row["prompt"],
                      "donor_prompt": row["patch_prompt"], "token_role": token_role,
                      "recipient_token_index": row["recipient_token_index"], "donor_token_index": row["donor_token_index"],
                      "target_token": row["target_token"], **({"foil_token": row["foil_token"]} if foil_required else {})})
    if not items:
        raise ValueError("The selected validation split has no eligible examples")
    if template and (template.get("mode") != "white_box" or template.get("kind") != "intervention"):
        raise ValueError("Validation requires a white-box intervention template")
    parameters = (template or {}).get("parameters", {})
    sensitivity = parameters.get("analysis_role") == "sensitivity"
    if sensitivity and parameters.get("random_seed", 7) == 7 and parameters.get("restoration_epsilon", 0.001) == 0.001:
        raise ValueError("A sensitivity template must vary the frozen control seed or restoration epsilon")
    source_cells = source.get("diagnostic", {}).get("cells", []) if isinstance(source.get("diagnostic"), dict) else []
    ranked_history = [
        {
            "cell_id": row["cell_id"],
            "component": row.get("component"),
            "layer": row.get("layer"),
            "token_index": row.get("token_index"),
            "delta": row.get("delta"),
            "trivial_output_restoration": row.get("trivial_output_restoration"),
            "selected": row["cell_id"] == cell["cell_id"],
        }
        for row in sorted(
            [c for c in source_cells if isinstance(c.get("delta"), (int, float))],
            key=lambda item: abs(item["delta"]),
            reverse=True,
        )[:5]
    ]
    predicted_dir = (
        previous["expected_direction"] if previous["expected_direction"] in {"increase", "decrease"}
        else "increase" if cell["delta"] >= 0 else "decrease"
    )
    return DiagnosticPlan.model_validate({
        "operation": "diagnostic", "protocol_version": "diagnostic-v2", "mode": "validation",
        "input_set_version": sample["content_digest"], "expected_direction": predicted_dir,
        "inputs": items, "metric": previous["metric"],
        "absolute_tolerance": previous["absolute_tolerance"],
        "selection": {"kind": "patch", "layers": [cell["layer"]], "positions": [cell["token_index"]],
                      "components": [cell["component"]], "donor_positions": {cell["token_index"]: cell["donor_token_index"]}},
        "controls": {"random_layer": cell["layer"], "random_component": cell["component"],
                     "random_seed": parameters.get("random_seed", 7),
                     "restoration_epsilon": parameters.get("restoration_epsilon", 0.001)},
        "discovery": {"run_id": source["run_id"], "plan_version": source["plan_version"],
                      "cell_id": cell["cell_id"], "artifact_digest": cell["artifact_digest"],
                      **({"discovery_search_size": len(source_cells)} if source_cells else {}),
                      **({"selection_history": ranked_history} if ranked_history else {})},
        "dataset": {"dataset_id": sample["dataset_id"], "dataset_version": sample["version"],
                    "dataset_digest": sample["content_digest"], "sample_seed": sample["seed"],
                    "sample_ids": [item["id"] for item in items],
                    **({"analysis_role": "sensitivity"} if sensitivity else {}),
                    **({"template_id": template["template_id"], "template_version": template["version"],
                        "template_digest": template["content_digest"]} if template else {})},
        "frozen_hypothesis": {
            "predicted_direction": predicted_dir,
            "primary_site": f"{cell['component']}:{cell['layer']}",
            "minimum_absolute_effect": parameters.get("minimum_absolute_effect", 0.0),
            "stopping_rule": parameters.get("stopping_rule", "fixed_n_groups"),
            "planned_groups": len({item["group_id"] for item in items}),
            "alpha": parameters.get("alpha", 0.05),
        },
        "resource_limit": parameters.get("resource_limit", previous["resource_limit"]),
        "seeds": previous["seeds"], "repetitions": previous["repetitions"],
    })


def collect_sweep(service, tenant, run, plan, record):
    snapshot = run["target"]
    target = (service.target(tenant, snapshot["target_id"]) if plan.mode == "inspection" else
              service.intervention_target(tenant, snapshot["target_id"]))
    if plan.mode == "inspection" and not target.supports_capture:
        raise PermissionError("Current target policy does not permit inspection")
    if (target.model_id, target.revision) != (snapshot["model_id"], snapshot["requested_revision"]):
        raise ValueError("The frozen sweep checkpoint is unavailable")
    cells = planned_sweep_cells(plan)
    checkpoint = None
    private_inputs = bool(run["plan"].get("_private_inputs_digest"))
    for example in plan.inputs:
        if checkpoint is not None and callable(getattr(checkpoint, "set_inputs", None)):
            checkpoint.set_inputs(prompt=example.prompt, patch_prompt=example.donor_prompt)
        else:
            checkpoint = target.adapter_factory(prompt=example.prompt, patch_prompt=example.donor_prompt)
        if (checkpoint.model_id, checkpoint.revision) != (target.model_id, target.revision):
            raise ValueError("The observed checkpoint differs from the frozen sweep")
        try:
            describe = callable(getattr(checkpoint, "describe_architecture", None))
            architecture = checkpoint.describe_architecture() if describe else None
            input_metadata = None
            if describe:
                input_metadata = {"omission_reason": "Token IDs and text derive from protected worker inputs."} if (
                    private_inputs
                ) else checkpoint.describe_inputs()
            first_cell = True
            metric = {"metric": plan.metric.name, "foil_token": plan.metric.foil_token,
                      "reduction": plan.metric.reduction} if plan.protocol_version == "diagnostic-v2" else {}
            execute = checkpoint.executor(target_token=plan.metric.target_token, **metric) if plan.mode in {"sweep", "overhead"} else None
            baseline = {}
            for cell in cells:
                if cell["input_id"] != example.id:
                    continue
                seed = cell["seed"]
                site = {key: cell[key] for key in ("component", "layer", "token_index")}
                measurement = {**cell, "observed_revision": checkpoint.revision,
                               "metric": plan.metric.model_dump(mode="json"), "scores": {}, "status": "completed"}
                if first_cell:
                    measurement.update(architecture=architecture, inputs=input_metadata)
                    first_cell = False
                scores = measurement["scores"]
                try:
                    if plan.mode == "overhead":
                        measurement["overhead"] = measure_overhead(execute, cell)
                    elif plan.mode == "validation":
                        measurement.update(_matched_validation(checkpoint, plan, example, cell))
                    elif plan.mode == "inspection":
                        captured = checkpoint.capture(layers=[cell["layer"]], token_indices=[cell["token_index"]],
                                                      component=cell["component"])
                        vector = captured[f"layer.{cell['layer']}"][0]
                        measurement["activation_summary"] = {"element_count": len(vector),
                            "mean": fsum(vector) / len(vector), "min": min(vector), "max": max(vector),
                            "l2_norm": sqrt(fsum(value ** 2 for value in vector)), "units": "activation"}
                        if not private_inputs:
                            measurement["selected_tokens"] = checkpoint.describe_selection(cell["token_index"], None)
                        if cell["component"] == "residual" and not private_inputs:
                            measurement["prediction"] = checkpoint.inspect_prediction(
                                layer=cell["layer"], position=cell["token_index"], candidate=plan.metric.target_token,
                            )
                            prediction = measurement["prediction"]
                            if example.expected_token and prediction.get("top_k"):
                                expected_ids = checkpoint.tokenizer.encode(example.expected_token, add_special_tokens=False)
                                if len(expected_ids) == 1 and checkpoint.tokenizer.encode(
                                    example.prompt + example.expected_token, add_special_tokens=False,
                                ) == checkpoint.tokens[0].tolist() + expected_ids:
                                    prediction["label"] = {"id": expected_ids[0], "text": example.expected_token,
                                                           "matched": prediction["top_k"][0]["id"] == expected_ids[0]}
                        if cell["component"] == "attn":
                            measurement["attention"] = checkpoint.inspect_attention(
                                layer=cell["layer"], position=cell["token_index"],
                            )
                        if cell["donor_token_index"] is not None:
                            try:
                                checkpoint.set_inputs(prompt=example.donor_prompt)
                                donor = checkpoint.capture(layers=[cell["layer"]], token_indices=[cell["donor_token_index"]],
                                                           component=cell["component"])[f"layer.{cell['layer']}"][0]
                                measurement["donor_activation_summary"] = {"element_count": len(donor),
                                    "mean": fsum(donor) / len(donor), "min": min(donor), "max": max(donor),
                                    "l2_norm": sqrt(fsum(value ** 2 for value in donor)), "units": "activation"}
                            finally:
                                checkpoint.set_inputs(prompt=example.prompt, patch_prompt=example.donor_prompt)
                    else:
                        if seed not in baseline:
                            baseline[seed] = execute(seed=seed, intervention=None)
                        variants = {"baseline": baseline[seed], "sham": execute(seed=seed, intervention={**site, "kind": "sham"}),
                                    "intervention": execute(seed=seed, intervention={
                                        **site, "kind": plan.selection.kind,
                                        **({"donor_token_index": cell["donor_token_index"]} if plan.selection.kind == "patch" else {}),
                                    })}
                        scores.update({name: value["score"] for name, value in variants.items()})
                        if not all(type(value) in {int, float} and isfinite(value) for value in scores.values()):
                            raise ValueError("Invalid diagnostic score")
                        measurement["delta"] = scores["intervention"] - scores["baseline"]
                        measurement["sham_effect"] = scores["sham"] - scores["baseline"]
                        measurement["control_passed"] = abs(measurement["sham_effect"]) <= plan.absolute_tolerance
                        num_layers = len(checkpoint._blocks()) if hasattr(checkpoint, "_blocks") else None
                        prompt_len = int(checkpoint.tokens.shape[1]) if hasattr(checkpoint, "tokens") else None
                        measurement.update(classify_intervention_site(
                            layer=cell["layer"], num_layers=num_layers,
                            token_index=cell["token_index"], prompt_len=prompt_len,
                            component=cell["component"],
                        ))
                        if plan.protocol_version == "diagnostic-v2":
                            fields = {"token_count", "per_token_log_probs", "target_score", "foil_score", "foil_token_count",
                                      "foil_per_token_log_probs"}
                            measurement["score_details"] = {name: {key: value for key, value in arm.items() if key in fields}
                                                            for name, arm in variants.items()}
                except (ArithmeticError, ValueError, RuntimeError):
                    measurement.update(status="excluded", reason="The selected cell could not be scored.",
                                       scores={key: value for key, value in scores.items()
                                               if type(value) in {int, float} and isfinite(value)})
                finally:
                    checkpoint.clear_hooks()
                record(measurement)
        finally:
            checkpoint.clear_hooks()


def _matched_positions(recipient, donor, cell):
    pairs = set()
    for aligned in (zip(recipient, donor), zip(reversed(recipient), reversed(donor))):
        for left, right in aligned:
            if left["id"] != right["id"]:
                break
            if (not left["special"] and not right["special"] and left["position"] != cell["token_index"]
                    and right["position"] != cell["donor_token_index"]):
                pairs.add((left["position"], right["position"]))
    return sorted(pairs)


def _matched_validation(checkpoint, plan, example, cell):
    started = monotonic()
    tokens = checkpoint.describe_inputs()
    recipient, donor = tokens["recipient"], tokens["donor"] or []
    position, donor_position = cell["token_index"], cell["donor_token_index"]
    if (position >= len(recipient) or donor_position >= len(donor) or recipient[position]["special"]
            or donor[donor_position]["special"]):
        return {"status": "excluded", "exclusion_reason": "invalid_token_role_alignment"}
    pool = _matched_positions(recipient, donor, cell)
    if not pool:
        return {"status": "excluded", "exclusion_reason": "missing_matched_random_control"}
    rng = Random(f"{plan.controls.random_seed}:{example.id}")
    random_position, random_donor = rng.choice(pool)
    metric = {"target_token": example.target_token, "foil_token": example.foil_token,
              "metric": plan.metric.name, "reduction": plan.metric.reduction}
    seed = cell["seed"]
    site = {"layer": cell["layer"], "component": cell["component"], "token_index": position}
    arms = {}
    reverse_patching = None
    sensitivity_curve = None
    monotonic_sensitivity = None
    try:
        checkpoint.set_inputs(prompt=example.donor_prompt)
        arms["clean"] = checkpoint.executor(**metric)(seed=seed, intervention=None)
        if plan.controls and plan.controls.bidirectional:
            checkpoint.set_inputs(prompt=example.donor_prompt, patch_prompt=example.prompt)
            rev_out = checkpoint.executor(**metric)(seed=seed, intervention={
                "layer": cell["layer"], "component": cell["component"],
                "token_index": donor_position, "kind": "patch", "donor_token_index": position,
            })
            rev_score = rev_out["score"]
            reverse_effect = rev_score - arms["clean"]["score"]
            reverse_patching = {
                "reverse_score": rev_score,
                "clean_score": arms["clean"]["score"],
                "reverse_effect": reverse_effect,
            }
        checkpoint.set_inputs(prompt=example.prompt, patch_prompt=example.donor_prompt)
        execute = checkpoint.executor(**metric)
        arms["changed"] = execute(seed=seed, intervention=None)
        arms["sham"] = execute(seed=seed, intervention={**site, "kind": "sham"})
        arms["patched"] = execute(seed=seed, intervention={**site, "kind": "patch", "donor_token_index": donor_position})
        arms["random_control"] = execute(seed=seed, intervention={
            **site, "kind": "patch", "token_index": random_position, "donor_token_index": random_donor,
        })
        if plan.controls and plan.controls.sensitivity_scales:
            curve = []
            for scale in sorted(plan.controls.sensitivity_scales):
                scaled = execute(seed=seed, intervention={
                    **site, "kind": "patch", "donor_token_index": donor_position, "scale": scale,
                })
                curve.append({
                    "scale": scale,
                    "score": scaled["score"],
                    "delta": scaled["score"] - arms["changed"]["score"],
                })
            sensitivity_curve = curve
            deltas = [item["delta"] for item in curve]
            if plan.expected_direction == "increase":
                monotonic_sensitivity = all(deltas[i] <= deltas[i + 1] + 1e-6 for i in range(len(deltas) - 1))
            else:
                monotonic_sensitivity = all(deltas[i] >= deltas[i + 1] - 1e-6 for i in range(len(deltas) - 1))
    except (ArithmeticError, ValueError, RuntimeError):
        return {"status": "excluded", "exclusion_reason": "unavailable_arm",
                "scores": {key: arm["score"] for key, arm in arms.items() if isfinite(arm["score"])}}
    finally:
        checkpoint.set_inputs(prompt=example.prompt, patch_prompt=example.donor_prompt)
    scores = {key: arm["score"] for key, arm in arms.items()}
    if any(not isfinite(score) for score in scores.values()):
        return {"status": "excluded", "exclusion_reason": "invalid_arm_score"}
    sham_effect = scores["sham"] - scores["changed"]
    passed = abs(sham_effect) <= plan.absolute_tolerance
    num_layers = len(checkpoint._blocks()) if hasattr(checkpoint, "_blocks") else None
    prompt_len = len(recipient)
    site_class = classify_intervention_site(
        layer=cell["layer"], num_layers=num_layers,
        token_index=position, prompt_len=prompt_len,
        component=cell["component"],
    )
    control_causally_reachable = not (
        num_layers is not None and cell["layer"] == num_layers - 1 and random_position < prompt_len - 1
    )
    control_comparability = "causally_comparable" if control_causally_reachable else "non_causal_control"
    epsilon = plan.controls.restoration_epsilon if plan.controls else 0.001
    output_state_overwrite_suspect = (
        abs(scores["patched"] - scores["clean"]) <= 1e-6
        and abs(scores["random_control"] - scores["changed"]) <= 1e-6
        and abs(scores["clean"] - scores["changed"]) > epsilon
    )
    if reverse_patching is not None:
        fwd_delta = scores["patched"] - scores["changed"]
        rev_delta = reverse_patching["reverse_effect"]
        if plan.expected_direction == "increase":
            reverse_patching["bidirectional_consistent"] = fwd_delta > 0 and rev_delta < 0
        else:
            reverse_patching["bidirectional_consistent"] = fwd_delta < 0 and rev_delta > 0
    payload = {"scores": scores, "delta": scores["patched"] - scores["changed"], "sham_effect": sham_effect,
            "control_passed": passed, "status": "completed" if passed else "excluded",
            "exclusion_reason": None if passed else "sham_outside_tolerance",
            "metric": {**plan.metric.model_dump(mode="json"), "target_token": example.target_token, "foil_token": example.foil_token},
            "token_role": example.token_role, "duration_ms": (monotonic() - started) * 1000,
            "control_mapping": {"recipient": random_position, "donor": random_donor, "pool_size": len(pool),
                                "seed": plan.controls.random_seed,
                                "control_causally_reachable": control_causally_reachable,
                                "control_comparability": control_comparability},
            "control_causally_reachable": control_causally_reachable,
            "control_comparability": control_comparability,
            "output_state_overwrite_suspect": output_state_overwrite_suspect,
            **site_class,
            "hook_cleanup": checkpoint.verify_cleanup(),
            "score_details": {key: {name: arm[name] for name in ("token_count", "per_token_log_probs", "foil_token_count",
                                                                 "foil_per_token_log_probs") if name in arm}
                              for key, arm in arms.items()}}
    if reverse_patching is not None:
        payload["reverse_patching"] = reverse_patching
    if sensitivity_curve is not None:
        payload["sensitivity_curve"] = sensitivity_curve
        payload["monotonic_sensitivity"] = monotonic_sensitivity
    return payload


def validation_result(plan, measurements):
    source_site = f"{plan.selection.components[0]}:{plan.selection.layers[0]}"
    num_comparisons = (plan.discovery.discovery_search_size or 1) if plan.discovery else 1
    alpha = plan.frozen_hypothesis.alpha if plan.frozen_hypothesis else 0.05
    return summarize_validation(
        [{**item, "site_id": f"{item['component']}:{item['layer']}"} for item in measurements],
        site_id=source_site, sham_tolerance=plan.absolute_tolerance,
        epsilon=plan.controls.restoration_epsilon, direction=plan.expected_direction,
        num_comparisons=num_comparisons, alpha=alpha,
        capital_controls=any(item.get("capital_reference_freeze") for item in measurements),
    )


def measure_overhead(execute, cell):
    site = {key: cell[key] for key in ("component", "layer", "token_index")}
    arms = {"baseline": None, "instrumented": {**site, "kind": "sham"}}
    for _ in range(5):
        for intervention in arms.values():
            execute(seed=cell["seed"], intervention=intervention)

    process = psutil.Process()
    values = []
    for index in range(30):
        pair = {}
        order = tuple(arms) if index % 2 == 0 else tuple(reversed(arms))
        for label in order:
            stopped = Event()
            rss = [process.memory_info().rss]

            def sample():
                while not stopped.wait(0.01):
                    rss.append(process.memory_info().rss)

            monitor = Thread(target=sample, daemon=True)
            monitor.start()
            started = monotonic()
            try:
                result = execute(seed=cell["seed"], intervention=arms[label])
                elapsed = (monotonic() - started) * 1000
            finally:
                stopped.set()
                monitor.join()
            rss.append(process.memory_info().rss)
            pair[label] = {"latency_ms": elapsed, "sampled_peak_process_bytes": max(rss), "score": result["score"]}
        values.append({"order": list(order), **pair})
    return {"warmups_per_arm": 5, "pairs": values, "peak_cuda_bytes": None, "process_memory_sampling_seconds": 0.01}


def summarize_overhead(overhead):
    pairs = overhead["pairs"]
    delta = sorted(row["instrumented"]["latency_ms"] - row["baseline"]["latency_ms"] for row in pairs)
    return {"eligible_pairs": len(pairs), "warmups_per_arm": overhead["warmups_per_arm"],
            "median_latency_delta_ms": median(delta), "p95_latency_delta_ms": delta[ceil(0.95 * len(delta)) - 1],
            "peak_process_bytes": {arm: max(row[arm]["sampled_peak_process_bytes"] for row in pairs)
                                   for arm in ("baseline", "instrumented")}, "peak_cuda_bytes": None,
            "control_max_score_difference": max(abs(row["instrumented"]["score"] - row["baseline"]["score"]) for row in pairs)}


def retained_collector_reports(run: dict, cells: list[dict]) -> list[dict]:
    """Distinguish live measurement scope from full method support."""
    mode = run["plan"].get("mode", "sweep")
    available = [item for item in cells if item.get("availability") == "available"]

    def evidence(items):
        return [{key: row[key] for key in ("cell_id", "artifact_id", "artifact_digest")} for row in items]

    if mode == "validation":
        plan = DiagnosticPlan.model_validate(run["plan"])
        reconstructed = [item if item.get("availability") == "available" else {
            **item, "scores": {}, "exclusion_reason": item.get("availability", item["status"]),
        } for item in cells]
        summary = validation_result(plan, reconstructed)
        return [{"method": "MI1", "scope": "matched_restoration", "support_status": "scoped_measurement",
                 "analysis_role": plan.dataset.analysis_role or "primary",
                 "model_outcome": summary["outcome"], "evaluator_valid": summary["eligible_groups"] > 0,
                 "coverage": {"eligible_groups": summary["eligible_groups"], "planned_groups": summary["planned_groups"]},
                 "missing_protocol_coverage": ["circuit_only", "circuit_ablated", "matched_random_ablation"],
                 "measurements": summary, "evidence_refs": evidence(available)}]
    if mode == "inspection":
        projections = [cell for cell in available if cell.get("prediction", {}).get("final_parity", {}).get("valid")]
        labeled = [cell["prediction"]["label"] for cell in projections if cell["prediction"].get("label")]
        return [{"method": "MI3", "scope": "prediction_trajectory", "support_status": "scoped_measurement",
                 "model_outcome": None, "evaluator_valid": bool(projections),
                 "coverage": {"projected_positions": len(projections),
                              "planned_positions": sum(cell["component"] == "residual" for cell in cells),
                              "labeled_positions": len(labeled)},
                 "labeled_accuracy": fsum(item["matched"] for item in labeled) / len(labeled) if labeled else None,
                 "missing_protocol_coverage": ["held_out_early_exit"] + ([] if labeled else ["labeled_accuracy"]),
                 "measurements": [cell["prediction"] for cell in projections], "evidence_refs": evidence(projections)}]
    if mode == "overhead":
        measured = [cell for cell in available if cell.get("overhead", {}).get("pairs")]
        summary = summarize_overhead(measured[0]["overhead"]) if measured else None
        return [{"method": "DX1", "scope": "matched_cpu_sham_overhead", "support_status": "scoped_measurement",
                 "model_outcome": None, "evaluator_valid": bool(summary and summary["eligible_pairs"] == 30
                    and summary["control_max_score_difference"] <= run["plan"]["absolute_tolerance"]),
                 "coverage": {"eligible_pairs": summary["eligible_pairs"] if summary else 0, "planned_pairs": 30},
                 "missing_protocol_coverage": ["cuda"], "measurements": summary, "evidence_refs": evidence(measured)}]
    return []


def compare_diagnostic_runs(source, rerun, read_artifact):
    if (not source or source["status"] != "succeeded" or rerun["status"] != "succeeded"
            or rerun.get("source_run_id") != source["run_id"] or source["target"] != rerun["target"]
            or source["plan_version"] != rerun["plan_version"] or source["plan"] != rerun["plan"]):
        return {"status": "unavailable", "reason": "The rerun does not match a completed frozen source."}
    arms_by_run = []
    for run in (source, rerun):
        manifests = {ref["id"]: ref for ref in run.get("artifacts", [])}
        scores = {}
        for row in run["diagnostic"]["results"]:
            ref = manifests.get(row["artifact_id"])
            if not ref or ref["digest"] != row["artifact_digest"]:
                continue
            state, raw = read_artifact(ref)
            if state != "available" or raw is None:
                continue
            measured = json.loads(raw)
            if measured.get("control_passed") is not True or measured["observed_revision"] != run["target"]["requested_revision"]:
                continue
            scores[row["cell_id"]] = measured["scores"]
        arms_by_run.append(scores)
    original, repeated = arms_by_run
    differences, missing = [], []
    tolerance = source["plan"]["absolute_tolerance"]
    for cell in source["diagnostic"]["planned"]:
        cell_id = cell["cell_id"]
        if cell_id not in original or cell_id not in repeated or original[cell_id].keys() != repeated[cell_id].keys():
            missing.append(cell_id)
            continue
        for arm, score in original[cell_id].items():
            actual = repeated[cell_id][arm]
            delta = actual - score
            differences.append({"cell_id": cell_id, "condition": arm, "source": score, "rerun": actual,
                                "delta": delta, "within_tolerance": abs(delta) <= tolerance})
    mismatch = next((item for item in differences if not item["within_tolerance"]), None)
    return {"status": "unavailable" if missing or not differences else "different" if mismatch else "reproduced",
            "source_run_id": source["run_id"], "rerun_id": rerun["run_id"], "absolute_tolerance": tolerance,
            "independent_actor": source.get("submitted_by") != rerun.get("submitted_by"),
            "arms": differences, "missing_cells": missing, "first_divergent_arm": mismatch,
            "maximum_absolute_difference": max((abs(item["delta"]) for item in differences), default=None)}

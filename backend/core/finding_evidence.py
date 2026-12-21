"""Resolve immutable finding citations against retained investigation evidence."""

import json
from math import isfinite
from typing import Callable

from pydantic import ValidationError

from backend.core.paired_inference_results import CapitalArmScores
from backend.schemas.entities import Finding, FindingClaim


class FindingEvidenceError(ValueError):
    """A citation does not identify the declared measurement."""


def resolve_diagnostic_claim(finding, claim, run, read_artifact, *, validating=False):
    response = {"id": claim.id, "statement": claim.statement, "run_id": str(claim.run_id),
                "plan_version": claim.plan_version, "measurements": []}
    if not run:
        if validating:
            raise FindingEvidenceError("Cited diagnostic run does not belong to the investigation")
        response["evidence_assessment"] = assess_evidence(None, claim_kind=finding.claim_kind)
        return response
    target = run["target"]
    if (run.get("operation") != "diagnostic" or run["plan_version"] != claim.plan_version
            or target["requested_revision"] != finding.target_version or finding.access_mode != target["access_mode"]
            or run["status"] in {"queued", "running"}):
        raise FindingEvidenceError("Cited diagnostic does not match the checkpoint and frozen plan")
    manifests = {item["id"]: item for item in run.get("artifacts", [])}
    cells = {row["cell_id"]: row for row in run["diagnostic"]["results"]}
    response.update(run_url=run["status_url"], trace_url=run.get("trace_url"), target=target,
                    discovery=run["plan"].get("discovery"))
    for citation in claim.diagnostic_cells:
        cell = cells.get(citation.cell_id, {})
        ref = manifests.get(cell.get("artifact_id"), {})
        if ref.get("digest") != citation.artifact_digest or cell.get("artifact_digest") != citation.artifact_digest:
            state, raw = "missing" if not ref else "digest_mismatch", None
        else:
            state, raw = read_artifact(ref)
        if validating and state != "available":
            raise FindingEvidenceError("Cited diagnostic evidence is unavailable")
        response["measurements"].append({**citation.model_dump(mode="json"), "availability": state,
                                         "diagnostic_cell": json.loads(raw) if raw else None})
    valid = {row["cell_id"] for row in response["measurements"] if row["availability"] == "available"}
    assessment = assess_evidence(run, read_artifact, cell_ids=valid, claim_kind=finding.claim_kind)
    response["evidence_assessment"] = assessment
    if validating and finding.claim_kind == "mechanism_hypothesis" and (
        run["plan"].get("mode") != "validation" or assessment["level"] != "L3"
        or assessment["coverage"]["tested_pairs"] != len(claim.diagnostic_cells)
    ):
        raise FindingEvidenceError("A diagnostic mechanism claim requires retained matched validation arms")
    if finding.claim_kind == "mechanism_hypothesis" and finding.interpretation == "supported":
        coverage = assess_evidence(run, read_artifact)["coverage"]
        if (run.get("validation_result", {}).get("outcome") != "supported"
                or run["plan"].get("dataset", {}).get("analysis_role") == "sensitivity"
                or coverage["selected"] != coverage["tested_pairs"]):
            if validating:
                raise FindingEvidenceError("A supported direction requires the complete retained primary validation")
            assessment["reasons"].append("The complete primary validation is unavailable for the directional claim.")
    return response


def observation_key(row: dict) -> tuple:
    return (row["input_id"], row["repetition"], row["seed"], row["condition"])


def _build_epistemic_status(
    *,
    run: dict | None,
    level: str | None,
    tested: list[dict],
    trivial_output_detected: bool,
    reviews: list[dict] | None = None,
    reproduction: dict | None = None,
) -> dict:
    """Separate intervention support, statistical replication, independent reproduction, and reviewer approval."""
    plan = (run or {}).get("plan") or {}
    validation = (run or {}).get("validation_result") or {}
    mode = plan.get("mode")

    if trivial_output_detected and not tested:
        intervention_support = "output_restoration_only"
    elif level == "L3" and mode == "validation":
        if validation.get("mechanism_supported") is True or (
            validation.get("outcome") == "supported" and not trivial_output_detected
        ):
            intervention_support = "causal_mechanism_supported"
        elif validation.get("outcome") == "contradicted":
            intervention_support = "contradicted"
        elif validation.get("outcome") == "inconclusive":
            intervention_support = "inconclusive"
        else:
            intervention_support = "sham_passed_single"
    elif level == "L3":
        intervention_support = "sham_passed_single"
    elif validation.get("outcome") == "contradicted":
        intervention_support = "contradicted"
    elif validation.get("outcome") == "inconclusive":
        intervention_support = "inconclusive"
    else:
        intervention_support = "none"

    if validation:
        eligible = validation.get("eligible_groups", 0)
        outcome = validation.get("outcome")
        if outcome == "supported" and eligible >= 10:
            statistical_replication = "replicated"
        elif outcome in {"inconclusive", "contradicted"} and eligible >= 10:
            statistical_replication = "null_or_mixed"
        else:
            statistical_replication = "underpowered"
    elif (run or {}).get("operation") == "diagnostic" and mode == "sweep":
        statistical_replication = "single_input_discovery"
    else:
        statistical_replication = "not_applicable"

    repro = reproduction or (run or {}).get("reproduction") or {}
    if repro.get("within_tolerance") is True and repro.get("independent_actor") is True:
        independent_reproduction = "reproduced"
    elif repro.get("within_tolerance") is False:
        independent_reproduction = "divergent"
    elif repro.get("missing_measurements") or repro.get("expired"):
        independent_reproduction = "unavailable"
    else:
        independent_reproduction = "pending"

    review_list = reviews if reviews is not None else ((run or {}).get("reviews") or [])
    decisions = {item.get("decision") for item in review_list if isinstance(item, dict)}
    if "disagree" in decisions or "disagreed" in decisions:
        reviewer_approval = "disagreed"
    elif "agree" in decisions or "approved" in decisions:
        reviewer_approval = "approved"
    elif "expired" in decisions:
        reviewer_approval = "expired"
    else:
        reviewer_approval = "pending"

    return {
        "intervention_support": intervention_support,
        "statistical_replication": statistical_replication,
        "independent_reproduction": independent_reproduction,
        "reviewer_approval": reviewer_approval,
    }


def assess_evidence(run: dict | None, read_artifact=None, *, citations=None,
                    capture=None, claim_kind="observation", cell_ids=None,
                    reviews=None, reproduction=None) -> dict:
    """Classify retained measurements and expose why stronger claims are unavailable."""
    rows = {observation_key(row): row for row in (run or {}).get("observations", [])}
    manifests = {item["id"]: item for item in (run or {}).get("artifacts", [])}
    citations_by_key = {observation_key(item): item for item in citations or []}
    selected = (list(rows.items()) if citations is None else
                [(key, rows.get(key, {})) for key in citations_by_key])
    missing, verified, grouped = [], [], {}
    reasons = []
    trivial_output_detected = False
    revision = (run or {}).get("target", {}).get("requested_revision")
    level = None
    for key, row in selected:
        ref = manifests.get(row.get("artifact_id"))
        citation = citations_by_key.get(key)
        if ref is None or ref["redaction_class"] not in {"model_text", "intervention_score"}:
            state, content = "missing", None
        elif citation and citation["artifact_digest"] != ref["digest"]:
            state, content = "digest_mismatch", None
        else:
            state, content = read_artifact(ref)
        locator = dict(zip(("input_id", "repetition", "seed", "condition"), key))
        if state != "available" or content is None:
            missing.append({**locator, "status": state})
            continue
        payload = json.loads(content)
        verified.append({**locator, "artifact_digest": ref["digest"]})
        level = level or "L0"
        matching_checkpoint = bool(revision and row.get("observed_revision") == revision)
        if matching_checkpoint and payload.get("activation_summaries"):
            level = "L2"
        score = row.get("score")
        if (ref["redaction_class"] == "intervention_score" and matching_checkpoint
                and row.get("collection_status") == "collected"
                and row.get("hook_cleanup", {}).get("forward_hooks_restored") is not False
                and isinstance(score, (int, float)) and isfinite(score)
                and (payload.get("output") or {}).get("score") == score):
            grouped.setdefault(key[:3], {})[key[3]] = row

    tested = []
    if run and run.get("operation") == "intervention":
        plan = run["plan"]
        examples = {item["id"]: item for item in plan["inputs"]}
        for (input_id, repetition, seed), arms in grouped.items():
            if set(arms) != {"baseline", "sham", "intervention"} or input_id not in examples:
                continue
            if (any(row.get("layer") != plan["intervention"]["layer"]
                    or row.get("token_alignment") != examples[input_id]["token_alignment"] for row in arms.values())
                    or abs(arms["sham"]["score"] - arms["baseline"]["score"]) > plan["absolute_tolerance"]):
                continue
            tested.append({"input_id": input_id, "repetition": repetition, "seed": seed})
        if tested:
            level = "L3"
        else:
            reasons.append("No complete retained intervention at the declared checkpoint and site passed its matched sham.")
    if capture and capture.get("model_id") and capture.get("model_revision") and capture.get("summaries"):
        level = "L2"
        verified.append({key: capture[key] for key in ("model_id", "model_revision")})
    diagnostic = (run or {}).get("diagnostic") or {}
    planned_cells = diagnostic.get("planned", [])
    if cell_ids is not None:
        planned_cells = [item for item in planned_cells if item["cell_id"] in cell_ids]
    if citations is None and planned_cells:
        results = {row["cell_id"]: row for row in diagnostic.get("results", [])}
        for locator in planned_cells:
            result = results.get(locator["cell_id"], {})
            ref = manifests.get(result.get("artifact_id"), {})
            if not ref or ref.get("digest") != result.get("artifact_digest"):
                missing.append({**locator, "status": "missing" if not ref else "digest_mismatch"})
                continue
            state, raw = read_artifact(ref)
            if state != "available" or raw is None:
                missing.append({**locator, "status": state})
                continue
            measurement = json.loads(raw)
            if (measurement.get("observed_revision") != revision or not revision
                    or any(measurement.get(key) != value for key, value in locator.items())):
                missing.append({**locator, "status": "provenance_mismatch"})
                continue
            verified.append({**locator, "artifact_digest": ref["digest"], "observed_revision": revision})
            level = level or "L0"
            if measurement.get("activation_summary") and level == "L0":
                level = "L2"
            if measurement.get("control_passed") is True:
                scores = measurement.get("scores", {})
                baseline = "changed" if (run["plan"].get("mode") == "validation") else "baseline"
                expected_arms = ({"clean", "changed", "sham", "patched", "random_control"} if baseline == "changed"
                                 else {"baseline", "sham", "intervention"})
                tolerance = run["plan"]["absolute_tolerance"]
                if run.get("capital_reference_freeze"):
                    try:
                        passed = (run["capital_reference_freeze"] == measurement.get("capital_reference_freeze")
                                  and measurement.get("hook_cleanup", {}).get("forward_hooks_restored") is True
                                  and CapitalArmScores.model_validate(scores).shams_pass(tolerance))
                    except ValidationError:
                        passed = False
                else:
                    passed = (set(scores) == expected_arms
                              and all(type(value) in {int, float} and isfinite(value) for value in scores.values())
                              and abs(scores["sham"] - scores[baseline]) <= tolerance)
                if passed:
                    if (measurement.get("trivial_output_restoration") is True
                            or measurement.get("localization_class") == "output_state_restoration"):
                        trivial_output_detected = True
                        reason = (
                            "Final-layer residual patching at the final prompt token performs direct "
                            "output-state restoration rather than intermediate mechanism localization."
                        )
                        if reason not in reasons:
                            reasons.append(reason)
                    else:
                        level = "L3"
                        tested.append(locator)
    if not verified:
        reasons.append("No retained measurement could be verified.")
    epistemic_status = _build_epistemic_status(
        run=run,
        level=level,
        tested=tested,
        trivial_output_detected=trivial_output_detected,
        reviews=reviews,
        reproduction=reproduction,
    )
    return {"level": level, "claim_kind": claim_kind, "reasons": reasons, "missing": missing,
            "coverage": {"selected": len(selected) + len(planned_cells) + int(capture is not None),
                         "retained": len(verified), "tested_pairs": len(tested)},
            "epistemic_status": epistemic_status,
            "measurements": verified, "tested_pairs": tested}


def resolve_claim(
    finding: Finding, claim: FindingClaim, run: dict | None,
    read_artifact: Callable[[dict], tuple[str, bytes | None]], *, validating: bool = False,
) -> dict:
    citations = [item.model_dump(mode="json") for item in claim.observations]
    projection = {
        "id": claim.id, "statement": claim.statement, "run_id": str(claim.run_id),
        "plan_version": claim.plan_version, "measurements": [],
    }
    projection["evidence_assessment"] = assess_evidence(
        run, read_artifact, citations=citations, claim_kind=finding.claim_kind,
    )
    if run is None:
        if validating:
            raise FindingEvidenceError("Cited run does not belong to this investigation")
        projection["measurements"] = [{
            **item, "availability": "missing", "output": None,
            "missing_reason": "The cited run or its frozen plan is no longer retained.",
        } for item in citations]
        return projection

    snapshot = run["target"]
    if (run["plan_version"] != claim.plan_version or snapshot["access_mode"] != finding.access_mode
            or finding.target_version != (snapshot["requested_revision"] or "unknown")
            or run["status"] in {"queued", "running"}):
        raise FindingEvidenceError("Cited run does not match the frozen plan and target")
    projection["run_url"] = run["status_url"]
    projection["trace_url"] = run.get("trace_url")
    projection["target"] = snapshot
    conditions = {item["condition"] for item in citations}
    internal = run.get("operation") == "intervention"
    trio = {"baseline", "sham", "intervention"}
    valid_conditions = ({"baseline", "intervention"}, trio) if internal else ({"baseline", "changed"},)
    pairs = {(item["input_id"], item["repetition"], item["seed"]) for item in citations}
    if conditions not in valid_conditions or len(conditions) != len(citations) or len(pairs) != 1:
        raise FindingEvidenceError("Cite the distinct arms of one matched measurement")

    mechanism = finding.claim_kind == "mechanism_hypothesis"
    if validating and mechanism and (not internal or conditions != trio):
        raise FindingEvidenceError("A mechanism hypothesis requires baseline, sham and intervention evidence")
    if internal:
        input_id, repetition, seed = next(iter(pairs))
        pair = next((item for item in run.get("pairs", [])
                     if (item["input_id"], item["repetition"], item["seed"]) == (input_id, repetition, seed)), None)
        if validating and mechanism and (not pair or pair["control_passed"] is not True or pair["effect"] is None):
            raise FindingEvidenceError("A mechanism hypothesis requires a complete pair with a passing sham")
        if pair:
            plan = run["plan"]
            example = next(item for item in plan["inputs"] if item["id"] == input_id)
            projection["intervention"] = {
                "model_id": snapshot["model_id"], "revision": snapshot["requested_revision"],
                "input_set_version": plan["input_set_version"], "input_id": input_id,
                "group": pair["group"], "repetition": repetition, "seed": seed,
                "device": run.get("execution", {}).get("inputs", {}).get(input_id, {}).get("device"),
                **plan["intervention"], "token_alignment": example["token_alignment"],
                "target_token": plan["metric"]["target_token"], "absolute_tolerance": plan["absolute_tolerance"],
                "effect": pair["effect"], "sham_effect": pair["sham_effect"],
                "control_passed": pair["control_passed"],
            }

    observations = {
        (item["input_id"], item["repetition"], item["seed"], item["condition"]): item
        for item in run["observations"]
    }
    manifests = {item["id"]: item for item in run.get("artifacts", [])}
    for citation in citations:
        locator = (citation["input_id"], citation["repetition"], citation["seed"], citation["condition"])
        observation = observations.get(locator, {})
        reference = manifests.get(observation.get("artifact_id"))
        measurement = {**citation, "score": observation.get("score"),
                       "observed_revision": observation.get("observed_revision"), "output": None}
        if validating and mechanism and (
            reference is None or reference["redaction_class"] != "intervention_score"
            or observation.get("observed_revision") != snapshot["requested_revision"]
        ):
            raise FindingEvidenceError("Mechanism evidence must come from the cited checkpoint")
        if (validating and reference is not None and finding.interpretation == "supported"
                and snapshot["requested_revision"] is not None
                and observation.get("observed_revision") != finding.target_version):
            raise FindingEvidenceError("Supported findings require the declared observed model revision")
        if reference is None or reference["redaction_class"] not in {"model_text", "intervention_score"}:
            if validating:
                raise FindingEvidenceError("Cited measurement has no retained comparison artifact")
            measurement["availability"] = "missing"
            measurement["missing_reason"] = (
                "The cited observation is no longer retained." if not observation
                else "The cited observation has no retained comparison artifact manifest."
            )
        elif reference["digest"] != citation["artifact_digest"]:
            if validating:
                raise FindingEvidenceError("Cited artifact digest does not match the measurement")
            measurement["availability"] = "digest_mismatch"
            measurement["missing_reason"] = "The retained manifest digest differs from the cited digest."
        else:
            availability, content = read_artifact(reference)
            if (validating and availability != "available"
                    and (mechanism or finding.interpretation != "inconclusive" or availability == "digest_mismatch")):
                raise FindingEvidenceError("Cited comparison evidence is unavailable")
            measurement.update(
                availability=availability, artifact_url=reference["url"],
                output=json.loads(content)["output"] if content is not None else None,
            )
            if availability != "available":
                measurement["missing_reason"] = {
                    "missing": "The cited artifact object is no longer retained.",
                    "expired": "The cited artifact retention deadline has passed.",
                    "digest_mismatch": "The cited artifact failed digest verification.",
                    "unavailable": "The cited artifact store is temporarily unavailable.",
                }[availability]
        projection["measurements"].append(measurement)
    if validating and mechanism and projection["evidence_assessment"]["level"] != "L3":
        raise FindingEvidenceError("Mechanism evidence requires retained scores at the declared site and checkpoint")
    return projection

"""Resolve immutable finding citations against retained investigation evidence."""

import json
from typing import Callable

from backend.schemas.entities import Finding, FindingClaim


class FindingEvidenceError(ValueError):
    """A citation does not identify the declared measurement."""


def resolve_claim(
    finding: Finding, claim: FindingClaim, run: dict | None,
    read_artifact: Callable[[dict], tuple[str, bytes | None]], *, validating: bool = False,
) -> dict:
    citations = [item.model_dump(mode="json") for item in claim.observations]
    projection = {
        "id": claim.id, "statement": claim.statement, "run_id": str(claim.run_id),
        "plan_version": claim.plan_version, "measurements": [],
    }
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
    valid_conditions = ({"baseline", "intervention"}, {"baseline", "sham", "intervention"}) if (
        run.get("operation") == "intervention"
    ) else ({"baseline", "changed"},)
    pairs = {(item["input_id"], item["repetition"], item["seed"]) for item in citations}
    if conditions not in valid_conditions or len(conditions) != len(citations) or len(pairs) != 1:
        raise FindingEvidenceError("Cite the distinct arms of one matched measurement")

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
                    and (finding.interpretation != "inconclusive" or availability == "digest_mismatch")):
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
    return projection

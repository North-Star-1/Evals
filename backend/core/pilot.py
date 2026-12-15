"""Pilot baseline from tenant-scoped, retained investigation evidence."""

from datetime import datetime
from math import fsum, isfinite
import os
from uuid import UUID

from pydantic import Field, field_validator

from backend.core.investigation_traces import inspect_run_trace
from backend.core.benchmarks import validate_run_protocol, within_tolerance
from backend.schemas.entities import StrictModel


def worker_rate():
    raw = os.getenv("EVALS_WORKER_COST_PER_SECOND")
    if not raw:
        return None
    try:
        rate = float(raw)
    except ValueError:
        return None
    return rate if isfinite(rate) and 0 <= rate <= 1e12 else None


class PairViewed(StrictModel):
    run_id: UUID


class InconclusiveClosure(StrictModel):
    limitation: str = Field(min_length=1, max_length=2000)

    @field_validator("limitation")
    @classmethod
    def require_reason(cls, value):
        if not value.strip():
            raise ValueError("Describe the evidence limitation")
        return value.strip()


def costs(runs, rate):
    model = [arm.get("cost") for run in runs for arm in run["observations"]]
    workers = [attempt.get("consumed_runtime_seconds") for run in runs for attempt in run.get("attempts", [])]
    worker = [seconds * rate if seconds is not None and rate is not None else None for seconds in workers]
    known = [value for value in model + worker if value is not None]
    return {
        "known_subtotal": fsum(known) if known else None, "covered": len(known),
        "components": len(model) + len(worker), "missing_model": model.count(None),
        "missing_worker": worker.count(None), "worker_rate_per_second": rate,
    }


def compare(source, rerun, available):
    if (not source or not rerun or source["status"] != "succeeded" or rerun["status"] != "succeeded"
            or rerun.get("source_run_id") != source["run_id"] or source["target"] != rerun["target"]
            or source["plan_version"] != rerun["plan_version"]
            or not source.get("submitted_by") or not rerun.get("submitted_by")
            or source["submitted_by"] == rerun["submitted_by"]):
        return "unavailable"
    scores = []
    for run in (source, rerun):
        refs = {item["id"]: item for item in run.get("artifacts", [])}
        values = {}
        for arm in run["observations"]:
            ref = refs.get(arm.get("artifact_id"))
            if arm.get("score") is None or not ref or not available(ref):
                return "unavailable"
            key = (arm["input_id"], arm["repetition"], arm["seed"], arm["condition"])
            if key in values:
                return "unavailable"
            values[key] = arm["score"]
        scores.append(values)
    original, repeated = scores
    if not original or original.keys() != repeated.keys():
        return "unavailable"
    if source.get("operation") == "intervention":
        result = rerun.get("reproduction") or {}
        if result.get("unknown_versions") != [] or result.get("missing_measurements"):
            return "unavailable"
        passed = result.get("within_tolerance") and result.get("independent_actor")
    else:
        revisions = {arm.get("observed_revision") for run in (source, rerun) for arm in run["observations"]}
        if len(revisions) != 1 or None in revisions or any(
            pair.get("revision_drift") for run in (source, rerun) for pair in run["pairs"]
        ):
            return "unavailable"
        if spec := source.get("benchmark"):
            try:
                validate_run_protocol(spec, source["operation"])
            except ValueError:
                return "unavailable"
            left, right = source.get("benchmark_result"), rerun.get("benchmark_result")
            if spec != rerun.get("benchmark") or not left or not right or left["excluded_pairs"] or right["excluded_pairs"]:
                return "unavailable"
            tolerance = spec["absolute_tolerance"]
            passed = within_tolerance(left, right, tolerance) and all(
                abs(value - repeated[key]) <= tolerance for key, value in original.items()
            )
        else:
            passed = original == repeated
    return "reproduced" if passed else "different"


def summarize(record, runs, reviewed, trace_available, available):
    attempted = [run for run in runs if run.get("attempts")]
    complete = sum(
        run["status"] != "running" and trace_available(run.get("_trace"))
        and not inspect_run_trace(run)["missing_expected_spans"] for run in attempted
    )
    by_id = {run["run_id"]: run for run in runs}
    results = []
    for finding in reviewed:
        outcomes = []
        for source_id in {str(claim.run_id) for claim in finding.claims}:
            source = by_id.get(source_id)
            checks = {compare(source, run, available) for run in runs if run.get("source_run_id") == source_id}
            outcomes.append("reproduced" if "reproduced" in checks else
                            "different" if "different" in checks else "unavailable")
        outcome = ("unavailable" if not outcomes or "unavailable" in outcomes else
                   "different" if "different" in outcomes else "reproduced")
        results.append({"id": str(finding.id), "revision": finding.revision, "outcome": outcome})
    viewed = record.get("first_view")
    return {
        "investigation_id": record["id"], "question": record["question"], "started_at": record["created_at"],
        "first_view": viewed, "first_comparison_seconds": (
            datetime.fromisoformat(viewed["at"]) - datetime.fromisoformat(record["created_at"])
        ).total_seconds() if viewed else None,
        "attempted_runs": len(attempted), "complete_traces": complete,
        "findings": results, "inconclusive": record.get("closure"),
        "cost": costs(attempted, record.get("worker_rate_per_second")),
    }


def cohort_report(cohort, rows):
    findings = [finding for row in rows for finding in row["findings"]]
    return {
        "cohort": cohort, "investigations": rows,
        "attempted_runs": sum(row["attempted_runs"] for row in rows),
        "complete_traces": sum(row["complete_traces"] for row in rows),
        "reviewed": len(findings), "reproduced": sum(f["outcome"] == "reproduced" for f in findings),
        "unavailable": sum(f["outcome"] == "unavailable" for f in findings),
        "inconclusive": sum(row["inconclusive"] is not None for row in rows),
    }

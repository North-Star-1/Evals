"""Verify trace structure and match retained spans to a run's frozen evidence."""

from collections import defaultdict
from datetime import datetime
from math import isfinite
import re


def span_locator(record):
    return record.get("input_id"), record.get("repetition"), record.get("condition")


def inspect_span_graph(trace, trace_id):
    """Return unique connected spans and diagnostics, without changing evidence."""
    errors = []
    invalid = set()
    grouped = defaultdict(list)

    def reject(span, code, reason):
        identifier = span.get("span_id")
        invalid.add(identifier if isinstance(identifier, str) else None)
        operation = span.get("operation")
        errors.append({"code": code, "operation": operation if isinstance(operation, str) else "unknown",
                       "span_id": identifier, "reason": reason})

    for span in trace.get("spans", []):
        if not isinstance(span, dict):
            errors.append({"code": "invalid_span", "operation": "unknown", "span_id": None,
                           "reason": "Retained span is not a record."})
            continue
        identifier = span.get("span_id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{16}", identifier) or identifier == "0" * 16:
            reject(span, "invalid_span_id", "Span ID must be a nonzero 16-digit hexadecimal value.")
            continue
        grouped[identifier].append(span)
        if any(not isinstance(span.get(key), str) or not span[key] for key in ("operation", "status", "service_name")):
            reject(span, "invalid_span", "Span operation, service or status is missing.")
        parent = span.get("parent_span_id")
        if parent is not None and (not isinstance(parent, str) or not re.fullmatch(r"[0-9a-f]{16}", parent)):
            reject(span, "invalid_parent_id", "Parent span ID is invalid.")
        if (span.get("trace_id") != trace_id or not isinstance(trace_id, str)
                or not re.fullmatch(r"[0-9a-f]{32}", trace_id) or trace_id == "0" * 32):
            reject(span, "trace_id_mismatch", "Span does not belong to the retained run trace.")
        try:
            started = datetime.fromisoformat(span["started_at"])
            ended = datetime.fromisoformat(span["ended_at"]) if span.get("ended_at") else None
            duration = span.get("duration_ms")
            if started.tzinfo is None or (ended and (ended.tzinfo is None or ended < started)):
                raise ValueError
            if duration is not None and (type(duration) not in {float, int} or not isfinite(duration) or duration < 0):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            reject(span, "invalid_timing", "Span timing is missing, unzoned or invalid.")
    for identifier, spans in grouped.items():
        if len(spans) > 1:
            reject(spans[0], "duplicate_span_id", "More than one span has this identity.")
    unique = {identifier: spans[0] for identifier, spans in grouped.items() if len(spans) == 1}
    roots = [span for span in unique.values() if span.get("parent_span_id") is None]
    root_id = trace.get("root_span_id")
    if not isinstance(root_id, str):
        root_id = None
    if (len(roots) != 1 or roots[0].get("span_id") != root_id or roots[0].get("operation") != "submission"):
        errors.append({"code": "invalid_submission_root", "operation": "submission", "span_id": root_id,
                       "reason": "A trace needs exactly its declared submission root."})
        invalid.add(root_id)
    connected = {}
    for identifier, span in unique.items():
        current, visited = identifier, set()
        while current not in visited and current not in invalid and current in unique:
            visited.add(current)
            if current == root_id:
                connected[identifier] = span
                break
            current = unique[current].get("parent_span_id")
        else:
            errors.append({"code": "invalid_parent_chain", "operation": span.get("operation", "unknown"),
                           "span_id": identifier, "reason": "Parent chain is missing, cyclic or belongs to an invalid span."})
    return connected, errors


def inspect_run_trace(run):
    trace = run["_trace"]
    connected, errors = inspect_span_graph(trace, run["trace_id"])
    missing = {error["operation"] for error in errors}

    def mismatch(operation, reason, span=None):
        missing.add(operation)
        if span is not None:
            errors.append({"code": "evidence_mismatch", "operation": operation,
                           "span_id": span.get("span_id"), "reason": reason})

    attempts = {attempt["attempt_id"]: attempt for attempt in run.get("attempts", [])}
    workers = defaultdict(list)
    for span in connected.values():
        if span["operation"] == "worker":
            workers[span.get("attempt_id")].append(span)
    accepted_workers = {}
    for attempt in attempts:
        candidates = workers[attempt]
        if (len(candidates) == 1 and candidates[0].get("parent_span_id") == trace["root_span_id"]
                and candidates[0].get("status") == attempts[attempt]["status"]):
            accepted_workers[attempt] = candidates[0]["span_id"]
        else:
            mismatch("worker", "The accepted attempt needs one worker child of submission.")
    if not attempts:
        missing.add("worker")
    for attempt in set(workers) - set(attempts):
        mismatch("worker", "Worker span does not identify a retained attempt.", workers[attempt][0])

    if run.get("operation") == "diagnostic":
        planned = {item["cell_id"] for item in run["diagnostic"]["planned"]}
        rows = run["diagnostic"]["results"]
        manifests = {item["id"]: item for item in run.get("artifacts", [])}
        publications = defaultdict(list)
        for span in connected.values():
            if span["operation"] == "artifact_publication":
                publications[span.get("artifact_id")].append(span)
        seen = set()
        for row in rows:
            cell_id = row["cell_id"]
            cell = connected.get(row.get("span_id"), {})
            if (cell_id not in planned or cell_id in seen or cell.get("operation") != "diagnostic_cell"
                    or cell.get("cell_id") != cell_id or cell.get("attempt_id") != row["attempt_id"]
                    or cell.get("status") != row["status"]
                    or cell.get("parent_span_id") != accepted_workers.get(row["attempt_id"])):
                mismatch("diagnostic_cell", "The retained cell needs its accepted worker span.", cell or None)
            seen.add(cell_id)
            artifact = manifests.get(row["artifact_id"], {})
            matches = publications[row["artifact_id"]]
            if (len(matches) != 1 or artifact.get("digest") != row["artifact_digest"]
                    or matches[0].get("digest") != row["artifact_digest"]
                    or matches[0].get("parent_span_id") != row["span_id"]
                    or matches[0].get("attempt_id") != row["attempt_id"]):
                mismatch("artifact_publication", "The cell artifact needs a matching publication span.")
        if planned - seen:
            missing.add("diagnostic_cell")
        return {"missing_expected_spans": sorted(missing), "integrity_errors": errors}

    conditions = ("baseline", "sham", "intervention") if run.get("operation") == "intervention" else ("baseline", "changed")
    expected = {(item["id"], repetition, condition) for item in run["plan"]["inputs"]
                for repetition in range(1, run["plan"]["repetitions"] + 1) for condition in conditions}
    inferences = defaultdict(list)
    for span in connected.values():
        if span["operation"] == "inference":
            inferences[span_locator(span)].append(span)
    observations = defaultdict(list)
    for observation in run.get("observations", []):
        observations[span_locator(observation)].append(observation)
    accepted_inferences = {}
    for locator in expected:
        candidates, arms = inferences[locator], observations[locator]
        if len(candidates) != 1 or len(arms) != 1:
            mismatch("inference", "Every planned arm needs one recorded inference and observation.",
                     candidates[0] if candidates else None)
            continue
        span, observation = candidates[0], arms[0]
        if (span["span_id"] != observation.get("span_id")
                or span.get("attempt_id") != observation.get("attempt_id")
                or span.get("parent_span_id") != accepted_workers.get(observation.get("attempt_id"))
                or span.get("status") != observation.get("collection_status")
                or span.get("observed_revision") != observation.get("observed_revision")):
            mismatch("inference", "Inference identity, attempt, revision or outcome differs from its observation.", span)
            continue
        accepted_inferences[span["span_id"]] = observation
    for locator in set(inferences) - expected:
        mismatch("inference", "Inference does not identify a planned arm.", inferences[locator][0])
    if set(observations) - expected:
        missing.add("inference")

    manifests = {reference["id"]: reference for reference in run.get("artifacts", [])}
    expected_operations = set()
    for observation in run.get("observations", []):
        inference_id = observation.get("span_id")
        if observation.get("collection_status") == "collected" and observation.get("artifact_id") not in manifests:
            missing.add("artifact_publication")
        operations = []
        if observation.get("activation_summaries") or observation.get("capture"):
            operations.append("capture")
        if run.get("operation") == "intervention" and observation.get("condition") == "intervention":
            operations.append("intervention")
        for operation in operations:
            expected_operations.add((operation, inference_id))
            children = [span for span in connected.values() if span["operation"] == operation
                        and span.get("parent_span_id") == inference_id]
            selection = run["plan"].get("intervention", {})
            if (inference_id not in accepted_inferences or len(children) != 1
                    or any(children[0].get(key) != value for key, value in {
                        "attempt_id": observation.get("attempt_id"), "input_id": observation.get("input_id"),
                        "condition": observation.get("condition"), "layer": selection.get("layer"),
                        "token_index": observation.get("token_alignment", {}).get("recipient_token_index"),
                        "status": (observation["capture"]["status"] if operation == "capture" and observation.get("capture")
                                   else observation.get("collection_status")),
                    }.items())):
                mismatch(operation, "The attempted operation needs its matching inference child.", children[0] if children else None)
    for span in connected.values():
        if span["operation"] in {"capture", "intervention"} and (
            span["operation"], span.get("parent_span_id")
        ) not in expected_operations:
            mismatch(span["operation"], "Operation does not identify a retained capture or intervention.", span)
    publications = defaultdict(list)
    for span in connected.values():
        if span["operation"] == "artifact_publication":
            publications[span.get("artifact_id")].append(span)
    for identifier, reference in manifests.items():
        candidates = publications[identifier]
        if len(candidates) != 1:
            mismatch("artifact_publication", "Every retained artifact needs one publication span.")
            continue
        span = candidates[0]
        observation = accepted_inferences.get(span.get("parent_span_id"))
        cited_by = [arm for arm in run.get("observations", []) if arm.get("artifact_id") == identifier]
        if (observation is None or span.get("digest") != reference["digest"]
                or span.get("attempt_id") != observation.get("attempt_id")
                or (cited_by and cited_by[0].get("span_id") != span.get("parent_span_id"))):
            mismatch("artifact_publication", "Publication parent, attempt or digest differs from the retained artifact.", span)
    for identifier in set(publications) - set(manifests):
        mismatch("artifact_publication", "Publication has no retained manifest.", publications[identifier][0])
    return {"missing_expected_spans": sorted(missing), "integrity_errors": errors}

"""Export retained investigation spans to an operator-configured OTLP receiver."""

from datetime import datetime, timezone
import json
import logging

import httpx

from backend.core.storage import ControlPlaneStore
from backend.core.investigation_redaction import redact_investigation
from backend.core.investigation_traces import inspect_span_graph


logger = logging.getLogger(__name__)
RETRYABLE_STATUS = {408, 429, 502, 503, 504}


def _attribute(key, value):
    if isinstance(value, bool):
        typed = {"boolValue": value}
    elif isinstance(value, int):
        typed = {"intValue": str(value)}
    elif isinstance(value, float):
        typed = {"doubleValue": value}
    else:
        typed = {"stringValue": str(value)}
    return {"key": key, "value": typed}


def _unix_nanos(timestamp):
    instant = datetime.fromisoformat(timestamp)
    delta = instant - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return str((delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000)


class InvalidTraceError(ValueError):
    """Retained trace cannot be exported as a coherent OTLP envelope."""


def _otlp_body(scope, trace):
    trace = redact_investigation(trace)
    root = next((span for span in trace["spans"] if isinstance(span, dict)
                 and span.get("span_id") == trace.get("root_span_id")), {})
    _, errors = inspect_span_graph(trace, root.get("trace_id"))
    if errors:
        raise InvalidTraceError("Retained trace has invalid span identities or parent relationships")
    services = {}
    tenant, investigation, run = scope
    dimensions = {"tenant_id": tenant, "investigation_id": investigation, "run_id": run}
    for span in trace["spans"]:
        fields = {
            key: span[key] for key in (
                "condition", "input_id", "repetition", "observed_revision", "attempt_id",
                "artifact_id", "digest", "missing_reason", "status", "duration_ms",
                "cost",
                "layer", "token_index",
            ) if span.get(key) is not None
        }
        fields.update({f"usage.{key}": value for key, value in (span.get("usage") or {}).items()})
        record = {
            "traceId": span["trace_id"], "spanId": span["span_id"],
            "name": span["operation"], "kind": 1,
            "startTimeUnixNano": _unix_nanos(span["started_at"]),
            "endTimeUnixNano": _unix_nanos(span["ended_at"] or span["started_at"]),
            "attributes": [
                _attribute("evals." + key, value) for key, value in {**dimensions, **fields}.items()
            ],
            "status": {"code": 2 if span["status"] in {"failed", "interrupted"} else 0},
        }
        if parent := span["parent_span_id"]:
            record["parentSpanId"] = parent
        else:
            record["links"] = [
                {"traceId": link["trace_id"], "spanId": link["span_id"]}
                for link in trace["links"] if link.get("span_id")
            ]
        services.setdefault(span["service_name"], []).append(record)
    return {"resourceSpans": [
        {
            "resource": {"attributes": [_attribute("service.name", service)]},
            "scopeSpans": [{"scope": {"name": "evals.investigations"}, "spans": spans}],
        }
        for service, spans in services.items()
    ]}


def export_investigation_traces(client: httpx.Client, endpoint: str, store: ControlPlaneStore) -> None:
    for scope, trace in store.pending_investigation_trace_exports(now=datetime.now(timezone.utc)):
        if trace["retention_until"] <= datetime.now(timezone.utc).isoformat():
            continue
        try:
            with client.stream("POST", endpoint, json=_otlp_body(scope, trace)) as response:
                if response.status_code in RETRYABLE_STATUS:
                    logger.warning("OTLP receiver was temporarily unavailable")
                    continue
                outcome = "rejected"
                if response.status_code == 200:
                    reply = bytearray()
                    for chunk in response.iter_bytes():
                        reply.extend(chunk)
                        if len(reply) > 4 * 1024 * 1024:
                            raise ValueError("OTLP response exceeds the size limit")
                    partial = (json.loads(reply) if reply else {}).get("partialSuccess", {})
                    outcome = "partial" if int(partial.get("rejectedSpans", 0)) else "accepted"
        except InvalidTraceError:
            outcome = "invalid_trace"
        except httpx.TransportError:
            logger.warning("Investigation trace export failed; retained trace remains pending")
            continue
        except (ValueError, AttributeError, TypeError, KeyError):
            outcome = "rejected"
        store.mark_investigation_trace_exported(scope, outcome, now=datetime.now(timezone.utc))

"""Part 11 contracts for connected traces, search and OTLP publication.

SQLite and synthetic adapters exercise restart and real process boundaries.
HTTP collector doubles verify the OTLP envelope/acknowledgement contract, not a
production collector's persistence. Corruption cases edit only temporary records
while the API is stopped. Completeness checks must report damaged evidence.
OTLP response rules: https://opentelemetry.io/docs/specs/otlp/#otlphttp-response
"""

from contextlib import closing
from datetime import datetime, timezone
import json
from multiprocessing import get_context
import re
import sqlite3
from uuid import UUID, uuid4

import httpx
import pytest

from backend.core.auth import Role
from backend.core.investigation_telemetry import export_investigation_traces
from backend.core.investigation_worker import InvestigationWorker, investigation_artifacts
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_observability import (
    EvidenceAdapter, SYNTHETIC_SECRET, completed_run, deployment, read_trace, registered_target,
)
from backend.tests.test_investigation_findings import (
    body, post, record_comparison, review, start_finding, workspace as finding_workspace,
)
from backend.tests.test_investigation_interventions import (
    ControlledAdapter, execute, internal_plan, new_investigation, open_workspace,
)
from backend.tests.test_investigations_api import (
    BASELINE_PROMPT, comparison, create_investigation, save_plan, submit_run, wait_for_run,
)


ENDPOINT = "https://collector.test/v1/traces"


class UsageAdapter(EvidenceAdapter):
    def generate(self, *, seed):
        return {**super().generate(seed=seed), "usage": {"input_tokens": 7, "output_tokens": 1}, "cost": 0.01}


class CaptureTraceAdapter(ControlledAdapter):
    def capture(self, *, layers, token_indices):
        return {f"layer.{layers[0]}": [[1.0, 2.0, 3.0, 4.0]]}


def execute_usage_worker(database, tenant):
    with closing(ControlPlaneStore(database)) as store, closing(registered_target(UUID(tenant), UsageAdapter)) as service:
        worker = InvestigationWorker(store, investigation_artifacts(database), service, expires_in_days=30)
        assert worker.run_once()


def connected_spans(trace):
    spans = {span["span_id"]: span for span in trace["spans"]}
    assert len(spans) == len(trace["spans"]), "Span IDs must be unique"
    assert re.fullmatch(r"[0-9a-f]{32}", trace["trace_id"])
    roots = [span for span in spans.values() if span["parent_span_id"] is None]
    assert len(roots) == 1 and roots[0]["operation"] == "submission"
    for identifier, span in spans.items():
        assert re.fullmatch(r"[0-9a-f]{16}", identifier)
        assert span["trace_id"] == trace["trace_id"]
        assert datetime.fromisoformat(span["ended_at"]) >= datetime.fromisoformat(span["started_at"])
        assert span["duration_ms"] >= 0
        ancestors = {identifier}
        while span["parent_span_id"] is not None:
            parent = span["parent_span_id"]
            assert parent in spans, "A retained child needs its retained parent"
            assert parent not in ancestors, "Trace contains a parent cycle"
            ancestors.add(parent)
            span = spans[parent]
        assert roots[0]["span_id"] in ancestors
    return spans


def wire_spans(payload):
    return [span for resource in payload["resourceSpans"]
            for scope in resource["scopeSpans"] for span in scope["spans"]]


def attributes(span):
    return {attribute["key"]: next(iter(attribute["value"].values())) for attribute in span["attributes"]}


def rewrite_trace(path, run, mutate):
    with closing(sqlite3.connect(path)) as database, database:
        scope = (run["investigation_id"], run["run_id"])
        raw = database.execute(
            "SELECT data_json FROM investigation_runs WHERE investigation_id=? AND id=?", scope,
        ).fetchone()[0]
        record = json.loads(raw)
        mutate(record["_trace"])
        database.execute(
            "UPDATE investigation_runs SET data_json=? WHERE investigation_id=? AND id=?",
            (json.dumps(record), *scope),
        )


@pytest.fixture
def retained(deployment, comparison):
    with deployment() as (client, _):
        return completed_run(client, comparison, sensitive=True)


def test_submission_context_crosses_real_worker_process_and_api_restart(deployment, comparison, tmp_path):
    with deployment(inline=False) as (client, _):
        tenant = client.get("/session").json()["tenant_id"]
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, comparison)
        receipt = body(submit_run(client, investigation, plan["version"], key="part-11-process"), 202)
        queued_root = read_trace(client, receipt).json()["spans"][0]
    child = get_context("spawn").Process(target=execute_usage_worker, args=(tmp_path / "observability.db", tenant))
    child.start()
    try:
        child.join(timeout=15)
        assert not child.is_alive(), "Separate worker failed to exit"
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.kill()
            child.join(timeout=5)
        child.close()

    with deployment(role=Role.REVIEWER, inline=False) as (client, foreign):
        run = wait_for_run(client, receipt["status_url"])
        trace = read_trace(client, run).json()
        assert trace["investigation_id"] == investigation
        assert trace["trace_id"] == receipt["trace_id"]
        assert trace["spans"][0] == queued_root
        assert trace["missing_expected_spans"] == []
        spans = connected_spans(trace)
        worker = next(span for span in spans.values() if span["operation"] == "worker")
        assert worker["parent_span_id"] == queued_root["span_id"]
        for arm in run["observations"]:
            inference = spans[arm["span_id"]]
            assert inference["parent_span_id"] == worker["span_id"]
            assert inference["attempt_id"] == arm["attempt_id"] == worker["attempt_id"]
            assert inference["usage"] == {"input_tokens": 7, "output_tokens": 1}
            assert inference["cost"] == pytest.approx(0.01)
            assert inference["observed_revision"] == "a" * 40
            publication = next(span for span in spans.values() if span.get("artifact_id") == arm["artifact_id"])
            assert publication["parent_span_id"] == inference["span_id"]
            manifest = next(item for item in run["artifacts"] if item["id"] == arm["artifact_id"])
            assert publication["digest"] == manifest["digest"]
        assert "usage" not in run["unavailable_signals"] and "cost" not in run["unavailable_signals"]
        assert run["unavailable_signals"]["tool_activity"]
        assert not any(span["operation"] == "tool" for span in spans.values())
        assert client.get(run["trace_url"], headers=foreign).status_code in {403, 404}
    requests = []
    with closing(ControlPlaneStore(tmp_path / "observability.db")) as store, httpx.Client(transport=httpx.MockTransport(
        lambda request: (requests.append(json.loads(request.content)) or httpx.Response(200, json={})),
    )) as collector:
        export_investigation_traces(collector, ENDPOINT, store)
    assert len(requests) == 1
    service_names = {attributes({"attributes": resource["resource"]["attributes"]})["service.name"]
                     for resource in requests[0]["resourceSpans"]}
    assert service_names == {"evals-api", "evals-worker"}
    for span in wire_spans(requests[0]):
        assert int(span["endTimeUnixNano"]) >= int(span["startTimeUnixNano"])
        if span["name"] == "inference":
            fields = attributes(span)
            assert fields["evals.usage.input_tokens"] == "7"
            assert fields["evals.usage.output_tokens"] == "1"
            assert fields["evals.cost"] == pytest.approx(0.01)
            assert span["parentSpanId"] == worker["span_id"]


def capture_run(open_workspace, internal_plan):
    plan = {**internal_plan, "inputs": internal_plan["inputs"][:1], "seeds": [7], "repetitions": 1}
    with open_workspace(CaptureTraceAdapter) as (client, _):
        investigation = new_investigation(client)
        frozen = save_plan(client, investigation, plan)
        run = execute(client, investigation, frozen["version"])
        assert run["status"] == "succeeded"
    return run


def test_capture_and_intervention_spans_reopen_under_their_inference(open_workspace, internal_plan):
    run = capture_run(open_workspace, internal_plan)
    with open_workspace(CaptureTraceAdapter, role=Role.REVIEWER) as (client, _):
        trace = read_trace(client, run).json()
        assert trace["missing_expected_spans"] == []
        spans = connected_spans(trace)
        assert {span["operation"] for span in spans.values()} >= {"capture", "intervention", "artifact_publication"}
        for span in spans.values():
            if span["operation"] in {"capture", "intervention"}:
                parent = spans[span["parent_span_id"]]
                assert parent["operation"] == "inference"
                assert span["input_id"] == parent["input_id"]
                assert span["layer"] == internal_plan["intervention"]["layer"]
                assert span["token_index"] == internal_plan["inputs"][0]["token_alignment"]["recipient_token_index"]
                assert span["attempt_id"] == parent["attempt_id"]
                if span["operation"] == "capture":
                    observation = next(arm for arm in run["observations"] if arm["span_id"] == parent["span_id"])
                    assert span["started_at"] == observation["capture"]["started_at"]
                    assert span["ended_at"] == observation["capture"]["ended_at"]
                    assert datetime.fromisoformat(parent["started_at"]) <= datetime.fromisoformat(span["started_at"])
                    assert datetime.fromisoformat(span["ended_at"]) <= datetime.fromisoformat(parent["ended_at"])
        assert run["unavailable_signals"]["usage"] and run["unavailable_signals"]["cost"]


@pytest.mark.parametrize("operation", ["capture", "intervention"])
def test_missing_attempted_internal_operation_is_flagged(open_workspace, internal_plan, tmp_path, operation):
    run = capture_run(open_workspace, internal_plan)
    rewrite_trace(tmp_path / "internal.db", run, lambda trace: trace.update(
        spans=[span for span in trace["spans"] if span["operation"] != operation],
    ))
    with open_workspace(CaptureTraceAdapter) as (client, _):
        trace = read_trace(client, run).json()
        assert operation in trace["missing_expected_spans"], f"Missing attempted {operation} was reported complete"


@pytest.mark.parametrize("damage", [
    "submission", "worker", "inference", "artifact_publication", "orphan-parent", "parent-cycle",
    "foreign-trace", "duplicate-arm", "duplicate-span-id",
    "wrong-worker-attempt", "wrong-artifact-digest", "wrong-inference-revision", "extra-publication",
])
def test_trace_completeness_checks_connections_and_arm_identity_not_only_counts(retained, deployment, tmp_path, damage):
    def corrupt(trace):
        spans = trace["spans"]
        if damage in {"submission", "worker", "inference", "artifact_publication"}:
            trace["spans"] = [span for span in spans if span["operation"] != damage]
        elif damage == "orphan-parent":
            next(span for span in spans if span["operation"] == "inference")["parent_span_id"] = uuid4().hex[:16]
        elif damage == "foreign-trace":
            next(span for span in spans if span["operation"] == "worker")["trace_id"] = uuid4().hex
        elif damage == "parent-cycle":
            worker = next(span for span in spans if span["operation"] == "worker")
            worker["parent_span_id"] = worker["span_id"]
        elif damage == "wrong-worker-attempt":
            next(span for span in spans if span["operation"] == "worker")["attempt_id"] = uuid4().hex
        elif damage == "wrong-artifact-digest":
            next(span for span in spans if span["operation"] == "artifact_publication")["digest"] = "sha256:" + "0" * 64
        elif damage == "wrong-inference-revision":
            next(span for span in spans if span["operation"] == "inference")["observed_revision"] = "0" * 40
        elif damage == "extra-publication":
            source = next(span for span in spans if span["operation"] == "artifact_publication")
            spans.append({**source, "span_id": uuid4().hex[:16], "artifact_id": uuid4().hex})
        else:
            inferences = [span for span in spans if span["operation"] == "inference"]
            if damage == "duplicate-span-id":
                inferences[1]["span_id"] = inferences[0]["span_id"]
            else:
                inferences[1].update(input_id=inferences[0]["input_id"], condition=inferences[0]["condition"],
                                     repetition=inferences[0]["repetition"])

    rewrite_trace(tmp_path / "observability.db", retained, corrupt)
    with deployment(inline=False) as (client, _):
        trace = read_trace(client, retained).json()
        assert trace["missing_expected_spans"], f"Broken trace was reported complete: {damage}"
        if damage in {"submission", "worker", "inference", "artifact_publication"}:
            assert damage in trace["missing_expected_spans"]


def test_reviewed_finding_and_linked_rerun_preserve_trace_identity_after_restart(finding_workspace, tmp_path):
    with finding_workspace() as work:
        finding, run = start_finding(work)
        revision = body(post(work.client, "/findings", finding), 201)
        agreement = body(review(work, finding["id"]), 201)
        rerun = wait_for_run(work.client, body(submit_run(
            work.client, run["investigation_id"], run["plan_version"], key="part-11-linked",
            source_run_id=run["run_id"],
        ), 202)["status_url"])
    with finding_workspace() as work:
        evidence = body(work.client.get(revision["evidence_url"], headers=work.reviewer), 200)
        original_trace = body(work.client.get(evidence["claims"][0]["trace_url"], headers=work.reviewer), 200)
        repeated_trace = read_trace(work.client, rerun).json()
        assert original_trace["trace_id"] == run["trace_id"] != repeated_trace["trace_id"]
        assert original_trace["investigation_id"] == repeated_trace["investigation_id"]
        root = next(span for span in original_trace["spans"] if span["parent_span_id"] is None)
        assert {"trace_id": run["trace_id"], "run_id": run["run_id"], "span_id": root["span_id"]} in repeated_trace["links"]
        history = body(work.client.get(f"/findings/{finding['id']}"), 200)
        assert history["revisions"][0]["reviews"] == [agreement]
    requests = []
    with closing(ControlPlaneStore(tmp_path / "findings.db")) as store, httpx.Client(transport=httpx.MockTransport(
        lambda request: (requests.append(json.loads(request.content)) or httpx.Response(200, json={})),
    )) as collector:
        export_investigation_traces(collector, ENDPOINT, store)
    root_exports = [span for payload in requests for span in wire_spans(payload) if span["name"] == "submission"]
    repeated_root = next(span for span in root_exports if span["traceId"] == rerun["trace_id"])
    assert repeated_root["links"] == [{"traceId": run["trace_id"], "spanId": root["span_id"]}]


def test_history_search_combines_project_revision_operation_and_outcome(finding_workspace):
    with finding_workspace() as work:
        finding, wanted = start_finding(work)
        record_comparison(work.client)
    filters = {"project_id": finding["project_id"], "model_revision": "a" * 40,
               "operation": "behavioral", "outcome": "measured_effect"}
    with finding_workspace() as work:
        matches = body(work.client.get("/investigations", params=filters, headers=work.reviewer), 200)
        assert [row["last_run_id"] for row in matches] == [wanted["run_id"]]
        assert body(work.client.get("/investigations", params=filters, headers=work.foreign), 200) == []
        for key, wrong in {"project_id": str(uuid4()), "model_revision": "b" * 40,
                           "operation": "capture", "outcome": "null_effect"}.items():
            assert body(work.client.get("/investigations", params={**filters, key: wrong}), 200) == []


def test_search_reopens_an_older_matching_run_when_newest_outcome_differs(deployment, comparison):
    with deployment() as (client, _):
        original = completed_run(client, comparison)
        updated = save_plan(client, original["investigation_id"], {
            **comparison, "inputs": [{**comparison["inputs"][0], "changed_prompt": BASELINE_PROMPT}],
        })
        newer = wait_for_run(client, body(submit_run(
            client, original["investigation_id"], updated["version"], key="part-11-null",
        ), 202)["status_url"])
        assert newer["outcome"] == "null_effect"
    with deployment(inline=False) as (client, _):
        matches = body(client.get("/investigations", params={"outcome": "measured_effect"}), 200)
        assert [row["last_run_id"] for row in matches] == [original["run_id"]]
        assert connected_spans(read_trace(client, original).json())


@pytest.mark.parametrize("failure", [408, 429, 502, 503, 504, "timeout", "disconnect"])
def test_retryable_collector_failures_stay_pending_across_restart(retained, tmp_path, failure):
    requests = []

    def receive(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("Synthetic collector timeout", request=request)
            if failure == "disconnect":
                raise httpx.ReadError("Synthetic collector disconnect", request=request)
            return httpx.Response(failure, json={"message": "Retry later"})
        return httpx.Response(200, json={})

    path = tmp_path / "observability.db"
    with httpx.Client(transport=httpx.MockTransport(receive)) as collector:
        with closing(ControlPlaneStore(path)) as store:
            expected_scope = store.pending_investigation_trace_exports(now=datetime.now(timezone.utc))[0][0]
            export_investigation_traces(collector, ENDPOINT, store)
            assert len(store.pending_investigation_trace_exports(now=datetime.now(timezone.utc))) == 1
        with closing(ControlPlaneStore(path)) as restarted:
            export_investigation_traces(collector, ENDPOINT, restarted)
            export_investigation_traces(collector, ENDPOINT, restarted)
            assert restarted.pending_investigation_trace_exports(now=datetime.now(timezone.utc)) == []
    assert len(requests) == 2 and requests[0] == requests[1]
    assert SYNTHETIC_SECRET not in json.dumps(requests)
    for span in wire_spans(requests[1]):
        assert span["traceId"] == retained["trace_id"]
        fields = attributes(span)
        assert fields["evals.investigation_id"] == retained["investigation_id"] == expected_scope[1]
        assert fields["evals.run_id"] == retained["run_id"] == expected_scope[2]
        assert fields["evals.tenant_id"] == expected_scope[0]


@pytest.mark.parametrize(("reply", "expected"), [
    ("accepted", "accepted"), ("partial", "partial"), ("bad-request", "rejected"), ("oversized", "rejected"),
])
def test_terminal_collector_response_is_recorded_without_duplicate_export(retained, tmp_path, reply, expected):
    requests = []

    def receive(request):
        requests.append(request)
        assert request.headers["content-type"] == "application/json"
        if reply == "partial":
            return httpx.Response(200, json={"partialSuccess": {"rejectedSpans": "1", "errorMessage": "Synthetic rejection"}})
        if reply == "bad-request":
            return httpx.Response(400, json={"message": "Synthetic bad telemetry"})
        if reply == "oversized":
            return httpx.Response(200, content=b" " * (4 * 1024 * 1024 + 1))
        return httpx.Response(200, json={})

    path = tmp_path / "observability.db"
    with httpx.Client(transport=httpx.MockTransport(receive)) as collector:
        with closing(ControlPlaneStore(path)) as store:
            scope = store.pending_investigation_trace_exports(now=datetime.now(timezone.utc))[0][0]
            export_investigation_traces(collector, ENDPOINT, store)
        with closing(ControlPlaneStore(path)) as restarted:
            export_investigation_traces(collector, ENDPOINT, restarted)
            saved = restarted.get_investigation_run(*scope)
            assert saved["_trace"]["export_outcome"] == expected
            assert saved["_trace"]["exported_at"]
    assert len(requests) == 1


def test_expired_trace_is_not_retried_after_a_collector_outage(retained, tmp_path, monkeypatch):
    requests = []

    def unavailable(request):
        requests.append(request)
        return httpx.Response(503, json={})

    path = tmp_path / "observability.db"
    with httpx.Client(transport=httpx.MockTransport(unavailable)) as collector:
        with closing(ControlPlaneStore(path)) as store:
            scope, trace = store.pending_investigation_trace_exports(now=datetime.now(timezone.utc))[0]
            export_investigation_traces(collector, ENDPOINT, store)
        boundary = datetime.fromisoformat(trace["retention_until"])

        class AtExpiry(datetime):
            @classmethod
            def now(cls, tz=None):
                return boundary.astimezone(tz) if tz else boundary.replace(tzinfo=None)

        monkeypatch.setattr("backend.core.investigation_telemetry.datetime", AtExpiry)
        with closing(ControlPlaneStore(path)) as restarted:
            export_investigation_traces(collector, ENDPOINT, restarted)
            assert restarted.pending_investigation_trace_exports(now=boundary) == []
            assert not restarted.get_investigation_run(*scope)["_trace"].get("exported_at")
    assert len(requests) == 1


@pytest.mark.parametrize("status", ["queued", "running"])
def test_nonterminal_trace_is_not_exported_as_a_completed_trace(deployment, comparison, tmp_path, status):
    with deployment(inline=False) as (client, _):
        tenant = client.get("/session").json()["tenant_id"]
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, comparison)
        receipt = body(submit_run(client, investigation, plan["version"], key="part-11-unfinished"), 202)
    with closing(ControlPlaneStore(tmp_path / "observability.db")) as store:
        if status == "running":
            assert store.claim_investigation_run(((tenant, "synthetic-behavior"),), now=datetime.now(timezone.utc))
        requests = []
        with httpx.Client(transport=httpx.MockTransport(
            lambda request: (requests.append(request) or httpx.Response(200, json={})),
        )) as collector:
            export_investigation_traces(collector, ENDPOINT, store)
        assert requests == []
        assert store.get_investigation_run(tenant, investigation, receipt["run_id"])["status"] == status


def test_failed_inference_is_a_connected_error_span_without_invented_artifact(deployment, comparison, monkeypatch, tmp_path):
    original_generate = EvidenceAdapter.generate

    def fail_changed(adapter, *, seed):
        if adapter.prompt.startswith("I think"):
            raise RuntimeError("Synthetic failed provider arm")
        return original_generate(adapter, seed=seed)

    monkeypatch.setattr(EvidenceAdapter, "generate", fail_changed)
    with deployment() as (client, _):
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, comparison)
        receipt = body(submit_run(client, investigation, plan["version"], key="part-11-failed-arm"), 202)
        run = wait_for_run(client, receipt["status_url"], expected_status="failed")
    with deployment(inline=False) as (client, _):
        trace = read_trace(client, run).json()
        assert trace["missing_expected_spans"] == []
        spans = connected_spans(trace)
        failed = next(span for span in spans.values() if span["operation"] == "inference" and span["condition"] == "changed")
        assert failed["status"] == "failed"
        assert failed["missing_reason"]
        assert failed["usage"] is None and failed["cost"] is None
        assert not any(span.get("parent_span_id") == failed["span_id"] and span["operation"] == "artifact_publication"
                       for span in spans.values())
        assert run["unavailable_signals"]["usage"] and run["unavailable_signals"]["cost"]
    requests = []
    with closing(ControlPlaneStore(tmp_path / "observability.db")) as store, httpx.Client(transport=httpx.MockTransport(
        lambda request: (requests.append(json.loads(request.content)) or httpx.Response(200, json={})),
    )) as collector:
        export_investigation_traces(collector, ENDPOINT, store)
    wire = next(span for span in wire_spans(requests[0]) if span["spanId"] == failed["span_id"])
    assert wire["status"]["code"] == 2
    fields = attributes(wire)
    assert fields["evals.missing_reason"] == failed["missing_reason"]
    assert "evals.cost" not in fields
    assert not any(key.startswith("evals.usage.") for key in fields)


def test_failed_capture_has_its_own_connected_timing_and_error(open_workspace, internal_plan):
    class FailedCaptureAdapter(CaptureTraceAdapter):
        def capture(self, *, layers, token_indices):
            raise RuntimeError("Synthetic failed activation capture")

    plan = {**internal_plan, "inputs": internal_plan["inputs"][:1], "seeds": [7], "repetitions": 1}
    with open_workspace(FailedCaptureAdapter) as (client, _):
        investigation = new_investigation(client)
        frozen = save_plan(client, investigation, plan)
        run = execute(client, investigation, frozen["version"])
        assert run["status"] == "failed"
        trace = read_trace(client, run).json()
        assert trace["missing_expected_spans"] == []
        spans = connected_spans(trace)
        capture = next(span for span in spans.values() if span["operation"] == "capture")
        assert capture["status"] == "failed" and capture["missing_reason"]
        assert spans[capture["parent_span_id"]]["condition"] == "baseline"


def test_export_rejects_a_corrupt_parent_graph_without_contacting_collector(retained, tmp_path):
    rewrite_trace(tmp_path / "observability.db", retained, lambda trace: trace["spans"][1].update(
        parent_span_id=uuid4().hex[:16],
    ))
    with closing(ControlPlaneStore(tmp_path / "observability.db")) as store:
        scope = store.pending_investigation_trace_exports(now=datetime.now(timezone.utc))[0][0]
        requests = []
        with httpx.Client(transport=httpx.MockTransport(
            lambda request: (requests.append(request) or httpx.Response(200, json={})),
        )) as collector:
            export_investigation_traces(collector, ENDPOINT, store)
        assert requests == []
        assert store.get_investigation_run(*scope)["_trace"]["export_outcome"] == "invalid_trace"

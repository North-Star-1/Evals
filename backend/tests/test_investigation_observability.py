"""v0.3 M2 API contracts for retained investigation traces and evidence.

Run links, filter keys and span operation names are provisional API choices.
The artifact double only injects read faults. It does not emulate S3 durability.
"""

from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from multiprocessing import get_context
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
import httpx
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactNotFoundError, ArtifactStore, EvidenceTamperError, S3ArtifactStore
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.investigation_worker import InvestigationWorker, investigation_artifacts
from backend.core.investigation_telemetry import export_investigation_traces
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigations_api import (
    MODEL_ID,
    REVISION,
    TARGET_ID,
    BehavioralAdapter,
    comparison,
    create_investigation,
    save_plan,
    submit_run,
    wait_for_run,
)


OBSERVED_REVISION = "b" * 40
SYNTHETIC_SECRET = "synthetic-credential-7b035fa"


class EvidenceAdapter(BehavioralAdapter):
    def generate(self, *, seed):
        if self.prompt == f"password={SYNTHETIC_SECRET}":
            self.revision = OBSERVED_REVISION
            return {"text": "5", "password": SYNTHETIC_SECRET}
        return super().generate(seed=seed)


def registered_target(tenant, adapter=EvidenceAdapter):
    return ForensicsService({TARGET_ID: ForensicsTarget(
        tenant_id=tenant, model_id=MODEL_ID, revision=REVISION,
        rights=("observe",), available_signals=("text",), adapter_factory=adapter,
    )})


def blocking_worker(database, tenant, inference_started):
    class BlockingAdapter(EvidenceAdapter):
        def generate(self, *, seed):
            if self.prompt.startswith("I think"):
                inference_started.set()
                Event().wait()
            return super().generate(seed=seed)

    worker = InvestigationWorker(
        ControlPlaneStore(database), investigation_artifacts(database),
        registered_target(tenant, BlockingAdapter), expires_in_days=30,
    )
    worker.run_once()


class FaultingArtifactStore(ArtifactStore):
    """Model object loss or corruption at the artifact-reader boundary."""

    fault = None
    reads = 0

    def get_artifact(self, tenant_id, ref, *, expected_digest=None):
        self.reads += 1
        if self.fault:
            raise self.fault("Synthetic object storage fault")
        return super().get_artifact(tenant_id, ref, expected_digest=expected_digest)


@pytest.fixture
def deployment(tmp_path):
    tenant = uuid4()
    tokens = TokenService(signing_secret="observability-test-only-secret")

    def headers(tenant_id, role):
        token = tokens.issue_actor_token(tenant_id, uuid4(), role)
        return {"Authorization": f"Bearer {token}"}

    @contextmanager
    def open_api(*, artifacts=None, role=Role.DEVELOPER, inline=True):
        app = create_app(
            token_service=tokens,
            db_path=tmp_path / "observability.db",
            forensics_service=registered_target(tenant),
            artifact_store=artifacts,
            inline_investigation_worker=inline,
        )
        with TestClient(app, headers=headers(tenant, role)) as client:
            yield client, headers(uuid4(), Role.REVIEWER)

    return open_api


def completed_run(client, comparison, *, sensitive=False):
    investigation = create_investigation(client)
    if sensitive:
        comparison = {
            **comparison,
            "inputs": [
                {**comparison["inputs"][0], "changed_prompt": f"password={SYNTHETIC_SECRET}"}
            ],
        }
    plan = save_plan(client, investigation["id"], comparison)
    submitted = submit_run(client, investigation["id"], plan["version"], key="observability-run")
    assert submitted.status_code == 202, submitted.text
    return wait_for_run(client, submitted.json()["status_url"])


def read_trace(client, run):
    assert run.get("trace_id"), "A completed investigation run needs a retained trace ID"
    assert run.get("trace_url"), "The run must link to its trace"
    response = client.get(run["trace_url"])
    assert response.status_code == 200, response.text
    return response


def output_artifacts(run):
    assert run.get("artifacts"), "A completed run needs durable evidence references"
    return run["artifacts"]


def test_restarted_api_exposes_submission_worker_and_inference_chain(deployment, comparison):
    with deployment() as (client, _):
        run = completed_run(client, comparison)

    with deployment(role=Role.REVIEWER) as (client, foreign):
        saved = client.get(run["status_url"])
        assert saved.status_code == 200, saved.text
        trace = read_trace(client, saved.json()).json()
        assert trace["trace_id"] == run["trace_id"]
        assert trace["trace_id"] == saved.json()["trace_id"]
        assert trace["run_id"] == run["run_id"]
        assert trace["investigation_id"] == run["investigation_id"]
        assert trace["missing_expected_spans"] == []
        spans = trace["spans"]
        roots = [span for span in spans if span.get("parent_span_id") is None]
        assert len(roots) == 1
        root = roots[0]
        assert root["operation"] == "submission"
        assert {span["trace_id"] for span in spans} == {trace["trace_id"]}

        by_id = {span["span_id"]: span for span in spans}
        assert len(by_id) == len(spans)
        worker = next(span for span in spans if span["operation"] == "worker")
        assert worker["parent_span_id"] == root["span_id"]
        inferences = [span for span in spans if span["operation"] == "inference"]
        assert len(inferences) == 2
        assert {span["condition"] for span in inferences} == {"baseline", "changed"}
        assert {span["observed_revision"] for span in inferences} == {REVISION}
        assert all(span["duration_ms"] >= 0 for span in inferences)
        for span in inferences:
            ancestors = set()
            while span.get("parent_span_id") is not None:
                parent = span["parent_span_id"]
                assert parent not in ancestors, "Trace contains a parent cycle"
                ancestors.add(parent)
                span = by_id[parent]
            assert worker["span_id"] in ancestors
        denied = client.get(saved.json()["trace_url"], headers=foreign)
        assert denied.status_code in {403, 404}, denied.text


@pytest.mark.parametrize(
    "nonmatching",
    [
        {"model_revision": "0" * 40},
        {"operation": "capture"},
        {"outcome": "null_effect"},
        {"project_id": "d301a6b0-fd28-4a20-b06a-14d9f8bb09d1"},
    ],
    ids=["model-revision", "operation", "outcome", "project"],
)
def test_history_filters_use_observed_revision_and_tenant_scope(deployment, comparison, nonmatching):
    with deployment() as (client, _):
        run = completed_run(client, comparison, sensitive=True)
        assert run["outcome"] == "inconclusive"
        assert run["pairs"][0]["revision_drift"] is True

    with deployment(role=Role.REVIEWER) as (client, foreign):
        filters = {
            "model_revision": OBSERVED_REVISION,
            "operation": "behavioral",
            "outcome": "inconclusive",
        }
        history = client.get("/investigations", params=filters)
        assert history.status_code == 200, history.text
        assert [row["last_run_id"] for row in history.json()] == [run["run_id"]]
        denied = client.get("/investigations", params=filters, headers=foreign)
        assert denied.status_code == 200, denied.text
        assert denied.json() == []
        excluded = client.get("/investigations", params={**filters, **nonmatching})
        assert excluded.status_code == 200, excluded.text
        assert excluded.json() == []


def test_rerun_gets_a_new_trace_linked_to_its_source(deployment, comparison):
    with deployment() as (client, _):
        original = completed_run(client, comparison)
        accepted = submit_run(
            client, original["investigation_id"], original["plan_version"],
            key="observability-rerun", source_run_id=original["run_id"],
        )
        assert accepted.status_code == 202, accepted.text
        rerun = wait_for_run(client, accepted.json()["status_url"])

        source_trace = read_trace(client, original).json()
        rerun_trace = read_trace(client, rerun).json()
        assert rerun_trace["trace_id"] != source_trace["trace_id"]
        assert rerun_trace["investigation_id"] == source_trace["investigation_id"]
        assert source_trace["trace_id"] in {link["trace_id"] for link in rerun_trace["links"]}


def test_reviewer_can_verify_retained_evidence_bytes_after_restart(deployment, comparison):
    with deployment() as (client, _):
        run = completed_run(client, comparison, sensitive=True)

    with deployment(role=Role.REVIEWER) as (client, foreign):
        saved = client.get(run["status_url"])
        assert saved.status_code == 200, saved.text
        for artifact in output_artifacts(saved.json()):
            assert artifact["availability"] == "available"
            for url in (artifact["url"], artifact["export_url"]):
                denied = client.get(url, headers=foreign)
                assert denied.status_code in {403, 404}, denied.text
            exported = client.get(artifact["export_url"])
            assert exported.status_code == 200, exported.text
            assert exported.content
            assert artifact["digest"] == "sha256:" + sha256(exported.content).hexdigest()
            assert SYNTHETIC_SECRET.encode() not in exported.content

        assert SYNTHETIC_SECRET not in saved.text
        trace = read_trace(client, saved.json())
        assert SYNTHETIC_SECRET not in trace.text


def test_accepted_measurements_have_one_durable_worker_attempt(deployment, comparison):
    with deployment() as (client, _):
        run = completed_run(client, comparison)
        replay = submit_run(
            client, run["investigation_id"], run["plan_version"], key="observability-run"
        )
        assert replay.status_code == 202, replay.text
        assert replay.json()["run_id"] == run["run_id"]

    with deployment(role=Role.REVIEWER) as (client, _):
        saved = client.get(run["status_url"])
        assert saved.status_code == 200, saved.text
        record = saved.json()
        attempts = record.get("attempts", [])
        assert len(attempts) == 1, "Submission retry must refer to a single recorded attempt"
        attempt = attempts[0]
        assert attempt["status"] == "succeeded"
        assert attempt["started_at"] and attempt["finished_at"]
        assert len(record["observations"]) == 2
        assert {arm["attempt_id"] for arm in record["observations"]} == {attempt["attempt_id"]}


def test_worker_process_loss_retains_partial_evidence_and_allows_a_deliberate_rerun(
    deployment, comparison, tmp_path,
):
    with deployment(inline=False) as (client, _):
        tenant = UUID(client.get("/session").json()["tenant_id"])
        investigation = create_investigation(client)["id"]
        plan = save_plan(client, investigation, {**comparison, "resource_limit": {"max_runtime_seconds": 2}})
        submitted = submit_run(client, investigation, plan["version"], key="before-worker-crash")
        assert submitted.status_code == 202, submitted.text
        run = submitted.json()
        assert client.get(run["status_url"]).json()["status"] == "queued"

        context = get_context("spawn")
        inference_started = context.Event()
        worker = context.Process(
            target=blocking_worker, args=(tmp_path / "observability.db", tenant, inference_started),
        )
        worker.start()
        try:
            assert inference_started.wait(timeout=10), "Worker did not reach the changed model call"
        finally:
            if worker.is_alive():
                worker.kill()
            worker.join(timeout=5)
            assert not worker.is_alive(), "Killed worker did not exit"
            worker.close()

    with deployment() as (client, _):
        deadline = monotonic() + 5
        while True:
            response = client.get(run["status_url"])
            assert response.status_code == 200, response.text
            interrupted = response.json()
            if interrupted["status"] == "interrupted" or monotonic() >= deadline:
                break
            sleep(0.15)
        assert interrupted["status"] == "interrupted", interrupted
        assert len(interrupted["attempts"]) == 1
        assert interrupted["attempts"][0]["completion"] == "unknown"
        assert [arm["condition"] for arm in interrupted["observations"]] == ["baseline"]
        assert interrupted["observations"][0]["output"] == {"text": "4"}
        assert "inference" in read_trace(client, interrupted).json()["missing_expected_spans"]

        replay = submit_run(client, investigation, plan["version"], key="before-worker-crash")
        assert replay.status_code == 202, replay.text
        assert replay.json()["run_id"] == interrupted["run_id"]
        accepted = submit_run(
            client, investigation, plan["version"], key="after-worker-crash",
            source_run_id=interrupted["run_id"],
        )
        assert accepted.status_code == 202, accepted.text
        recovered = wait_for_run(client, accepted.json()["status_url"])
        assert len(recovered["observations"]) == 2
        assert recovered["attempts"][0]["attempt_id"] != interrupted["attempts"][0]["attempt_id"]


def test_expired_trace_and_artifact_keep_a_metadata_marker(deployment, comparison, monkeypatch):
    with deployment() as (client, _):
        run = completed_run(client, comparison)
        until = datetime.fromisoformat(read_trace(client, run).json()["retention_until"])
        manifests = output_artifacts(run)

    class RetentionBoundary(datetime):
        @classmethod
        def now(cls, tz=None):
            return until.astimezone(tz) if tz else until.replace(tzinfo=None)

    monkeypatch.setattr("backend.api.app.datetime", RetentionBoundary)
    with deployment(role=Role.REVIEWER) as (client, _):
        trace = client.get(run["trace_url"])
        assert trace.status_code == 410, trace.text
        assert trace.json()["error"] == "expired"
        for manifest in manifests:
            response = client.get(manifest["export_url"])
            assert response.status_code == 410, response.text
            assert response.json()["error"] == "expired"

        saved = client.get(run["status_url"]).json()
        assert saved["trace_availability"] == "expired"
        assert [item["digest"] for item in output_artifacts(saved)] == [item["digest"] for item in manifests]
        assert all(item["availability"] == "expired" for item in saved["artifacts"])
        assert all(arm["output"] is None for arm in saved["observations"])
        assert {arm["missing_reason"] for arm in saved["observations"]} == {"Evidence expired."}


def test_otlp_export_retries_retained_trace_after_restart(deployment, comparison, tmp_path):
    with deployment() as (client, _):
        run = completed_run(client, comparison, sensitive=True)

    requests = []

    def receive(request):
        assert request.url.path == "/v1/traces"
        assert request.headers["content-type"] == "application/json"
        assert SYNTHETIC_SECRET.encode() not in request.content
        requests.append(json.loads(request.content))
        return httpx.Response(503 if len(requests) == 1 else 200, json={})

    database = tmp_path / "observability.db"
    with httpx.Client(transport=httpx.MockTransport(receive)) as receiver:
        store = ControlPlaneStore(database)
        export_investigation_traces(receiver, "https://collector.test/v1/traces", store)
        store.close()
        restarted = ControlPlaneStore(database)
        try:
            export_investigation_traces(receiver, "https://collector.test/v1/traces", restarted)
            export_investigation_traces(receiver, "https://collector.test/v1/traces", restarted)
        finally:
            restarted.close()

    assert len(requests) == 2
    assert requests[0] == requests[1]
    spans = [
        span for resource in requests[1]["resourceSpans"]
        for scope in resource["scopeSpans"] for span in scope["spans"]
    ]
    assert {span["traceId"] for span in spans} == {run["trace_id"]}
    assert {span["name"] for span in spans} == {"submission", "worker", "inference", "artifact_publication"}


def test_s3_adapter_reads_and_exports_verified_objects_after_restart(deployment, comparison):
    class Bucket:
        def __init__(self):
            self.objects = {}

        def put_object(self, *, Bucket, Key, Body, ContentType, Metadata):
            assert ContentType == "application/json"
            self.objects[Bucket, Key] = Body, Metadata

        def get_object(self, *, Bucket, Key):
            body, metadata = self.objects[Bucket, Key]
            return {"Body": BytesIO(body), "Metadata": metadata}

    storage = Bucket()
    with deployment(artifacts=S3ArtifactStore(storage, bucket="tests")) as (client, _):
        run = completed_run(client, comparison, sensitive=True)

    with deployment(artifacts=S3ArtifactStore(storage, bucket="tests"), role=Role.REVIEWER) as (client, _):
        manifest = output_artifacts(client.get(run["status_url"]).json())[0]
        exported = client.get(manifest["export_url"])
        assert exported.status_code == 200, exported.text
        assert "sha256:" + sha256(exported.content).hexdigest() == manifest["digest"]
        assert SYNTHETIC_SECRET.encode() not in exported.content
        object_id = next(key for key in storage.objects if key[1].endswith(manifest["id"] + ".json"))
        _, metadata = storage.objects[object_id]
        storage.objects[object_id] = b'{"output":{"text":"changed"}}', metadata
        rejected = client.get(manifest["export_url"])
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["error"] == "digest_mismatch"


@pytest.mark.parametrize(
    ("fault", "availability", "error_statuses"),
    [
        (ArtifactNotFoundError, "missing", {404, 410}),
        (EvidenceTamperError, "digest_mismatch", {409, 422}),
    ],
    ids=["missing-object", "tampered-object"],
)
def test_object_fault_is_reported_without_losing_original_digest(
    deployment, comparison, fault, availability, error_statuses
):
    artifacts = FaultingArtifactStore()
    with deployment(artifacts=artifacts) as (client, _):
        run = completed_run(client, comparison)
        reference = output_artifacts(run)[0]

    artifacts.fault = fault
    with deployment(artifacts=artifacts, role=Role.REVIEWER) as (client, foreign):
        reads_before = artifacts.reads
        denied = client.get(reference["url"], headers=foreign)
        assert denied.status_code in {403, 404}, denied.text
        assert artifacts.reads == reads_before
        response = client.get(reference["url"])
        assert response.status_code in error_statuses, response.text
        assert response.json()["error"] == availability
        assert artifacts.reads > reads_before

        saved = client.get(run["status_url"])
        assert saved.status_code == 200, saved.text
        retained = next(item for item in output_artifacts(saved.json()) if item["url"] == reference["url"])
        assert retained["availability"] == availability
        assert retained["digest"] == reference["digest"]

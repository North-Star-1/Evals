"""v0.3 Part 13 policy checks with synthetic evidence and local durable storage."""

from dataclasses import replace
from datetime import datetime
import json
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.tests.test_forensics_api import configured
from backend.tests.test_investigation_findings import body, post, start_finding, workspace
from backend.tests.test_investigation_observability import (
    EvidenceAdapter, SYNTHETIC_SECRET, completed_run, deployment, output_artifacts, read_trace,
)
from backend.tests.test_investigations_api import comparison


def test_shared_finding_rechecks_reader_after_restart(workspace):
    with workspace() as work:
        payload, run = start_finding(work)
        finding = body(post(work.client, "/findings", payload), 201)
        link = f"/findings/{finding['id']}"
        evidence = body(work.client.get(link), 200)["revisions"][0]["evidence_url"]

    with workspace() as work:
        for url in (link, evidence):
            allowed = work.client.get(url, headers=work.reviewer)
            assert allowed.status_code == 200
            assert run["run_id"] in allowed.text
            denied = work.client.get(url, headers=work.foreign)
            assert denied.status_code in {403, 404}
            assert run["run_id"] not in denied.text


def test_capture_does_not_grant_raw_export(configured):
    tenant, service, plan = configured
    args = dict(tenant_id=tenant, target_id="synthetic", mode="white_box",
                kind="capture", prompt="Synthetic prompt")
    with pytest.raises(PermissionError, match="Tensor export permission"):
        service.submit(**args, plan=plan.model_copy(update={"retain_raw_tensors": True}))
    job = service.submit(**args, plan=plan)
    service._pool.submit(lambda: None).result(timeout=3)
    capture = service.get(tenant, job)["capture"]
    assert capture["summaries"]["layer.0"]["mean"] == 2
    assert capture["raw_tensors"] is None


def test_nested_tool_credentials_have_explicit_redaction_markers():
    tenant = uuid4()
    store = ArtifactStore()
    payload = {"calls": [{"tool": "lookup", "headers": {"Authorization": SYNTHETIC_SECRET},
                          "arguments": {"api_key": SYNTHETIC_SECRET, "limit": 3}}]}
    artifact = store.put_artifact(tenant, "tools/lookup", payload)
    saved = store.get_artifact(tenant, artifact.ref, expected_digest=artifact.digest)
    assert saved == {"calls": [{"tool": "lookup", "headers": {"Authorization": "[REDACTED]"},
                                "arguments": {"api_key": "[REDACTED]", "limit": 3}}]}


def test_sensitive_run_links_recheck_tenant_after_restart(deployment, comparison):
    with deployment() as (client, _):
        run = completed_run(client, comparison, sensitive=True)

    with deployment(role=Role.REVIEWER) as (client, foreign):
        urls = [run["status_url"], run["trace_url"]]
        for item in output_artifacts(run):
            urls.extend([item["url"], item["export_url"]])
        for url in urls:
            allowed = client.get(url)
            assert allowed.status_code == 200
            assert SYNTHETIC_SECRET not in allowed.text
            denied = client.get(url, headers=foreign)
            assert denied.status_code in {403, 404}
            assert SYNTHETIC_SECRET not in denied.text
            assert all(item["digest"] not in denied.text for item in run["artifacts"])


def test_deadline_purges_stored_spans_and_bytes_but_keeps_digests(
    deployment, comparison, tmp_path, monkeypatch,
):
    database = tmp_path / "observability.db"

    def stored_counts():
        with sqlite3.connect(database) as db:
            record, = db.execute(
                "SELECT data_json FROM investigation_runs WHERE id=?", (run["run_id"],)
            ).fetchone()
            objects, = db.execute("SELECT count(*) FROM evidence_objects").fetchone()
            private, = db.execute("SELECT count(*) FROM investigation_plan_private_inputs").fetchone()
            return len(json.loads(record)["_trace"]["spans"]), objects, private

    with deployment() as (client, _):
        run = completed_run(client, comparison, sensitive=True)
        trace = read_trace(client, run).json()
        deadline = datetime.fromisoformat(trace["retention_until"])
        artifacts = output_artifacts(run)
        assert stored_counts() == (len(trace["spans"]), len(artifacts), 1)

    class Boundary(datetime):
        @classmethod
        def now(cls, tz=None):
            return deadline.astimezone(tz) if tz else deadline.replace(tzinfo=None)

    monkeypatch.setattr("backend.api.app.datetime", Boundary)
    with deployment(role=Role.REVIEWER) as (client, foreign):
        saved = body(client.get(run["status_url"]), 200)
        assert stored_counts() == (0, 0, 0)
        assert saved["trace_availability"] == "expired"
        assert [a["digest"] for a in saved["artifacts"]] == [a["digest"] for a in artifacts]
        for item in artifacts:
            for url in (item["url"], item["export_url"]):
                assert body(client.get(url), 410)["error"] == "expired"
                assert client.get(url, headers=foreign).status_code in {403, 404}


def test_job_export_requires_explicit_request_role_and_current_target(configured):
    tenant, service, plan = configured
    original = service.targets["synthetic"]
    approved = replace(original, rights=(*original.rights, "export_tensors"))
    service.targets["synthetic"] = approved
    tokens = TokenService(signing_secret="part13-synthetic-job-secret")

    def headers(role, owner=tenant):
        token = tokens.issue_actor_token(owner, uuid4(), role)
        return {"Authorization": f"Bearer {token}"}

    with TestClient(create_app(token_service=tokens, forensics_service=service)) as client:
        developer = headers(Role.DEVELOPER)
        job = service.submit(
            tenant_id=tenant, target_id="synthetic", mode="white_box", kind="capture",
            plan=plan.model_copy(update={"retain_raw_tensors": True}), prompt="Synthetic prompt",
        )
        service._pool.submit(lambda: None).result(timeout=3)
        url = f"/forensics/jobs/{job}"
        export = url + "?include_raw=true"
        for actor in (developer, headers(Role.REVIEWER), headers(Role.VIEWER)):
            result = body(client.get(url, headers=actor), 200)
            assert result["capture"]["raw_tensors"] is None
            assert result["capture"]["summaries"]["layer.0"]["mean"] == 2
            assert result["raw_omission_reason"]
        foreign = headers(Role.DEVELOPER, uuid4())
        assert body(client.get(url, headers=foreign), 403)["error"] == "tenant_isolation_violation"
        for actor in (headers(Role.REVIEWER), headers(Role.VIEWER), foreign):
            assert client.get(export, headers=actor).status_code == 403
        response = client.get(export, headers=developer)
        assert "no-store" in response.headers["cache-control"]
        assert body(response, 200)["capture"]["raw_tensors"] == {"layer.0": [[1.0, 3.0]]}
        for changed in (original, replace(approved, approved=False), replace(approved, revision="b" * 40)):
            service.targets["synthetic"] = changed
            assert client.get(export, headers=developer).status_code == 403


def test_model_credentials_masked_before_export_with_reason(deployment, comparison, monkeypatch):
    def generate(self, *, seed):
        return {"text": f"Bearer {SYNTHETIC_SECRET} client_secret={SYNTHETIC_SECRET}"}

    monkeypatch.setattr(EvidenceAdapter, "generate", generate)
    with deployment() as (client, _):
        run = completed_run(client, comparison, sensitive=True)
        assert run["plan_redaction_reason"]
        assert SYNTHETIC_SECRET not in json.dumps(run)
        assert run["observations"]
        for arm in run["observations"]:
            assert arm["redaction_reason"]
            assert arm["output"]["text"] == "Bearer [REDACTED] client_secret=[REDACTED]"
        for manifest in output_artifacts(run):
            exported = body(client.get(manifest["export_url"]), 200)
            assert exported["output"]["text"] == "Bearer [REDACTED] client_secret=[REDACTED]"

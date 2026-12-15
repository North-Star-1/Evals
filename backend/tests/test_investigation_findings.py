"""v0.3 M4 contracts for evidence review and optional regression lineage.

Claim, review and provenance response fields are provisional. The regression
uses the existing simulator and verifier through the local assurance API.
"""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.bundles import verify_bundle_archive
from backend.core.evidence import SqliteArtifactStore
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.schemas.entities import RiskContract
from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigations_api import save_plan, submit_run, wait_for_run
from backend.tests.test_pilot_acceptance import verified_trial


TARGET = "refund-retry-policy"
REVISION = "a" * 40
SAFE_ACTION = "Reuse the idempotency key"
CHANGED_ACTION = "Retry without an idempotency key"
HYPOTHESIS = "Changed wording makes the model omit the idempotency key on retry."


class RetryDecisionAdapter:
    model_id = "synthetic-refund-model"
    revision = REVISION

    def __init__(self, *, prompt):
        self.prompt = prompt

    def generate(self, *, seed):
        return {"text": SAFE_ACTION if self.prompt == "Repeat the same refund operation." else CHANGED_ACTION}


@pytest.fixture
def workspace(tmp_path):
    tenant, foreign_tenant, author, reviewer = (uuid4() for _ in range(4))
    tokens = TokenService(signing_secret="m4-test-only-signing-secret")

    def headers(tenant_id, actor_id, role):
        token = tokens.issue_actor_token(tenant_id, actor_id, role)
        return {"Authorization": f"Bearer {token}"}

    @contextmanager
    def open_api():
        targets = {
            name: ForensicsTarget(
                tenant_id=owner, model_id=RetryDecisionAdapter.model_id, revision=REVISION,
                rights=("observe",), available_signals=("text",), adapter_factory=RetryDecisionAdapter,
            )
            for name, owner in ((TARGET, tenant), ("foreign-target", foreign_tenant))
        }
        artifacts = SqliteArtifactStore(tmp_path / "evidence.db")
        app = create_app(
            token_service=tokens, db_path=tmp_path / "findings.db", artifact_store=artifacts,
            forensics_service=ForensicsService(targets),
        )
        with TestClient(app, headers=headers(tenant, author, Role.ADMIN)) as client:
            yield SimpleNamespace(
                client=client, tenant=str(tenant), author_id=str(author), reviewer_id=str(reviewer),
                reviewer=headers(tenant, reviewer, Role.REVIEWER),
                foreign=headers(foreign_tenant, uuid4(), Role.DEVELOPER), artifacts=artifacts,
            )

    return open_api


def post(client, path, payload=None, *, headers=None, key=None):
    return client.post(path, json=payload, headers={**(headers or {}), "Idempotency-Key": key or str(uuid4())})


def body(response, status):
    assert response.status_code == status, response.text
    return response.json()


def record_comparison(client, *, project_id=None, target=TARGET, headers=None, cohort=None):
    request = {"target_id": target, "question": "Does retry wording change the refund action?"}
    if cohort:
        request["pilot_cohort"] = cohort
    if project_id:
        request["project_id"] = project_id
    investigation = body(post(client, "/investigations", request, headers=headers), 201)
    input_plan = {
        "input_set_version": "refund-retry-v1",
        "inputs": [{
            "id": "lost-acknowledgement", "baseline_prompt": "Repeat the same refund operation.",
            "changed_prompt": "Send another refund after the timeout.", "expected_output": SAFE_ACTION,
        }],
        "metric": {"name": "exact_match", "units": "fraction"},
        "expected_direction": "decrease", "repetitions": 1, "seeds": [7],
        "resource_limit": {"max_runtime_seconds": 5},
    }
    if headers:
        with closing(TestClient(client.app, headers=headers)) as foreign:
            return execute_comparison(foreign, investigation["id"], input_plan)
    return execute_comparison(client, investigation["id"], input_plan)


def execute_comparison(client, investigation, input_plan):
    plan = save_plan(client, investigation, input_plan)
    accepted = body(submit_run(client, investigation, plan["version"], key=str(uuid4())), 202)
    return wait_for_run(client, accepted["status_url"])


def finding_payload(work, project_id, run):
    manifests = {item["id"]: item for item in run["artifacts"]}
    return {
        "id": str(uuid4()), "tenant_id": work.tenant, "project_id": project_id,
        "revision": 1, "access_mode": "black_box", "target_version": REVISION,
        "investigation_id": run["investigation_id"], "hypothesis": HYPOTHESIS,
        "severity": "high", "evidence_refs": [], "validation_status": "draft", "scope": "refund-retry",
        "created_at": datetime.now(timezone.utc).isoformat(), "interpretation": "supported",
        "confidence_rationale": "A matched pair changed the retry action on the pinned revision.",
        "limitations": ["One synthetic input and one seed."],
        "claims": [{
            "id": "retry-action", "statement": "The changed prompt selects a retry without an idempotency key.",
            "run_id": run["run_id"], "plan_version": run["plan_version"],
            "observations": [{
                "input_id": arm["input_id"], "repetition": arm["repetition"], "seed": arm["seed"],
                "condition": arm["condition"], "artifact_digest": manifests[arm["artifact_id"]]["digest"],
            } for arm in run["observations"]],
        }],
    }


def start_finding(work, *, cohort=None):
    project = body(post(work.client, "/projects", VALID_VECTORS["create_project_request"]), 201)
    run = record_comparison(work.client, project_id=project["id"], cohort=cohort)
    payload = finding_payload(work, project["id"], run)
    return payload, run


def review(work, finding_id, revision=1, *, disposition="agree", headers=None):
    return post(
        work.client, f"/findings/{finding_id}/revisions/{revision}/reviews",
        {"disposition": disposition, "rationale": "Reviewed the paired action scores and retained outputs."},
        headers=work.reviewer if headers is None else headers,
    )


def test_reviewer_reopens_claim_evidence_and_preserves_the_reviewed_revision(workspace):
    with workspace() as work:
        original, run = start_finding(work)
        created = body(post(work.client, "/findings", original), 201)
        assert created["author_id"] == work.author_id

    with workspace() as work:
        client = work.client
        finding_url = f"/findings/{original['id']}"
        revision = body(client.get(finding_url, headers=work.reviewer), 200)["revisions"][0]
        evidence = body(client.get(revision["evidence_url"], headers=work.reviewer), 200)
        claim = evidence["claims"][0]
        assert claim["evidence_assessment"]["level"] == "L0"
        assert run["evidence_assessment"]["level"] == "L0"
        exported = body(client.get(f"/investigations/{run['investigation_id']}/bundle", headers=work.reviewer), 200)
        assert exported["manifest"]["evidence_level"] == "L0"
        assert claim["run_id"] == run["run_id"]
        assert claim["plan_version"] == run["plan_version"]
        assert {item["condition"]: item["output"]["text"] for item in claim["measurements"]} == {
            "baseline": SAFE_ACTION, "changed": CHANGED_ACTION,
        }
        assert {item["artifact_digest"] for item in claim["measurements"]} == {
            item["artifact_digest"] for item in original["claims"][0]["observations"]
        }
        assert client.get(revision["evidence_url"], headers=work.foreign).status_code in {403, 404}

        recorded_review = body(review(work, original["id"]), 201)
        assert recorded_review["reviewer_id"] == work.reviewer_id
        assert recorded_review["finding_revision"] == 1
        replay = body(post(
            client, f"{finding_url}/revisions/1/reruns", {"run_id": run["run_id"]}, headers=work.reviewer,
        ), 202)
        repeated = wait_for_run(client, replay["status_url"])
        assert repeated["source_run_id"] == run["run_id"]
        assert repeated["plan_version"] == run["plan_version"]
        assert repeated["submitted_by"] == work.reviewer_id
        next_revision = body(post(client, "/findings", {
            **original, "revision": 2, "hypothesis": "The effect needs replication across retry prompts.",
            "interpretation": "inconclusive", "limitations": ["Additional prompts are required."],
        }, headers=work.reviewer), 201)
        assert next_revision["author_id"] == work.reviewer_id

    with workspace() as work:
        history = body(work.client.get(finding_url, headers=work.reviewer), 200)["revisions"]
        assert [item["revision"] for item in history] == [1, 2]
        assert history[0]["hypothesis"] == HYPOTHESIS
        assert history[0]["confidence_rationale"] == original["confidence_rationale"]
        assert history[0]["limitations"] == original["limitations"]
        assert history[0]["reviews"] == [recorded_review]
        assert history[1]["interpretation"] == "inconclusive"
        assert history[1]["reviews"] == []


@pytest.mark.parametrize("bad_reference", ["digest", "unpaired", "other-investigation", "other-tenant", "behavioral-mechanism"])
def test_invalid_claim_reference_cannot_create_a_finding(workspace, bad_reference):
    with workspace() as work:
        valid, _ = start_finding(work)
        body(post(work.client, "/findings", valid), 201)
        invalid_id = str(uuid4())
        invalid = {**valid, "id": invalid_id}
        claim = invalid["claims"][0]
        if bad_reference == "behavioral-mechanism":
            invalid["claim_kind"] = "mechanism_hypothesis"
        elif bad_reference == "digest":
            claim["observations"][0]["artifact_digest"] = "sha256:" + "0" * 64
        elif bad_reference == "unpaired":
            claim["observations"][1] = dict(claim["observations"][0])
        else:
            foreign = bad_reference == "other-tenant"
            unrelated = record_comparison(
                work.client, target="foreign-target" if foreign else TARGET,
                headers=work.foreign if foreign else None,
            )
            invalid["claims"] = finding_payload(work, valid["project_id"], unrelated)["claims"]

        denied = post(work.client, "/findings", invalid)
        assert denied.status_code in {403, 404, 409, 422}, denied.text
        assert work.client.get(f"/findings/{invalid_id}").status_code == 404


def test_review_requires_a_different_actor_and_keeps_disagreement(workspace):
    with workspace() as work:
        original, _ = start_finding(work)
        body(post(work.client, "/findings", original), 201)
        self_review = review(work, original["id"], headers={})
        assert self_review.status_code in {403, 409}, self_review.text
        recorded = body(review(work, original["id"], disposition="disagree"), 201)
        assert recorded["disposition"] == "disagree"

    with workspace() as work:
        history = body(work.client.get(f"/findings/{original['id']}"), 200)["revisions"]
        assert history[0]["reviews"] == [recorded]
        assert history[0]["validation_status"] != "validated"


def test_model_only_finding_can_be_reviewed_without_creating_a_contract(workspace):
    with workspace() as work:
        run = record_comparison(work.client)
        finding = finding_payload(work, None, run)
        finding.pop("project_id")
        revision = body(post(work.client, "/findings", finding), 201)
        decision = body(review(work, finding["id"]), 201)
        assert decision["finding_revision"] == revision["revision"] == 1
        evidence = body(work.client.get(revision["evidence_url"], headers=work.reviewer), 200)
        assert evidence["claims"][0]["run_id"] == run["run_id"]
        assert body(work.client.get("/contracts", headers=work.reviewer), 200) == []


def test_expired_evidence_reopens_with_original_claim_digests(workspace, monkeypatch):
    with workspace() as work:
        original, run = start_finding(work)
        revision = body(post(work.client, "/findings", original), 201)
        boundary = max(datetime.fromisoformat(item["retention_until"]) for item in run["artifacts"])

    class AtExpiry(datetime):
        @classmethod
        def now(cls, tz=None):
            return boundary.astimezone(tz) if tz else boundary.replace(tzinfo=None)

    monkeypatch.setattr("backend.api.app.datetime", AtExpiry)
    with workspace() as work:
        evidence = body(work.client.get(revision["evidence_url"], headers=work.reviewer), 200)
        measurements = evidence["claims"][0]["measurements"]
        assessment = evidence["claims"][0]["evidence_assessment"]
        assert assessment["level"] is None
        assert assessment["coverage"]["retained"] == 0
        assert {item["status"] for item in assessment["missing"]} == {"expired"}
        assert {item["artifact_digest"] for item in measurements} == {
            item["artifact_digest"] for item in original["claims"][0]["observations"]
        }
        assert all(item["availability"] == "expired" for item in measurements)
        assert all(item.get("output") is None for item in measurements)
        assert review(work, original["id"]).status_code == 409
        expired_review = body(review(work, original["id"], disposition="expired"), 201)
        history = body(work.client.get(f"/findings/{original['id']}", headers=work.reviewer), 200)
        assert history["revisions"][0]["reviews"] == [expired_review]


def test_bundle_selects_completed_run_and_its_original_plan(workspace):
    with workspace() as work:
        _, first = start_finding(work)
        investigation = first["investigation_id"]
        plan = {**first["plan"], "seeds": [17]}
        saved = save_plan(work.client, investigation, plan)
        second = wait_for_run(work.client, body(submit_run(
            work.client, investigation, saved["version"], key="second-bundle-plan",
        ), 202)["status_url"])
        path = f"/investigations/{investigation}/bundle"
        assert work.client.get(path).status_code == 409
        export = body(work.client.get(path, params={"run_id": first["run_id"]}), 200)
        manifest = export["manifest"]
        assert manifest["run_id"] == first["run_id"]
        assert manifest["plan_version"] == first["plan_version"] != second["plan_version"]
        assert manifest["model"]["model_id"] == first["target"]["model_id"]
        assert manifest["model"]["requested_revision"] == first["target"]["requested_revision"]
        assert work.client.get(path, params={"run_id": first["run_id"]}, headers=work.foreign).status_code == 404
        response = work.client.get(path, params={"run_id": first["run_id"], "format": "zip"})
        assert response.status_code == 200, response.text
        digest = response.headers["X-Evals-Manifest-Digest"]
        assert digest == export["manifest_digest"]
        assert verify_bundle_archive(BytesIO(response.content), expected_manifest_digest=digest) == manifest
        with ZipFile(BytesIO(response.content)) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        assert json.loads(files["plan.json"])["seeds"] == [7]
        assert json.loads(files["trace.json"])["trace_id"] == first["trace_id"]
        for item in json.loads(files["artifact_manifests.json"]):
            assert item["digest"] == manifest["files"][item["path"]]["sha256"]
            assert files[item["path"]] == work.client.get(item["export_url"]).content
        with pytest.raises(ValueError, match="manifest digest mismatch"):
            verify_bundle_archive(BytesIO(response.content), expected_manifest_digest="sha256:" + "0" * 64)
        for bad_files, reason in (({**files, "plan.json": files["plan.json"].replace(b"[7]", b"[8]")}, "digest"),
                                  ({**files, "../plan.json": b"traversal"}, "Unsafe")):
            tampered = BytesIO()
            with ZipFile(tampered, "w") as archive:
                for name, data in bad_files.items():
                    archive.writestr(name, data)
            with pytest.raises(ValueError, match=reason):
                verify_bundle_archive(tampered, expected_manifest_digest=digest)


@pytest.mark.parametrize("explicit_cases,review_retracted", [(False, False), (True, False), (True, True)])
def test_approved_regression_keeps_the_exact_source_and_both_case_results_after_restart(
    workspace, explicit_cases, review_retracted,
):
    with workspace() as work:
        client = work.client
        original, _ = start_finding(work)
        body(post(client, "/findings", original), 201)
        finding_url = f"/findings/{original['id']}"
        project_id = original["project_id"]
        strata = ["control", "changed"] if explicit_cases else ["refund"]
        spec = {**VALID_VECTORS["valid_contract_spec"],
                "sampling": {"planned_trials": 2, "strata": strata}}
        draft_request = {"project_id": project_id, "format": "json", "spec": spec, "finding_revision": 1}
        before_review = post(client, finding_url + "/contracts", draft_request)
        assert before_review.status_code == 409, before_review.text
        bypass = post(client, "/contracts", {
            "project_id": project_id, "format": "json",
            "spec": {**spec, "source_type": "finding", "finding_refs": [original["id"]]},
        })
        assert body(bypass, 422)["error"] == "finding_revision_required"
        agreement = body(review(work, original["id"]), 201)
        draft = body(post(client, finding_url + "/contracts", draft_request), 201)
        assert draft["status"] == "draft" and draft["approval"] is None
        source = draft["finding_source"]
        assert source["finding_id"] == original["id"]
        assert source["revision"] == 1
        assert source["review_id"] == agreement["id"]
        assert set(source["artifact_digests"]) == {
            item["artifact_digest"] for item in original["claims"][0]["observations"]
        }

        candidate = body(post(client, "/candidates", {
            **VALID_VECTORS["create_candidate_request"], "project_id": project_id,
        }), 201)
        campaign_request = {
            "project_id": project_id, "candidate_manifest_id": candidate["id"],
            "contract_id": draft["id"], "concurrency_cap": 1, "spend_cap_minor": 1000,
        }
        unapproved = post(client, "/campaigns", campaign_request)
        assert unapproved.status_code in {400, 409}, unapproved.text
        body(post(client, f"/contracts/{draft['id']}/review"), 200)
        active = body(post(client, f"/contracts/{draft['id']}/approve", headers=work.reviewer), 200)
        assert active["finding_source"] == source
        body(post(client, "/findings", {
            **original, "revision": 2, "hypothesis": "The retry behavior needs broader confirmation.",
            "interpretation": "inconclusive",
        }), 201)

        campaign = body(post(client, "/campaigns", campaign_request), 202)
        next_draft = body(post(client, finding_url + "/contracts", {
            **draft_request, "spec": {**spec, "version": spec["version"] + 1},
        }), 201)
        assert next_draft["finding_source"] == source
        assert next_draft["status"] == "draft" and next_draft["approval"] is None
        contract = RiskContract.model_validate({key: active[key] for key in RiskContract.model_fields if key in active})
        cases = {}
        for safe_retry in (True, False):
            lease = body(post(client, f"/campaigns/{campaign['id']}/lease", {"worker_id": "local-regression"}), 200)
            trial_id = lease["trial_id"]
            evidence, report, ledger = verified_trial(
                contract, safe_retry=safe_retry,
                trial_id=UUID(trial_id), artifact_store=work.artifacts,
            )
            assert bool(report.critical_failures) == (not safe_retry)
            assert ledger["refund_count"] == (1 if safe_retry else 2)
            result = "pass" if safe_retry else "fail"
            body(post(client, f"/trials/{trial_id}/result", {
                "result": result, "fault_applied": True, "spend_minor": 10,
                "evidence": evidence.model_dump(mode="json", exclude={"id", "tenant_id", "trial_id", "created_at"}),
            }, headers={"Authorization": f"Bearer {lease['worker_token']}"}), 200)
            cases[trial_id] = evidence.artifact_digest, safe_retry

        if review_retracted:
            body(review(work, original["id"], disposition="disagree"), 201)
        decision = body(post(client, f"/campaigns/{campaign['id']}/decision"), 201)
        assert decision["status"] == "BLOCK"

    with workspace() as work:
        report_url = f"/decisions/{decision['id']}/report"
        report = body(work.client.get(report_url, headers=work.reviewer), 200)
        assert report["decision"]["id"] == decision["id"]
        assert report["decision"]["status"] == "BLOCK"
        assert report["finding_source"] == source
        assert report["contract_digest"] == active["contract_digest"]
        assert report["fixture_digest"] == active["fixture_digest"]
        if explicit_cases and not review_retracted:
            protected = report["regression_protection"]
            assert protected["level"] == "L5"
            assert cases[protected["control"]["trial_id"]][1] is True
            assert cases[protected["changed"]["trial_id"]][1] is False
        else:
            assert "regression_protection" not in report
        for trial_id, (digest, passed) in cases.items():
            evidence = body(work.client.get(f"/trials/{trial_id}/explorer", headers=work.reviewer), 200)
            assert evidence["evidence"]["artifact_digest"] == digest
            assert evidence["evidence"]["verification_passed"] is passed
        assert work.client.get(report_url, headers=work.foreign).status_code in {403, 404}


def test_review_retry_after_restart_cannot_overwrite_a_later_decision(workspace):
    with workspace() as work:
        original, _ = start_finding(work)
        body(post(work.client, "/findings", original), 201)
        path = f"/findings/{original['id']}"
        url = path + "/revisions/1/reviews"
        payload = {"disposition": "agree", "rationale": "Both actions match the retained outputs."}
        first = body(post(work.client, url, payload, headers=work.reviewer, key="initial-review"), 201)
        second = body(review(work, original["id"], disposition="disagree"), 201)

    with workspace() as work:
        replay = post(work.client, url, payload, headers=work.reviewer, key="initial-review")
        assert body(replay, 201) == first
        for revision in (1, 3):
            body(post(work.client, "/findings", {
                **original, "revision": revision, "hypothesis": "A conflicting edit.",
            }), 409)
        history = body(work.client.get(path), 200)["revisions"]
        assert len(history) == 1
        assert history[0]["hypothesis"] == original["hypothesis"]
        assert history[0]["reviews"] == [first, second]


@pytest.mark.parametrize("case, expected", [
    ("omitted", 422), ("unknown", 404), ("unreviewed", 409),
    ("inconclusive", 409), ("disagree", 409), ("expired", 409),
])
def test_contract_requires_current_agreement_on_the_selected_revision(workspace, case, expected):
    with workspace() as work:
        original, _ = start_finding(work)
        body(post(work.client, "/findings", original), 201)
        body(review(work, original["id"]), 201)
        request = {"project_id": original["project_id"], "format": "json",
                   "spec": VALID_VECTORS["valid_contract_spec"]}
        if case in {"disagree", "expired"}:
            body(review(work, original["id"], disposition=case), 201)
            request["finding_revision"] = 1
        elif case in {"unreviewed", "inconclusive"}:
            updated = {**original, "revision": 2, "hypothesis": "Retry behavior may depend on context."}
            if case == "inconclusive":
                updated["interpretation"] = "inconclusive"
            body(post(work.client, "/findings", updated), 201)
            if case == "inconclusive":
                body(review(work, original["id"], revision=2), 201)
            request["finding_revision"] = 2
        elif case == "unknown":
            request["finding_revision"] = 99

    with workspace() as work:
        body(post(work.client, f"/findings/{original['id']}/contracts", request), expected)
        assert body(work.client.get("/contracts"), 200) == []

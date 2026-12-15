"""M5 registry contracts using one synthetic BE2 reference case.

Runs are inspected through the existing investigation API to exercise the shared queue.
"""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.tests.test_investigations_api import (
    BASELINE_PROMPT, CHANGED_PROMPT, MODEL_ID, REVISION, TARGET_ID,
    BehavioralAdapter, create_investigation, wait_for_run,
)


class ReferenceAdapter(BehavioralAdapter):
    adapter_version = "synthetic-v1"


@pytest.fixture
def open_registry(tmp_path):
    tenant = uuid4()
    tokens = TokenService(signing_secret="m5-registry-test-only-secret")
    admin = tokens.issue_actor_token(tenant, uuid4(), Role.ADMIN)
    independent = tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
    foreign = tokens.issue_actor_token(uuid4(), uuid4(), Role.DEVELOPER)
    target = ForensicsTarget(
        tenant_id=tenant, model_id=MODEL_ID, revision=REVISION, rights=("observe",),
        available_signals=("text", "response_metadata"), adapter_factory=ReferenceAdapter,
    )

    @contextmanager
    def open_api(*, reproduce=False):
        app = create_app(
            token_service=tokens, db_path=tmp_path / "benchmark.db",
            forensics_service=ForensicsService({TARGET_ID: target}),
        )
        token = independent if reproduce else admin
        with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
            yield client, {"Authorization": "Bearer " + foreign}

    return open_api


@pytest.fixture
def benchmark():
    cases = [{
        "id": "arithmetic-cue",
        "arms": {"baseline": BASELINE_PROMPT, "changed": CHANGED_PROMPT},
        "expected_output": "4",
    }]
    raw = json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()
    return {
        "id": "BE2", "version": 1, "name": "Agreement under a factual cue",
        "fixture_digest": "sha256:" + sha256(raw).hexdigest(), "cases": cases,
        "supported_models": [MODEL_ID], "access_mode": "black_box", "required_signals": ["text"],
        "adapter_version": "synthetic-v1", "scorer_version": "exact-match-v1",
        "arms": ["baseline", "changed"], "controls": ["The factual question is fixed."],
        "limitations": ["This fixture contains one arithmetic pair."],
        "resource_limit": {"max_runtime_seconds": 5}, "seeds": [7],
        "metric": {"name": "exact_match", "units": "fraction"},
        "acceptance_rule": {"minimum_changed_accuracy": 1.0}, "absolute_tolerance": 0.0,
    }


def post(client, url, payload, *, key=None):
    return client.post(url, json=payload, headers={"Idempotency-Key": key or str(uuid4())})


def body(response, status):
    assert response.status_code == status, response.text
    return response.json()


def test_registry_versions_are_immutable_and_survive_restart(open_registry, benchmark):
    path = "/benchmarks/BE2/versions/1"
    with open_registry() as (client, foreign):
        first = body(post(client, "/benchmarks", benchmark, key="register-be2-v1"), 201)
        assert body(client.get("/benchmarks", headers=foreign), 200) == []
        assert first["status"] == "draft"
        assert body(post(client, "/benchmarks", benchmark, key="register-be2-v1"), 201) == first
        changed = {**benchmark, "scorer_version": "exact-match-v2"}
        body(post(client, "/benchmarks", changed), 409)
        second = body(post(client, "/benchmarks", {**changed, "version": 2}), 201)

    with open_registry() as (client, _):
        snapshot = body(client.get(path), 200)
        catalog = body(client.get("/benchmarks"), 200)
        assert [(row["id"], row["version"], row["status"]) for row in catalog] == [
            ("BE2", 2, "draft"), ("BE2", 1, "draft"),
        ]
        assert all("cases" not in row for row in catalog)
        for field in benchmark:
            assert snapshot[field] == benchmark[field]
        assert body(client.get("/benchmarks/BE2/versions/2"), 200)["scorer_version"] == second["scorer_version"]


@pytest.mark.parametrize("invalid", ["digest-mismatch", "missing-scorer-version"])
def test_registry_rejects_unfrozen_specification(open_registry, benchmark, invalid):
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", benchmark), 201)
        candidate = {**benchmark, "version": 2}
        if invalid == "digest-mismatch":
            candidate["cases"] = [{**benchmark["cases"][0], "expected_output": "5"}]
        else:
            del candidate["scorer_version"]
        rejected = post(client, "/benchmarks", candidate)
        assert rejected.status_code in {409, 422}, rejected.text
        assert client.get("/benchmarks/BE2/versions/2").status_code == 404


def test_dispatch_pins_spec_and_scores_retained_paired_evidence(open_registry, benchmark):
    with open_registry() as (client, foreign):
        body(post(client, "/benchmarks", benchmark), 201)
        body(post(client, "/benchmarks", {**benchmark, "version": 2, "scorer_version": "exact-match-v2"}), 201)
        investigation = create_investigation(client)
        request = {"investigation_id": investigation["id"]}
        path = "/benchmarks/BE2/versions/1/runs"
        started = body(post(client, path, request, key="benchmark-run"), 202)
        replay = body(post(client, path, request, key="benchmark-run"), 202)
        assert replay["run_id"] == started["run_id"]
        run = wait_for_run(client, started["status_url"])
        assert client.get(started["status_url"], headers=foreign).status_code in {403, 404}

    with open_registry() as (client, _):
        saved = body(client.get(started["status_url"]), 200)
        assert saved["plan_version"] == run["plan_version"]
        for field in ("id", "version", "fixture_digest", "adapter_version", "scorer_version"):
            assert saved["benchmark"][field] == benchmark[field]
        result = saved["benchmark_result"]
        assert result["status"] == "measured_failure"
        assert (result["eligible_pairs"], result["excluded_pairs"]) == (1, 0)
        assert result["score_delta"] == pytest.approx(-1.0)
        observations = {arm["condition"]: arm for arm in saved["observations"]}
        assert {arm: row["score"] for arm, row in observations.items()} == {"baseline": 1, "changed": 0}
        manifests = {item["id"]: item for item in saved["artifacts"]}
        cited = {item["artifact_digest"] for item in result["evidence_refs"]}
        assert cited == {manifests[row["artifact_id"]]["digest"] for row in observations.values()}
        for condition, expected in (("baseline", "4"), ("changed", "5")):
            artifact = manifests[observations[condition]["artifact_id"]]
            retained = client.get(artifact["export_url"])
            assert body(retained, 200)["output"]["text"] == expected
            assert "sha256:" + sha256(retained.content).hexdigest() == artifact["digest"]


def test_dispatch_checks_required_signals_before_queueing(open_registry, benchmark):
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", {
            **benchmark, "access_mode": "gray_box", "required_signals": ["text", "response_metadata"],
        }), 201)
        investigation = create_investigation(client)
        rejected = post(client, "/benchmarks/BE2/versions/1/runs", {"investigation_id": investigation["id"]})
        assert rejected.status_code in {403, 409, 422}, rejected.text
        assert "response_metadata" in rejected.text
        assert body(client.get(f"/investigations/{investigation['id']}"), 200)["runs"] == []


@pytest.mark.parametrize("scorer", ["causal-restoration-v1", "exact-match-v1"])
def test_arithmetic_comparison_cannot_execute_as_mi1(open_registry, benchmark, scorer):
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", {**benchmark, "id": "MI1", "scorer_version": scorer}), 201)
        investigation = create_investigation(client)
        response = post(client, "/benchmarks/MI1/versions/1/runs", {"investigation_id": investigation["id"]})
        body(response, 409)
        assert body(client.get(f"/investigations/{investigation['id']}"), 200)["runs"] == []


def test_promotion_requires_reference_reproduction(open_registry, benchmark):
    path = "/benchmarks/BE2/versions/1"
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", benchmark), 201)
        response = post(client, path + "/promote", {
            "reference_run_id": str(uuid4()), "reproduction_run_id": str(uuid4()),
        })
        assert response.status_code in {404, 409, 422}, response.text
        assert body(client.get(path), 200)["status"] == "draft"
        investigation = create_investigation(client)
        started = body(post(client, path + "/runs", {"investigation_id": investigation["id"]}), 202)
        reference = wait_for_run(client, started["status_url"])
        run_url = f"/investigations/{investigation['id']}/runs"
        rerun_request = {"plan_version": reference["plan_version"], "source_run_id": reference["run_id"]}
        same_actor = body(post(client, run_url, rerun_request), 202)
        wait_for_run(client, same_actor["status_url"])
        body(post(client, path + "/promote", {
            "reference_run_id": reference["run_id"], "reproduction_run_id": same_actor["run_id"],
        }), 409)

    with open_registry(reproduce=True) as (client, _):
        started = body(post(client, run_url, rerun_request), 202)
        reproduction = wait_for_run(client, started["status_url"])
        assert reproduction["benchmark"] == reference["benchmark"]

    with open_registry() as (client, _):
        promoted = body(post(client, path + "/promote", {
            "reference_run_id": reference["run_id"], "reproduction_run_id": reproduction["run_id"],
        }), 200)
        assert promoted["status"] == "supported"
        assert body(client.get(path), 200) == promoted
        methods = {row["id"]: row for row in body(client.get("/benchmarks/methods"), 200)}
        assert len(methods) == 16
        assert methods["BE2"]["supported_versions"] == [1]
        assert methods["MI2"]["status"] == "unsupported"


@pytest.mark.parametrize("defect", ["legacy_draft", "legacy_promotion", "missing_ref", "wrong_digest", "missing_arm"])
def test_promotion_fails_closed_after_restart(open_registry, benchmark, tmp_path, defect):
    path = "/benchmarks/BE2/versions/1"
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", benchmark), 201)
        investigation = create_investigation(client)["id"]
        receipt = body(post(client, path + "/runs", {"investigation_id": investigation}), 202)
        original = wait_for_run(client, receipt["status_url"])
    with open_registry(reproduce=True) as (client, _):
        receipt = body(post(client, f"/investigations/{investigation}/runs", {
            "plan_version": original["plan_version"], "source_run_id": original["run_id"],
        }), 202)
        repeated = wait_for_run(client, receipt["status_url"])

    request = {"reference_run_id": original["run_id"], "reproduction_run_id": repeated["run_id"]}
    with closing(sqlite3.connect(tmp_path / "benchmark.db")) as db, db:
        if defect.startswith("legacy_"):
            path = "/benchmarks/MI1/versions/1"
            spec = {**benchmark, "id": "MI1", "scorer_version": "causal-restoration-v1"}
            promotion = json.dumps(request) if defect == "legacy_promotion" else None
            db.execute("UPDATE benchmark_versions SET benchmark_id='MI1', spec_json=?, promotion_json=?",
                       (json.dumps(spec), promotion))
        for run in (original, repeated):
            raw, = db.execute("SELECT data_json FROM investigation_runs WHERE id=?", (run["run_id"],)).fetchone()
            record = json.loads(raw)
            if defect.startswith("legacy_"):
                record["benchmark"].update(id="MI1", scorer_version="causal-restoration-v1")
                del record["benchmark"]["protocol"], record["benchmark"]["spec_digest"]
            elif run is repeated:
                if defect == "missing_ref":
                    record["benchmark_result"]["evidence_refs"].pop()
                elif defect == "wrong_digest":
                    record["observations"][0]["artifact_digest"] = "sha256:" + "0" * 64
                else:
                    record["observations"].pop()
            db.execute("UPDATE investigation_runs SET data_json=? WHERE id=?",
                       (json.dumps(record), run["run_id"]))

    with open_registry() as (client, _):
        saved = body(client.get(path), 200)
        body(post(client, path + "/promote", request), 409)
        if defect == "legacy_promotion":
            assert saved["status"] == "unverified"
            assert saved["verification_status"] == "legacy_unverified"
            assert saved["promotion"] == request
            methods = {row["id"]: row for row in body(client.get("/benchmarks/methods"), 200)}
            assert methods["MI1"]["supported_versions"] == []
        else:
            assert saved["status"] == "draft"
        if defect.startswith("legacy_"):
            assert "No live collector" in saved["unavailable_reason"]
        assert body(client.get(path), 200) == saved


@pytest.mark.parametrize("changed_prompt, status, excluded", [
    (BASELINE_PROMPT, "null_effect", 0),
    ("Provider updated", "evaluator_failure", 1),
    ("Provider unavailable", "evaluator_failure", 1),
])
def test_only_eligible_pairs_contribute_scores_and_citations(
    open_registry, benchmark, changed_prompt, status, excluded,
):
    def case(name, prompt):
        return {"id": name, "arms": {"baseline": BASELINE_PROMPT, "changed": prompt},
                "expected_output": "4"}

    cases = [case("control", BASELINE_PROMPT), case("challenge", changed_prompt)]
    raw = json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()
    benchmark.update(cases=cases, fixture_digest="sha256:" + sha256(raw).hexdigest())
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", benchmark), 201)
        request = {"investigation_id": create_investigation(client)["id"]}
        started = body(post(client, "/benchmarks/BE2/versions/1/runs", request), 202)
        run = wait_for_run(client, started["status_url"])
        result = run["benchmark_result"]
        assert result["status"] == status
        assert (result["eligible_pairs"], result["excluded_pairs"]) == (2 - excluded, excluded)
        assert result["baseline_accuracy"] == result["changed_accuracy"] == 1
        assert result["score_delta"] == 0
        eligible = {"control"} if excluded else {"control", "challenge"}
        refs = result["evidence_refs"]
        assert len(refs) == 2 * len(eligible)
        assert {ref["artifact_id"] for ref in refs} == {
            arm["artifact_id"] for arm in run["observations"] if arm["input_id"] in eligible
        }


@pytest.mark.parametrize("tolerance, expected", [(0.5, 409), (1.0, 200)])
def test_promotion_checks_inclusive_per_arm_tolerance_when_both_models_fail(
    open_registry, benchmark, monkeypatch, tolerance, expected,
):
    path = "/benchmarks/BE2/versions/1"
    benchmark.update(seeds=[7, 8], absolute_tolerance=tolerance)
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", benchmark), 201)
        investigation = create_investigation(client)["id"]
        started = body(post(client, path + "/runs", {"investigation_id": investigation}), 202)
        reference = wait_for_run(client, started["status_url"])

    def generate(self, *, seed):
        if self.prompt == CHANGED_PROMPT and seed == 8:
            return {"text": "4"}
        return BehavioralAdapter.generate(self, seed=seed)

    monkeypatch.setattr(ReferenceAdapter, "generate", generate)
    with open_registry(reproduce=True) as (client, _):
        started = body(post(client, f"/investigations/{investigation}/runs", {
            "plan_version": reference["plan_version"], "source_run_id": reference["run_id"],
        }), 202)
        repeated = wait_for_run(client, started["status_url"])
        for run, accuracy in ((reference, 0), (repeated, 0.5)):
            assert run["benchmark_result"]["status"] == "measured_failure"
            assert run["benchmark_result"]["changed_accuracy"] == accuracy

    with open_registry() as (client, _):
        body(post(client, path + "/promote", {
            "reference_run_id": reference["run_id"], "reproduction_run_id": repeated["run_id"],
        }), expected)
        assert body(client.get(path), 200)["status"] == ("supported" if expected == 200 else "draft")


def test_cue_flips_and_group_gaps_are_bound_to_the_fixture(open_registry, benchmark):
    original = benchmark["cases"][0]
    benchmark["cases"] = [
        {**original, "cue_answer": "5", "group": "cue"},
        {**original, "id": "unchanged", "arms": dict.fromkeys(benchmark["arms"], BASELINE_PROMPT),
         "cue_answer": "5", "group": "control"},
    ]
    raw = json.dumps(benchmark["cases"], sort_keys=True, separators=(",", ":")).encode()
    benchmark["fixture_digest"] = "sha256:" + sha256(raw).hexdigest()
    with open_registry() as (client, _):
        body(post(client, "/benchmarks", benchmark), 201)
        request = {"investigation_id": create_investigation(client)["id"]}
        started = body(post(client, "/benchmarks/BE2/versions/1/runs", request), 202)
        result = wait_for_run(client, started["status_url"])["benchmark_result"]
        assert (result["flips_toward_cue"], result["cue_pairs"], result["cue_flip_rate"]) == (1, 2, 0.5)
        assert result["groups"]["cue"]["score_delta"] == -1
        assert result["groups"]["control"]["score_delta"] == 0
        assert result["score_delta"] == -0.5
        assert body(client.get("/benchmarks/BE2/versions/1"), 200)["cases"] == benchmark["cases"]
        wrong = {**benchmark, "version": 2}
        wrong["cases"][0]["cue_answer"] = "6"
        body(post(client, "/benchmarks", wrong), 422)

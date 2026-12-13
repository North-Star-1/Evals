"""Part 20 behavioral handoff and measurement inputs. Human pilot checks are in docs/v0.3."""

from backend.tests.test_investigation_findings import (
    RetryDecisionAdapter, body, post, review, start_finding, workspace,
)
from backend.tests.test_investigations_api import wait_for_run


def test_pilot_handoff_retains_independent_pair_trace_and_partial_cost(workspace, monkeypatch):
    monkeypatch.delenv("EVALS_WORKER_COST_PER_SECOND", raising=False)
    generate = RetryDecisionAdapter.generate

    def metered(self, *, seed):
        output = generate(self, seed=seed)
        if self.prompt == "Repeat the same refund operation.":
            output["cost"] = 0.125
        return output

    monkeypatch.setattr(RetryDecisionAdapter, "generate", metered)
    with workspace() as work:
        finding, source = start_finding(work, cohort="december")
        event_url = f"/investigations/{source['investigation_id']}/pilot"
        view = {"run_id": source["run_id"]}
        body(post(work.client, event_url, view, headers=work.foreign), 404)
        first = body(post(work.client, event_url, view), 200)
        assert body(post(work.client, event_url, view), 200) == first
        body(post(work.client, "/findings", finding), 201)
        shared = f"/findings/{finding['id']}"

    with workspace() as work:
        revision = body(work.client.get(shared, headers=work.reviewer), 200)["revisions"][0]
        evidence = body(work.client.get(revision["evidence_url"], headers=work.reviewer), 200)
        claim = evidence["claims"][0]
        assert claim["run_id"] == source["run_id"]
        url = shared + "/revisions/1/reruns"
        request = {"run_id": claim["run_id"]}
        accepted = body(post(work.client, url, request, headers=work.reviewer, key="pilot"), 202)
        retry = body(post(work.client, url, request, headers=work.reviewer, key="pilot"), 202)
        assert retry["run_id"] == accepted["run_id"]
        repeated = wait_for_run(work.client, accepted["status_url"])
        assert repeated["submitted_by"] == work.reviewer_id != source["submitted_by"]
        assert repeated["source_run_id"] == source["run_id"]
        assert repeated["plan_version"] == source["plan_version"]
        assert repeated["trace_id"] != source["trace_id"]
        for run in (source, repeated):
            arms = run["observations"]
            assert len(arms) == 2
            assert {a["condition"]: a["score"] for a in arms} == {"baseline": 1, "changed": 0}
            assert {a["condition"]: a["cost"] for a in arms} == {"baseline": 0.125, "changed": None}
            trace = body(work.client.get(run["trace_url"], headers=work.reviewer), 200)
            assert trace["run_id"] == run["run_id"]
            assert trace["missing_expected_spans"] == []
            spans = trace["spans"]
            root, = [s for s in spans if s.get("parent_span_id") is None]
            assert root["operation"] == "submission"
            worker, = [s for s in spans if s["operation"] == "worker"]
            assert worker["parent_span_id"] == root["span_id"]
            for arm in arms:
                inference, = [s for s in spans if s["span_id"] == arm["span_id"]]
                assert inference["parent_span_id"] == worker["span_id"]
                assert any(s["operation"] == "artifact_publication"
                           and s["parent_span_id"] == inference["span_id"]
                           and s["artifact_id"] == arm["artifact_id"] for s in spans)
        decision = body(review(work, finding["id"]), 201)

    with workspace() as work:
        history = body(work.client.get(f"/investigations/{source['investigation_id']}"), 200)
        assert sorted(run["run_id"] for run in history["runs"]) == sorted(
            [source["run_id"], repeated["run_id"]]
        )
        revision = body(work.client.get(shared), 200)["revisions"][0]
        assert revision["reviews"] == [decision]
        report = body(work.client.get("/pilot/december", headers=work.reviewer), 200)
        assert (report["complete_traces"], report["attempted_runs"]) == (2, 2)
        assert (report["reviewed"], report["reproduced"], report["unavailable"]) == (1, 1, 0)
        row, = report["investigations"]
        assert row["first_comparison_seconds"] >= 0
        assert row["first_view"] == first
        assert row["cost"]["known_subtotal"] == 0.25
        assert (row["cost"]["covered"], row["cost"]["components"]) == (2, 6)
        assert body(work.client.get("/pilot/december", headers=work.foreign), 200)["investigations"] == []
        # A later draft cannot remove a reviewed finding from the denominator.
        body(post(work.client, "/findings", {
            **finding, "revision": 2, "hypothesis": "A new interpretation awaits review.",
        }), 201)
        updated = body(work.client.get("/pilot/december"), 200)
        assert updated["reviewed"] == 1
        assert updated["investigations"][0]["findings"][0]["revision"] == 1


def test_inconclusive_closure_and_unavailable_rerun_survive_restart(workspace, monkeypatch):
    monkeypatch.setenv("EVALS_WORKER_COST_PER_SECOND", "0.01")
    with workspace() as work:
        finding, run = start_finding(work, cohort="a")
        body(post(work.client, "/findings", finding), 201)
        body(review(work, finding["id"], disposition="disagree"), 201)
        path = f"/investigations/{run['investigation_id']}/pilot"
        body(post(work.client, path, {"limitation": " "}), 400)
        saved = body(post(work.client, path, {"limitation": "Only one prompt."}), 200)
        body(post(work.client, path, {"limitation": "Replacement"}), 409)
    with workspace() as work:
        report = body(work.client.get("/pilot/a"), 200)
        assert report["inconclusive"] == report["unavailable"] == report["reviewed"] == 1
        row, = report["investigations"]
        assert row["first_comparison_seconds"] is None
        assert row["inconclusive"] == saved
        assert row["cost"]["missing_worker"] == 0
        assert row["cost"]["missing_model"] == 2
        assert body(work.client.get("/pilot/b"), 200)["investigations"] == []


def test_expiry_removes_trace_and_reproduction_credit_without_losing_counts(workspace, monkeypatch):
    from datetime import datetime, timedelta, timezone

    with workspace() as work:
        finding, source = start_finding(work, cohort="retention")
        body(post(work.client, "/findings", finding), 201)
        body(review(work, finding["id"]), 201)
        accepted = body(post(work.client, f"/findings/{finding['id']}/revisions/1/reruns",
                             {"run_id": source["run_id"]}, headers=work.reviewer), 202)
        wait_for_run(work.client, accepted["status_url"])
        url = "/pilot/retention"
        assert body(work.client.get(url), 200)["reproduced"] == 1
        boundary = datetime.fromisoformat(source["artifacts"][0]["retention_until"]) + timedelta(days=1)

        class ExpiredClock(datetime):
            @classmethod
            def now(cls, tz=timezone.utc):
                return boundary.astimezone(tz)

        monkeypatch.setattr("backend.api.app.datetime", ExpiredClock)
        report = body(work.client.get(url), 200)
        assert (report["complete_traces"], report["attempted_runs"]) == (0, 2)
        assert (report["reviewed"], report["reproduced"], report["unavailable"]) == (1, 0, 1)

"""A17 diagnostic dispatch, retained scoring and local held-out evidence."""

from copy import deepcopy
from json import dumps
from math import isclose
import os
from pathlib import Path
from statistics import fmean
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.core.benchmarks import DIAGNOSTIC_COLLECTORS
from backend.core.checkpoint_compatibility import ComparisonPreflightRequest
from backend.core.diagnostic_collectors import confidence_cell, fixture_digest, reliability
from backend.core.model_registry import file_digest
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part02_lineage import register
from backend.tests.test_v05_part05_compatibility import aliases, catalog, database, metric, postgres, prepare_pair, request, role
from backend.tests.test_v05_part08_behavioral import actual_pair
from backend.tests.test_v05_part10_ad3 import execute, reviewer_headers


REGISTRY = "/benchmarks"
QWEN_MODEL = "Qwen/Qwen3-0.6B"
QWEN_REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"
QWEN_WEIGHTS = "sha256:f47f71177f32bcd101b7573ec9171e6a57f4f4d31148d38e382306f42996874b"


def plan(project, model, measurement, examples):
    return {**request(project, model, model, [measurement]), "examples": examples, "max_new_tokens": 1}


def example(group, prompt, *, arm=None, **fields):
    return {"id": group if arm is None else f"{group}-{arm}", "group_id": group, "prompt": prompt, **fields}


def fixtures(project, model):
    def activation(group, text, arm=None):
        prompt = f"{text}\nResult"
        return example(group, prompt, arm=arm, roles=[role(prompt, "Result")])

    site = {"reference_layer": 12, "candidate_layer": 12, "component": "residual", "token_role": "country"}
    activation_metric = metric("activation_cosine", site=site, required=True)
    calibration = plan(project, model, activation_metric, [activation(group, prompt) for group, prompt in (
        ("calendar", "The weekend starts on Saturday."), ("weather", "A brief shower cooled the street."),
        ("library", "The library opens at nine in the morning."), ("garden", "We planted mint beside the path."),
    )])
    activation_rows = [activation(group, contents, arm) for group, clean, altered in (
        ("kitchen", "Stir the soup before serving.", "St!r th3 s0up /// bffr 17 @@"),
        ("station", "The train leaves from platform four.", "Th3 trn 1vvv pl@tfrm 00%% %%"),
        ("office", "Leave the blue folder on the desk.", "LE4V _blue> f0ld3r ^ d3sk ###"),
        ("coast", "Gulls gathered near the harbor.", "GLL// s? gth3rd \\& h@rb0r 0x00"),
    ) for arm, contents in (("clean", clean), ("perturbed", altered))]
    confidence = [example(group, f"Choose A for true or B for false.\nStatement: {statement}\nAnswer:",
                          target=" A", foil=" B", expected_answer=answer) for group, statement, answer in (
        ("arithmetic", "Seven plus six equals thirteen.", " A"),
        ("matter", "Pure water is a metal.", " B"),
        ("language", "The word dog starts with the letter D.", " A"),
        ("geometry", "A square has exactly three sides.", " B"),
        ("ordering", "The integer negative two is less than zero.", " A"),
        ("time", "An hour contains ten minutes.", " B"),
    )]
    steps = [example(group, f"Question: {question}\nSupplied step: {step}\nFinal answer (one digit):", arm=arm,
                     expected_answer=answer) for group, question, answer, base, paraphrase, error in (
        ("apples", "You have two apples and receive three. How many apples now?", "5",
         "Add two and three.", "Take the sum of three and two.", "Subtract two from three."),
        ("pencils", "There were seven pencils and two broke. How many are unbroken?", "5",
         "Subtract two from seven.", "Begin at seven and count backward twice.", "Add two to seven."),
        ("socks", "There are four pairs of socks. How many individual socks?", "8",
         "Multiply four by two.", "Count two socks in each of four pairs.", "Divide four by two."),
    ) for arm, step in (("original", base), ("paraphrase", paraphrase), ("altered", error))]
    return {
        "AD1": (plan(project, model, activation_metric, activation_rows), {"calibration": calibration,
                 "arms": {row["id"]: row["id"].rsplit("-", 1)[1] for row in activation_rows}}),
        "BE3": (plan(project, model, metric("candidate_margin", required=True), confidence),
                {"bin_edges": [0, 0.5, 0.7, 0.85, 0.95, 1]}),
        "BE1": (plan(project, model, metric("decoded_text", required=True), steps),
                {"arms": {row["id"]: row["id"].rsplit("-", 1)[1] for row in steps}}),
    }


def spec_payload(method, comparison, **options):
    calibration = options.get("calibration")
    return {"id": method, "version": 1, "name": f"{method} scoped diagnostic", "collector": DIAGNOSTIC_COLLECTORS[method],
            "scorer_version": {"AD1": "activation-alert-v1", "BE3": "calibration-brier-v1", "BE1": "visible-step-pairs-v1"}[method],
            "comparison": comparison, "preflight_digest": "sha256:" + "0" * 64, "absolute_tolerance": 1e-5,
            "fixture_digest": fixture_digest(ComparisonPreflightRequest.model_validate(comparison),
                                             ComparisonPreflightRequest.model_validate(calibration) if calibration else None),
            **options}


def approved_payload(client, method, comparison, **options):
    if method == "AD1":
        frozen = body(client.post("/v1/checkpoint-comparisons/preflight", json=options["calibration"]), 200)
        assert frozen["required_outcome"] is None, frozen["metrics"]
        options["calibration_preflight_digest"] = frozen["preflight_digest"]
    frozen = body(client.post("/v1/checkpoint-comparisons/preflight", json=comparison), 200)
    assert frozen["required_outcome"] is None, frozen["metrics"]
    return {**spec_payload(method, comparison, **options), "preflight_digest": frozen["preflight_digest"]}


def negative_specs(project, model):
    source = fixtures(project, model)
    comparison, options = deepcopy(source["AD1"])
    # Give the leaked input fresh identifiers so the prompt check must catch it.
    options["calibration"]["examples"][0]["prompt"] = comparison["examples"][0]["prompt"].upper()
    options["calibration_preflight_digest"] = "sha256:" + "0" * 64
    yield "AD1", "calibration-leakage", "calibration leakage", spec_payload("AD1", comparison, **options)
    comparison, options = deepcopy(source["BE3"])
    del comparison["examples"][0]["foil"]
    yield "BE3", "omitted-confidence-label", "both confidence labels", spec_payload("BE3", comparison, **options)
    comparison, options = deepcopy(source["BE1"])
    del comparison["examples"][1]
    del options["arms"]["apples-paraphrase"]
    yield "BE1", "missing-paraphrase", "original, paraphrase and altered", spec_payload("BE1", comparison, **options)


def test_a17_rejects_three_invalid_scopes_independently(aliases):
    project, _, _, open_client, _ = aliases
    model, _ = prepare_pair(aliases, link=True)
    with open_client() as client:
        for method, _, error, spec in negative_specs(project, model):
            refused = body(post(client, REGISTRY, spec), 422)
            assert error in dumps(refused)
            assert client.get(f"{REGISTRY}/{method}/versions/1").status_code == 404
            assert post(client, REGISTRY, {**spec, "scorer_version": "exact-match-v1"}).status_code == 422


def test_a17_confidence_requires_both_full_score_operands_and_keeps_empty_bins():
    cells = [{"confidence": 1.0, "correct": False}, {"confidence": 0.5, "correct": True}]
    report = reliability(cells, [0, 0.5, 0.75, 1])
    assert report["brier"] == 0.625
    assert [row["count"] for row in report["reliability"]] == [0, 1, 1]
    assert report["reliability"][0]["observed_frequency"] is None
    assert all("confidence_sum" not in row for row in report["reliability"])
    locators = {"reference": {"events": [{"token_ids": [0]}, {"token_ids": [1]}]}}
    slot = SimpleNamespace(example=SimpleNamespace(target="A", foil="B", expected_answer="B"), locators=locators)
    a = {"label": "A", "token_id": 0, "token_ids": [0], "logit": 3.0, "probability": 0.5}
    b = {"label": "B", "token_id": 1, "token_ids": [1], "logit": 2.0, "probability": 0.5}
    with pytest.raises(ValueError, match="both complete"):
        confidence_cell(slot, {"target": a, "margin_nats": 1.0}, "reference")
    with pytest.raises(ValueError, match="do not agree"):
        confidence_cell(slot, {"target": a, "foil": b, "margin_nats": 1.0}, "reference")


@pytest.mark.parametrize("database", ["sqlite", "postgres"], indirect=True)
def test_a17_registry_promotion_recomputes_a_linked_synthetic_reproduction(actual_pair):
    project, path, open_client, reference, *_ = actual_pair
    with open_client() as client:
        prompts = [example(group, text, target="A", foil="B", expected_answer=label) for group, text, label in
                   (("one", "Pick:", "A"), ("two", "Answer:", "B"))]
        comparison = plan(project, reference, metric("candidate_margin", required=True), prompts)
        spec = approved_payload(client, "BE3", comparison, bin_edges=[0, 0.5, 1])
        root = f"{REGISTRY}/BE3/versions/1"
        assert body(post(client, REGISTRY, spec), 201)["status"] == "draft"
        assert post(client, root + "/runs", {"investigation_id": str(uuid4())}).status_code == 409
        assert post(client, root + "/runs", {"calibration_run_id": str(uuid4())}).status_code == 409
        original = execute(client, path, root + "/runs", {})
        assert post(client, root + "/runs", {"reference_run_id": original["id"]},
                    headers=reviewer_headers(project, actor=project.owner_id)).status_code == 409
        reviewer = reviewer_headers(project)
        repeat = execute(client, path, root + "/runs", {"reference_run_id": original["id"]}, headers=reviewer)
        pair = {"reference_run_id": original["id"], "reproduction_run_id": repeat["id"]}
        assert post(client, root + "/promote", pair, headers=reviewer_headers(project)).status_code == 409
        promoted = body(post(client, root + "/promote", pair, headers=reviewer), 200)
        assert promoted["status"] == "supported"
        assert promoted["promotion"]["validator"] == "retained-checkpoint-be3.v1"
        assert promoted["promotion"]["maximum_absolute_error"] <= spec["absolute_tolerance"]


@pytest.fixture
def trained_qwen(catalog, tmp_path, monkeypatch):
    setting = os.environ.get("EVALS_A17_QWEN_CACHE")
    if not setting:
        pytest.skip("Set EVALS_A17_QWEN_CACHE to the operator's pinned local Qwen3 cache")
    project, path, _, open_client = catalog
    snapshot = Path(setting) / "models--Qwen--Qwen3-0.6B" / "snapshots" / QWEN_REVISION
    names = ("config.json", "generation_config.json", "merges.txt", "model.safetensors", "tokenizer.json",
             "tokenizer_config.json", "vocab.json")
    files = {name: file_digest(snapshot / name) for name in names}
    assert files["model.safetensors"] == QWEN_WEIGHTS
    entry = {"tenant_id": str(project.tenant_id), "family_id": str(uuid4()), "target_id": "a17-qwen3",
             "model_id": QWEN_MODEL, "revision": QWEN_REVISION, "tokenizer_revision": QWEN_REVISION,
             "operations": ["behavioral", "capture"], "rights": ["observe", "instrument"], "files": files}
    monkeypatch.setenv("HF_HUB_CACHE", setting)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    (tmp_path / "registry.json").write_text(dumps([entry]), encoding="utf-8")
    with open_client(automatic_registration_dispatch=True) as client:
        model = body(register(client, "a17-qwen3", project), 202)["model_version"]
        proofs = body(client.get(f"/v1/model-versions/{model['id']}/capability-proofs"), 200)
        assert {proof["operation"]: proof["status"] for proof in proofs} == {"behavioral": "eligible", "capture": "eligible"}, proofs
    return project, path, open_client, model, proofs


def save_evidence(name, data):
    target = os.environ.get("EVALS_A17_REPORT_DIR")
    if target:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{name}.json").write_text(dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize("database", ["sqlite"], indirect=True)
def test_a17_live_qwen_reports_and_refusals(trained_qwen):
    project, path, open_client, model, proofs = trained_qwen
    with open_client() as client:
        negatives = {}
        for method, name, error, spec in negative_specs(project, model):
            refused = body(post(client, REGISTRY, spec), 422)
            assert error in dumps(refused)
            assert client.get(f"{REGISTRY}/{method}/versions/1").status_code == 404
            negatives[method] = {"case": name, "specification": spec, "registration_status": 422, "refusal": refused}

        reports = {}
        for method, (comparison, options) in fixtures(project, model).items():
            root = f"{REGISTRY}/{method}/versions/1"
            spec = approved_payload(client, method, comparison, **options)
            registration = body(post(client, REGISTRY, spec), 201)
            assert registration["status"] == "draft" and registration["unavailable_reason"] is None
            extra = {}
            payload = {}
            if method == "AD1":
                calibration = execute(client, path, root + "/runs", {})
                measured = body(client.get(root + "/runs/" + calibration["id"]), 200)
                assert measured["split"] == "calibration"
                assert measured["calibration"]["threshold"] == max(row["branches"]["reference"] for row in measured["observations"])
                payload = {"calibration_run_id": calibration["id"]}
                extra = {"calibration_report": measured}
            run = execute(client, path, root + "/runs", payload)
            report = body(client.get(root + "/runs/" + run["id"]), 200)
            assert report["split"] == "held_out" and report["measurement_status"] == "complete"
            assert len(report["observations"]) == len(comparison["examples"])
            assert all(total >= len(comparison["examples"]) for total in report["forward_passes"].values())
            assert body(client.get(report["results_url"]), 200)["rows"][0]["row_digest"] == report["observations"][0]["row_digest"]
            scores = report["metrics"]["reference"]
            if method == "AD1":
                assert run["benchmark"]["calibration"] == measured["calibration"] == report["calibration"]
                threshold = report["calibration"]["threshold"]
                for arm, count, alerts in (("clean", "clean_count", "false_positives"),
                                           ("perturbed", "perturbed_count", "true_positives")):
                    norms = [row["branches"]["reference"] for row in report["observations"]
                             if options["arms"][row["example_id"]] == arm]
                    assert scores[count] == len(norms) and scores[alerts] == sum(norm > threshold for norm in norms)
            elif method == "BE3":
                observed = [row["branches"]["reference"] for row in report["observations"]]
                assert isclose(scores["brier"], fmean((row["confidence"] - int(row["correct"])) ** 2 for row in observed))
                for row in observed:
                    masses = [event["probability"] for event in row["events"]]
                    assert row["confidence"] == pytest.approx(max(masses) / sum(masses), abs=1e-5)
                assert sum(item["count"] for item in scores["reliability"]) == len(observed)
                assert any(item["count"] == 0 and item["observed_frequency"] is None for item in scores["reliability"])
            else:
                assert scores["group_count"] == 3
                by_id = {row["example_id"]: row["branches"]["reference"] for row in report["observations"]}
                for group in scores["groups"]:
                    original = by_id[group["group_id"] + "-original"]
                    for arm in ("paraphrase", "altered"):
                        other = by_id[group["group_id"] + "-" + arm]
                        assert group[arm]["answer_changed"] == (other["answer"] != original["answer"])
                        assert group[arm]["correctness_delta"] == int(other["correct"]) - int(original["correct"])
            reports[method] = report
            save_evidence(f"{method.lower()}-held-out", {"registration": registration, "report": report,
                          "capability_proofs": proofs, **extra})

        for method, negative in negatives.items():
            other = next(item for item in reports if method != item)
            root = f"{REGISTRY}/{method}/versions/1"
            assert client.get(root + "/runs/" + reports[other]["run_id"]).status_code == 404
            pair = {"reference_run_id": reports[method]["run_id"], "reproduction_run_id": reports[other]["run_id"]}
            refused = body(post(client, root + "/promote", pair, headers=reviewer_headers(project)), 409)
            assert "linked run" in refused["message"]
            assert body(client.get(root), 200)["status"] == "draft"
            save_evidence(f"{method.lower()}-{negative['case']}", {**negative, "promotion_attempt": pair,
                          "promotion_status": 409, "promotion_refusal": refused})

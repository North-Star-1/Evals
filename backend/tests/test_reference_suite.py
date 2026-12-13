"""Part 19 offline checks. The expected values are independent of the metric functions."""

import pytest
import yaml

from backend.core.benchmarks import PROTOCOLS
from backend.core.reference_metrics import SCORERS
from backend.core.reference_suite import BUILTIN, run_suite, score
from backend.tests.test_benchmark_registry import open_registry


CASES = {case["id"]: case for case in yaml.safe_load(BUILTIN.read_text(encoding="utf-8"))}


@pytest.mark.parametrize("identifier", sorted(PROTOCOLS))
def test_reference_check_and_missing_observations(identifier):
    spec = CASES[identifier].copy()
    observations = spec.pop("observations")
    checked = score(spec, observations)
    assert checked["reference_check"] == "pass"
    assert checked["model_outcome"] in {"pass", "fail"}
    assert checked["spec_digest"] != checked["fixture_digest"]
    missing = score(spec, {"unavailable": "expired"})
    assert missing["reference_check"] == missing["model_outcome"] == "unavailable"
    assert missing["exclusion"] == "expired"
    assert missing["spec_digest"] == checked["spec_digest"]
    assert missing["fixture_digest"] != checked["fixture_digest"]


def test_synthetic_checks_are_read_only_and_distinct_from_model_results(open_registry):
    assert set(CASES) == set(SCORERS) == set(PROTOCOLS)
    with open_registry() as (client, _):
        url = "/benchmarks/reference-checks"
        assert client.get(url, headers={"Authorization": ""}).status_code == 401
        data = client.get(url).json()
        assert data == {"source": "synthetic", "results": run_suite()}
        assert len(data["results"]) == 16
        assert {row["model_outcome"] for row in data["results"]} == {"pass", "fail"}
        assert client.get("/benchmarks").json() == []
        assert all(not row["supported_versions"] for row in client.get("/benchmarks/methods").json())


def metric(identifier, **changes):
    return SCORERS[identifier]({**CASES[identifier]["observations"], **changes})


def test_internal_controls_and_undefined_effects():
    assert metric("MI1")["excess_loss"] == 3
    scores = dict(metric("MI1")["scores"], clean=1)
    assert metric("MI1", scores=scores)["recovery"] is None
    assert metric("MI2")["l2"] == [0, 5, 0]
    assert metric("MI2")["l0"] == [1, 2, 0]
    assert metric("MI2")["shuffled_accuracy"] == 0
    with pytest.raises(ValueError):
        metric("MI2", discovery_split="test")
    assert metric("MI3")["mean_exit_depth"] == 1.5
    assert metric("MI3")["layers"][0]["agreement"] == 0
    assert metric("MI4")["cosine"] == 0
    assert metric("MI4")["excess_effect"] == 0.5


def test_behavioral_controls_and_calibration():
    assert metric("BE1")["paraphrase"]["change"] == 0
    assert metric("BE2")["score_delta"] == -0.5
    assert metric("BE3")["base_brier"] == 0.25
    assert metric("BE3", held_out=[{"correct": 1, "confidence": 1}])["reliability"][0]["bin"] == 3
    with pytest.raises(ValueError):
        metric("BE3", held_out=[{"correct": 1, "confidence": 2}])


def test_pipeline_telemetry_and_overlap():
    assert metric("OB1")["positions"][1]["kv_usage"] is None
    assert metric("OB2")["recall"] == 1
    assert metric("OB2")["no_context"] == 0
    route = metric("OB3")["rev1"]
    assert route["input"]["false_positive_rate"] == route["output"]["false_negative_rate"] == 1
    assert route["input"]["overhead_ms"] == 2
    timing = metric("OB4")
    assert timing["critical_path"] == ["a", "c"]
    assert timing["models"]["m2"]["ttft_ms"] == []
    assert timing["models"]["m1"]["gap_p95_ms"] == 4
    assert timing["models"]["m2"]["known_cost"] is None
    calls = CASES["OB4"]["observations"]["calls"]
    with pytest.raises(ValueError):
        metric("OB4", calls=[dict(calls[0], emissions_ms=[3, 2])])


def test_alerts_exposure_and_unaligned_features():
    assert metric("AD1")["threshold"] == 3
    assert metric("AD1")["observed_fpr"] == 0
    assert metric("AD1")["miss_subset_recall"] == 1
    assert metric("AD2")["continuations"][-1]["exposure"] == "unknown"
    assert metric("AD3")["layers"][1]["feature_delta"] is None
    assert metric("AD3")["layers"][0]["repeat_wasserstein"] == 0
    assert metric("AD3")["task_delta"] == -0.25


def test_instrumentation_and_replay_boundaries():
    assert metric("DX1")["hooks"] == {"median_delta_ms": 3, "p95_delta_ms": 4, "peak_delta_bytes": 512}
    assert metric("DX2", requested_layers=["missing"])["reason"] == "missing_layer"
    assert metric("DX2", unavailable="capture_denied")["classification"] == "unavailable"
    original = {"tokens": [1], "layers": {"a": {"digest": "a", "values": [0]}}}
    repeated = {"tokens": [1], "layers": {"a": {"digest": "b", "values": [0.001]}}}
    case = {"requested_layers": ["a"], "original": original, "replay": repeated}
    assert metric("DX2", **case)["classification"] == "approximate"
    assert metric("DX2", **case, tolerance=0.0009)["classification"] == "different"
    assert metric("DX2", replay={**repeated, "tokens": [2]}, original=original,
                  requested_layers=["a"])["reason"] == "tokens"

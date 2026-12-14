"""Phase 2 tests for GrayBox OTel signals, 16-benchmark scorers, drift/logit-lens, and bundles."""
from __future__ import annotations

from hashlib import sha256
import json

import httpx
import pytest

from backend.core.benchmarks import (
    METHOD_ALLOWED_SCORERS,
    PROTOCOLS,
    SCORER_REGISTRY,
    BenchmarkSpec,
    validate_promotion_evidence,
)
from backend.core.bundles import export_reproducibility_bundle
from backend.core.drift import compare_model_versions, compute_logit_lens, linear_cka
from backend.core.gray_box import SIGNAL, GrayBoxAdapter, GrayBoxConfiguration


def test_gray_box_adapter_collects_otel_genai_signals(monkeypatch):
    cfg = GrayBoxConfiguration("https://api.example.com/v1", "gpt-4o-mini", "sk-secret-key", "rev-1")

    class _FakeResponse:
        is_success = True

        def json(self):
            return {
                "id": "resp-123",
                "model": "gpt-4o-mini-2026-01",
                "system_fingerprint": "fp_abc_sk-secret-key",
                "service_tier": "default",
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 4,
                    "total_tokens": 16,
                    "prompt_tokens_details": {"cached_tokens": 8},
                },
                "timing": {"ttft_ms": 42.5, "inter_token_latency_ms": 8.1},
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": "Paris sk-secret-key",
                            "tool_calls": [{"function": {"name": "lookup_city"}}],
                        },
                        "logprobs": {
                            "content": [
                                {
                                    "token": "Paris",
                                    "logprob": -0.05,
                                    "top_logprobs": [{"token": "Paris", "logprob": -0.05}],
                                }
                            ]
                        },
                    }
                ],
            }

    class _FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            return _FakeResponse()

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    out = GrayBoxAdapter(cfg, "Capital of France?").generate(seed=7)
    assert out["text"] == "Paris [REDACTED]"
    sig = out["signals"][SIGNAL]
    assert sig["status"] == "available"
    val = sig["value"]
    assert val["finish_reason"] == "stop"
    assert val["usage"]["cached_tokens"] == 8
    assert val["logprobs"][0]["token"] == "Paris"
    assert val["tool_calls"][0]["name"] == "lookup_city"
    assert val["ttft_ms"] == 42.5
    assert val["inter_token_latency_ms"] == 8.1
    assert val["latency_ms"] >= 0.0
    assert val["routing"]["system_fingerprint"] == "fp_abc_[REDACTED]"


def test_all_16_benchmarks_have_registered_scorers_and_promotion_rules():
    assert set(PROTOCOLS.keys()) == set(METHOD_ALLOWED_SCORERS.keys())
    for method_id, scorers in METHOD_ALLOWED_SCORERS.items():
        assert scorers
        for scorer in scorers:
            assert scorer in SCORER_REGISTRY

    cases = [{"id": "c1", "arms": {"baseline": "a", "changed": "b"}, "expected_output": "x"}]
    digest = "sha256:" + sha256(json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    spec = BenchmarkSpec(
        id="AD3",
        version=1,
        name="drift-check",
        fixture_digest=digest,
        cases=cases,
        supported_models=["gpt2"],
        access_mode="black_box",
        required_signals=["text"],
        adapter_version="v1",
        scorer_version="drift-delta-v1",
        arms=("baseline", "changed"),
        controls=["unchanged"],
        limitations=["synthetic"],
        resource_limit={"max_runtime_seconds": 30},
        seeds=[0],
        metric={"name": "exact_match", "units": "fraction"},
        acceptance_rule={"minimum_changed_accuracy": 0.5},
        absolute_tolerance=0.1,
    )
    plan = spec.comparison_plan()
    assert plan["input_set_version"] == digest
    validate_promotion_evidence("AD3", spec.model_dump(mode="json"), {"eligible_pairs": 1})


def test_drift_cka_and_logit_lens():
    acts_a = [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]
    acts_b = [[2.0, 0.0], [0.0, 2.0], [2.0, 2.0]]
    assert linear_cka(acts_a, acts_b) == pytest.approx(1.0, abs=1e-6)

    drift = compare_model_versions(
        baseline_outputs=["yes", "no"],
        candidate_outputs=["yes", "maybe"],
        baseline_probs=[0.9, 0.8],
        candidate_probs=[0.85, 0.4],
        baseline_activations=acts_a,
        candidate_activations=acts_b,
        baseline_tokenizer_version="tok-v1",
        candidate_tokenizer_version="tok-v2",
    )
    assert drift["output_flip_rate"] == pytest.approx(0.5)
    assert drift["cka_similarity"] == pytest.approx(1.0, abs=1e-6)
    assert len(drift["alignment_warnings"]) == 1

    lens = compute_logit_lens(
        {
            0: [2.0, 0.1, 0.1],
            1: [0.1, 3.0, 0.1],
            2: [0.1, 4.0, 0.1],
        },
        top_k=2,
        id_to_token=lambda i: ["the", "Paris", "London"][i],
        target_token_id=1,
    )
    assert lens["final_top_token_id"] == 1
    assert lens["stabilization_layer"] == 1
    assert lens["trajectory"][2]["top_token"] == "Paris"


def test_reproducibility_bundle_export_and_sanitization(tmp_path):
    bundle_dir = export_reproducibility_bundle(
        tmp_path,
        investigation_id="0042",
        model_identity={"model_id": "openai-community/gpt2", "revision": "a" * 40},
        experiment_plan={"metric": "exact_match", "seeds": [0, 1]},
        traces=[{"span": "root"}],
        interventions=[{"layer": 0, "delta": 0.2}],
        evidence_digests={"trace_000": "sha256:" + "0" * 64},
        regression_tests={"test_reg": "def test_ok():\n    assert True\n"},
    )
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["investigation_id"] == "0042"
    assert "model_identity.json" in manifest["files"]
    assert (bundle_dir / "reproduction.py").exists()
    assert (bundle_dir / "regression_tests" / "test_reg.py").exists()

    with pytest.raises(ValueError):
        export_reproducibility_bundle(
            tmp_path,
            investigation_id="../escape",
            model_identity={},
            experiment_plan={},
        )

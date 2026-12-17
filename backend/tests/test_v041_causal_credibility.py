"""v0.4.1 Scientific Credibility tests: causal validity, controls, and statistical rigor."""
from __future__ import annotations

import json
from hashlib import sha256

import torch
import torch.nn as nn

from backend.core.diagnostic_experiments import (
    DiagnosticPlan,
    _matched_validation,
)
from backend.core.finding_evidence import assess_evidence
from backend.core.forensics_adapter import TransformerForensicsAdapter, classify_intervention_site
from backend.core.model_registry import ArchitectureSpec


class _TinyTokenizer:
    def __init__(self):
        self.vocab = {"<pad>": 0, "The": 1, "capital": 2, "of": 3, "Italy": 4, "France": 5, "is": 6, "Paris": 7, "Rome": 8}
        self.inv = {v: k for k, v in self.vocab.items()}
        self.eos_token_id = 0
        self.all_special_ids = [0]

    def get_vocab(self):
        return dict(self.vocab)

    def encode(self, text, add_special_tokens=False):
        ids = []
        for tok in text.strip().split():
            ids.append(self.vocab.get(tok, 1))
        return ids

    def decode(self, ids, skip_special_tokens=True):
        return " ".join(self.inv.get(i, "?") for i in ids)

    def __call__(self, text, return_tensors=None):
        ids = self.encode(text)
        return {"input_ids": torch.tensor([ids], dtype=torch.long)}


class _TinyBlock(nn.Module):
    def __init__(self, hidden: int, vocab_size: int):
        super().__init__()
        self.attn = nn.Identity()
        self.mlp = nn.Identity()
        self.proj = nn.Linear(hidden, hidden, bias=False)
        nn.init.eye_(self.proj.weight)

    def forward(self, x):
        return (self.proj(self.attn(x) + self.mlp(x) - x),)


class _TinyLM(nn.Module):
    def __init__(self, num_layers: int = 3, hidden: int = 4, vocab_size: int = 16):
        super().__init__()
        self.embed = nn.Embedding(vocab_size, hidden)
        with torch.no_grad():
            self.embed.weight.zero_()
            self.embed.weight[4] = torch.tensor([0.0, 0.0, 0.0, 2.0])  # Italy -> Rome-ish
            self.embed.weight[5] = torch.tensor([2.0, 0.0, 0.0, 0.0])  # France -> Paris-ish
        self.blocks = nn.ModuleList([_TinyBlock(hidden, vocab_size) for _ in range(num_layers)])
        self.head = nn.Linear(hidden, vocab_size, bias=False)
        with torch.no_grad():
            self.head.weight.zero_()
            self.head.weight[7] = torch.tensor([3.0, 0.0, 0.0, 0.0])  # Paris
            self.head.weight[8] = torch.tensor([0.0, 0.0, 0.0, 3.0])  # Rome
        self.config = type("Cfg", (), {"model_type": "gpt2", "n_embd": hidden, "n_layer": num_layers, "n_head": 1, "n_positions": 32})()

    def get_input_embeddings(self):
        return self.embed

    def get_output_embeddings(self):
        return self.head

    def forward(self, input_ids, use_cache=False):
        h = self.embed(input_ids)
        for idx, block in enumerate(self.blocks):
            h = block(h)[0]
            if idx == 0:
                mixed = h.clone()
                mixed[:, -1, :] = h[:, -1, :] + h[:, 3, :]
                h = mixed
        logits = self.head(h)
        return type("Out", (), {"logits": logits})()


def _make_adapter():
    arch = ArchitectureSpec(
        family="gpt2",
        block_path="blocks",
        attention_attr="attn",
        mlp_attr="mlp",
        hidden_size_attr="n_embd",
        max_context_attr="n_positions",
    )
    return TransformerForensicsAdapter(
        model_id="tiny-test",
        revision="0" * 40,
        prompt="The capital of Italy is",
        patch_prompt="The capital of France is",
        architecture=arch,
        model=_TinyLM(num_layers=3),
        tokenizer=_TinyTokenizer(),
    )


def test_classify_final_layer_output_restoration():
    final_res = classify_intervention_site(layer=11, num_layers=12, token_index=4, prompt_len=5, component="residual")
    assert final_res["trivial_output_restoration"] is True
    assert final_res["localization_class"] == "output_state_restoration"

    mid_res = classify_intervention_site(layer=7, num_layers=12, token_index=3, prompt_len=5, component="residual")
    assert mid_res["trivial_output_restoration"] is False
    assert mid_res["localization_class"] == "intermediate_mechanism"

    final_mlp = classify_intervention_site(layer=11, num_layers=12, token_index=4, prompt_len=5, component="mlp")
    assert final_mlp["trivial_output_restoration"] is False


def test_assess_evidence_blocks_l3_for_trivial_output_restoration():
    payload = {
        "observed_revision": "0" * 40,
        "cell_id": "sha256:" + "a" * 64,
        "component": "residual",
        "layer": 11,
        "token_index": 4,
        "control_passed": True,
        "trivial_output_restoration": True,
        "localization_class": "output_state_restoration",
        "scores": {"clean": 2.0, "changed": -2.0, "sham": -2.0, "patched": 2.0, "random_control": -2.0},
    }
    raw = json.dumps(payload).encode("utf-8")
    digest = "sha256:" + sha256(raw).hexdigest()
    run = {
        "target": {"requested_revision": "0" * 40},
        "plan": {"mode": "validation", "absolute_tolerance": 0.001},
        "artifacts": [{"id": "art1", "digest": digest}],
        "diagnostic": {
            "planned": [{"cell_id": payload["cell_id"], "component": "residual", "layer": 11, "token_index": 4}],
            "results": [{"cell_id": payload["cell_id"], "artifact_id": "art1", "artifact_digest": digest}],
        },
    }
    assessment = assess_evidence(run, lambda ref: ("available", raw), claim_kind="mechanism_hypothesis")
    assert assessment["level"] != "L3"
    assert assessment["coverage"]["tested_pairs"] == 0
    assert any("output-state restoration" in r for r in assessment["reasons"])


def test_matched_validation_controls_bidirectional_and_sensitivity():
    adapter = _make_adapter()
    plan = DiagnosticPlan(
        operation="diagnostic",
        protocol_version="diagnostic-v2",
        mode="validation",
        input_set_version="test-v1",
        expected_direction="increase",
        inputs=[{
            "id": "france-italy",
            "group_id": "france-italy",
            "prompt": "The capital of Italy is",
            "donor_prompt": "The capital of France is",
            "token_role": "country",
            "recipient_token_index": 3,
            "donor_token_index": 3,
            "target_token": " Paris",
            "foil_token": " Rome",
        }],
        selection={
            "kind": "patch",
            "components": ["residual"],
            "layers": [0],
            "positions": [3],
            "donor_positions": {3: 3},
        },
        metric={"name": "candidate_margin", "units": "nats", "target_token": " Paris", "foil_token": " Rome"},
        controls={
            "random_layer": 0,
            "random_component": "residual",
            "random_seed": 7,
            "bidirectional": True,
            "sensitivity_scales": [0.0, 0.5, 1.0],
        },
        discovery={
            "run_id": "00000000-0000-0000-0000-000000000001",
            "plan_version": 1,
            "cell_id": "sha256:" + "a" * 64,
            "artifact_digest": "sha256:" + "b" * 64,
        },
        dataset={
            "dataset_id": "ds",
            "dataset_version": 1,
            "dataset_digest": "d" * 64,
            "sample_seed": 7,
            "sample_ids": ["france-italy"],
        },
        seeds=[7],
        repetitions=1,
        resource_limit={"max_runtime_seconds": 60, "max_activation_elements": 10000},
    )
    res = _matched_validation(adapter, plan, plan.inputs[0], {"layer": 0, "component": "residual", "token_index": 3, "donor_token_index": 3, "seed": 7})
    assert res["status"] == "completed"
    assert res["trivial_output_restoration"] is False
    assert res["control_causally_reachable"] is True
    assert res["control_comparability"] == "causally_comparable"
    assert "reverse_patching" in res
    assert res["reverse_patching"]["reverse_effect"] < 0
    assert res["reverse_patching"]["bidirectional_consistent"] is True
    assert len(res["sensitivity_curve"]) == 3
    assert res["monotonic_sensitivity"] is True

    # Final-layer final-token check
    res_final = _matched_validation(
        adapter, plan, plan.inputs[0],
        {"layer": 2, "component": "residual", "token_index": 4, "donor_token_index": 4, "seed": 7},
    )
    assert res_final["trivial_output_restoration"] is True
    assert res_final["localization_class"] == "output_state_restoration"
    assert res_final["control_causally_reachable"] is False
    assert res_final["control_comparability"] == "non_causal_control"


def test_multiple_comparisons_and_group_uncertainty_and_absolute_effects():
    from backend.core.forensics_scoring import adjust_multiple_comparisons, summarize_validation

    mc = adjust_multiple_comparisons([0.001, 0.02, 0.04, 0.50], alpha=0.05, method="bh")
    assert mc["num_comparisons"] == 4
    assert mc["bonferroni_threshold"] == 0.0125
    assert mc["bonferroni_rejected"] == [True, False, False, False]
    assert mc["bh_rejected"] == [True, True, False, False]
    assert mc["bh_adjusted_p_values"][0] == 0.004

    rows = []
    for idx in range(10):
        rows.append({
            "group_id": f"g-{idx}",
            "input_id": f"i-{idx}",
            "seed": 7,
            "repetition": 1,
            "site_id": "residual:7",
            "scores": {
                "clean": 3.0,
                "changed": -1.0,
                "sham": -1.0,
                "patched": 2.0 + 0.1 * idx,
                "random_control": -1.0,
            },
        })
    summary = summarize_validation(rows, site_id="residual:7", sham_tolerance=0.001, num_comparisons=24, alpha=0.05)
    assert summary["outcome"] == "supported"
    assert summary["mechanism_supported"] is True
    assert summary["mean_absolute_effect"] is not None
    assert summary["mean_restoration"] is not None
    assert summary["group_std"] is not None and summary["group_std"] > 0
    assert summary["group_sem"] is not None and summary["group_sem"] > 0
    assert summary["group_iqr"] is not None
    assert summary["min_group_effect"] < summary["max_group_effect"]
    assert summary["multiple_comparisons"]["num_comparisons"] == 24
    assert abs(summary["multiple_comparisons"]["bonferroni_threshold"] - 0.05 / 24) < 1e-12


def test_validation_plan_records_search_size_history_and_frozen_hypothesis():
    from backend.core.diagnostic_experiments import validation_plan

    source = {
        "run_id": "00000000-0000-0000-0000-000000000001",
        "plan_version": 1,
        "plan": {
            "expected_direction": "increase",
            "inputs": [{"id": "f-i", "group_id": "france-italy", "prompt": "The capital of Italy is", "donor_prompt": "The capital of France is"}],
            "metric": {"name": "candidate_margin", "units": "nats", "target_token": " Paris", "foil_token": " Rome"},
            "absolute_tolerance": 0.001,
            "resource_limit": {"max_runtime_seconds": 120, "max_activation_elements": 10000},
            "seeds": [7],
            "repetitions": 1,
        },
        "diagnostic": {
            "cells": [
                {"cell_id": "sha256:" + "a" * 64, "component": "residual", "layer": 7, "token_index": 3, "delta": 5.0, "trivial_output_restoration": False},
                {"cell_id": "sha256:" + "b" * 64, "component": "residual", "layer": 11, "token_index": 4, "delta": 7.0, "trivial_output_restoration": True},
            ]
        },
    }
    cell = {
        "cell_id": "sha256:" + "a" * 64,
        "artifact_digest": "sha256:" + "c" * 64,
        "layer": 7,
        "component": "residual",
        "token_index": 3,
        "donor_token_index": 3,
        "delta": 5.0,
    }
    sample = {
        "dataset_id": "ds",
        "version": 1,
        "content_digest": "d" * 64,
        "seed": 7,
        "items": [{
            "item_id": "de-es", "group_id": "germany-spain", "split": "validation", "token_role": "country",
            "prompt": "The capital of Spain is", "patch_prompt": "The capital of Germany is",
            "recipient_token_index": 3, "donor_token_index": 3, "expected_output": "Berlin",
            "target_token": " Berlin", "foil_token": " Madrid",
        }],
    }
    plan = validation_plan(source, cell, "country", sample)
    assert plan.discovery.discovery_search_size == 2
    assert len(plan.discovery.selection_history) == 2
    assert plan.frozen_hypothesis is not None
    assert plan.frozen_hypothesis.primary_site == "residual:7"
    assert plan.frozen_hypothesis.stopping_rule == "fixed_n_groups"


def test_signed_bundle_manifest_and_epistemic_axes(tmp_path):
    from io import BytesIO
    import pytest
    from backend.core.bundles import (
        BUNDLE_SCHEMA,
        bundle_archive,
        verify_bundle_archive,
    )

    secret = "test-bundle-signing-secret-12345"
    files = {
        "model_identity.json": b'{"model_id":"gpt2"}',
        "investigation.json": b'{"id":"inv-1"}',
    }
    manifest = {
        "schema_version": BUNDLE_SCHEMA,
        "investigation_id": "inv-1",
        "run_id": None,
        "files": {
            name: {"size_bytes": len(raw), "sha256": "sha256:" + sha256(raw).hexdigest()}
            for name, raw in sorted(files.items())
        },
    }
    zip_bytes = bundle_archive(manifest, files, signing_secret=secret)
    verified = verify_bundle_archive(BytesIO(zip_bytes), signing_secret=secret)
    assert verified["signature"].startswith("hmac-sha256:")

    with pytest.raises(ValueError, match="signature invalid or missing"):
        verify_bundle_archive(BytesIO(zip_bytes), signing_secret="wrong-secret-0000000000")

    # Unsigned v0.4 compatibility
    unsigned_zip = bundle_archive(manifest, files)
    assert verify_bundle_archive(BytesIO(unsigned_zip))["schema_version"] == BUNDLE_SCHEMA


def test_empirical_compute_and_memory_estimation():
    from backend.core.forensics_budget import calibrate_empirical_budget, measure_process_rss_bytes

    rss = measure_process_rss_bytes()
    assert rss > 0
    preflight = {"device": "cpu", "dtype": "float32", "forward_passes": 40, "estimated_memory_bytes": 500_000_000, "measurement": "preflight_estimate"}
    uncalibrated = calibrate_empirical_budget(preflight)
    assert uncalibrated["measurement"] == "preflight_estimate"
    assert uncalibrated["empirical_samples"] == 0

    calibrated = calibrate_empirical_budget(
        preflight,
        observed_samples=[
            {"forward_passes": 10, "duration_ms": 500.0, "peak_rss_bytes": 600_000_000},
            {"forward_passes": 20, "duration_ms": 1200.0, "peak_rss_bytes": 750_000_000},
        ],
    )
    assert calibrated["measurement"] == "empirical_calibrated"
    assert calibrated["empirical_samples"] == 2
    assert calibrated["ms_per_forward_pass"] == 55.0
    assert abs(calibrated["estimated_runtime_seconds"] - 2.2) < 1e-9
    assert calibrated["calibrated_memory_bytes"] == 750_000_000




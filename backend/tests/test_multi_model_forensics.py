"""Phase 1 tests for ModelRegistry, multi-architecture adapter, multi-token scoring, and causal sweeps."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import torch
import torch.nn as nn

from backend.core.forensics_adapter import Gpt2ForensicsAdapter, TransformerForensicsAdapter
from backend.core.forensics_scoring import compute_distribution_metrics, restoration_ratio, summarize_validation
from backend.core.model_registry import ModelRegistry, detect_architecture, estimate_vram_mb


class _ToyBlock(nn.Module):
    def __init__(self, hidden_size: int, *, use_gpt2_names: bool = False):
        super().__init__()
        attn = nn.Linear(hidden_size, hidden_size, bias=False)
        mlp = nn.Linear(hidden_size, hidden_size, bias=False)
        if use_gpt2_names:
            self.attn = attn
            self.mlp = mlp
        else:
            self.self_attn = attn
            self.mlp = mlp

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x + self.mlp(self.self_attn(x) if hasattr(self, "self_attn") else self.attn(x))


class _ToyCausalLM(nn.Module):
    def __init__(self, *, family: str, vocab_size: int = 32, hidden_size: int = 8, num_layers: int = 2):
        super().__init__()
        self.embed = nn.Embedding(vocab_size, hidden_size)
        self.lm_head = nn.Linear(hidden_size, vocab_size, bias=False)
        if family == "gpt2":
            self.config = SimpleNamespace(
                model_type="gpt2",
                n_embd=hidden_size,
                n_positions=64,
                n_head=2,
                n_layer=num_layers,
            )
            self.transformer = nn.Module()
            self.transformer.h = nn.ModuleList(
                [_ToyBlock(hidden_size, use_gpt2_names=True) for _ in range(num_layers)]
            )
            self._is_gpt2 = True
        else:
            self.config = SimpleNamespace(
                model_type=family,
                hidden_size=hidden_size,
                max_position_embeddings=64,
                num_attention_heads=2,
                num_hidden_layers=num_layers,
            )
            self.model = nn.Module()
            self.model.layers = nn.ModuleList(
                [_ToyBlock(hidden_size, use_gpt2_names=False) for _ in range(num_layers)]
            )
            self._is_gpt2 = False

    def forward(self, input_ids: torch.Tensor, use_cache: bool = False):
        h = self.embed(input_ids)
        blocks = self.transformer.h if self._is_gpt2 else self.model.layers
        for block in blocks:
            h = block(h)
        return SimpleNamespace(logits=self.lm_head(h))


class _ToyTokenizer:
    eos_token_id = 0

    def __call__(self, text: str, return_tensors: str = "pt"):
        ids = self.encode(text, add_special_tokens=False)
        return {"input_ids": torch.tensor([ids], dtype=torch.long)}

    def encode(self, text: str, add_special_tokens: bool = False) -> list[int]:
        return [((ord(ch) % 28) + 1) for ch in text] or [1]

    def decode(self, ids, skip_special_tokens: bool = True) -> str:
        return "".join(chr((int(i) % 26) + 97) for i in ids)


def test_model_registry_detects_families_vram_and_tokenizer():
    registry = ModelRegistry()
    for family, model_id in [
        ("gpt2", "openai-community/gpt2"),
        ("qwen2", "Qwen/Qwen2.5-0.5B"),
        ("llama", "meta-llama/Llama-3.2-1B"),
        ("gemma", "google/gemma-2-2b"),
        ("mistral", "mistralai/Mistral-7B-v0.3"),
    ]:
        spec = detect_architecture(model_id=model_id)
        assert spec.family == family

    reg = registry.register_model(
        model_id="Qwen/Qwen2.5-0.5B",
        model_type="qwen2",
        dtype="bfloat16",
        hidden_size=896,
        num_layers=24,
        vocab_size=151936,
        tokenizer_vocab_size=151936,
        gpu_available=True,
        available_vram_mb=8192,
    )
    assert reg.recommended_device == "cuda"
    assert reg.estimated_vram_mb == estimate_vram_mb(
        hidden_size=896, num_layers=24, vocab_size=151936, dtype="bfloat16"
    )
    assert reg.tokenizer_compatible is True

    bad_tok = registry.register_model(
        model_id="meta-llama/Llama-3.2-1B",
        model_type="llama",
        hidden_size=2048,
        num_layers=16,
        vocab_size=32000,
        tokenizer_vocab_size=32010,
        gpu_available=True,
        available_vram_mb=500,
    )
    assert bad_tok.tokenizer_compatible is False
    assert bad_tok.recommended_device == "cpu"
    assert len(bad_tok.warnings) >= 2

    api_reg = registry.register_model(model_id="gpt-4o", access_mode="black_box")
    assert api_reg.family == "hosted_api"
    assert api_reg.capabilities == ("observe",)


def test_distribution_metrics_and_effect_sizes():
    base = [1.0, 2.0, 0.5, -1.0]
    intervened = [1.0, 3.5, 0.5, -1.0]
    metrics = compute_distribution_metrics(
        base, intervened, target_token_id=1, foil_token_id=0, corrupted_target_prob=0.2
    )
    assert metrics["prob_diff"] > 0
    assert metrics["logit_diff"] == pytest.approx(1.5)
    assert metrics["log_prob_diff"] > 0
    assert metrics["kl_divergence"] >= 0
    assert metrics["js_divergence"] >= 0
    assert metrics["restoration_score"] is not None

    assert restoration_ratio(0.75, 0.25, 0.125) == -0.25
    assert restoration_ratio(0.75, 0.25, 0.25) == 0
    assert restoration_ratio(0.75, 0.25, 0.875) == 1.25
    assert restoration_ratio(0.0005, 0.0, 0.25) is None


def test_validation_bootstraps_groups_and_preserves_unusable_controls():
    rows = [{
        "group_id": f"group-{index:02}", "input_id": f"input-{index:02}", "seed": 7, "repetition": 1,
        "site_id": "residual-layer-3-country", "scores": {
            "clean": 0.9, "changed": 0.2, "sham": 0.2, "patched": 0.4 + index / 100, "random_control": 0.3,
        },
    } for index in range(10)]
    settings = {"site_id": "residual-layer-3-country", "sham_tolerance": 0.001}
    measured = summarize_validation(rows, **settings)
    assert measured["eligible_groups"] == 10 and measured["outcome"] == "supported"
    assert measured["ci_95_low"] < measured["mean_matched_effect"] < measured["ci_95_high"]
    repeated = summarize_validation(rows + [{**rows[0], "repetition": 2}], **settings)
    assert repeated["planned_repetitions"] == 11 and repeated["planned_seed_units"] == 10
    assert (repeated["ci_95_low"], repeated["ci_95_high"]) == (measured["ci_95_low"], measured["ci_95_high"])
    assert repeated["measurements"][1]["exclusion_reason"] == "repeated_seed"
    altered = {**rows[0], "scores": {**rows[0]["scores"], "sham": 0.4}}
    excluded = summarize_validation([altered, *rows[1:]], **settings)
    assert excluded["eligible_groups"] == 9 and excluded["ci_95_low"] is None
    assert excluded["measurements"][0]["exclusion_reason"] == "sham_outside_tolerance"
    assert excluded["measurements"][0]["scores"]["sham"] == 0.4
    opposite = summarize_validation(rows, **settings, direction="decrease")
    assert opposite["outcome"] == "contradicted" and len(opposite["counterexamples"]) == 10


@pytest.mark.parametrize("family", ["gpt2", "qwen2", "llama", "gemma", "mistral"])
def test_multi_architecture_adapter_multitoken_and_sweep(family: str):
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = _ToyCausalLM(family=family, vocab_size=32, hidden_size=8, num_layers=2)
    tokenizer = _ToyTokenizer()
    adapter = TransformerForensicsAdapter(
        model_id=f"org/{family}-toy",
        revision="a" * 40,
        prompt="hello",
        patch_prompt="world",
        device=device,
        model=model,
        tokenizer=tokenizer,
    )
    try:
        captured = adapter.capture(layers=[0, 1], token_indices=[0, 2], component="mlp")
        assert set(captured.keys()) == {"layer.0", "layer.1"}
        assert adapter.verify_cleanup()["forward_hooks_restored"] is True

        # Multi-token target ("abc" -> 3 tokens) must work without raising.
        execute = adapter.executor(target_token="abc", foil_token="x")
        out = execute(seed=0, intervention=None)
        assert out["token_count"] == 3
        assert 0.0 < out["score"] <= 1.0
        assert len(out["per_token_probs"]) == 3

        sweep = adapter.run_causal_sweep(
            target_token="ab",
            layers=[0, 1],
            token_indices=[0, 1, 2, 3],
            kind="patch",
            components=("residual", "attn", "mlp"),
        )
        assert len(sweep["heatmap"]["residual"]) == 2
        assert len(sweep["heatmap"]["attn"][0]) == 4
        assert len(sweep["ranked_effects"]) == 24
        assert sweep["statistics"]["discovery_cells"] == 24
        assert sweep["statistics"]["independent_groups"] == 1
        assert sweep["statistics"]["ci_95_low"] is None
        assert sweep["statistics"]["ci_95_high"] is None
    finally:
        adapter.clear_hooks()


def test_gpt2_forensics_adapter_subclass_compatibility():
    model = _ToyCausalLM(family="gpt2")
    tokenizer = _ToyTokenizer()
    adapter = Gpt2ForensicsAdapter(
        revision="b" * 40,
        prompt="hi",
        device="cpu",
        model=model,
        tokenizer=tokenizer,
    )
    assert adapter.model_id == "openai-community/gpt2"
    assert adapter.arch.family == "gpt2"
    assert adapter.capture(layers=[0], token_indices=[0])["layer.0"]

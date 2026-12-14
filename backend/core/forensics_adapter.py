"""Multi-architecture PyTorch forensics adapter (GPT-2, Qwen, Llama, Gemma, Mistral)."""
from __future__ import annotations

import math
from typing import Any

from backend.core.forensics import TokenAlignmentError, validate_revision
from backend.core.forensics_scoring import compute_distribution_metrics, summarize_effect_sizes
from backend.core.investigation_redaction import redact_investigation
from backend.core.model_registry import ArchitectureSpec, detect_architecture


class TransformerForensicsAdapter:
    """Architecture-agnostic white-box adapter backed by PyTorch forward hooks."""

    adapter_version = "transformer-forensics-3"
    inference_settings = {"attention": "eager", "use_cache": False, "training": False}
    generation_settings = {"strategy": "greedy", "max_new_tokens": 32}

    def __init__(
        self,
        *,
        model_id: str,
        revision: str,
        prompt: str,
        device: str = "cpu",
        patch_prompt: str | None = None,
        architecture: ArchitectureSpec | None = None,
        model: Any | None = None,
        tokenizer: Any | None = None,
    ):
        validate_revision(revision)
        import torch

        self.model_id = model_id
        self.revision = revision
        self.torch = torch
        self.device = device

        if model is None or tokenizer is None:
            from transformers import AutoModelForCausalLM, AutoTokenizer

            self.tokenizer = AutoTokenizer.from_pretrained(
                self.model_id,
                revision=revision,
                local_files_only=True,
                trust_remote_code=False,
            )
            self.model = (
                AutoModelForCausalLM.from_pretrained(
                    self.model_id,
                    revision=revision,
                    local_files_only=True,
                    trust_remote_code=False,
                    attn_implementation=self.inference_settings["attention"],
                )
                .to(device)
                .eval()
            )
        else:
            self.model = model.to(device).eval() if hasattr(model, "to") else model
            self.tokenizer = tokenizer

        config = getattr(self.model, "config", None)
        self.arch: ArchitectureSpec = architecture or detect_architecture(
            model_type=getattr(config, "model_type", None),
            architectures=getattr(config, "architectures", None),
            model_id=self.model_id,
        )
        self.dtype = str(getattr(self.model, "dtype", "float32")).removeprefix("torch.")
        self.tokenizer_version = revision
        self.model_config_version = revision
        self.handles: list[Any] = []
        self._original_hooks = self._hook_ids()
        self.set_inputs(prompt=prompt, patch_prompt=patch_prompt)

    def _get_arch(self) -> ArchitectureSpec:
        arch = getattr(self, "arch", None)
        if arch is None:
            config = getattr(self.model, "config", None)
            arch = detect_architecture(
                model_type=getattr(config, "model_type", None),
                architectures=getattr(config, "architectures", None),
                model_id=getattr(self, "model_id", None),
            )
            self.arch = arch
        return arch

    def _blocks(self):
        return self._get_arch().resolve_blocks(self.model)

    def _hidden_size(self) -> int:
        return self._get_arch().hidden_size(self.model.config)

    def _max_context(self) -> int:
        return min(512, self._get_arch().max_context(self.model.config))

    def _component_module(self, layer: int, component: str):
        arch = self._get_arch()
        block = self._blocks()[layer]
        if component == "residual":
            return block
        if component == "attn":
            if hasattr(block, arch.attention_attr):
                return getattr(block, arch.attention_attr)
            raise AttributeError(f"Block {layer} missing attention '{arch.attention_attr}'")
        if component == "mlp":
            if hasattr(block, arch.mlp_attr):
                return getattr(block, arch.mlp_attr)
            raise AttributeError(f"Block {layer} missing mlp '{arch.mlp_attr}'")
        raise ValueError(f"Unsupported component '{component}'")

    def _hook_ids(self):
        return tuple(tuple(getattr(block, "_forward_hooks", ())) for block in self._blocks())

    def set_inputs(self, *, prompt: str, patch_prompt: str | None = None):
        """Reuse weights only inside this job. Never carry hooks or tokens across inputs."""
        self.clear_hooks()
        tokens = self.tokenizer(prompt, return_tensors="pt")["input_ids"].to(self.device)
        max_ctx = self._max_context()
        if not 1 <= tokens.shape[1] <= max_ctx:
            raise ValueError(f"Prompt must contain between 1 and {max_ctx} tokens")
        self.prompt, self.patch_prompt, self.tokens = prompt, patch_prompt, tokens

    def generate(self, *, seed: int) -> dict:
        """Return a deterministic continuation. Greedy decoding uses no randomness."""
        with self.torch.inference_mode():
            tokens = self.model.generate(
                self.tokens,
                do_sample=False,
                max_new_tokens=self.generation_settings["max_new_tokens"],
                pad_token_id=self.tokenizer.eos_token_id,
            )
        continuation = tokens[0, self.tokens.shape[1]:]
        return {
            "text": self.tokenizer.decode(continuation, skip_special_tokens=True),
            "usage": {"input_tokens": self.tokens.shape[1], "output_tokens": continuation.shape[0]},
        }

    def validate_selection(self, layers, token_indices, max_elements):
        if not token_indices or min(token_indices) < 0 or max(token_indices) >= self.tokens.shape[1]:
            raise TokenAlignmentError("Recipient token is outside the model input")
        blocks = self._blocks()
        if not layers or min(layers) < 0 or max(layers) >= len(blocks):
            raise ValueError("Layer is outside the model input")
        if len(layers) * len(token_indices) * self._hidden_size() > max_elements:
            raise ValueError("Capture exceeds element budget before execution")

    def clear_hooks(self):
        for handle in self.handles:
            handle.remove()
        self.handles.clear()
        if hasattr(self, "_original_hooks") and self._hook_ids() != self._original_hooks:
            raise RuntimeError(f"{self.arch.family} forward hooks differ from the clean checkpoint")

    def verify_cleanup(self):
        self.clear_hooks()
        return {"forward_hooks_restored": self._hook_ids() == self._original_hooks}

    def capture(self, *, layers, token_indices, component: str = "residual"):
        self.validate_selection(layers, token_indices, 1_000_000)
        captured = {}

        def recorder(layer):
            def hook(module, inputs, output):
                hidden = output[0] if isinstance(output, tuple) else output
                captured[f"layer.{layer}"] = hidden[0, token_indices, :].detach().cpu().tolist()
            return hook

        try:
            for layer in layers:
                mod = self._component_module(layer, component)
                self.handles.append(mod.register_forward_hook(recorder(layer)))
            with self.torch.inference_mode():
                self.model(self.tokens, use_cache=False)
            return captured
        finally:
            self.clear_hooks()

    def describe_selection(self, recipient_index, donor_index):
        """Only publish token identities for inputs that pass prompt redaction."""
        max_ctx = self._max_context()

        def describe(prompt, tokens, index):
            if redact_investigation(prompt) != prompt:
                return {"omission_reason": "Token hidden by prompt redaction."}
            if not 0 <= index < tokens.shape[1] <= max_ctx:
                return {"omission_reason": "Token alignment is outside the prompt."}
            token_id = int(tokens[0, index])
            return {"id": token_id, "text": self.tokenizer.decode([token_id])}

        selection = {"recipient": describe(self.prompt, self.tokens, recipient_index)}
        if donor_index is not None:
            donor = self.tokenizer(self.patch_prompt, return_tensors="pt")["input_ids"]
            selection["donor"] = describe(self.patch_prompt, donor, donor_index)
        return selection

    def _score_tokens(self, encoded: list[int]) -> dict[str, Any]:
        """Score single-token or multi-token target continuation under current hooks."""
        with self.torch.inference_mode():
            if len(encoded) == 1:
                logits = self.model(self.tokens, use_cache=False).logits[0, -1].float()
                probs = logits.softmax(dim=-1)
                score = float(probs[encoded[0]].item())
                return {
                    "score": score,
                    "log_prob": math.log(max(score, 1e-12)),
                    "per_token_probs": [score],
                    "logits": logits.detach().cpu().tolist(),
                }

            # Multi-token sequence probability: teacher-forced product of conditional probabilities.
            target_tensor = self.torch.tensor([encoded], dtype=self.tokens.dtype, device=self.device)
            full_tokens = self.torch.cat([self.tokens, target_tensor], dim=1)
            logits_seq = self.model(full_tokens, use_cache=False).logits[0].float()
            prompt_len = self.tokens.shape[1]
            per_token_probs: list[float] = []
            total_log_prob = 0.0
            first_logits = logits_seq[prompt_len - 1]
            for offset, tok_id in enumerate(encoded):
                step_logits = logits_seq[prompt_len - 1 + offset]
                step_prob = float(step_logits.softmax(dim=-1)[tok_id].item())
                per_token_probs.append(step_prob)
                total_log_prob += math.log(max(step_prob, 1e-12))
            return {
                "score": math.exp(total_log_prob),
                "log_prob": total_log_prob,
                "mean_log_prob": total_log_prob / len(encoded),
                "per_token_probs": per_token_probs,
                "logits": first_logits.detach().cpu().tolist(),
            }

    def executor(self, *, target_token: str, foil_token: str | None = None):
        encoded = self.tokenizer.encode(target_token, add_special_tokens=False)
        if not encoded:
            raise ValueError("Intervention score target must encode to at least one token")
        foil_id = None
        if foil_token:
            foil_enc = self.tokenizer.encode(foil_token, add_special_tokens=False)
            if foil_enc:
                foil_id = foil_enc[0]

        def execute(*, seed, intervention):
            self.torch.manual_seed(seed)
            try:
                if intervention is not None:
                    layer, position = intervention["layer"], intervention["token_index"]
                    component = intervention.get("component", "residual")
                    self.validate_selection([layer], [position], 1_000_000)
                    replacement = None
                    kind = intervention["kind"]
                    if kind not in {"patch", "ablate", "sham"}:
                        raise ValueError("Unsupported intervention")
                    mod = self._component_module(layer, component)
                    if kind == "patch":
                        if not self.patch_prompt:
                            raise TokenAlignmentError("Patching requires an approved donor prompt")
                        donor = self.tokenizer(self.patch_prompt, return_tensors="pt")["input_ids"].to(self.device)
                        donor_position = intervention.get("donor_token_index", position)
                        max_ctx = self._max_context()
                        if not 0 <= donor_position < donor.shape[1] <= max_ctx:
                            raise TokenAlignmentError("Donor prompt token selection is invalid")
                        saved = {}

                        def donor_hook(module, inputs, output):
                            hidden = output[0] if isinstance(output, tuple) else output
                            saved["value"] = hidden[0, donor_position, :].detach().clone()

                        handle = mod.register_forward_hook(donor_hook)
                        try:
                            with self.torch.inference_mode():
                                self.model(donor, use_cache=False)
                        finally:
                            handle.remove()
                        replacement = saved["value"]

                    def intervene(module, inputs, output):
                        hidden = output[0] if isinstance(output, tuple) else output
                        modified = hidden.clone()
                        if kind != "sham":
                            modified[0, position, :] = 0 if replacement is None else replacement
                        return (modified, *output[1:]) if isinstance(output, tuple) else modified

                    self.handles.append(mod.register_forward_hook(intervene))

                scored = self._score_tokens(encoded)
                result = {
                    "score": scored["score"],
                    "log_prob": scored["log_prob"],
                    "per_token_probs": scored["per_token_probs"],
                    "token_count": len(encoded),
                }
                if "mean_log_prob" in scored:
                    result["mean_log_prob"] = scored["mean_log_prob"]
                if foil_id is not None:
                    result["target_token_id"] = encoded[0]
                    result["foil_token_id"] = foil_id
                result["_logits"] = scored["logits"]
                return result
            finally:
                self.clear_hooks()

        return execute

    def run_causal_sweep(
        self,
        *,
        target_token: str,
        layers: list[int],
        token_indices: list[int],
        kind: str = "patch",
        components: tuple[str, ...] = ("residual",),
        seed: int = 0,
        foil_token: str | None = None,
    ) -> dict[str, Any]:
        """Run automated layer x token x component causal sweep with sham control."""
        execute = self.executor(target_token=target_token, foil_token=foil_token)
        baseline = execute(seed=seed, intervention=None)
        base_logits = baseline.pop("_logits")
        encoded = self.tokenizer.encode(target_token, add_special_tokens=False)
        target_id = encoded[0]
        foil_id = baseline.get("foil_token_id")

        sham_result = execute(
            seed=seed,
            intervention={"kind": "sham", "layer": layers[0], "token_index": token_indices[0]},
        )
        sham_result.pop("_logits", None)

        heatmap: dict[str, list[list[float]]] = {}
        ranked_effects: list[dict[str, Any]] = []
        all_intervened_scores: list[float] = []
        all_baseline_scores: list[float] = []

        for component in components:
            matrix: list[list[float]] = []
            for layer in layers:
                row: list[float] = []
                for pos in token_indices:
                    out = execute(
                        seed=seed,
                        intervention={
                            "kind": kind,
                            "layer": layer,
                            "token_index": pos,
                            "component": component,
                        },
                    )
                    int_logits = out.pop("_logits")
                    dist = compute_distribution_metrics(
                        base_logits,
                        int_logits,
                        target_token_id=target_id,
                        foil_token_id=foil_id,
                    )
                    delta = out["score"] - baseline["score"]
                    row.append(delta)
                    all_baseline_scores.append(baseline["score"])
                    all_intervened_scores.append(out["score"])
                    ranked_effects.append(
                        {
                            "component": component,
                            "layer": layer,
                            "token_index": pos,
                            "score": out["score"],
                            "delta": delta,
                            "log_prob_diff": dist["log_prob_diff"],
                            "kl_divergence": dist["kl_divergence"],
                            "js_divergence": dist["js_divergence"],
                            "rank_change": dist["rank_change"],
                        }
                    )
                matrix.append(row)
            heatmap[component] = matrix

        ranked_effects.sort(key=lambda item: abs(item["delta"]), reverse=True)
        stats = summarize_effect_sizes(all_baseline_scores, all_intervened_scores)
        return {
            "model_id": self.model_id,
            "family": self.arch.family,
            "kind": kind,
            "baseline_score": baseline["score"],
            "sham_score": sham_result["score"],
            "layers": list(layers),
            "token_indices": list(token_indices),
            "heatmap": heatmap,
            "ranked_effects": ranked_effects,
            "statistics": stats,
        }


class Gpt2ForensicsAdapter(TransformerForensicsAdapter):
    """Pinned GPT-2 forensics adapter preserving v0.3 constructor compatibility."""

    model_id = "openai-community/gpt2"
    adapter_version = "gpt2-forensics-2"

    def __init__(
        self,
        *,
        revision: str,
        prompt: str,
        device: str = "cpu",
        patch_prompt: str | None = None,
        model: Any | None = None,
        tokenizer: Any | None = None,
    ):
        super().__init__(
            model_id=self.model_id,
            revision=revision,
            prompt=prompt,
            device=device,
            patch_prompt=patch_prompt,
            model=model,
            tokenizer=tokenizer,
        )

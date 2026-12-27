"""Multi-architecture PyTorch forensics adapter (GPT-2, Qwen, Llama, Gemma, Mistral)."""
from __future__ import annotations

import math
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from backend.core.forensics import TokenAlignmentError, validate_revision
from backend.core.forensics_scoring import compute_distribution_metrics, summarize_discovery
from backend.core.investigation_redaction import redact_investigation
from backend.core.model_registry import ApprovedCheckpoint, ArchitectureSpec, detect_architecture, resolve_approved_checkpoint


# Process-local numerical test observer. No API or environment switch.
_score_observer = ContextVar("evals_score_observer", default=None)


def classify_intervention_site(
    *,
    layer: int,
    num_layers: int | None,
    token_index: int,
    prompt_len: int | None,
    component: str,
) -> dict[str, Any]:
    """Distinguish direct final-layer output-state restoration from intermediate mechanisms."""
    trivial = bool(
        component == "residual"
        and num_layers is not None
        and num_layers > 0
        and layer == num_layers - 1
        and prompt_len is not None
        and prompt_len > 0
        and token_index == prompt_len - 1
    )
    return {
        "trivial_output_restoration": trivial,
        "localization_class": "output_state_restoration" if trivial else "intermediate_mechanism",
    }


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
        checkpoint: ApprovedCheckpoint | None = None,
        cache: Path | None = None,
        runtime_fingerprint: str | None = None,
        allow_derived: bool = False,
    ):
        local = bool(checkpoint and allow_derived and revision == checkpoint.revision
                     and revision.startswith("local-sha256-"))
        if not local:
            validate_revision(revision)
        import torch

        self.model_id = model_id
        self.revision = revision
        self.torch = torch
        self.device = device

        if model is None or tokenizer is None:
            from transformers import AutoModelForCausalLM, AutoTokenizer
            from backend.core import neutrino_runtime

            source = self.model_id
            native = checkpoint is not None and checkpoint.adapter == neutrino_runtime.ADAPTER
            if checkpoint is not None:
                path, profile = resolve_approved_checkpoint(
                    checkpoint, cache, self.adapter_version, allow_derived=allow_derived,
                )
                if profile["fingerprint"] != runtime_fingerprint:
                    raise ValueError("Approved checkpoint runtime fingerprint changed")
                if native and device != profile["device"]:
                    raise ValueError("Neutrino must use the device in its approved runtime")
                source = str(path)
            self.tokenizer = AutoTokenizer.from_pretrained(
                source,
                revision=None if local else revision,
                local_files_only=True,
                trust_remote_code=False,
            )
            if native:
                import fermion

                loader = fermion.language_model_loader()
                self.model = loader.TrtcV4ForCausalLM.from_pretrained(
                    source, local_files_only=True, trust_remote_code=False, dtype=torch.bfloat16,
                ).to("cuda:0").eval()
                self.model.set_attn_implementation(self.inference_settings["attention"])
            else:
                self.model = AutoModelForCausalLM.from_pretrained(
                    source,
                    revision=None if local else revision,
                    local_files_only=True,
                    trust_remote_code=False,
                    attn_implementation=self.inference_settings["attention"],
                    **({"use_safetensors": True, "torch_dtype": torch.float32} if checkpoint is not None else {}),
                ).to(device).eval()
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
        self.runtime_fingerprint = runtime_fingerprint
        self.handles: list[Any] = []
        if checkpoint is not None:
            if max(self.tokenizer.get_vocab().values(), default=-1) >= self.model.get_input_embeddings().num_embeddings:
                raise ValueError("The tokenizer vocabulary exceeds the pinned model's embedding table")
            for layer in range(len(self._blocks())):
                for component in ("residual", "attn", "mlp"):
                    self._component_module(layer, component)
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
        architecture = self._get_arch()
        return tuple(tuple(tuple(getattr(module, "_forward_hooks", ())) for module in (
            block, getattr(block, architecture.attention_attr, None), getattr(block, architecture.mlp_attr, None),
        )) for block in self._blocks())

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
                use_cache=False,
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
        return {key: value.tolist() for key, value in self.capture_vectors(
            layers=layers, token_indices=token_indices, component=component,
        ).items()}

    def capture_vectors(self, *, layers, token_indices, component: str = "residual"):
        self.validate_selection(layers, token_indices, 1_000_000)
        captured = {}

        def recorder(layer):
            def hook(module, inputs, output):
                hidden = output[0] if isinstance(output, tuple) else output
                captured[f"layer.{layer}"] = hidden[0, token_indices, :].detach().cpu()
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

    def describe_inputs(self):
        def tokens_from(tensor):
            special = set(getattr(self.tokenizer, "all_special_ids", []))
            return [{"position": index, "id": token, "text": self.tokenizer.decode([token]),
                     "special": token in special} for index, token in enumerate(tensor[0].tolist())]

        recipient = tokens_from(self.tokens)
        donor = None
        if self.patch_prompt:
            donor_tokens = self.tokenizer(self.patch_prompt, return_tensors="pt")["input_ids"]
            if donor_tokens.shape[1] <= self._max_context():
                donor = tokens_from(donor_tokens)
        return {"recipient": recipient, "donor": donor,
                "donor_unavailable_reason": "Donor tokens exceed the supported context." if self.patch_prompt and donor is None else None}

    def describe_architecture(self):
        architecture = self._get_arch()
        configuration = self.model.config
        blocks = self._blocks()
        return {
            "model_id": self.model_id, "revision": self.revision, "family": architecture.family,
            "block_path": architecture.block_path, "layer_count": len(blocks), "hidden_width": self._hidden_size(),
            "attention_heads": architecture.num_heads(configuration),
            "key_value_heads": getattr(configuration, "num_key_value_heads", None),
            "context_length": architecture.max_context(configuration), "supported_context_length": self._max_context(),
            "dtype": self.dtype, "device": self.device,
            "component_sites": {"residual": architecture.block_path, "attn": architecture.attention_attr,
                                "mlp": architecture.mlp_attr},
        }

    def prediction_projections(self, *, layer, position):
        """Read the selected projection, final projection and direct logits in one forward."""
        self.validate_selection([layer], [position], 1_000_000)
        blocks = self._blocks()
        family = self._get_arch().family
        backbone = getattr(self.model, "transformer" if family == "gpt2" else "model", None)
        norm = getattr(backbone, "ln_f" if family == "gpt2" else "norm", None)
        output_head = self.model.get_output_embeddings()
        if not callable(norm) or not callable(output_head):
            return None
        selected = {}

        def capture(index):
            def record(module, inputs, output):
                residual = output[0] if isinstance(output, tuple) else output
                selected[index] = residual[0, position, :].detach().clone()
            return record

        final = len(blocks) - 1
        try:
            for index in sorted({layer, final}):
                self.handles.append(blocks[index].register_forward_hook(capture(index)))
            with self.torch.inference_mode():
                direct = self.model(self.tokens, use_cache=False).logits[0, position].float()
                projected = {index: output_head(norm(vector.unsqueeze(0)))[0].float()
                             for index, vector in selected.items()}
                return projected[layer], projected[final], direct
        finally:
            self.clear_hooks()

    def inspect_prediction(self, *, layer, position, candidate, top_k=5, tolerance=1e-5):
        """Project one residual position through final normalization and the output head."""
        self.validate_selection([layer], [position], 1_000_000)
        token_ids = self.tokenizer.encode(candidate, add_special_tokens=False)
        if len(token_ids) != 1:
            return {"unavailable_reason": "Candidate rank requires one vocabulary token."}
        candidate_id = token_ids[0]
        projections = self.prediction_projections(layer=layer, position=position)
        if projections is None:
            return {"unavailable_reason": "Final normalization or vocabulary projection is unavailable."}
        selected, final, direct = projections
        direct_p, projected_p = direct.softmax(-1), final.softmax(-1)
        maximum_error = float((direct_p - projected_p).abs().max().item())
        parity = int(projected_p.argmax()) == int(direct_p.argmax()) and maximum_error <= tolerance
        if not parity:
            return {"unavailable_reason": "Final residual projection differs from direct inference.",
                    "maximum_probability_error": maximum_error, "tolerance": tolerance}
        probabilities = selected.softmax(-1)
        logits_log_prob = selected.log_softmax(-1)
        top = probabilities.topk(min(top_k, probabilities.shape[0]))
        return {"layer": layer, "position": position, "candidate_id": candidate_id,
                "candidate_probability": float(probabilities[candidate_id]),
                "candidate_rank": int((probabilities > probabilities[candidate_id]).sum().item()) + 1,
                "entropy": float(-(probabilities * logits_log_prob).sum()),
                "top_k": [{"id": index, "text": self.tokenizer.decode([index]), "probability": score}
                          for index, score in zip(top.indices.tolist(), top.values.tolist())],
                "final_parity": {"valid": parity, "maximum_probability_error": maximum_error,
                                 "tolerance": tolerance, "top_token_id": int(direct_p.argmax())}}

    def attention_rows(self, *, layer, position, padding_positions=()):
        self.validate_selection([layer], [position], 1_000_000)
        length = self.tokens.shape[1]
        if length > 128:
            raise ValueError("Attention inspection is limited to 128 prompt tokens.")
        captured = {}

        def capture(module, inputs, output):
            if isinstance(output, tuple) and len(output) >= 2 and self.torch.is_tensor(output[1]):
                captured["rows"] = output[1][0, :, position, :].detach().float().cpu().clone()

        try:
            self.handles.append(self._component_module(layer, "attn").register_forward_hook(capture))
            with self.torch.inference_mode():
                if padding_positions:
                    mask = self.torch.ones_like(self.tokens)
                    mask[0, list(padding_positions)] = 0
                    self.model(self.tokens, attention_mask=mask, use_cache=False)
                else:
                    self.model(self.tokens, use_cache=False)
        finally:
            self.clear_hooks()
        return captured.get("rows")

    def inspect_attention(self, *, layer, position):
        self.validate_selection([layer], [position], 1_000_000)
        length = self.tokens.shape[1]
        if length > 128:
            return {"unavailable_reason": "Attention inspection is limited to 128 prompt tokens."}
        rows = self.attention_rows(layer=layer, position=position)
        if rows is None:
            return {"unavailable_reason": "The checkpoint did not return attention weights."}
        if (rows.shape[-1] != length or not self.torch.isfinite(rows).all()
                or not self.torch.allclose(rows.sum(-1), self.torch.ones(rows.shape[0]), atol=1e-5, rtol=0)
                or (position + 1 < length and rows[:, position + 1:].abs().max() > 1e-7)):
            return {"unavailable_reason": "Attention rows did not pass normalization and causal-mask checks."}
        return {"layer": layer, "query_position": position,
                "module": self._get_arch().attention_attr, "normalization": "softmax",
                "masked_key_positions": list(range(position + 1, length)),
                "heads": [{"head": index, "weights": weights} for index, weights in enumerate(rows.tolist())]}

    def continuation_logits(self, encoded: list[int]):
        """Return next-token rows for a frozen teacher-forced continuation."""
        prompt_len = self.tokens.shape[1]
        if not encoded or prompt_len + len(encoded) - 1 > self._max_context():
            raise ValueError("Continuation exceeds the supported model context or is empty")
        with self.torch.inference_mode():
            full_tokens = self.tokens
            if len(encoded) > 1:
                target_tensor = self.torch.tensor([encoded[:-1]], dtype=self.tokens.dtype, device=self.device)
                full_tokens = self.torch.cat([self.tokens, target_tensor], dim=1)
            return self.model(full_tokens, use_cache=False).logits[0, prompt_len - 1:].float()

    def _score_tokens(self, encoded: list[int]) -> dict[str, Any]:
        """Score single-token or multi-token target continuation under current hooks."""
        logits = self.continuation_logits(encoded)
        # Accumulate the full vocabulary in FP64 without changing model inference precision.
        per_token = [float(row.double().log_softmax(dim=-1)[token_id].item()) for row, token_id in zip(logits, encoded, strict=True)]
        total = sum(per_token)
        result = {
            "score": math.exp(total), "log_prob": total,
            "per_token_probs": [math.exp(value) for value in per_token], "per_token_log_probs": per_token,
            "logits": logits[0].detach().cpu().tolist(),
        }
        if len(encoded) > 1:
            result["mean_log_prob"] = total / len(encoded)
        return result

    def executor(self, *, target_token: str, foil_token: str | None = None,
                 metric: str | None = None, reduction: str | None = None):
        encoded = self.tokenizer.encode(target_token, add_special_tokens=False)
        if not encoded:
            raise ValueError("Intervention score target must encode to at least one token")
        foil = self.tokenizer.encode(foil_token, add_special_tokens=False) if foil_token else []
        if metric in {"next_token_probability", "candidate_margin"} and len(encoded) != 1:
            raise ValueError("The selected metric requires a single target token")
        if foil_token and metric != "sequence_contrast" and len(foil) != 1:
            raise ValueError("The selected foil must encode to exactly one token")
        if metric == "candidate_margin" and (len(foil) != 1 or encoded == foil):
            raise ValueError("Candidate margin requires distinct single-token candidates")
        if metric == "sequence_contrast" and (not foil or encoded == foil or reduction not in {"sum", "mean"}):
            raise ValueError("Sequence contrast requires distinct continuations and a declared reduction")
        if metric is not None:
            for text, token_ids in ((target_token, encoded), (foil_token, foil)):
                if text and self.tokenizer.encode(self.prompt + text, add_special_tokens=False) != (
                    self.tokens[0].tolist() + token_ids
                ):
                    raise TokenAlignmentError("Candidate tokenization changes at the prompt boundary")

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
                            if replacement is None:
                                modified[0, position, :] = 0
                            else:
                                scale = float(intervention.get("scale", 1.0))
                                if not 0.0 <= scale <= 1.0:
                                    raise ValueError("Intervention scale must be within [0.0, 1.0]")
                                if scale == 1.0:
                                    modified[0, position, :] = replacement
                                else:
                                    modified[0, position, :] = (1.0 - scale) * modified[0, position, :] + scale * replacement
                        return (modified, *output[1:]) if isinstance(output, tuple) else modified

                    self.handles.append(mod.register_forward_hook(intervene))

                scored = self._score_tokens(encoded)
                result = {
                    "score": scored["score"],
                    "log_prob": scored["log_prob"],
                    "per_token_probs": scored["per_token_probs"],
                    "per_token_log_probs": scored["per_token_log_probs"],
                    "token_count": len(encoded),
                }
                if "mean_log_prob" in scored:
                    result["mean_log_prob"] = scored["mean_log_prob"]
                if foil:
                    result["target_token_id"] = encoded[0]
                    result["foil_token_id"] = foil[0]
                if metric == "candidate_margin":
                    result["score"] = scored["logits"][encoded[0]] - scored["logits"][foil[0]]
                elif metric == "sequence_log_probability":
                    result["score"] = scored["log_prob"]
                elif metric == "sequence_contrast":
                    foil_scored = self._score_tokens(foil)
                    foil_score = foil_scored["log_prob"]
                    target_score = scored["log_prob"]
                    if reduction == "mean":
                        target_score /= len(encoded)
                        foil_score /= len(foil)
                    result.update(score=target_score - foil_score, target_score=target_score, foil_score=foil_score,
                                  foil_token_count=len(foil), foil_per_token_log_probs=foil_scored["per_token_log_probs"])
                result["_logits"] = scored["logits"]
                observer = _score_observer.get()
                if observer is not None:
                    observer(self.prompt, self.patch_prompt, seed, dict(intervention or {}),
                             encoded[0], foil[0] if foil else None, tuple(scored["logits"]), self.tokens[0].tolist())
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
                    site_class = classify_intervention_site(
                        layer=layer,
                        num_layers=len(self._blocks()),
                        token_index=pos,
                        prompt_len=self.tokens.shape[1],
                        component=component,
                    )
                    ranked_effects.append(
                        {
                            "input_id": "discovery-input", "group_id": "discovery-input", "seed": seed,
                            "component": component,
                            "layer": layer,
                            "token_index": pos,
                            "score": out["score"],
                            "baseline_score": baseline["score"],
                            "control_status": "shared_sham_only",
                            "delta": delta,
                            "log_prob_diff": dist["log_prob_diff"],
                            "kl_divergence": dist["kl_divergence"],
                            "js_divergence": dist["js_divergence"],
                            "rank_change": dist["rank_change"],
                            **site_class,
                        }
                    )
                matrix.append(row)
            heatmap[component] = matrix

        ranked_effects.sort(key=lambda item: abs(item["delta"]), reverse=True)
        stats = summarize_discovery(ranked_effects)
        return {
            "model_id": self.model_id,
            "family": self.arch.family,
            "kind": kind,
            "baseline_score": baseline["score"],
            "sham_score": sham_result["score"],
            "shared_sham": {"component": "residual", "layer": layers[0], "token_index": token_indices[0],
                            "score": sham_result["score"]},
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

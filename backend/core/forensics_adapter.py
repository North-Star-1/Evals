"""Optional PyTorch GPT-2 adapter. Loads only a pinned, locally cached checkpoint."""
from __future__ import annotations

from backend.core.forensics import TokenAlignmentError, validate_revision


class Gpt2ForensicsAdapter:
    model_id = "openai-community/gpt2"
    adapter_version = "gpt2-forensics-1"
    generation_settings = {"strategy": "greedy", "max_new_tokens": 32}

    def __init__(self, *, revision: str, prompt: str, device: str = "cpu", patch_prompt: str | None = None):
        validate_revision(revision)
        import torch
        from transformers import AutoTokenizer, GPT2LMHeadModel

        self.revision, self.prompt, self.patch_prompt = revision, prompt, patch_prompt
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(
            self.model_id, revision=revision, local_files_only=True, trust_remote_code=False,
        )
        self.model = GPT2LMHeadModel.from_pretrained(
            self.model_id, revision=revision, local_files_only=True, trust_remote_code=False,
            attn_implementation="eager",
        ).to(device).eval()
        self.device = device
        self.dtype = str(self.model.dtype).removeprefix("torch.")
        self.tokenizer_version = revision
        self.model_config_version = revision
        self.handles = []
        self.tokens = self.tokenizer(prompt, return_tensors="pt")["input_ids"].to(device)
        if not 1 <= self.tokens.shape[1] <= min(512, self.model.config.n_positions):
            raise ValueError("Prompt must contain between 1 and 512 tokens")

    def generate(self, *, seed: int) -> dict:
        """Return a deterministic continuation. Greedy decoding uses no randomness."""
        with self.torch.inference_mode():
            tokens = self.model.generate(
                self.tokens, do_sample=False, max_new_tokens=self.generation_settings["max_new_tokens"],
                pad_token_id=self.tokenizer.eos_token_id,
            )
        continuation = tokens[0, self.tokens.shape[1]:]
        return {
            "text": self.tokenizer.decode(continuation, skip_special_tokens=True),
            "usage": {"input_tokens": self.tokens.shape[1], "output_tokens": continuation.shape[0]},
        }

    def validate_selection(self, layers, token_indices, max_elements):
        if max(layers) >= len(self.model.transformer.h) or max(token_indices) >= self.tokens.shape[1]:
            raise ValueError("Layer or token is outside the model input")
        if len(layers) * len(token_indices) * self.model.config.n_embd > max_elements:
            raise ValueError("Capture exceeds element budget before execution")

    def clear_hooks(self):
        for handle in self.handles:
            handle.remove()
        self.handles.clear()

    def capture(self, *, layers, token_indices):
        captured = {}
        def recorder(layer):
            def hook(module, inputs, output):
                hidden = output[0] if isinstance(output, tuple) else output
                captured[f"layer.{layer}"] = hidden[0, token_indices, :].detach().cpu().tolist()
            return hook
        try:
            for layer in layers:
                self.handles.append(self.model.transformer.h[layer].register_forward_hook(recorder(layer)))
            with self.torch.inference_mode():
                self.model(self.tokens, use_cache=False)
            return captured
        finally:
            self.clear_hooks()

    def executor(self, *, target_token: str):
        encoded = self.tokenizer.encode(target_token, add_special_tokens=False)
        if len(encoded) != 1:
            raise ValueError("Intervention score target must be a single token")

        def execute(*, seed, intervention):
            self.torch.manual_seed(seed)
            try:
                if intervention is not None:
                    layer, position = intervention["layer"], intervention["token_index"]
                    self.validate_selection([layer], [position], 1_000_000)
                    replacement = None
                    kind = intervention["kind"]
                    if kind not in {"patch", "ablate", "sham"}:
                        raise ValueError("Unsupported intervention")
                    if kind == "patch":
                        if not self.patch_prompt:
                            raise TokenAlignmentError("Patching requires an approved donor prompt")
                        donor = self.tokenizer(self.patch_prompt, return_tensors="pt")["input_ids"].to(self.device)
                        donor_position = intervention.get("donor_token_index", position)
                        if not 0 <= donor_position < donor.shape[1] <= min(512, self.model.config.n_positions):
                            raise TokenAlignmentError("Donor prompt token selection is invalid")
                        saved = {}
                        def donor_hook(module, inputs, output):
                            hidden = output[0] if isinstance(output, tuple) else output
                            saved["value"] = hidden[0, donor_position, :].detach().clone()
                        handle = self.model.transformer.h[layer].register_forward_hook(donor_hook)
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
                    self.handles.append(self.model.transformer.h[layer].register_forward_hook(intervene))
                with self.torch.inference_mode():
                    logits = self.model(self.tokens, use_cache=False).logits[0, -1].float()
                    score = logits.softmax(dim=-1)[encoded[0]].item()
                return {"score": score}
            finally:
                self.clear_hooks()
        return execute

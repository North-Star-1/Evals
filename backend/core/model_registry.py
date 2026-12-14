"""Architecture-agnostic ModelAdapter protocol and dynamic ModelRegistry (v0.4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable


DTYPE_BYTES: dict[str, int] = {
    "float32": 4,
    "fp32": 4,
    "float16": 2,
    "fp16": 2,
    "bfloat16": 2,
    "bf16": 2,
    "int8": 1,
    "int4": 1,
}


@dataclass(frozen=True)
class ArchitectureSpec:
    """Normalized module-path and dimension mapping for a transformer family."""

    family: str
    block_path: str
    hidden_size_attr: str
    max_context_attr: str
    attention_attr: str = "self_attn"
    mlp_attr: str = "mlp"
    num_heads_attr: str = "num_attention_heads"
    num_layers_attr: str = "num_hidden_layers"
    supports_transformer_lens: bool = True

    def resolve_blocks(self, model: Any) -> Any:
        """Traverse dotted block_path on a PyTorch module (e.g. 'transformer.h' or 'model.layers')."""
        node = model
        for part in self.block_path.split("."):
            if not hasattr(node, part):
                raise AttributeError(
                    f"Model missing expected block path '{self.block_path}' (failed at '{part}')"
                )
            node = getattr(node, part)
        return node

    def hidden_size(self, config: Any) -> int:
        for attr in (self.hidden_size_attr, "hidden_size", "n_embd", "d_model"):
            val = getattr(config, attr, None)
            if isinstance(val, int) and val > 0:
                return val
        raise ValueError(f"Unable to determine hidden size for family '{self.family}'")

    def max_context(self, config: Any) -> int:
        for attr in (self.max_context_attr, "max_position_embeddings", "n_positions", "n_ctx"):
            val = getattr(config, attr, None)
            if isinstance(val, int) and val > 0:
                return val
        return 2048

    def num_heads(self, config: Any) -> int | None:
        for attr in (self.num_heads_attr, "num_attention_heads", "n_head"):
            val = getattr(config, attr, None)
            if isinstance(val, int) and val > 0:
                return val
        return None


DEFAULT_ARCHITECTURES: dict[str, ArchitectureSpec] = {
    "gpt2": ArchitectureSpec(
        family="gpt2",
        block_path="transformer.h",
        hidden_size_attr="n_embd",
        max_context_attr="n_positions",
        attention_attr="attn",
        mlp_attr="mlp",
        num_heads_attr="n_head",
        num_layers_attr="n_layer",
    ),
    "llama": ArchitectureSpec(
        family="llama",
        block_path="model.layers",
        hidden_size_attr="hidden_size",
        max_context_attr="max_position_embeddings",
    ),
    "qwen2": ArchitectureSpec(
        family="qwen2",
        block_path="model.layers",
        hidden_size_attr="hidden_size",
        max_context_attr="max_position_embeddings",
    ),
    "qwen3": ArchitectureSpec(
        family="qwen3",
        block_path="model.layers",
        hidden_size_attr="hidden_size",
        max_context_attr="max_position_embeddings",
    ),
    "gemma": ArchitectureSpec(
        family="gemma",
        block_path="model.layers",
        hidden_size_attr="hidden_size",
        max_context_attr="max_position_embeddings",
    ),
    "gemma2": ArchitectureSpec(
        family="gemma2",
        block_path="model.layers",
        hidden_size_attr="hidden_size",
        max_context_attr="max_position_embeddings",
    ),
    "mistral": ArchitectureSpec(
        family="mistral",
        block_path="model.layers",
        hidden_size_attr="hidden_size",
        max_context_attr="max_position_embeddings",
    ),
}

_FAMILY_ALIASES: dict[str, str] = {
    "qwen": "qwen2",
    "qwen2_moe": "qwen2",
    "gemma3": "gemma2",
    "gpt_neox": "llama",
}


@runtime_checkable
class ModelAdapter(Protocol):
    """Protocol implemented by white-box, gray-box, and black-box model adapters."""

    model_id: str
    adapter_version: str

    def generate(self, *, seed: int) -> dict[str, Any]:
        ...

    def capture(self, *, layers: list[int], token_indices: list[int]) -> dict[str, Any]:
        ...

    def executor(self, *, target_token: str) -> Callable[..., dict[str, Any]]:
        ...


@dataclass(frozen=True)
class ModelRegistration:
    """Registered model metadata, capabilities, and resource placement."""

    model_id: str
    family: str
    access_mode: str
    backend: str = "pytorch"
    architecture: ArchitectureSpec | None = None
    capabilities: tuple[str, ...] = ("observe",)
    dtype: str = "float32"
    estimated_vram_mb: float = 0.0
    recommended_device: str = "cpu"
    tokenizer_compatible: bool = True
    warnings: tuple[str, ...] = field(default_factory=tuple)


def detect_architecture(
    *,
    model_type: str | None = None,
    architectures: list[str] | tuple[str, ...] | None = None,
    model_id: str | None = None,
) -> ArchitectureSpec:
    """Auto-detect an ArchitectureSpec from HF config metadata or model_id."""
    candidates: list[str] = []
    if model_type:
        candidates.append(model_type.strip().lower())
    if architectures:
        for arch in architectures:
            lowered = arch.strip().lower()
            for known in (*DEFAULT_ARCHITECTURES.keys(), *_FAMILY_ALIASES.keys()):
                if known in lowered:
                    candidates.append(known)
    if model_id:
        lowered_id = model_id.strip().lower()
        for known in (*DEFAULT_ARCHITECTURES.keys(), *_FAMILY_ALIASES.keys()):
            if known in lowered_id:
                candidates.append(known)

    for candidate in candidates:
        canonical = _FAMILY_ALIASES.get(candidate, candidate)
        if canonical in DEFAULT_ARCHITECTURES:
            return DEFAULT_ARCHITECTURES[canonical]

    raise ValueError(
        f"Unsupported model architecture (model_type={model_type!r}, model_id={model_id!r})"
    )


def estimate_vram_mb(
    *,
    num_parameters: int | None = None,
    hidden_size: int | None = None,
    num_layers: int | None = None,
    vocab_size: int = 50257,
    dtype: str = "float32",
) -> float:
    """Estimate model weight + KV/activation overhead in MiB."""
    bytes_per_param = DTYPE_BYTES.get(dtype.lower(), 4)
    if num_parameters is None:
        if hidden_size is None or num_layers is None:
            return 0.0
        # Transformer approximation: ~12 * L * H^2 + vocab * H
        num_parameters = (12 * num_layers * hidden_size * hidden_size) + (vocab_size * hidden_size)
    weight_bytes = num_parameters * bytes_per_param
    # Include 25% overhead for activations and forward hooks.
    return round((weight_bytes * 1.25) / (1024 * 1024), 2)


def check_tokenizer_compatibility(
    *,
    tokenizer_vocab_size: int | None,
    model_vocab_size: int | None,
    eos_token_id: int | None = None,
) -> tuple[bool, tuple[str, ...]]:
    """Verify tokenizer vocabulary matches model embedding table."""
    warnings: list[str] = []
    if tokenizer_vocab_size is not None and model_vocab_size is not None:
        if tokenizer_vocab_size > model_vocab_size:
            warnings.append(
                f"Tokenizer vocab ({tokenizer_vocab_size}) exceeds model embeddings ({model_vocab_size})"
            )
            return False, tuple(warnings)
        if tokenizer_vocab_size < model_vocab_size:
            warnings.append(
                f"Model embedding table ({model_vocab_size}) has padded tokens beyond tokenizer ({tokenizer_vocab_size})"
            )
    if eos_token_id is None:
        warnings.append("Tokenizer has no eos_token_id; pad_token_id fallback may be required")
    return True, tuple(warnings)


class ModelRegistry:
    """Dynamic registry of supported model families, adapters, and resource checks."""

    def __init__(self) -> None:
        self._architectures: dict[str, ArchitectureSpec] = dict(DEFAULT_ARCHITECTURES)
        self._registrations: dict[str, ModelRegistration] = {}

    def register_architecture(self, spec: ArchitectureSpec) -> None:
        self._architectures[spec.family.lower()] = spec

    def get_architecture(self, family: str) -> ArchitectureSpec:
        canonical = _FAMILY_ALIASES.get(family.lower(), family.lower())
        if canonical not in self._architectures:
            raise KeyError(f"Unknown architecture family: {family}")
        return self._architectures[canonical]

    def register_model(
        self,
        *,
        model_id: str,
        access_mode: str = "white_box",
        model_type: str | None = None,
        architectures: list[str] | None = None,
        backend: str = "pytorch",
        dtype: str = "float32",
        num_parameters: int | None = None,
        hidden_size: int | None = None,
        num_layers: int | None = None,
        vocab_size: int = 50257,
        tokenizer_vocab_size: int | None = None,
        eos_token_id: int | None = 0,
        gpu_available: bool = False,
        available_vram_mb: float = 0.0,
    ) -> ModelRegistration:
        """Validate architecture, precision/VRAM budget, and tokenizer compatibility."""
        if access_mode == "black_box":
            reg = ModelRegistration(
                model_id=model_id,
                family="hosted_api",
                access_mode=access_mode,
                backend="api",
                capabilities=("observe",),
                dtype="n/a",
                estimated_vram_mb=0.0,
                recommended_device="remote",
            )
            self._registrations[model_id] = reg
            return reg

        spec = detect_architecture(
            model_type=model_type,
            architectures=architectures,
            model_id=model_id,
        )
        if backend == "transformer_lens" and not spec.supports_transformer_lens:
            raise ValueError(f"TransformerLens backend is not supported for '{spec.family}'")

        vram_mb = estimate_vram_mb(
            num_parameters=num_parameters,
            hidden_size=hidden_size,
            num_layers=num_layers,
            vocab_size=vocab_size,
            dtype=dtype,
        )
        tok_ok, warnings = check_tokenizer_compatibility(
            tokenizer_vocab_size=tokenizer_vocab_size,
            model_vocab_size=vocab_size if tokenizer_vocab_size is not None else None,
            eos_token_id=eos_token_id,
        )
        device = "cuda" if gpu_available and (available_vram_mb <= 0 or vram_mb <= available_vram_mb) else "cpu"
        if gpu_available and available_vram_mb > 0 and vram_mb > available_vram_mb:
            warnings = (*warnings, f"Estimated VRAM ({vram_mb} MiB) exceeds available ({available_vram_mb} MiB); falling back to cpu")

        caps = ("observe", "instrument", "intervene") if access_mode == "white_box" else ("observe", "signal")
        reg = ModelRegistration(
            model_id=model_id,
            family=spec.family,
            access_mode=access_mode,
            backend=backend,
            architecture=spec,
            capabilities=caps,
            dtype=dtype,
            estimated_vram_mb=vram_mb,
            recommended_device=device,
            tokenizer_compatible=tok_ok,
            warnings=warnings,
        )
        self._registrations[model_id] = reg
        return reg

    def get(self, model_id: str) -> ModelRegistration | None:
        return self._registrations.get(model_id)

    def list_models(self) -> list[ModelRegistration]:
        return list(self._registrations.values())

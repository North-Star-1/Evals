"""Architecture-agnostic ModelAdapter protocol and dynamic ModelRegistry (v0.4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
from os import environ
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Protocol, runtime_checkable
from uuid import UUID

from pydantic import Field, TypeAdapter, model_serializer, model_validator

from backend.core.idempotency import compute_request_hash
from backend.core.model_composition import LoRAComposition, ModelComposition, composition_artifact_digest
from backend.core import neutrino_runtime
from backend.schemas.entities import StrictModel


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


CheckpointRevision = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|local-sha256-[0-9a-f]{64})$")]
CheckpointDigest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
CheckpointDtype = Literal["float32", "float16", "bfloat16"]
Operation = Literal["behavioral", "capture", "intervention"]
_CHECKPOINT_FILES = {
    "config.json", "generation_config.json", "model.safetensors", "tokenizer.json",
    "tokenizer_config.json", "special_tokens_map.json", "added_tokens.json", "merges.txt", "vocab.json",
}
_REQUIRED_FILES = {"config.json", "tokenizer.json", "model.safetensors"}
_IMPLICIT_COMPOSITION_FILES = {"adapter_config.json", "adapter_model.bin", "adapter_model.safetensors", "chat_template.jinja"}


class CheckpointCaps(StrictModel):
    max_forward_passes: Annotated[int, Field(strict=True, ge=1, le=100_000)] = 2048
    max_activation_elements: Annotated[int, Field(strict=True, ge=1, le=1_000_000)] = 1_000_000
    max_memory_mb: Annotated[int, Field(strict=True, ge=32, le=262144)] = 8192


CheckpointTargetId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class ApprovedCheckpoint(StrictModel):
    target_id: CheckpointTargetId
    tenant_id: UUID
    family_id: UUID | None = None
    model_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")]
    revision: CheckpointRevision
    tokenizer_revision: CheckpointRevision
    adapter: str = "transformer"
    operations: frozenset[Operation] = Field(min_length=1)
    rights: frozenset[Literal["observe", "instrument", "intervene", "export_tensors"]]
    device: Literal["cpu", "cuda"] = "cpu"
    files: dict[str, CheckpointDigest]
    caps: CheckpointCaps = Field(default_factory=CheckpointCaps)
    composition: ModelComposition | None = None
    dtype: CheckpointDtype | None = None

    @model_validator(mode="after")
    def validate_files(self):
        adapter_files = ({adapter.weights_file for adapter in self.composition.adapters}
                         if isinstance(self.composition, LoRAComposition) else set())
        optional = {"chat_template.jinja"} if self.composition is not None else set()
        required = _REQUIRED_FILES | adapter_files
        allowed = _CHECKPOINT_FILES | optional | adapter_files
        if self.adapter == neutrino_runtime.ADAPTER:
            if (self.model_id != neutrino_runtime.MODEL_ID or self.device != "cuda" or self.dtype != "bfloat16"
                    or (self.composition is not None and self.composition.kind not in {"base", "fine_tune"})):
                raise ValueError("Neutrino requires a base or derived TRTC v4 CUDA bfloat16 checkpoint")
            required = (_REQUIRED_FILES - {"model.safetensors"}) | {neutrino_runtime.CONTAINER}
            allowed = (_CHECKPOINT_FILES - {"model.safetensors"}) | {neutrino_runtime.CONTAINER}
        if not required <= self.files.keys() <= allowed:
            raise ValueError("Checkpoint manifest must pin the required model, tokenizer and declared adapter files")
        return self

    @model_serializer(mode="wrap")
    def preserve_legacy_manifest(self, serialize):
        data = serialize(self)
        return {key: value for key, value in data.items() if key not in {"composition", "dtype"} or value is not None}

    @property
    def artifact_digest(self) -> str:
        return composition_artifact_digest(self.files, self.composition)

    @property
    def expected_local_revision(self) -> str:
        return "local-sha256-" + self.artifact_digest.removeprefix("sha256:")

    def validate_revision_identity(self) -> None:
        if self.composition is not None and self.composition.kind != "base":
            if self.revision != self.expected_local_revision:
                raise ValueError("A derived checkpoint revision must match its local content digest")
        elif self.revision.startswith("local-sha256-"):
            raise ValueError("A local revision requires a declared derivative composition")

    @property
    def execution_unavailable_reason(self) -> str | None:
        if self.composition is not None and self.composition.kind != "base":
            return {
                "fine_tune": "unverified_derived_checkpoint",
                "quantized": "unverified_quantization",
                "lora": "unverified_adapter_stack",
            }[self.composition.kind]
        if self.adapter == neutrino_runtime.ADAPTER:
            return None
        return "unverified_execution_profile" if self.dtype not in {None, "float32"} else None

    @property
    def supports_derived_profile(self) -> bool:
        return self.dtype in {None, "float32"} or self.adapter == neutrino_runtime.ADAPTER


def read_approved_checkpoints(path: str) -> list[ApprovedCheckpoint]:
    entries = TypeAdapter(list[ApprovedCheckpoint]).validate_json(Path(path).read_bytes())
    if len({entry.target_id for entry in entries}) != len(entries):
        raise ValueError("Duplicate target ID in model registry")
    return entries


def file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def configured_checkpoint_cache() -> Path:
    hub_home = Path(environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    return Path(environ.get("HF_HUB_CACHE", hub_home / "hub"))


def verify_checkpoint_inventory(entry: ApprovedCheckpoint, cache: Path) -> tuple[Path, dict]:
    """Verify the pinned file inventory without importing a model loader."""
    cache = cache.resolve()
    root = cache / ("models--" + entry.model_id.replace("/", "--"))
    snapshot = root / "snapshots" / entry.revision
    if not snapshot.resolve().is_relative_to(cache) or not snapshot.is_dir():
        raise ValueError("The pinned checkpoint is absent from the local cache")
    recognized = _CHECKPOINT_FILES | _IMPLICIT_COMPOSITION_FILES | {neutrino_runtime.CONTAINER}
    existing = {path.name for path in snapshot.iterdir() if entry.composition is not None or path.name in recognized}
    if existing != entry.files.keys():
        raise ValueError("The pinned checkpoint manifest does not match the cached files")
    for name, digest in entry.files.items():
        path = snapshot / name
        if not path.resolve().is_relative_to(cache) or not path.is_file() or file_digest(path) != digest:
            raise ValueError(f"The cached checkpoint digest differs for {name}")
    configuration = json.loads((snapshot / "config.json").read_bytes())
    if not isinstance(configuration, dict):
        raise ValueError("The pinned checkpoint config must be a JSON object")
    if ((entry.composition is None or entry.composition.kind != "quantized")
            and configuration.get("quantization_config") is not None):
        raise ValueError("A quantized checkpoint requires a declared composition")
    if entry.adapter == neutrino_runtime.ADAPTER:
        configuration = neutrino_runtime.checkpoint_configuration(snapshot, configuration)
    elif configuration.get("model_type") == "trtc_v4":
        raise ValueError("The native TRTC loader requires the explicit Neutrino adapter")
    return snapshot, configuration


def resolve_approved_checkpoint(
    entry: ApprovedCheckpoint, cache: Path, adapter_version: str, *, allow_derived: bool = False,
) -> tuple[Path, dict]:
    entry.validate_revision_identity()
    reason = entry.execution_unavailable_reason
    if reason and not (allow_derived and reason == "unverified_derived_checkpoint" and entry.supports_derived_profile):
        raise ValueError(f"No qualified execution profile for this checkpoint ({reason})")
    if entry.adapter not in {"transformer", neutrino_runtime.ADAPTER}:
        raise ValueError("The configured adapter is unsupported")
    if entry.tokenizer_revision != entry.revision and not entry.revision.startswith("local-sha256-"):
        raise ValueError("Tokenizer revision differs from the pinned checkpoint")
    if entry.device != "cpu" and entry.adapter != neutrino_runtime.ADAPTER:
        raise ValueError("CUDA has no verified execution profile")
    snapshot, configuration = verify_checkpoint_inventory(entry, cache)
    return snapshot, checkpoint_runtime_profile(entry, configuration, adapter_version)


def checkpoint_runtime_profile(entry: ApprovedCheckpoint, configuration: dict, adapter_version: str) -> dict:
    """Derive runtime identity from a verified configuration and the local runtime."""
    family = configuration.get("model_type")
    if not isinstance(family, str) or family not in DEFAULT_ARCHITECTURES:
        raise ValueError("The pinned checkpoint has an unsupported architecture")
    site = DEFAULT_ARCHITECTURES[family]
    dimensions = {field: configuration.get(key) for field, key in {
        "hidden_size": site.hidden_size_attr, "context_length": site.max_context_attr,
        "layers": site.num_layers_attr, "attention_heads": site.num_heads_attr, "vocab_size": "vocab_size",
    }.items()}
    if any(type(value) is not int or value <= 0 for value in dimensions.values()):
        raise ValueError("The pinned checkpoint config lacks valid architecture dimensions")
    try:
        libraries = {name: version(name) for name in ("torch", "transformers", "tokenizers", "safetensors")}
    except PackageNotFoundError as exc:
        raise ValueError("The approved transformer runtime is not installed") from exc
    profile = {"device": "cpu", "dtype": "float32", "adapter_version": adapter_version,
               "dependencies": libraries, "architecture": {"family": family, **dimensions},
               "caps": entry.caps.model_dump(),
               "inference_settings": {"attention": "eager", "use_cache": False, "training": False}}
    if entry.adapter == neutrino_runtime.ADAPTER:
        profile.update(device="cuda", dtype="bfloat16", runtime=neutrino_runtime.runtime_binding(),
                       checkpoint_format="trtc-v4", weights_file=neutrino_runtime.CONTAINER)
    profile["fingerprint"] = checkpoint_runtime_fingerprint(profile, entry)
    return profile


def checkpoint_runtime_fingerprint(profile: dict, entry: ApprovedCheckpoint) -> str:
    """Bind verified runtime metadata to the operator's checkpoint registration."""
    scope = entry.model_dump(mode="json", exclude={"rights", "operations", "family_id"})
    scope.update(rights=sorted(entry.rights), operations=sorted(entry.operations))
    return compute_request_hash({**{key: value for key, value in profile.items() if key != "fingerprint"},
                                 "registration": scope})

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

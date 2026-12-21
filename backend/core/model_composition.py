"""Content identity for operator-approved model compositions."""

from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, field_validator, model_validator

from backend.core.idempotency import compute_request_hash
from backend.schemas.entities import Sha256Digest, StrictModel


class BaseComposition(StrictModel):
    kind: Literal["base"]


class FineTuneComposition(StrictModel):
    kind: Literal["fine_tune"]
    base_artifact_digest: Sha256Digest
    recipe_digest: Sha256Digest


class QuantizedComposition(StrictModel):
    kind: Literal["quantized"]
    base_artifact_digest: Sha256Digest
    recipe_digest: Sha256Digest
    quantizer: Annotated[str, Field(min_length=1, max_length=128)]
    bits: Annotated[int, Field(strict=True, ge=1, le=32)]
    group_size: Annotated[int, Field(strict=True, gt=0)] | None = None
    calibration_digest: Sha256Digest | None = None
    kernel_versions: dict[str, str] = Field(default_factory=dict, max_length=32)


class LoRAAdapter(StrictModel):
    weights_file: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.safetensors$")]
    base_artifact_digest: Sha256Digest
    rank: Annotated[int, Field(strict=True, gt=0)]
    alpha: Annotated[FiniteFloat, Field(strict=True, gt=0)]
    targets: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(min_length=1, max_length=128)
    scale: Annotated[FiniteFloat, Field(strict=True)]
    merge_state: Literal["merged", "unmerged"]

    @field_validator("targets")
    @classmethod
    def canonical_targets(cls, targets: list[str]) -> list[str]:
        if len(set(targets)) != len(targets):
            raise ValueError("Adapter target modules must be distinct")
        return sorted(targets)


class LoRAComposition(StrictModel):
    kind: Literal["lora"]
    base_artifact_digest: Sha256Digest
    adapters: list[LoRAAdapter] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def check_adapter_bases(self):
        if any(adapter.base_artifact_digest != self.base_artifact_digest for adapter in self.adapters):
            raise ValueError("Each LoRA adapter must declare the stack's base artifact")
        names = [adapter.weights_file.casefold() for adapter in self.adapters]
        if "model.safetensors" in names or len(set(names)) != len(names):
            raise ValueError("LoRA adapters must declare distinct files apart from the model weights")
        return self


ModelComposition = Annotated[
    BaseComposition | FineTuneComposition | QuantizedComposition | LoRAComposition,
    Field(discriminator="kind"),
]


def composition_artifact_digest(files: dict[str, str], composition: ModelComposition | None) -> str:
    if composition is None or isinstance(composition, BaseComposition):
        return compute_request_hash(files)
    return compute_request_hash({
        "schema_version": "model-composition.v1",
        "files": files,
        "composition": composition.model_dump(mode="json"),
    })

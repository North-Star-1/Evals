"""Versioned dataset management, deterministic sampling, and forensic experiment templates."""
from __future__ import annotations

from hashlib import sha256
import json
import random
from typing import Annotated, Any, Literal

from pydantic import Field, model_serializer, model_validator

from backend.schemas.entities import StrictModel

SplitName = Literal["train", "validation", "test", "calibration"]
TemplateKind = Literal["causal_sweep", "logit_lens", "drift", "intervention", "benchmark"]
AccessMode = Literal["black_box", "gray_box", "white_box"]
_SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"


def _canonical_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


class DatasetItem(StrictModel):
    """Single prompt/fixture item belonging to a versioned dataset split."""

    item_id: str = Field(min_length=1, max_length=128)
    prompt: str = Field(min_length=1, max_length=16000)
    expected_output: str | None = Field(default=None, max_length=16000)
    target_token: str | None = Field(default=None, max_length=256)
    foil_token: str | None = Field(default=None, max_length=256)
    patch_prompt: str | None = Field(default=None, max_length=16000)
    split: SplitName = "test"
    tags: list[str] = Field(default_factory=list, max_length=20)
    metadata: dict[str, str | int | float | bool] = Field(default_factory=dict)
    group_id: str | None = Field(default=None, pattern=_SLUG_PATTERN)
    token_role: str | None = Field(default=None, pattern=_SLUG_PATTERN)
    recipient_token_index: Annotated[int, Field(strict=True, ge=0, le=4095)] | None = None
    donor_token_index: Annotated[int, Field(strict=True, ge=0, le=4095)] | None = None

    @model_serializer(mode="wrap")
    def preserve_unannotated_items(self, serialize):
        data = serialize(self)
        for key in ("group_id", "token_role", "recipient_token_index", "donor_token_index"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class DatasetSpec(StrictModel):
    """Immutable versioned dataset specification with split validation."""

    dataset_id: str = Field(pattern=_SLUG_PATTERN)
    version: int = Field(ge=1, le=2**63 - 1)
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=1000)
    items: list[DatasetItem] = Field(min_length=1, max_length=10000)

    @model_validator(mode="after")
    def _validate_unique_items(self) -> DatasetSpec:
        seen: set[str] = set()
        group_splits = {}
        for item in self.items:
            if item.item_id in seen:
                raise ValueError(f"Duplicate item_id '{item.item_id}' in dataset")
            seen.add(item.item_id)
            if item.group_id and group_splits.setdefault(item.group_id, item.split) != item.split:
                raise ValueError(f"Independent group '{item.group_id}' appears across dataset splits")
        return self


class DatasetSampleRequest(StrictModel):
    """Deterministic sampling query for a versioned dataset."""

    split: SplitName | None = None
    tag: str | None = Field(default=None, min_length=1, max_length=64)
    limit: int = Field(default=10, ge=1, le=500)
    seed: int = Field(default=0, ge=0, le=2**31 - 1)
    stratify_by_split: bool = False


class ForensicTemplateSpec(StrictModel):
    """Reusable versioned experiment template for forensic runs."""

    template_id: str = Field(pattern=_SLUG_PATTERN)
    version: int = Field(ge=1, le=2**63 - 1)
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=1000)
    kind: TemplateKind
    mode: AccessMode = "white_box"
    parameters: dict[str, Any] = Field(default_factory=dict)
    default_dataset_id: str | None = Field(default=None, pattern=_SLUG_PATTERN)
    default_dataset_version: int | None = Field(default=None, ge=1, le=2**63 - 1)
    default_split: SplitName | None = None

    @model_validator(mode="after")
    def _validate_default_dataset_ref(self) -> ForensicTemplateSpec:
        if (self.default_dataset_id is None) != (self.default_dataset_version is None):
            raise ValueError(
                "default_dataset_id and default_dataset_version must both be set or both omitted"
            )
        if len(self.parameters) > 64:
            raise ValueError("Template parameters exceed maximum of 64 keys")
        return self


class TemplateInstantiateRequest(StrictModel):
    """Request to materialize a template with optional overrides and dataset sampling."""

    dataset_id: str | None = Field(default=None, pattern=_SLUG_PATTERN)
    dataset_version: int | None = Field(default=None, ge=1, le=2**63 - 1)
    sample: DatasetSampleRequest | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_dataset_ref(self) -> TemplateInstantiateRequest:
        if (self.dataset_id is None) != (self.dataset_version is None):
            raise ValueError("dataset_id and dataset_version must both be set or both omitted")
        if len(self.overrides) > 64:
            raise ValueError("Overrides exceed maximum of 64 keys")
        return self


def compute_split_counts(items: list[DatasetItem] | list[dict[str, Any]]) -> dict[str, int]:
    """Count items per split in canonical order."""
    counts = {"train": 0, "validation": 0, "test": 0, "calibration": 0}
    for item in items:
        split = item.split if isinstance(item, DatasetItem) else str(item.get("split", "test"))
        counts[split] = counts.get(split, 0) + 1
    return counts


def compute_dataset_digest(
    dataset_id: str,
    version: int,
    items: list[DatasetItem] | list[dict[str, Any]],
) -> str:
    """Compute a deterministic SHA-256 digest over dataset identity and items."""
    serialized = [
        item.model_dump(mode="json") if isinstance(item, DatasetItem) else item
        for item in items
    ]
    return _canonical_digest({"dataset_id": dataset_id, "version": version, "items": serialized})


def compute_template_digest(spec: ForensicTemplateSpec | dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest over a template specification."""
    payload = spec.model_dump(mode="json") if isinstance(spec, ForensicTemplateSpec) else dict(spec)
    payload.pop("content_digest", None)
    return _canonical_digest(payload)


def sample_dataset(dataset: dict[str, Any], request: DatasetSampleRequest) -> dict[str, Any]:
    """Deterministically sample items from a stored dataset using an isolated RNG."""
    items = list(dataset.get("items", []))
    if request.split is not None:
        items = [item for item in items if item.get("split") == request.split]
    if request.tag is not None:
        items = [item for item in items if request.tag in (item.get("tags") or [])]

    total_matching = len(items)
    rng = random.Random(request.seed)

    if request.stratify_by_split and request.split is None and items:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            buckets.setdefault(str(item.get("split", "test")), []).append(item)
        for bucket in buckets.values():
            rng.shuffle(bucket)

        sampled: list[dict[str, Any]] = []
        split_names = sorted(buckets.keys())
        # Round-robin pick across splits after shuffling so every non-empty split is represented.
        idx = 0
        while len(sampled) < min(request.limit, total_matching):
            progressed = False
            for name in split_names:
                bucket = buckets[name]
                if idx < len(bucket):
                    sampled.append(bucket[idx])
                    progressed = True
                    if len(sampled) >= request.limit:
                        break
            if not progressed:
                break
            idx += 1
    else:
        shuffled = list(items)
        rng.shuffle(shuffled)
        sampled = shuffled[: request.limit]

    return {
        "dataset_id": dataset["dataset_id"],
        "version": dataset["version"],
        "content_digest": dataset["content_digest"],
        "seed": request.seed,
        "total_matching": total_matching,
        "items": sampled,
    }


def instantiate_template(
    template: dict[str, Any],
    *,
    overrides: dict[str, Any] | None = None,
    sampled_items: list[dict[str, Any]] | None = None,
    dataset_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Materialize a reusable forensic template with parameter overrides and sampled items."""
    merged_params = dict(template.get("parameters") or {})
    if overrides:
        merged_params.update(overrides)

    result: dict[str, Any] = {
        "template_id": template["template_id"],
        "template_version": template["version"],
        "template_digest": template["content_digest"],
        "kind": template["kind"],
        "mode": template["mode"],
        "parameters": merged_params,
        "items": list(sampled_items or []),
    }
    if dataset_meta is not None:
        result["dataset"] = dataset_meta
    return result

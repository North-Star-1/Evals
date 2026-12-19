"""Retained measurements for one paired verification execution."""

from typing import Literal
from uuid import UUID

from pydantic import FiniteFloat

from backend.schemas.entities import Sha256Digest, StrictModel


class PairedInferenceError(ValueError):
    """An execution failure with a public reason and no scientific verdict."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class CapitalArmScores(StrictModel):
    clean: FiniteFloat
    changed: FiniteFloat
    patched: FiniteFloat
    clean_sham: FiniteFloat
    changed_sham: FiniteFloat
    matched_control: FiniteFloat
    reverse: FiniteFloat
    half_strength: FiniteFloat


class PairedCell(StrictModel):
    cell_id: Sha256Digest
    group_id: str
    input_id: str
    repetition: int
    seed: int
    scores: CapitalArmScores


class PairedBranch(StrictModel):
    role: Literal["reference", "reference_repeat", "candidate"]
    worker_receipt_id: UUID
    target_id: str
    revision: str
    artifact_digest: Sha256Digest
    runtime_fingerprint: Sha256Digest
    measurement_cache_hits: Literal[0] = 0
    forward_hooks_restored: Literal[True] = True
    cells: list[PairedCell]


class PairedGroupEffect(StrictModel):
    group_id: str
    reference: FiniteFloat
    reference_repeat: FiniteFloat
    candidate: FiniteFloat
    loss: FiniteFloat


class PairedInferenceResult(StrictModel):
    execution_id: UUID
    source_manifest_digest: Sha256Digest
    dataset_digest: str
    metric: str
    units: str
    purpose: Literal["fixture_surveillance"] = "fixture_surveillance"
    device: Literal["cpu"] = "cpu"
    dtype: Literal["float32"] = "float32"
    branches: tuple[PairedBranch, PairedBranch, PairedBranch]
    groups: list[PairedGroupEffect]
    reference_repeat_within_tolerance: bool
    shams_within_tolerance: bool

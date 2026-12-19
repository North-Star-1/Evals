"""Holdout identities derived from the signed source of a verification run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from backend.core.idempotency import compute_request_hash

if TYPE_CHECKING:
    from backend.core.mechanistic_contracts import MechanisticDraft
    from backend.core.source_eligibility import VerifiedCapitalSource


class VerificationHoldoutError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class HoldoutGroup:
    id: str
    identity_keys: tuple[str, ...]


def resolve_holdout_groups(draft: MechanisticDraft, source: VerifiedCapitalSource) -> list[HoldoutGroup]:
    experiment = draft.experiment
    dataset = experiment.dataset
    inputs = source.plan.inputs
    if (
        source.plan.dataset != dataset
        or {item.id: item.group_id for item in inputs} != experiment.group_by_input
        or len(set(experiment.group_by_input.values())) != experiment.hypothesis.planned_groups
    ):
        raise VerificationHoldoutError("holdout_plan_mismatch", "The signed holdout differs from the frozen contract")

    groups: dict[str, set[str]] = {}
    owners: dict[str, str] = {}
    for item in inputs:
        keys = (
            compute_request_hash({"group": item.group_id}),
            compute_request_hash({"dataset": dataset.dataset_id, "item": item.id}),
            compute_request_hash({"recipient_prompt": item.prompt}),
        )
        for key in keys:
            if owners.setdefault(key, item.group_id) != item.group_id:
                raise VerificationHoldoutError(
                    "holdout_group_identity_ambiguous", "One holdout identity refers to multiple frozen groups",
                )
        groups.setdefault(item.group_id, set()).update(keys)
    return [HoldoutGroup(group_id, tuple(sorted(keys))) for group_id, keys in sorted(groups.items())]

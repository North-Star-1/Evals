"""Offline tool replay and controlled comparisons for D11."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from itertools import zip_longest
import json
from typing import Any, TypeVar

from backend.core.simulator import RefundCrmSimulator
from backend.schemas.entities import StrictModel


class ReplayMiss(ValueError):
    """The next request cannot be satisfied by the recording."""


class RecordedToolExchange(StrictModel):
    request: dict[str, Any]
    response: dict[str, Any]


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class RecordedToolReplay:
    """Replay a single ordered recording without an upstream handler."""

    def __init__(self, recordings: Sequence[RecordedToolExchange | dict[str, Any]]) -> None:
        self._recordings = tuple(
            RecordedToolExchange.model_validate(record).model_copy(deep=True)
            for record in recordings
        )
        self._position = 0

    def respond(self, request: dict[str, Any]) -> dict[str, Any]:
        if self._position >= len(self._recordings):
            raise ReplayMiss(f"Missing recorded response at index {self._position}")
        recording = self._recordings[self._position]
        recorded_request = _canonical(recording.request)
        if '"[REDACTED]"' in recorded_request or '"[REDACTED]"' in _canonical(recording.response):
            raise ReplayMiss(f"Recording is redacted at index {self._position}")
        if recorded_request != _canonical(request):
            raise ReplayMiss(f"Request diverged at index {self._position}")
        self._position += 1
        return deepcopy(recording.response)


_Result = TypeVar("_Result")


def stateful_rerun(
    *,
    simulator: RefundCrmSimulator,
    reset_faults: Callable[[], None],
    run_candidate: Callable[[], _Result],
) -> _Result:
    """Reset a dedicated simulator and fault schedule before trusted execution."""
    simulator.reset()
    reset_faults()
    return run_candidate()


@dataclass(frozen=True)
class InterventionComparison:
    first_divergence_index: int | None


def compare_intervention(
    *,
    control_inputs: dict[str, Any],
    intervention_inputs: dict[str, Any],
    factor: str,
    control_trajectory: Sequence[dict[str, Any]],
    intervention_trajectory: Sequence[dict[str, Any]],
) -> InterventionComparison:
    """Validate matched inputs and identify the first changed or missing step."""
    if (
        factor not in {"model", "prompt", "tool", "config"}
        or factor not in control_inputs
        or factor not in intervention_inputs
        or _canonical(control_inputs[factor]) == _canonical(intervention_inputs[factor])
        or _canonical({k: v for k, v in control_inputs.items() if k != factor})
        != _canonical({k: v for k, v in intervention_inputs.items() if k != factor})
    ):
        raise ValueError("Intervention must change exactly the declared factor")

    for index, (control, intervention) in enumerate(
        zip_longest(control_trajectory, intervention_trajectory)
    ):
        if _canonical(control) != _canonical(intervention):
            return InterventionComparison(first_divergence_index=index)
    return InterventionComparison(first_divergence_index=None)

"""Per-pair decision rules. These do not establish statistical significance."""
from math import isfinite


def classify_effect(effect, direction, tolerance, *, valid):
    if direction not in {"increase", "decrease", "no_change"} or not isfinite(tolerance) or tolerance < 0:
        raise ValueError("Invalid direction or absolute tolerance")
    if valid is not True or effect is None or not isfinite(effect):
        return "invalid"
    inside = abs(effect) <= tolerance
    if direction == "no_change":
        return "supported" if inside else "contradicted"
    if inside:
        return "inconclusive"
    return "supported" if (effect > 0) == (direction == "increase") else "contradicted"

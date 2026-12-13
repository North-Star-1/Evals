"""Score local reference observations without promoting a method or publishing data."""

import argparse
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

import yaml

from backend.core.benchmarks import PROTOCOLS
from backend.core.reference_metrics import SCORERS, require


BUILTIN = Path(__file__).with_name("reference-v1.yaml")


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return "sha256:" + sha256(raw).hexdigest()


def read_metric(result, path):
    for key in path.split("."):
        result = result[int(key)] if isinstance(result, list) else result[key]
    return result


def score(spec, observations):
    method = spec["id"]
    require(method in SCORERS and spec["version"] == 1, "Unknown offline protocol")
    require(spec["access"] in {"white_box", "gray_box", "black_box"}, "Unknown access mode")
    require(spec["control"] and spec["limitation"] and spec["model"], "Missing reference context")
    require(spec["tolerance"] >= 0, "Invalid tolerance")
    result = {
        "id": method, "name": PROTOCOLS[method][0], "version": spec["version"],
        "spec_digest": digest(spec), "fixture_digest": digest(observations),
        "model": spec["model"], "access": spec["access"], "metric": spec["metric"],
        "control": spec["control"], "limitation": spec["limitation"],
        "acceptance": spec["acceptance"], "tolerance": spec["tolerance"],
        "scorer": "offline-reference-v1", "model_outcome": "unavailable", "reference_check": "unavailable",
    }
    if observations.get("unavailable"):
        return {**result, "exclusion": observations["unavailable"]}
    measured = SCORERS[method](observations)
    result["measurements"] = measured
    value = read_metric(measured, spec["metric"])
    if value is None:
        return {**result, "exclusion": "Undefined metric or missing denominator"}
    rule = spec["acceptance"]
    if "minimum" in rule:
        passed = value >= rule["minimum"]
    elif "maximum" in rule:
        passed = value <= rule["maximum"]
    else:
        passed = value == rule["equals"]
    result["model_outcome"] = "pass" if passed else "fail"
    if "reference" in spec:
        expected = spec["reference"]
        matches = isclose(value, expected, rel_tol=0, abs_tol=spec["tolerance"]) if (
            isinstance(expected, (float, int)) and isinstance(value, (float, int))
        ) else value == expected
        result["reference_check"] = "pass" if matches else "fail"
    return result


def run_suite(path=BUILTIN):
    cases = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    results = []
    for case in cases:
        spec = {k: v for k, v in case.items() if k != "observations"}
        try:
            results.append(score(spec, case["observations"]))
        except (KeyError, TypeError, ValueError, ArithmeticError, IndexError) as exc:
            results.append({"id": case.get("id"), "model_outcome": "unavailable",
                            "reference_check": "evaluator_failure", "error": str(exc)})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path, nargs="?", default=BUILTIN)
    args = parser.parse_args()
    results = run_suite(args.fixture)
    print(json.dumps(results, indent=2, allow_nan=False))
    return int(not results or any(r["reference_check"] != "pass" for r in results))


if __name__ == "__main__":
    raise SystemExit(main())

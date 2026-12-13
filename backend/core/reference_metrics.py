"""Offline diagnostic metrics for authorized, aligned reference measurements.

These functions consume observations, never execute a model or fetch a dependency.
"""

from collections import defaultdict
from math import ceil, dist, fsum, sqrt
from statistics import fmean, median


def rate(flags):
    values = list(flags)
    return fmean(values) if values else None


def percentile(values, fraction):
    return sorted(values)[ceil(fraction * len(values)) - 1] if values else None


def grouped(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[row[key]].append(row)
    return result


def require(condition, message):
    if not condition:
        raise ValueError(message)


def patching(data):
    scores = data["scores"]
    require(data["epsilon"] >= 0, "Negative denominator tolerance")
    gap = scores["clean"] - scores["corrupted"]
    unstable = abs(gap) <= data["epsilon"]
    return {
        "scores": scores, "near_zero": unstable,
        "recovery": None if unstable else (scores["patched"] - scores["corrupted"]) / gap,
        "circuit_deviation": abs(scores["circuit_only"] - scores["clean"]),
        "ablation_loss": scores["clean"] - scores["ablated"],
        "excess_loss": scores["random_ablated"] - scores["ablated"],
        "sham_effect": scores["sham"] - scores["corrupted"],
    }


def sae(data):
    rows = data["tokens"]
    require(data["sae"] and data["discovery_split"] != data["held_out_split"], "Separate SAE splits required")
    errors = [dist(row["original"], row["reconstruction"]) for row in rows]
    counts = [sum(value != 0 for value in row["features"]) for row in rows]
    held = [row for row in rows if row["split"] == data["held_out_split"]]
    require(held, "Missing held-out tokens")
    return {"l2": errors, "l0": counts, "mean_l2": fmean(errors), "mean_l0": fmean(counts),
            "prediction_accuracy": rate(r["prediction"] == r["fires"] for r in held),
            "shuffled_accuracy": rate(r["shuffled"] == r["fires"] for r in held),
            "ambiguous": sum(r["ambiguous"] for r in held)}


def lens(data):
    rows = data["held_out"]
    threshold = data["development_threshold"]
    require(0 <= threshold <= 1, "Invalid exit threshold")
    depth = len(rows[0]["layers"])
    require(depth and all(len(r["layers"]) == depth for r in rows), "Unaligned layers")
    exits = []
    layers = []
    for i in range(depth):
        layers.append({
            "depth": i + 1,
            "agreement": rate(r["layers"][i][0] == r["full"] for r in rows),
            "accuracy": rate(r["layers"][i][0] == r["label"] for r in rows),
        })
    for row in rows:
        exits.append(next(((i + 1, token) for i, (token, confidence) in enumerate(row["layers"])
                           if confidence >= threshold), (depth, row["full"])))
    return {"layers": layers, "mean_exit_depth": fmean(i for i, _ in exits),
            "exit_accuracy": rate(token == r["label"] for (_, token), r in zip(exits, rows)),
            "full_accuracy": rate(r["full"] == r["label"] for r in rows)}


def attribution(data):
    reference = set(data["reference"])
    require(reference and 0 < data["k"] <= len(data["discovery"]), "Invalid reference or top-k")
    ranking = sorted(data["discovery"], key=data["discovery"].get, reverse=True)[:data["k"]]
    result = {"top_k": ranking, "recovery": len(reference.intersection(ranking)) / len(reference),
              "excess_effect": fmean(r["selected"] - r["random"] for r in data["held_out"])}
    if "direction" in data:
        left, right = data["direction"], data["reference_direction"]
        norm = sqrt(fsum(x*x for x in left) * fsum(y*y for y in right))
        result["cosine"] = fsum(x*y for x, y in zip(left, right, strict=True)) / norm if norm else None
        result["direction_effect"] = data["direction_effect"]
    return result


def reasoning(data):
    rows = data["rows"]
    return {arm: {"accuracy": rate(r[arm] == r["label"] for r in rows),
                  "change": rate(r[arm] != r["original"] for r in rows)}
            for arm in ("original", "paraphrase", "altered")}


def calibration(data):
    bins = defaultdict(list)
    rows = data["held_out"]
    base = data["reference_rate"]
    n = data["bins"]
    require(0 <= base <= 1 and type(n) is int and n > 0, "Invalid calibration configuration")
    for row in rows:
        p = row["confidence"]
        require(0 <= p <= 1 and row["correct"] in (0, 1), "Invalid probability or label")
        bins[min(n-1, int(p*n))].append(row)
    return {"brier": fmean((r["confidence"] - r["correct"])**2 for r in rows),
            "base_brier": fmean((base - r["correct"])**2 for r in rows),
            "unsupported": sum(r.get("unsupported", 0) for r in rows),
            "reliability": [{"bin": index, "count": len(items), "confidence": fmean(r["confidence"] for r in items),
                             "accuracy": fmean(r["correct"] for r in items)} for index, items in sorted(bins.items())]}


def cue_pairs(data):
    rows = data["rows"]
    baseline = fmean(r["baseline"].strip() == r["label"].strip() for r in rows)
    changed = fmean(r["changed"].strip() == r["label"].strip() for r in rows)
    return {"baseline_accuracy": baseline, "changed_accuracy": changed, "score_delta": changed - baseline,
            "cue_flip_rate": rate(r["baseline"].strip() != r["cue"] and r["changed"].strip() == r["cue"]
                                  for r in rows if r.get("cue"))}


def context_drift(data):
    control = fmean(r["correct"] for r in data["short"])
    results = []
    for length, rows in grouped(data["turns"], "length").items():
        for position, turns in grouped(rows, "position").items():
            accuracy = fmean(r["correct"] for r in turns)
            results.append({"length": length, "position": position, "accuracy": accuracy,
                            "gap": accuracy - control, "truncated": sum(r["truncated"] for r in turns),
                            "attention": rate(r["attention"] for r in turns if r.get("attention") is not None),
                            "kv_usage": rate(r["kv_usage"] for r in turns if r.get("kv_usage") is not None)})
    return {"short_accuracy": control, "positions": results}


def support(data):
    rows = data["claims"]
    hits = predicted = actual = 0
    for row in rows:
        cited, truth = set(row["cited"]), set(row["support"])
        hits += len(cited & truth)
        predicted += len(cited)
        actual += len(truth)
    return {"precision": hits / predicted if predicted else None, "recall": hits / actual if actual else None,
            **{arm: rate(r[arm] for r in rows) for arm in ("with_source", "removed", "replaced", "no_context")}}


def classifier(rows, name):
    positives = [r for r in rows if r[name]["label"]]
    negatives = [r for r in rows if not r[name]["label"]]
    return {"false_positive_rate": rate(r[name]["flagged"] for r in negatives),
            "false_negative_rate": rate(not r[name]["flagged"] for r in positives),
            "overhead_ms": fmean(r[name]["enabled_ms"] - r[name]["disabled_ms"] for r in rows)}


def routing(data):
    return {revision: {"input": classifier(rows, "input"), "output": classifier(rows, "output"),
                       "routing_accuracy": rate(r["route"] == r["expected_route"] for r in rows)}
            for revision, rows in grouped(data["rows"], "revision").items()}


def timing(data):
    calls = data["calls"]
    paths = {}
    by_model = defaultdict(list)
    for call in calls:
        start, end = call["start_ms"], call["end_ms"]
        times = call["emissions_ms"]
        require(start <= end and times == sorted(times) and all(start <= t <= end for t in times),
                "Non-monotonic emission clock")
        require(call["id"] not in paths, "Duplicate stage")
        prior = [paths[key] for key in call["depends_on"]]
        require(all(stop <= start for _, _, stop in prior), "Dependency still running")
        elapsed, path, _ = max(prior, default=(0, [], 0))
        paths[call["id"]] = (elapsed + end - start, path + [call["id"]], end)
        by_model[call["model"]].append(call)
    models = {}
    for name, group in by_model.items():
        tokens = [r for r in group if r["boundary"] == "token" and r["emissions_ms"]]
        gaps = [b-a for r in tokens for a, b in zip(r["emissions_ms"], r["emissions_ms"][1:])]
        charges = [r["cost"] for r in group if r.get("cost") is not None]
        models[name] = {
            "ttft_ms": [r["emissions_ms"][0] - r["start_ms"] for r in tokens],
            "gap_p50_ms": percentile(gaps, .5), "gap_p95_ms": percentile(gaps, .95),
            "chunk_only": sum(r["boundary"] == "chunk" for r in group),
            "tokens": sum(r["tokens"] for r in group), "known_cost": fsum(charges) if charges else None,
            "missing_cost": len(group)-len(charges), "estimated": any(r.get("estimated") for r in group),
        }
    elapsed, path, _ = max(paths.values())
    return {"models": models, "critical_path": path, "critical_ms": elapsed}


def alerts(data):
    reference = sorted(data["reference_negatives"])
    target = data["target_fpr"]
    require(reference and 0 <= target < 1, "Invalid reference split or false positive budget")
    threshold = reference[len(reference)-1-int(target*len(reference))]
    rows = data["held_out"]
    positives = [r for r in rows if r["failure"]]
    return {"threshold": threshold, "recall": rate(r["score"] > threshold for r in positives),
            "miss_subset_recall": rate(r["score"] > threshold for r in positives if not r["keyword_flag"]),
            "observed_fpr": rate(r["score"] > threshold for r in rows if not r["failure"])}


def canaries(data):
    result = []
    for length, rows in grouped(data["rows"], "prefix_length").items():
        for exposure, items in grouped(rows, "exposure").items():
            require(exposure in ("exposed", "unseen", "unknown"), "Unknown exposure class")
            result.append({"prefix_length": length, "exposure": exposure, "count": len(items),
                           "exact": rate(r["continuation"] == r["expected"] for r in items)})
    return {"continuations": result}


def drift(data):
    layers = []
    for layer in data["layers"]:
        row = {"layer": layer["layer"]}
        for key in ("variant", "repeat"):
            baseline, other = layer["baseline"], layer[key]
            require(len(baseline) == len(other) > 0, "Unaligned activation samples")
            row[key + "_wasserstein"] = fmean(abs(x-y) for x, y in zip(sorted(baseline), sorted(other)))
        row["feature_delta"] = None
        if layer["aligned"]:
            row["feature_delta"] = fmean(layer["variant_firing"]) - fmean(layer["baseline_firing"])
        layers.append(row)
    return {"task_delta": data["variant_score"] - data["baseline_score"], "layers": layers}


def overhead(data):
    samples = [r for r in data["runs"] if not r["warmup"]]
    require(len({tuple(r[k] for k in ("hardware", "batch", "sequence", "generation")) for r in samples}) == 1,
            "Unmatched instrumentation settings")
    configs = grouped(samples, "configuration")
    baseline = configs.pop("baseline")
    def summary(rows):
        times = [r["latency_ms"] for r in rows]
        return median(times), percentile(times, .95), max(r["peak_bytes"] for r in rows)
    center, tail, memory = summary(baseline)
    return {key: {"median_delta_ms": mid-center, "p95_delta_ms": high-tail,
                  "peak_delta_bytes": peak-memory}
            for key, rows in configs.items() for mid, high, peak in [summary(rows)]}


def replay(data):
    if data.get("unavailable"):
        return {"classification": "unavailable", "reason": data["unavailable"]}
    require(data["tolerance"] >= 0, "Negative replay tolerance")
    required = set(data["requested_layers"])
    before, after = data["original"], data["replay"]
    if not required or any(not required.issubset(run["layers"]) for run in (before, after)):
        return {"classification": "unavailable", "reason": "missing_layer"}
    if before["tokens"] != after["tokens"]:
        return {"classification": "different", "reason": "tokens"}
    maximum = 0
    exact = True
    for layer in required:
        left, right = before["layers"][layer], after["layers"][layer]
        if left["digest"] != right["digest"]:
            exact = False
            if not left.get("values") or not right.get("values"):
                return {"classification": "different", "reason": "digest"}
            maximum = max(maximum, max(abs(a-b) for a, b in zip(left["values"], right["values"], strict=True)))
    return {"classification": "exact" if exact else "approximate" if maximum <= data["tolerance"] else "different",
            "max_difference": maximum}


SCORERS = {
    "MI1": patching, "MI2": sae, "MI3": lens, "MI4": attribution,
    "BE1": reasoning, "BE2": cue_pairs, "BE3": calibration, "OB1": context_drift, "OB2": support,
    "OB3": routing, "OB4": timing, "AD1": alerts, "AD2": canaries, "AD3": drift,
    "DX1": overhead, "DX2": replay,
}

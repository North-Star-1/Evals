"""Preflight estimates for approved checkpoints, without loading model weights."""

from functools import lru_cache
import json
from math import isfinite, prod
from pathlib import Path
from statistics import median

import psutil


@lru_cache(maxsize=8)
def _load_tokenizer(path: Path, digest: str):
    from tokenizers import Tokenizer

    try:
        return Tokenizer.from_file(str(path))
    except Exception as exc:
        # The native tokenizer reports malformed JSON as a built-in Exception.
        raise ValueError("The pinned tokenizer could not be loaded") from exc


def _float32_weight_bytes(path: Path) -> int:
    with path.open("rb") as handle:
        header_length = int.from_bytes(handle.read(8), byteorder="little")
        if not 0 < header_length <= 8 * 1024 * 1024:
            raise ValueError("The cached safetensors header exceeds the preflight limit")
        metadata = json.loads(handle.read(header_length))
    if not isinstance(metadata, dict):
        raise ValueError("The checkpoint weight header is invalid")
    elements = 0
    for name, tensor in metadata.items():
        if name == "__metadata__":
            continue
        shape = tensor.get("shape") if isinstance(tensor, dict) else None
        if not isinstance(shape, list) or any(type(dimension) is not int or dimension < 0 for dimension in shape):
            raise ValueError("The checkpoint weight header contains an invalid tensor shape")
        elements += prod(shape)
    if not elements:
        raise ValueError("The checkpoint weight header declares no model weights")
    return 4 * elements


def checkpoint_weight_bytes(snapshot: Path, profile: dict) -> int:
    if profile.get("checkpoint_format") == "trtc-v4":
        from backend.core.neutrino_runtime import CONTAINER

        return (snapshot / CONTAINER).stat().st_size
    return _float32_weight_bytes(snapshot / "model.safetensors")


def estimate_run_budget(plan, *, snapshot: Path, profile: dict, file_digests: dict, caps: dict) -> dict:
    """Validate context, site and limits. Memory is an estimate, RSS is measured by the worker."""
    try:
        tokenizer = _load_tokenizer(snapshot / "tokenizer.json", file_digests["tokenizer.json"])
        weight_bytes = checkpoint_weight_bytes(snapshot, profile)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        raise ValueError("The local tokenizer or weight header is unavailable for resource preflight") from exc
    architecture = profile["architecture"]
    max_context = min(architecture["context_length"], 512)
    hidden = architecture["hidden_size"]
    inputs = plan["inputs"]
    repetitions = len(inputs) * len(plan["seeds"])
    selected_elements = 0
    if plan.get("operation") == "diagnostic":
        selection = plan["selection"]
        if max(selection["layers"]) >= architecture["layers"]:
            raise ValueError("Selected layer exceeds the approved checkpoint depth")
        metric = plan["metric"]
        candidate_tokens = [tokenizer.encode(metric[key], add_special_tokens=False).ids
                            for key in ("target_token", "foil_token") if metric.get(key)]
        if any(not tokens for tokens in candidate_tokens):
            raise ValueError("The selected continuation produced no tokens")
        if (plan.get("mode") != "inspection" and metric["name"] in {"next_token_probability", "candidate_margin"}
                and any(len(tokens) != 1 for tokens in candidate_tokens)):
            raise ValueError("The selected metric requires single-token candidates")
        patch = selection["kind"] == "patch"
        lengths = []
        for row in inputs:
            length = len(tokenizer.encode(row["prompt"]).ids)
            validating = plan.get("mode") == "validation"
            recipient_positions = [row["recipient_token_index"]] if validating else selection["positions"]
            if max(recipient_positions) >= length:
                raise ValueError("Recipient token is outside the approved input")
            tokens = candidate_tokens
            if validating:
                tokens = [tokenizer.encode(row[key], add_special_tokens=False).ids for key in ("target_token", "foil_token")
                          if row.get(key)]
                if not tokens or any(not value or (metric["name"] in {"next_token_probability", "candidate_margin"}
                                                   and len(value) != 1) for value in tokens):
                    raise ValueError("A validation example has incompatible candidate tokenization")
            tail = max(map(len, tokens)) - 1 if plan.get("mode") != "inspection" else 0
            lengths.append(length + tail)
            if patch or row.get("donor_prompt"):
                length = len(tokenizer.encode(row["donor_prompt"]).ids)
                mapping = ({row["recipient_token_index"]: row["donor_token_index"]} if validating else
                           row.get("token_mapping") or selection["donor_positions"])
                if mapping and max(mapping.values()) >= length:
                    raise ValueError("Donor token is outside the approved input")
                lengths.append(length + (tail if validating else 0))
        max_tokens = max(lengths)
        cells = repetitions * len(selection["layers"]) * len(selection["positions"]) * len(selection["components"])
        score_passes = 2 if metric["name"] == "sequence_contrast" else 1
        inspection_passes = len(selection["layers"]) * len(selection["positions"]) * repetitions * (
            len(selection["components"]) + len({"attn", "residual"}.intersection(selection["components"]))
        )
        if plan.get("mode") == "inspection":
            inspection_passes += sum(len(item.get("token_mapping") or selection["donor_positions"]) for item in inputs) * (
                len(selection["layers"]) * len(selection["components"]) * len(plan["seeds"])
            )
        forward_passes = (inspection_passes if plan.get("mode") == "inspection" else
                          repetitions * score_passes + cells * (2 * score_passes + int(patch)))
        if plan.get("mode") == "validation":
            forward_passes = cells * (5 * score_passes + 2)
        elif plan.get("mode") == "overhead":
            forward_passes = 70
        selected_elements = cells * hidden
    elif plan.get("operation") == "intervention":
        layer = plan["intervention"]["layer"]
        if layer >= architecture["layers"]:
            raise ValueError("Selected layer exceeds the approved checkpoint depth")
        continuation = len(tokenizer.encode(plan["metric"]["target_token"], add_special_tokens=False).ids)
        if continuation != 1:
            raise ValueError("Next-token probability requires a single continuation token")
        patch = plan["intervention"]["kind"] == "patch"
        lengths = []
        for row in inputs:
            alignment = row["token_alignment"]
            count = len(tokenizer.encode(row["prompt"]).ids)
            if alignment["recipient_token_index"] >= count:
                raise ValueError("Recipient token is outside the approved input")
            lengths.append(count)
            if patch:
                count = len(tokenizer.encode(row["donor_prompt"]).ids)
                if alignment["donor_token_index"] >= count:
                    raise ValueError("Donor token is outside the approved input")
                lengths.append(count)
        max_tokens = max(lengths)
        selected_elements = len(inputs) * hidden
        forward_passes = len(inputs) + repetitions * (4 if patch else 3)
    else:
        generated = plan["generation_settings"]["max_new_tokens"]
        max_tokens = max(len(tokenizer.encode(row[key]).ids) for row in inputs
                         for key in ("baseline_prompt", "changed_prompt")) + generated
        forward_passes = 2 * repetitions * generated
    if max_tokens > max_context:
        raise ValueError(f"Token count {max_tokens} exceeds the approved context limit {max_context}")
    if forward_passes > caps["max_forward_passes"]:
        raise ValueError(f"Estimated forward passes {forward_passes} exceed the approved limit {caps['max_forward_passes']}")
    activation_cap = min(plan["resource_limit"].get("max_activation_elements", caps["max_activation_elements"]),
                         caps["max_activation_elements"])
    if selected_elements > activation_cap:
        raise ValueError(f"Selected activation elements {selected_elements} exceed the approved limit {activation_cap}")
    attention_layers = architecture["layers"] if (
        plan.get("mode") == "inspection" and "attn" in plan["selection"]["components"] and max_tokens <= 128
    ) else 1
    memory_bytes = weight_bytes + 4 * (
        max_tokens * (architecture["vocab_size"] + architecture["layers"] * hidden)
        + attention_layers * architecture["attention_heads"] * max_tokens ** 2 + selected_elements
    )
    memory_limit = min(plan["resource_limit"].get("max_memory_mb", caps["max_memory_mb"]), caps["max_memory_mb"])
    if memory_bytes > memory_limit * 1024 * 1024:
        raise ValueError(f"Estimated model and activation memory exceeds the {memory_limit} MiB limit")
    return {"device": profile["device"], "dtype": profile["dtype"], "forward_passes": forward_passes,
            "selected_activation_elements": selected_elements, "peak_context_tokens": max_tokens,
            "estimated_memory_bytes": memory_bytes, "measurement": "preflight_estimate"}


def measure_process_rss_bytes() -> int:
    """Return current process resident set size in bytes."""
    return int(psutil.Process().memory_info().rss)


def calibrate_empirical_budget(preflight: dict, *, observed_samples: list[dict] | None = None) -> dict:
    """Calibrate preflight compute and memory estimates using empirical worker observations."""
    valid = []
    for sample in observed_samples or []:
        passes = sample.get("forward_passes")
        duration_ms = sample.get("duration_ms")
        rss = sample.get("peak_rss_bytes")
        if (isinstance(passes, (int, float)) and passes > 0
                and isinstance(duration_ms, (int, float)) and isfinite(duration_ms) and duration_ms >= 0
                and isinstance(rss, (int, float)) and isfinite(rss) and rss > 0):
            valid.append((float(duration_ms) / float(passes), int(rss)))
    if not valid:
        return {
            **preflight,
            "empirical_samples": 0,
            "ms_per_forward_pass": None,
            "estimated_runtime_seconds": None,
            "calibrated_memory_bytes": preflight["estimated_memory_bytes"],
        }
    ms_per_pass = median(item[0] for item in valid)
    peak_rss = max(item[1] for item in valid)
    est_runtime_s = (ms_per_pass * preflight["forward_passes"]) / 1000.0
    calibrated_mem = max(int(preflight["estimated_memory_bytes"]), peak_rss)
    return {
        **preflight,
        "measurement": "empirical_calibrated",
        "empirical_samples": len(valid),
        "ms_per_forward_pass": ms_per_pass,
        "estimated_runtime_seconds": est_runtime_s,
        "calibrated_memory_bytes": calibrated_mem,
    }

"""Numerical checks and reductions for aligned checkpoint representations."""

from dataclasses import dataclass
from math import fsum, isfinite, log
from random import Random
from typing import Any

from backend.core.behavioral_comparison_models import CKAPoint, CKASiteReport
from backend.core.idempotency import compute_request_hash


class RepresentationUnavailable(ValueError):
    """An expected representation operand or measurement is unavailable."""


@dataclass(frozen=True)
class ActivationSample:
    key: tuple[str, str, int, int]
    vector: Any


def vector_norm(vector) -> float:
    if vector.ndim != 1 or not vector.numel() or not vector.isfinite().all().item():
        raise RepresentationUnavailable("invalid_activation_vector")
    return float(vector.double().norm())


def aligned_cosine(left, right) -> float:
    if left.shape != right.shape:
        raise RepresentationUnavailable("activation_width_mismatch")
    left_norm, right_norm = vector_norm(left), vector_norm(right)
    if not left_norm or not right_norm:
        raise RepresentationUnavailable("zero_activation_norm")
    return max(-1.0, min(1.0, float((left.double() / left_norm).dot(right.double() / right_norm))))


def _normalized_gram(matrix):
    import torch

    if matrix.ndim != 2 or matrix.shape[0] < 2 or not matrix.shape[1] or not matrix.isfinite().all().item():
        raise RepresentationUnavailable("invalid_cka_matrix")
    matrix = matrix.double()
    shifted = matrix - matrix[0]
    centered = shifted - shifted.mean(dim=0)
    gram = centered @ centered.T
    norm = float(torch.linalg.vector_norm(gram))
    if not norm:
        raise RepresentationUnavailable("zero_centered_gram_norm")
    if not isfinite(norm):
        raise RepresentationUnavailable("invalid_cka_matrix")
    return gram.div_(norm)


def _gram_similarity(left, right) -> float:
    return max(0.0, min(1.0, float(left.flatten().dot(right.flatten()))))


def centered_linear_cka(left, right) -> float:
    """Biased, centered linear CKA on already joined observations."""
    if left.ndim != 2 or right.ndim != 2 or left.shape[0] != right.shape[0]:
        raise RepresentationUnavailable("cka_sample_mismatch")
    return _gram_similarity(_normalized_gram(left), _normalized_gram(right))


def matched_activations(expected, branches):
    import torch

    if len(expected) != len(set(expected)):
        raise RepresentationUnavailable("cka_sample_mismatch")
    for branch in branches:
        if len(branch) != len(expected) or any(item is None for item in branch):
            raise RepresentationUnavailable("cka_incomplete_samples")
        if tuple(item.key for item in branch) != expected:
            raise RepresentationUnavailable("cka_sample_mismatch")
        if len({item.vector.shape for item in branch}) != 1:
            raise RepresentationUnavailable("activation_width_mismatch")
    return tuple(torch.stack([item.vector for item in branch]) for branch in branches)


def cka_subsets(sample_keys):
    groups = tuple(dict.fromkeys(key[0] for key in sample_keys))
    count = 2
    while count < len(groups):
        prefix = set(groups[:count])
        yield count, [index for index, key in enumerate(sample_keys) if key[0] in prefix]
        count *= 2
    yield len(groups), list(range(len(sample_keys)))


def shuffled_indices(size):
    indices = list(range(size))
    Random(7).shuffle(indices)
    if indices == list(range(size)):
        indices = indices[1:] + indices[:1]
    return indices


def _cka_point(groups, indices, matrices, widths):
    import torch

    warnings = []
    if groups < 4:
        warnings.append("few_independent_groups")
    if len(indices) == 2:
        warnings.append("two_sample_cka_degenerate")
    if max(widths) >= groups:
        warnings.append("high_dimensional_cka_bias")
    grams, failures = [], []
    for matrix in matrices:
        try:
            grams.append(_normalized_gram(matrix[indices]))
        except RepresentationUnavailable as exc:
            grams.append(None)
            failures.append(str(exc))
    reference, repeat, candidate = grams
    permutation = shuffled_indices(len(indices))
    candidate_score = _gram_similarity(reference, candidate) if reference is not None and candidate is not None else None
    shuffled = None
    if candidate_score is not None:
        order = torch.tensor(permutation, dtype=torch.long, device=candidate.device)
        shuffled = _gram_similarity(reference, candidate[order[:, None], order[None, :]])
    return CKAPoint(
        independent_groups=groups, samples=len(indices), candidate_cka=candidate_score,
        reference_repeat_cka=_gram_similarity(reference, repeat) if reference is not None and repeat is not None else None,
        shuffled_candidate_cka=shuffled,
        shuffle_indices=permutation, warnings=warnings, unavailable_reason=failures[0] if failures else None,
    )


def cka_site_report(site_index, site, alignment_digest, expected, branches) -> CKASiteReport:
    result = CKASiteReport(
        site_index=site_index, alignment_digest=alignment_digest, reference_layer=site["reference_layer"],
        candidate_layer=site["candidate_layer"], component=site["component"], token_role=site["token_role"],
        sample_order_digest=compute_request_hash(expected),
    )
    try:
        matrices = matched_activations(expected, branches)
    except RepresentationUnavailable as exc:
        result.unavailable_reason = str(exc)
        return result
    widths = tuple(matrix.shape[1] for matrix in matrices)
    result.feature_widths = widths
    result.points = [_cka_point(groups, indices, matrices, widths) for groups, indices in cka_subsets(expected)]
    usable = [point.independent_groups for point in result.points if point.independent_groups >= 3 and not point.unavailable_reason]
    result.usable_group_range = (min(usable), max(usable)) if usable else None
    result.unavailable_reason = result.points[-1].unavailable_reason
    return result


def normalized_attention(weights, *, query_index, padding_positions):
    values = [float(value) for value in weights]
    pads = set(padding_positions)
    if (not 0 <= query_index < len(values) or query_index in pads or any(not 0 <= key < len(values) for key in pads)
            or any(not isfinite(value) or value < 0 for value in values)):
        raise RepresentationUnavailable("invalid_attention_row")
    indices = [index for index in range(query_index + 1) if index not in pads]
    excluded = pads | set(range(query_index + 1, len(values)))
    if fsum(values[index] for index in excluded) > 1e-7:
        raise RepresentationUnavailable("masked_attention_mass")
    mass = fsum(values[index] for index in indices)
    if abs(mass - 1) > 1e-5 or not indices:
        raise RepresentationUnavailable("attention_row_not_normalized")
    return indices, [values[index] / mass for index in indices]


def attention_js(left, right) -> float:
    if left["keys"] != right["keys"] or not left["keys"]:
        raise RepresentationUnavailable("attention_key_alignment_mismatch")
    for row in (left, right):
        weights = row["weights"]
        if (len(weights) != len(row["keys"]) or any(not isfinite(value) or value < 0 for value in weights)
                or abs(fsum(weights) - 1) > 1e-5):
            raise RepresentationUnavailable("invalid_attention_row")
    return max(0.0, 0.5 * fsum(
        value * log(2 * value / (p + q))
        for p, q in zip(left["weights"], right["weights"], strict=True) for value in (p, q) if value
    ))


def collect_attention(adapter, *, layer, site, heads, side):
    recipient = site["recipient"]
    query = recipient["index"]
    alignment = site["attention"]
    pads = alignment["padding_positions"]
    tokens = adapter.tokens[0].tolist()
    if pads and any(tokens[index] != adapter.tokenizer.pad_token_id for index in pads):
        raise RepresentationUnavailable("runtime_attention_padding_mismatch")
    matrix = adapter.attention_rows(layer=layer, position=query, padding_positions=pads)
    matrix_available = matrix is not None and matrix.ndim == 2 and matrix.shape[1] == len(tokens)
    output = []
    for mapping in heads:
        head = mapping[side]
        evidence = {"head": head}
        try:
            if not matrix_available or head >= matrix.shape[0]:
                raise RepresentationUnavailable("attention_head_unavailable")
            indices, values = normalized_attention(matrix[head].tolist(), query_index=query, padding_positions=pads)
            keys = [{"index": index, "token_id": tokens[index]} for index in indices]
            if keys != alignment["keys"]:
                raise RepresentationUnavailable("attention_key_alignment_mismatch")
        except RepresentationUnavailable as exc:
            evidence["unavailable_reason"] = str(exc)
        else:
            evidence.update(keys=keys, weights=values)
        output.append(evidence)
    return {"layer": layer, "position": recipient, "padding_positions": pads, "heads": output}


def compare_attention_heads(reference, other):
    heads = []
    for source, target in zip(reference, other, strict=True):
        item = dict(target)
        reason = source.get("unavailable_reason") or target.get("unavailable_reason")
        if not reason:
            try:
                item["js_to_reference_nats"] = attention_js(source, target)
            except RepresentationUnavailable as exc:
                reason = str(exc)
        if reason:
            item["unavailable_reason"] = reason
        heads.append(item)
    return heads

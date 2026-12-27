"""Independent residual-stream oracle for sequential Qwen decoder blocks.

No EVALS imports. Measure the INPUT of the following block (or final norm).
The production adapter edits the preceding block's OUTPUT.
"""
from contextlib import contextmanager

import torch


@contextmanager
def before(module, callback):
    def wrapper(_module, args, kwargs):
        hidden = args[0] if args else kwargs["hidden_states"]
        replacement = callback(hidden)
        if replacement is None:
            return None
        if args:
            return (replacement, *args[1:]), kwargs
        return args, {**kwargs, "hidden_states": replacement}

    handle = module.register_forward_pre_hook(wrapper, with_kwargs=True)
    try:
        yield
    finally:
        handle.remove()


@torch.inference_mode()
def forward(model, tokenizer, prompt, *, layer, position, kind, donor=None, donor_position=None):
    decoder = model.model
    site = decoder.layers[layer + 1] if layer + 1 < len(decoder.layers) else decoder.norm

    def infer(text):
        ids = tokenizer.encode(text, add_special_tokens=False, return_tensors="pt")
        return model(input_ids=ids.to(model.device), use_cache=False).logits[0, -1].detach().float().cpu()

    if kind == "baseline":
        return infer(prompt)
    if kind not in {"patch", "sham", "ablate"}:
        raise ValueError(kind)
    saved = []
    if kind == "patch":
        def read(x):
            saved.append(x[:, donor_position:donor_position+1].clone())
        with before(site, read):
            infer(donor)
        if len(saved) != 1 or saved[0].shape[1] != 1:
            raise AssertionError("Missing or ambiguous reference donor site")
    calls = []

    def edit(x):
        calls.append(1)
        if not 0 <= position < x.size(1):
            raise IndexError(position)
        if kind == "sham":
            return x
        value = saved[0] if kind == "patch" else torch.zeros_like(x[:, position:position+1])
        return torch.cat((x[:, :position], value, x[:, position+1:]), dim=1)

    with before(site, edit):
        result = infer(prompt)
    if len(calls) != 1:
        raise AssertionError("Reference intervention site did not fire exactly once")
    return result


def metrics(base, changed, token, foil):
    # Independent torch reductions in float64. Match the published 1e-12 log floor
    # for distribution ratios. Target log probabilities are never clipped.
    a, b = base.double(), changed.double()
    la, lb = a.log_softmax(0), b.log_softmax(0)
    p, q = la.exp(), lb.exp()
    mid = (p + q) / 2

    def divergence(x, y):
        return float(x @ (x.clamp_min(1e-12).log() - y.clamp_min(1e-12).log()))

    def rank(x):
        return int((x > x[token]).sum()) + 1

    return {
        "baseline_prob": float(p[token]), "intervened_prob": float(q[token]),
        "prob_diff": float(q[token] - p[token]),
        "log_prob_diff": float(lb[token] - la[token]),
        "logit_diff": float((b[token] - b[foil]) - (a[token] - a[foil])),
        "kl_divergence": max(0.0, divergence(p, q)),
        "js_divergence": max(0.0, (divergence(p, mid) + divergence(q, mid)) / 2),
        "baseline_rank": rank(a), "intervened_rank": rank(b),
        "rank_change": rank(a) - rank(b),
        "baseline_entropy": float(-p @ la), "intervened_entropy": float(-q @ lb),
        "entropy_change": float(p @ la - q @ lb),
    }

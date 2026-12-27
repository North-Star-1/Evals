"""Fixed, single-template lexical contrast study, version 1. No model imports."""
from random import Random
from statistics import fmean
from math import isfinite

# Each ordered pair is (donor concept, recipient concept). No tuning or filtering by score.
PAIRS = (
    ("hot", "cold"), ("small", "large"), ("up", "down"), ("right", "left"),
    ("fast", "slow"), ("low", "high"), ("near", "far"), ("old", "new"),
    ("closed", "open"), ("full", "empty"), ("false", "true"), ("day", "night"),
    ("soft", "hard"), ("wet", "dry"), ("poor", "rich"), ("weak", "strong"),
    ("heavy", "light"), ("late", "early"), ("happy", "sad"), ("bad", "good"),
    ("clean", "dirty"), ("dead", "alive"), ("long", "short"), ("deep", "shallow"),
    ("outside", "inside"), ("start", "end"), ("lose", "win"), ("buy", "sell"),
    ("before", "after"), ("east", "west"),
)
LAYER = 8
SEED = 7
TOL = 0.001
ROLE = "contrast_word"


def heldout(encode):
    if len(PAIRS) != 30 or len({word for pair in PAIRS for word in pair}) != 60:
        raise ValueError("Expected 30 distinct concept pairs")
    rows = []
    for i, (donor, recipient) in enumerate(PAIRS, 1):
        key = f"opposite-{i:02d}"
        prompt = "The opposite of " + recipient + " is"
        patch = "The opposite of " + donor + " is"
        target, foil = " " + recipient, " " + donor
        if any(len(encode(x)) != 1 for x in (target,foil)) or encode(target) == encode(foil):
            raise ValueError(f"{key}: expected distinct single-token answers. No row may be discarded.")
        indices = []
        for text, word in ((prompt, target), (patch, foil)):
            prefix = encode("The opposite of")
            if encode(text) != prefix + encode(word) + encode(" is"):
                raise ValueError(f"{key}: concept did not align")
            if any(encode(text+x) != encode(text)+encode(x) for x in (target,foil)):
                raise ValueError(f"{key}: changed answer boundary")
            indices.append(len(prefix))
        rows.append(dict(item_id=key, group_id=key, split="validation", prompt=prompt, patch_prompt=patch,
                         recipient_token_index=indices[0], donor_token_index=indices[1], token_role=ROLE,
                         target_token=target, foil_token=foil, expected_output=foil))
    return rows


def summarize(rows):
    ids = {f"opposite-{i:02d}" for i in range(1,31)}
    if len(rows) != 30 or {r["group"] for r in rows} != ids:
        raise ValueError("Missing or duplicated held-out groups")
    rows = sorted(rows, key=lambda r:r["group"])
    for r in rows:
        if not all(isfinite(r[k]) for k in ("clean","changed","sham","patched","random_control")):
            raise ValueError("Invalid arm")
        if abs(r["sham"]-r["changed"]) > TOL:
            raise ValueError("Failed sham")
    effects = [r["patched"]-r["random_control"] for r in rows]
    rng = Random(SEED)
    means = sorted(fmean(rng.choices(effects,k=30)) for _ in range(10000))
    # Bonferroni adjustment for the two predeclared models, one site per model.
    lo, hi = means[124], means[9875]
    outcome = "supported" if lo > TOL else "contradicted" if hi < -TOL else "inconclusive"
    return dict(groups=30, mean_matched_margin_nats=fmean(effects), adjusted_interval_97_5=[lo,hi],
                direction=outcome, threshold_nats=TOL, positive_groups=sum(x>TOL for x in effects),
                negative_groups=sum(x < -TOL for x in effects), near_zero_groups=sum(abs(x)<=TOL for x in effects),
                clean_and_changed_correct=sum(r["clean"]>0 and r["changed"]<0 for r in rows),
                flips_to_donor=sum(r["changed"]<0 and r["patched"]>0 for r in rows),
                eligible_to_flip=sum(r["changed"]<0 for r in rows),
                matched_control_in_prefix=sum(r["control_position"] < r["position"] for r in rows),
                mean_patch_minus_changed=fmean(r["patched"]-r["changed"] for r in rows),
                scope="Fixed English antonyms and one prompt template. Conditional on these items and this checkpoint.")

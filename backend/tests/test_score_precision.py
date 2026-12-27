"""Regression for accumulation error across a large vocabulary."""
import math
from types import SimpleNamespace

import pytest

from backend.core.forensics_adapter import TransformerForensicsAdapter


def test_teacher_forced_normalization_keeps_small_vocabulary_terms():
    torch = pytest.importorskip("torch")
    logits = torch.full((2, 151936), -18.0, dtype=torch.float32)
    logits[:, 0] = 0
    fake = SimpleNamespace(continuation_logits=lambda ids: logits[:len(ids)])
    expected = -math.log1p(151935 * math.exp(-18.0))
    for ids in ([0], [0, 1]):
        scored = TransformerForensicsAdapter._score_tokens(fake, ids)
        assert scored["log_prob"] == pytest.approx(len(ids)*expected - 18*sum(ids), abs=1e-10, rel=0)
        assert scored["score"] == pytest.approx(math.exp(len(ids)*expected - 18*sum(ids)), rel=1e-10, abs=0)

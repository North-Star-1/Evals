from backend.core.forensics import _activation_counts


def test_activation_counts_cover_both_edges_and_zero():
    counts = _activation_counts([-12, 0, 12] * 300, -12, 12)
    assert len(counts) == 24
    assert sum(counts) == 900
    assert counts[0] == counts[12] == counts[-1] == 300


def test_constant_capture_has_one_bin():
    assert _activation_counts([0.0] * 896, 0, 0) == [896]

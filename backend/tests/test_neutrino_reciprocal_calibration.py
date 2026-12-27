import json
from pathlib import Path
import socket
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts import neutrino_reciprocal_calibration as study


@pytest.fixture
def reciprocal_records():
    frozen = {"groups": [{"id": "pair"}]}
    freeze_digest = study.digest(b"freeze")
    records = {}
    for role, target in study.TARGETS.items():
        records[role] = {
            "scope": study.SCOPE, "role": role, "freeze_digest": freeze_digest,
            "execution_id": str(uuid4()), "artifact_digest": study.ARTIFACTS[target],
            "runtime_fingerprint": target, "heldout_scored": False,
            "rows": [
                {
                    "input_id": f"pair-{direction}", "fresh_forwards": 12, "hooks_restored": True,
                    "scores": {"clean": 1.0, "clean_sham": 1.0, "changed": -1.0, "changed_sham": -1.0,
                               "patched": patched, "matched_control": 0.25, "reverse": -0.5, "half_strength": 0.0},
                }
                for direction, patched in enumerate((1.25, 3.25) if role != "candidate" else (2.25, 1.25))
            ],
        }
    return frozen, freeze_digest, records


def test_reciprocal_directions_are_one_paired_group(reciprocal_records):
    groups, repeat = study.join(*reciprocal_records)
    assert groups == [{"group_id": "pair", "reference": 2.0, "reference_repeat": 2.0, "candidate": 1.5}]
    assert repeat == 0.0


@pytest.mark.parametrize(("field", "value", "message"), [
    ("fresh_forwards", 11, "forward, sham or hook"),
    ("hooks_restored", False, "forward, sham or hook"),
    ("input_id", "pair-1", "duplicate"),
])
def test_rejects_incomplete_or_invalid_reciprocal_rows(reciprocal_records, field, value, message):
    reciprocal_records[2]["candidate"]["rows"][0][field] = value
    with pytest.raises(ValueError, match=message):
        study.join(*reciprocal_records)


@pytest.mark.parametrize(("role", "arm", "message"), [
    ("candidate", "clean_sham", "forward, sham or hook"),
    ("reference_repeat", "reverse", "disagreed on an arm"),
])
def test_rejects_bad_shams_and_reference_repeat_mismatches(reciprocal_records, role, arm, message):
    reciprocal_records[2][role]["rows"][0]["scores"][arm] = 99.0
    with pytest.raises(ValueError, match=message):
        study.join(*reciprocal_records)


@pytest.mark.parametrize(("field", "value"), [
    ("heldout_scored", True),
    ("artifact_digest", "unexpected"),
    ("freeze_digest", "different"),
])
def test_rejects_unbound_or_heldout_measurements(reciprocal_records, field, value):
    reciprocal_records[2]["candidate"][field] = value
    with pytest.raises(ValueError, match="unique development execution"):
        study.join(*reciprocal_records)


def test_rejects_reused_reference_execution(reciprocal_records):
    records = reciprocal_records[2]
    records["reference_repeat"]["execution_id"] = records["reference"]["execution_id"]
    with pytest.raises(ValueError, match="unique development execution"):
        study.join(*reciprocal_records)


EVIDENCE = Path(__file__).resolve().parents[2] / "docs/v0.5/evidence/neutrino-ordinary-v2"


def test_frozen_development_scope_and_locked_policy():
    frozen, freeze_digest = study.open_freeze(EVIDENCE)
    saved = study.read(EVIDENCE / "calibration.json")
    assert saved["freeze_digest"] == freeze_digest
    assert saved["heldout_scored"] is False
    assert len({country for group in frozen["groups"] for country in group["countries"]}) == 30
    assert all(item["request"]["D"] == item["request"]["study"]["impact_limit"] == 0.25
               for item in saved["studies"])
    assert [item["request"]["study"]["planned_groups"] for item in saved["studies"]] == [20, 10, 15]


def test_archived_development_calibration_replays_offline(tmp_path, monkeypatch):
    def deny_network(*args, **kwargs):
        pytest.fail("Development calibration replay attempted network access")

    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)
    for name in ["freeze.json", *(f"{role}.json" for role in study.TARGETS)]:
        (tmp_path / name).write_bytes((EVIDENCE / name).read_bytes())
    study.score(SimpleNamespace(output=tmp_path))
    assert json.loads((tmp_path / "calibration.json").read_bytes()) == study.read(EVIDENCE / "calibration.json")

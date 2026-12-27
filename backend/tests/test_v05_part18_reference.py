"""A18 streamed timing, frozen pricing and offline checkpoint replay."""

from copy import deepcopy
from decimal import Decimal
from importlib.metadata import PackagePath, distribution
import json
import os
from pathlib import Path
from shutil import copy2, copytree
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.core import checkpoint_replay
from backend.core.checkpoint_replay import Activation, ReplayObservation, ReplayPlan, build_bundle, compare_replay
from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import file_digest
from backend.core.stream_timing import StreamCall, StreamReport, Tariff, summarize_calls


MODEL = "Qwen/Qwen3-0.6B"
REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"
WEIGHTS = "sha256:f47f71177f32bcd101b7573ec9171e6a57f4f4d31148d38e382306f42996874b"
TARGET = "a18-qwen3"
MODULE = "backend.core.local_reference"
CASES = [
    {"id": "orchard", "prompt": "In the orchard, the old apple tree was"},
    {"id": "geometry", "prompt": "A rectangle has four sides and four"},
    {"id": "river", "prompt": "From the bridge we watched the river flow"},
]


def tariff(version="2026-fixture-v1"):
    return {"id": "a18-local-validation", "version": version, "basis": "benchmark_fixture",
            "source": "EVALS local token metering validation schedule", "model_id": MODEL, "revision": REVISION,
            "currency": "USD", "uncached_input_per_million": "2.00", "cached_input_per_million": "0.50",
            "output_per_million": "8.00"}


def save(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


def invoke(command, *args, env=None, expected=0, script=False):
    proc = subprocess.run([sys.executable, "-c" if script else "-m", command, *map(str, args)],
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert proc.returncode == expected, (proc.stdout[-4000:], proc.stderr[-4000:])
    return json.loads(proc.stdout)


def test_a18_pricing_applies_cache_once_preserves_unknown_and_validates_token_clock():
    base = {"id": "call", "warmup": False, "request_ns": 1_000_000, "emissions_ns": [2_000_000, 5_000_000],
            "completion_ns": 6_000_000, "input_tokens": 10, "cached_input_tokens": 4,
            "output_tokens": 2, "output_token_ids": [3, 5]}
    call = StreamCall.model_validate(base)
    rates = Tariff.model_validate(tariff())
    result = summarize_calls([call], rates)
    assert Decimal(result["cost"]["measured_total"]) == Decimal("0.000030")
    assert result["latency_ms"] == {"time_to_first_token": {"p50": 1, "p95": 1},
                                   "inter_token_gap": {"p50": 3, "p95": 3},
                                   "request_duration": {"p50": 5, "p95": 5}}
    for missing in (None, Tariff.model_validate({**tariff(), "cached_input_per_million": None})):
        assert summarize_calls([call], missing)["cost"]["measured_total"] is None
    for bad in ({"emissions_ns": [5_000_000, 2_000_000]}, {"emissions_ns": [2_000_000]}, {"cached_input_tokens": 11}):
        with pytest.raises(ValidationError):
            StreamCall.model_validate({**base, **bad})


def test_a18_replay_separates_exact_hashes_from_numeric_tolerance_and_locates_change():
    plan = ReplayPlan.model_validate({"target_id": TARGET, "cases": [{**CASES[0], "expected_answer": " yes"}],
                                      "max_new_tokens": 2, "activation_atol": 1e-5, "minimum_correct": 1,
                                      "site": {"layer": 1}})
    digest = compute_request_hash("identity")

    def row(values, *, text=" yes", token=42):
        return ReplayObservation(id=CASES[0]["id"], input_digest=compute_request_hash(plan.cases[0].model_dump(mode="json")),
                                 input_token_ids=[100, 200], output_token_ids=[token], text=text,
                                 output_digest=compute_request_hash([[token], text]),
                                 activation=Activation(layer=1, token_index=1, component="residual", values=values,
                                                       digest=compute_request_hash(values)))

    source = row([1.0, 2.0])
    entry = SimpleNamespace(model_id=MODEL, revision=REVISION, artifact_digest=digest)
    bundle = build_bundle(entry, SimpleNamespace(runtime_fingerprint=digest), plan, {}, [source])
    nearby = compare_replay(bundle, [row([1.0, 2.000001])])
    assert nearby["status"] == "matched" and not nearby["observations"][0]["activation_exact_digest"]
    outside = compare_replay(bundle, [row([1.0, 2.02])])
    assert outside["first_mismatch"] == "orchard/activation/1"
    assert outside["maximum_activation_absolute_error"] == pytest.approx(0.02)
    changed_output = compare_replay(bundle, [row([1.0, 2.0], text=" no", token=77)])
    assert changed_output["first_mismatch"] == "orchard/output" and changed_output["replayed_decision"] == "FAIL"


def test_a18_detects_changed_dependency_bytes_at_same_version(tmp_path, monkeypatch):
    filename = PackagePath("reference_runtime.pyd")
    filename.hash = object()
    runtime = tmp_path / filename
    runtime.write_bytes(b"reference runtime fixture")
    package = SimpleNamespace(files=[filename], version="1.0", locate_file=lambda record: tmp_path / record)
    monkeypatch.setattr(checkpoint_replay, "distribution", lambda _name: package)
    expected = {"dependencies": {"fixture": checkpoint_replay.installed_dependency("fixture")}, "code": {}}
    runtime.write_bytes(b"changed runtime fixture!!")
    actual = {"dependencies": {"fixture": checkpoint_replay.installed_dependency("fixture")}, "code": {}}
    with pytest.raises(checkpoint_replay.ReferenceError) as changed:
        checkpoint_replay.verify_environment(expected, actual)
    assert (changed.value.reason, changed.value.locator) == ("prerequisite_changed", "environment:dependencies/fixture")


NETWORK_ATTEMPT = """
import socket
from backend.core import local_reference

def blocked_dependency():
    try:
        socket.create_connection(('127.0.0.1', 9), timeout=0.1)
    except local_reference.ReferenceError:
        pass
    return {}

local_reference.replay_environment = blocked_dependency
raise SystemExit(local_reference.main())
"""


def incomplete_dependency(tmp_path, env):
    package = distribution("safetensors")
    root = Path(package.locate_file(""))
    meta = next(entry.parts[0] for entry in package.files if entry.name == "METADATA")
    isolated = tmp_path / "incomplete-site"
    copytree(root / "safetensors", isolated / "safetensors")
    copytree(root / meta, isolated / meta)
    runtime = next(path for path in (isolated / "safetensors").iterdir() if path.suffix in (".pyd", ".so"))
    runtime.unlink()
    return {**env, "PYTHONPATH": os.pathsep.join([str(isolated), env.get("PYTHONPATH", "")])}, runtime.name


@pytest.fixture
def local_checkpoint(tmp_path):
    cache = os.environ.get("EVALS_A18_QWEN_CACHE")
    if not cache:
        pytest.skip("Set EVALS_A18_QWEN_CACHE to the pinned local Qwen3 cache")
    snapshot = Path(cache) / "models--Qwen--Qwen3-0.6B" / "snapshots" / REVISION
    names = ("config.json", "generation_config.json", "merges.txt", "model.safetensors", "tokenizer.json",
             "tokenizer_config.json", "vocab.json")
    files = {name: file_digest(snapshot / name) for name in names}
    assert files["model.safetensors"] == WEIGHTS
    registry = save(tmp_path / "registry.json", [{
        "target_id": TARGET, "model_id": MODEL, "revision": REVISION, "tokenizer_revision": REVISION,
        "tenant_id": str(uuid4()), "family_id": str(uuid4()), "operations": ["behavioral", "capture"],
        "rights": ["observe", "instrument", "export_tensors"], "files": files,
    }])
    return {**os.environ, "EVALS_MODEL_REGISTRY_PATH": str(registry), "HF_HUB_CACHE": cache,
            "OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2"}


def test_a18_live_stream_retains_tariff_and_replays_offline(local_checkpoint, tmp_path):
    env = local_checkpoint
    timing = {"target_id": TARGET, "cases": CASES, "max_new_tokens": 4, "threads": 2,
              "repetitions": 2, "warmup_repetitions": 1}
    timing_plan = save(tmp_path / "timing-plan.json", timing)
    tariff_path = save(tmp_path / "tariff.json", tariff())
    priced = invoke(MODULE, "ob4", timing_plan, "--tariff", tariff_path, env=env)
    observed = priced["summary"]
    assert observed["sample_count"] == 6 and observed["warmup_count"] == 3
    assert observed["usage"]["output_tokens"] == 24 and observed["usage"]["cached_input_tokens"] == 0
    assert observed["latency_ms"]["time_to_first_token"]["p50"] > 0
    assert observed["latency_ms"]["inter_token_gap"]["p95"] > 0
    known_total = (Decimal(2) * observed["usage"]["input_tokens"] + Decimal(8) * observed["usage"]["output_tokens"]) / 1_000_000
    assert Decimal(observed["cost"]["measured_total"]) == known_total
    recorded = save(tmp_path / "priced.json", priced)
    save(tariff_path, {**tariff("2026-fixture-v2"), "output_per_million": "800.00"})
    assert invoke(MODULE, "verify-ob4", recorded, env=env) == priced
    tampered = deepcopy(priced)
    tampered["summary"]["cost"]["measured_total"] = "12"
    with pytest.raises(ValidationError):
        StreamReport.model_validate(tampered)
    unpriced = invoke(MODULE, "ob4", timing_plan, env=env)
    assert unpriced["summary"]["cost"]["status"] == "unknown"
    assert unpriced["summary"]["cost"]["measured_total"] is None and unpriced["tariff_digest"] is None

    # The decision rule is frozen before recording. This generic base model may miss the labels.
    scope = {"target_id": TARGET, "cases": [{**case, "expected_answer": answer} for case, answer in
             zip(CASES, (" full", " corners", " downstream"), strict=True)], "max_new_tokens": 4, "threads": 2,
             "site": {"layer": 12, "token_index": -1, "component": "residual"},
             "activation_atol": 1e-6, "minimum_correct": 1}
    replay_plan = save(tmp_path / "replay-plan.json", scope)
    source = invoke(MODULE, "record", replay_plan, env=env)
    bundle = save(tmp_path / "replay-bundle.json", source)
    repeated = invoke(MODULE, "dx2", bundle, env=env)
    assert repeated["status"] == "matched" and repeated["network_attempts"] == 0
    assert repeated["reference_decision"] == repeated["replayed_decision"]
    assert all(row["input_exact"] and row["output_exact"] and row["activation_within_tolerance"] for row in repeated["observations"])

    missing_env, filename = incomplete_dependency(tmp_path, env)
    absent = invoke(MODULE, "dx2", bundle, env=missing_env, expected=2)
    assert absent["reason"] == "prerequisite_missing" and absent["locator"].endswith(filename)
    attempted = invoke(NETWORK_ATTEMPT, "dx2", bundle, env=env, expected=2, script=True)
    assert attempted["reason"] == "offline_network_attempt" and attempted["locator"].startswith("socket.")
    edited = deepcopy(source)
    edited["plan"]["cases"][0]["prompt"] += " another word"
    altered = invoke(MODULE, "dx2", save(tmp_path / "altered.json", edited), env=env, expected=2)
    assert altered == {"status": "rejected", "reason": "invalid_evidence", "locator": "file:altered.json"}

    path = os.environ.get("EVALS_A18_REPORT_DIR")
    if path:
        destination = Path(path)
        destination.mkdir(parents=True, exist_ok=True)
        for name, record in {
            "ob4-priced": {"plan": timing, "measurement": priced, "verified_after_tariff_update": True},
            "ob4-unpriced": {"plan": timing, "measurement": unpriced},
            "dx2-result": repeated, "dx2-refusals": {"missing_dependency": absent, "network_attempt": attempted,
                                                     "changed_input": altered},
        }.items():
            save(destination / f"{name}.json", record)
        copy2(bundle, destination / "dx2-reference.json")
        copy2(Path(env["EVALS_MODEL_REGISTRY_PATH"]), destination / "checkpoint-registry-fixture.json")

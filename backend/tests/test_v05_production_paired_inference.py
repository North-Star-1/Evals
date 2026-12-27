"""Real local paired verification and fail-closed executor preflight."""

from contextlib import closing
from datetime import timezone
from functools import partial
import json
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from backend.api.app import get_app
from backend.core.comparison_budget import ResourceShape
from backend.core.evidence import _sha256_digest
from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import file_digest
from backend.core.paired_inference import configured_paired_executor
from backend.core.paired_inference_results import PairedInferenceError
from backend.core.paired_verification_worker import PairedVerificationWorker
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body
from backend.tests.test_v05_part01_source import fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_registration_dispatch import checkpoint
from backend.tests.test_v05_verification_holdout import add_group, ledger, queue, subscribe


PINS = {
    "gpt2": ("openai-community/gpt2", "607a30d783dfa663caf39e06633721c8d4cfcd7e"),
    "qwen": ("Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987"),
}
MODEL_FILES = (
    "config.json", "generation_config.json", "merges.txt", "model.safetensors", "tokenizer_config.json",
    "tokenizer.json", "vocab.json",
)
MATCHED_DONOR = b"The capital of Spain is"
CAPITAL_ARMS = {
    "clean", "changed", "patched", "clean_sham", "changed_sham", "matched_control", "reverse", "half_strength",
}


def pinned_target(case, family, target_id):
    enabled = f"EVALS_TEST_TRAINED_{family.upper()}"
    if os.environ.get(enabled) != "1":
        pytest.skip(f"Set {enabled}=1 with the pinned local snapshot")
    cache = os.environ.get("HF_HUB_CACHE")
    model, revision = PINS[family]
    if not cache:
        pytest.skip("Set HF_HUB_CACHE to the pinned local cache")
    snapshot = Path(cache) / ("models--" + model.replace("/", "--")) / "snapshots" / revision
    if not all((snapshot / name).is_file() for name in MODEL_FILES):
        pytest.skip(f"The pinned {family} files are unavailable")
    config = json.loads((snapshot / "config.json").read_bytes())
    layers = config.get("num_hidden_layers", config.get("n_layer"))
    return {
        "target_id": target_id, "tenant_id": str(case.tenant), "family_id": fixture_id(21),
        "model_id": model, "revision": revision, "tokenizer_revision": revision,
        "operations": ["intervention"], "rights": ["observe", "instrument", "intervene"],
        "files": {name: file_digest(snapshot / name) for name in MODEL_FILES},
    }, layers


def set_operator_inputs(case, tmp_path, monkeypatch, entries, *, donor=MATCHED_DONOR):
    manifest = tmp_path / "paired-checkpoints.json"
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    root = tmp_path / "paired-controls"
    monkeypatch.setenv("EVALS_PAIRED_CONTROL_DIR", str(root))
    tenant = root / str(case.tenant)
    tenant.mkdir(parents=True)
    if donor is not None:
        (tenant / f"{_sha256_digest(MATCHED_DONOR).removeprefix('sha256:')}.txt").write_bytes(donor)


def enqueue_pair(case, reference, layers, candidate, *, multiple_groups=False):
    reference_digest = compute_request_hash(reference["files"])

    def pin_plan(records):
        if multiple_groups:
            add_group(records)
        records["plan.json"]["resource_limit"]["max_runtime_seconds"] = 140
        records["plan.json"]["resource_limit"]["max_activation_elements"] = 100_000
        records["source_eligibility.json"]["num_layers"] = layers
        for name in ("model_identity.json", "source_eligibility.json", "run.json", "rerun.json"):
            records[name]["checkpoint_digest"] = reference_digest

    case.install_package = partial(case.install_package, edit_records=pin_plan)
    subscribe(case)
    registration = queue(case, candidate)
    event = body(case.client.get(registration["status_url"]), 200)
    run_id, = event["runs"]
    return UUID(run_id)


def execute_queued(case, run_id):
    with closing(ControlPlaneStore(case.database)) as store:
        worker = PairedVerificationWorker(
            store, configured_paired_executor(), clock=partial(case.clock.now, timezone.utc),
            memory_review=lambda _: None,
        )
        assert worker.execute(case.tenant, run_id)
        assert worker.execute(case.tenant, run_id) is False
    return body(case.client.get(f"/v1/verifications/{run_id}"), 200)


@pytest.mark.parametrize("family", ["gpt2", "qwen"])
def test_pinned_local_models_run_three_uncached_branches_on_all_reserved_groups(
    compiler_source, tmp_path, monkeypatch, family, record_property,
):
    case = compiler_source
    reference, layers = pinned_target(case, family, "reference")
    candidate = {**reference, "target_id": "candidate-unchanged"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    run_id = enqueue_pair(case, reference, layers, candidate, multiple_groups=True)

    if family == "gpt2":
        # Exercise the production ASGI assembly as well as the executor itself.
        monkeypatch.setenv("EVALS_DB_PATH", str(case.database))
        monkeypatch.setenv("EVALS_TOKEN_SIGNING_SECRET", "compiler-isolated-test-signing-key")
        monkeypatch.setenv("EVALS_INVESTIGATION_WORKER", "external")
        with TestClient(get_app(), headers=case.client.headers) as app:
            deadline = monotonic() + 150
            run = body(app.get(f"/v1/verifications/{run_id}"), 200)
            while run["status"] in {"queued", "running"} and monotonic() < deadline:
                sleep(1.75)
                run = body(app.get(f"/v1/verifications/{run_id}"), 200)
    else:
        run = execute_queued(case, run_id)

    assert run["status"] == "succeeded", run
    output = run["paired_result"]
    assert output["execution_id"] == run["execution"]["id"]
    frozen = body(case.client.get(f"/v1/verifications/{run_id}/plan"), 200)
    assert output["plan_digest"] == run["plan_digest"] == frozen["plan"]["digest"]
    assert output["purpose"] == "fixture_surveillance"
    assert output["device"] == "cpu" and output["dtype"] == "float32"
    assert output["alignment_digest"].startswith("sha256:")
    assert output["resource_estimate"]["total_forward_passes"] == 72
    branches = output["branches"]
    assert [branch["role"] for branch in branches] == ["reference", "reference_repeat", "candidate"]
    assert [branch["target_id"] for branch in branches] == ["reference", "reference", "candidate-unchanged"]
    assert len({branch["worker_receipt_id"] for branch in branches}) == 3
    by_role = {branch["role"]: branch for branch in branches}
    assert len(frozen["children"]) == 6
    for child in frozen["children"]:
        manifest = child["manifest"]
        branch = by_role[manifest["role"]]
        assert child["status"] == "succeeded" and child["worker_receipt_id"] == branch["worker_receipt_id"]
        assert manifest["cell_ids"] == [cell["cell_id"] for cell in branch["cells"] if cell["group_id"] == manifest["group_id"]]
    assert {branch["revision"] for branch in branches} == {reference["revision"]}
    assert all(branch["forward_hooks_restored"] and branch["measurement_cache_hits"] == 0 for branch in branches)
    exposure = ledger(case.database)["verification_holdout_reservations"]
    assert all(row["exposed_at"] for row in exposure)
    groups = {row["group_id"] for row in exposure}
    assert len(groups) == 2
    assert all({cell["group_id"] for cell in branch["cells"]} == groups for branch in branches)
    paired_ids = [cell["cell_id"] for cell in branches[0]["cells"]]
    assert all([cell["cell_id"] for cell in branch["cells"]] == paired_ids for branch in branches)
    for baseline, repeat, unchanged in zip(*(branch["cells"] for branch in branches), strict=True):
        assert set(baseline["scores"]) == CAPITAL_ARMS
        assert baseline["scores"] == pytest.approx(repeat["scores"], abs=1e-6)
        assert baseline["scores"] == pytest.approx(unchanged["scores"], abs=1e-6)
        assert baseline["scores"]["clean"] != 2.0  # The source fixture's retained score was never reused.
    effects = {cell["group_id"]: cell["scores"]["patched"] - cell["scores"]["matched_control"]
               for cell in branches[0]["cells"]}
    assert len(output["groups"]) == len(effects)
    for measurement in output["groups"]:
        assert measurement["reference"] == pytest.approx(effects[measurement["group_id"]])
        assert measurement["loss"] == pytest.approx(0.0, abs=1e-6)
    assert output["reference_repeat_within_tolerance"] and output["shams_within_tolerance"]
    assert MATCHED_DONOR.decode() not in json.dumps(output)
    record_property("pinned_paired_evidence", json.dumps({
        "model": reference["model_id"], "revision": reference["revision"],
        "groups": len(groups), "arms_per_cell": len(CAPITAL_ARMS),
        "branches": [branch["role"] for branch in branches],
        "maximum_absolute_unchanged_loss": max(abs(item["loss"]) for item in output["groups"]),
        "reference_repeat_within_tolerance": output["reference_repeat_within_tolerance"],
        "shams_within_tolerance": output["shams_within_tolerance"],
    }, sort_keys=True))


def test_pinned_gpt2_qwen_pair_rejects_unmapped_internal_site(compiler_source, tmp_path, monkeypatch):
    case = compiler_source
    reference, layers = pinned_target(case, "gpt2", "reference")
    candidate, _ = pinned_target(case, "qwen", "different-architecture")
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    run_id = enqueue_pair(case, reference, layers, candidate)
    run = execute_queued(case, run_id)
    assert run["status"] == "failed" and run["reason"] == "incompatible_checkpoint_pair"
    assert "paired_result" not in run


@pytest.mark.parametrize(("donor", "reason"), [
    (None, "matched_donor_unavailable"),
    (b"changed after signing", "matched_donor_integrity_error"),
])
def test_missing_or_changed_donor_cannot_produce_scores(compiler_source, checkpoint, tmp_path, monkeypatch, donor, reason):
    case = compiler_source
    entry, _, _ = checkpoint
    candidate = {**entry, "target_id": "candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [entry, candidate], donor=donor)
    run_id = enqueue_pair(case, entry, 2, candidate)
    run = execute_queued(case, run_id)
    assert run["status"] == "failed" and run["reason"] == reason
    assert "paired_result" not in run


def test_preflight_counts_reference_repeat_candidate_and_every_control(compiler_source, checkpoint, tmp_path, monkeypatch):
    case = compiler_source
    entry, _, _ = checkpoint
    # One candidate-margin cell requires 12 forwards per branch, or 36 for the whole pair.
    reference = {**entry, "caps": {"max_forward_passes": 35}}
    candidate = {**reference, "target_id": "candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    monkeypatch.setattr("backend.core.paired_inference._isolated_pair",
                        lambda *_args: pytest.fail("An over-budget pair must never reach the loading worker"))
    run_id = enqueue_pair(case, reference, 2, candidate)
    run = execute_queued(case, run_id)
    assert run["status"] == "failed" and run["reason"] == "paired_budget_unavailable"
    assert "paired_result" not in run


@pytest.mark.parametrize(("reviewed_limit", "operator_limit", "expected"), [
    (None, 128, "paired_budget_unavailable"),
    (96, 128, "budget_test_reached_worker"),
    (96, 95, "paired_budget_unavailable"),
])
def test_signed_paired_activation_limit_preserves_source_and_respects_operator_cap(
    compiler_source, checkpoint, tmp_path, monkeypatch, reviewed_limit, operator_limit, expected,
):
    case = compiler_source
    entry, _, _ = checkpoint
    reference = {**entry, "caps": {"max_activation_elements": operator_limit}}
    candidate = {**reference, "target_id": "candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    monkeypatch.setattr("backend.core.paired_inference.frozen_capital_alignment",
                        lambda *args: (compute_request_hash("alignment"), ([5], [5])))
    monkeypatch.setattr(ResourceShape, "read", lambda *args: ResourceShape(1024, 8, 64, 2, 2))

    def stop_before_loading(claim, donors, ref, cand, limits, journal):
        assert claim.plan.resource_limit.max_activation_elements == 32
        assert limits["max_activation_elements"] == 96
        raise PairedInferenceError("budget_test_reached_worker")

    monkeypatch.setattr("backend.core.paired_inference._isolated_pair", stop_before_loading)
    install = case.install_package

    def with_single_branch_limit(*, edit_records, **kwargs):
        def edit(records):
            edit_records(records)
            records["plan.json"]["resource_limit"]["max_activation_elements"] = 32

        return install(edit_records=edit, **kwargs)

    case.install_package = with_single_branch_limit
    if reviewed_limit is not None:
        case.request["policy"]["paired_activation_limit"] = reviewed_limit
    run_id = enqueue_pair(case, reference, 2, candidate)
    frozen = body(case.client.get(f"/v1/verifications/{run_id}/plan"), 200)
    assert frozen["plan"].get("paired_activation_limit") == reviewed_limit
    run = execute_queued(case, run_id)
    assert run["reason"] == expected

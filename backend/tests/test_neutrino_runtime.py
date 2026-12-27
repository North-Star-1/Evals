"""Neutrino's explicit local runtime lane and optional real capability receipt."""

from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from struct import pack
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.core.model_registry import ApprovedCheckpoint, verify_checkpoint_inventory
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source


ADAPTER = "neutrino-trtc-v4"
MODEL = "FermionResearch/Neutrino-8B"
REVISION = "83680bf550cb5e2b4c5a03b72697a882db859aa9"
CONTAINER = "neutrino-8b_v4.bin"


def entry(files, **overrides):
    return ApprovedCheckpoint.model_validate({
        "target_id": "neutrino", "model_id": MODEL, "revision": REVISION, "tokenizer_revision": REVISION,
        "tenant_id": str(uuid4()), "family_id": str(uuid4()), "adapter": ADAPTER, "device": "cuda",
        "dtype": "bfloat16", "operations": ["intervention"], "rights": ["observe", "instrument", "intervene"],
        "files": files, **overrides,
    })


def fixture_inventory(cache, *, container=CONTAINER):
    snapshot = cache / "models--FermionResearch--Neutrino-8B" / "snapshots" / REVISION
    snapshot.mkdir(parents=True)
    items = {
        "config.json": json.dumps({"model_type": "trtc_v4", "container": container}).encode(),
        "tokenizer.json": b"{}",
        CONTAINER: pack("<Iii9i2fi", 0x43545254, 4, 3, 36, 4096, 32, 8, 128, 128, 12288, 151936,
                        40960, 1e-6, 1e6, 2),
    }
    for name, raw in items.items():
        (snapshot / name).write_bytes(raw)
    return snapshot, {name: "sha256:" + sha256(raw).hexdigest() for name, raw in items.items()}


def test_neutrino_inventory_accepts_only_the_explicit_container_lane(tmp_path):
    snapshot, hashes = fixture_inventory(tmp_path)
    approved = entry(hashes)
    resolved, config = verify_checkpoint_inventory(approved, tmp_path)
    assert resolved == snapshot and config["hidden_size"] == 4096
    assert config["model_type"] == "qwen3" and config["num_hidden_layers"] == 36
    for fields in ({"adapter": "transformer"}, {"device": "cpu"}, {"dtype": "float32"}, {"model_id": "example/other"}):
        with pytest.raises(ValidationError):
            entry(hashes, **fields)
    (snapshot / CONTAINER).write_bytes(b"changed checkpoint")
    with pytest.raises(ValueError, match="checkpoint digest differs"):
        verify_checkpoint_inventory(approved, tmp_path)


def test_neutrino_loader_cannot_follow_an_unpinned_container_config(tmp_path):
    _, hashes = fixture_inventory(tmp_path, container="../other.bin")
    with pytest.raises(ValueError, match="pinned container"):
        verify_checkpoint_inventory(entry(hashes), tmp_path)


def test_neutrino_derivative_needs_a_content_addressed_revision(tmp_path):
    _, hashes = fixture_inventory(tmp_path)
    parent = entry(hashes)
    derived = entry(hashes, composition={
        "kind": "fine_tune", "base_artifact_digest": parent.artifact_digest, "recipe_digest": "sha256:" + "1" * 64,
    })
    with pytest.raises(ValueError, match="local content digest"):
        derived.validate_revision_identity()
    pinned = derived.model_copy(update={"revision": derived.expected_local_revision})
    pinned.validate_revision_identity()
    assert pinned.supports_derived_profile and pinned.execution_unavailable_reason == "unverified_derived_checkpoint"


@pytest.fixture
def staged_neutrino(tmp_path, monkeypatch):
    from backend.core.model_registry import file_digest

    setting = os.environ.get("EVALS_TEST_NEUTRINO_MODEL")
    if not setting:
        pytest.skip("Requires the pinned local Neutrino container")
    source = Path(setting)
    assert file_digest(source / CONTAINER) == "sha256:016c6f362ad237a8cf4043601efbc1e766574f76ea58691e78fdef51b4155fa0"
    cache = Path(os.environ.get("EVALS_TEST_NEUTRINO_CACHE", tmp_path / "hub"))
    snapshot = cache / "models--FermionResearch--Neutrino-8B" / "snapshots" / REVISION
    if "EVALS_TEST_NEUTRINO_CACHE" not in os.environ:
        snapshot.mkdir(parents=True)
        for name in (CONTAINER, "config.json", "tokenizer.json", "tokenizer_config.json", "generation_config.json", "merges.txt", "vocab.json"):
            try:
                os.link(source / name, snapshot / name)
            except OSError:
                copyfile(source / name, snapshot / name)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    return {p.name: file_digest(p) for p in snapshot.iterdir()}


def test_neutrino_real_registration_produces_qualified_intervention_proof(staged_neutrino, tmp_path, monkeypatch, record_property):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.core.auth import Role, TokenService
    from backend.tests.test_decisions_api import VALID_VECTORS
    from backend.tests.test_investigation_findings import body, post

    approved = entry(staged_neutrino)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps([approved.model_dump(mode="json")]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(registry))
    tokens = TokenService(signing_secret="neutrino-runtime-integration-test")
    headers = {"Authorization": "Bearer " + tokens.issue_actor_token(approved.tenant_id, uuid4(), Role.ADMIN)}
    with TestClient(create_app(db_path=tmp_path / "registry.db", token_service=tokens,
                               automatic_registration_dispatch=False, inline_investigation_worker=False),
                    headers=headers) as client:
        project = body(post(client, "/projects", VALID_VECTORS["create_project_request"]), 201)
        receipt = body(post(client, "/v1/model-versions", {"project_id": project["id"], "target_id": approved.target_id}), 202)
        registration = body(client.post(receipt["status_url"] + "/dispatch"), 200)
        proof, = body(client.get(f"/v1/model-versions/{receipt['model_version']['id']}/capability-proofs"), 200)
        assert registration["checkpoint_error"] is None, (registration, proof)
        assert proof["status"] == "eligible" and proof["profile"]["loader"] == ADAPTER
        assert proof["profile"]["device"] == "cuda" and proof["profile"]["dtype"] == "bfloat16"
        assert proof["measurements"]["forward_passes"] == 12
        record_property("neutrino_proof", json.dumps(proof, sort_keys=True))


@pytest.mark.skipif(os.environ.get("EVALS_TEST_NEUTRINO_PAIRED") != "1", reason="Opt-in real Neutrino paired worker test")
def test_neutrino_paired_worker_runs_a_fresh_alias_on_a_development_fixture(
    staged_neutrino, compiler_source, tmp_path, monkeypatch, record_property,
):
    from backend.core.idempotency import compute_request_hash
    from backend.tests.test_investigation_findings import body, post
    from backend.tests.test_v05_production_paired_inference import execute_queued, set_operator_inputs
    from backend.tests.test_v05_subscription_provisioning import contract_in_state
    from backend.tests.test_v05_verification_holdout import queue

    case = compiler_source
    base = entry(staged_neutrino, tenant_id=str(case.tenant), target_id="reference",
                 caps={"max_memory_mb": 12288}).model_dump(mode="json")
    alias = {**base, "target_id": "alias"}
    set_operator_inputs(case, tmp_path, monkeypatch, [base, alias])
    reference = queue(case, base)["model_version"]
    case.request["reference_version_id"] = reference["id"]
    candidate = body(post(case.client, "/v1/model-versions", {
        "project_id": str(case.finding.project_id), "target_id": alias["target_id"],
        "parents": [{"relationship": "alias_of", "version_id": reference["id"]}],
    }), 202)["model_version"]
    for model in (reference, candidate):
        proof, = body(case.client.get(f"/v1/model-versions/{model['id']}/capability-proofs"), 200)
        assert proof["status"] == "eligible", proof
    install = case.install_package

    def pin_source(records):
        records["plan.json"]["resource_limit"].update(max_runtime_seconds=300, max_activation_elements=100_000)
        records["source_eligibility.json"]["num_layers"] = 36
        for name in ("model_identity.json", "source_eligibility.json", "run.json", "rerun.json"):
            records[name]["checkpoint_digest"] = compute_request_hash(staged_neutrino)

    case.install_package = lambda **kwargs: install(edit_records=pin_source, **kwargs)
    contract = contract_in_state(case, "active")
    receipt = body(post(case.client, "/v1/verifications", {
        "contract_id": contract["id"], "contract_version": contract["version"],
        "contract_digest": contract["contract_digest"], "candidate_version_id": candidate["id"],
    }), 202)
    run = execute_queued(case, UUID(receipt["run_id"]))
    assert run["status"] == "succeeded", (run.get("reason"), run)
    result = run["paired_result"]
    assert (result["device"], result["dtype"]) == ("cuda", "bfloat16")
    assert result["shams_within_tolerance"] and result["reference_repeat_within_tolerance"]
    assert len({branch["worker_receipt_id"] for branch in result["branches"]}) == 3
    first, repeat, unchanged = [branch["cells"][0]["scores"] for branch in result["branches"]]
    assert first == repeat == unchanged
    record_property("neutrino_development_paired_run", json.dumps(result, sort_keys=True))

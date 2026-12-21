"""A04 capability evidence and first-access tests."""

from contextlib import closing
import json
import shutil
import sqlite3
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from backend.api.app import create_app
from backend.core.evidence import ArtifactStore
from backend.core.idempotency import compute_request_hash
from backend.core.model_composition import FineTuneComposition, composition_artifact_digest
from backend.core.model_registry import file_digest
from backend.core.registration_dispatch import operator_checkpoint_registry, resolve_registered_checkpoint
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_paired_verification_worker import enqueue, worker_for
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part02_lineage import database, parent, postgres, register
from backend.tests.test_v05_part11_compiler import compiler_source
from backend.tests.test_v05_production_paired_inference import enqueue_pair, execute_queued, set_operator_inputs
from backend.tests.test_v05_registration_dispatch import checkpoint, registration_request
from backend.tests.test_v05_verification_holdout import ledger


@pytest.mark.parametrize(("change", "reason"), [
    ("weights", "checkpoint_integrity_unavailable"),
    ("rights", "checkpoint_rights_unavailable"),
])
def test_a04_claim_rechecks_bytes_and_rights_after_probe(compiler_source, checkpoint, change, reason):
    case = compiler_source
    entry, manifest, weights = checkpoint
    _, run_id = enqueue(case, entry)
    url = f"/v1/verifications/{run_id}"
    queued = body(case.client.get(url), 200)
    proofs = body(case.client.get(f"/v1/model-versions/{queued['model_version_id']}/capability-proofs"), 200)
    proof, = proofs
    assert proof["operation"] == "intervention" and proof["status"] == "eligible"
    assert proof["id"] == queued["capability_proof_id"]
    before = ledger(case.database)
    if change == "weights":
        weights.write_bytes(b"substituted after a successful probe")
    else:
        manifest.write_text(json.dumps([{**entry, "rights": ["observe"]}]), encoding="utf-8")
    calls = []
    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, calls.append).execute(case.tenant, run_id) is False
    blocked = body(case.client.get(url), 200)
    assert blocked["status"] == "rejected" and blocked["reason"] == reason
    assert "execution" not in blocked and "paired_result" not in blocked and calls == []
    after = ledger(case.database)
    assert after["verification_holdout_reservations"] == before["verification_holdout_reservations"]
    assert after["verification_holdout_identities"] == before["verification_holdout_identities"]
    if change == "rights":
        state, = body(case.client.get(f"/v1/model-versions/{queued['model_version_id']}/capability-status"), 200)
        assert state["state"] == "revoked" and state["proof_id"] == proof["id"]


def test_a04_two_profiles_have_distinct_proofs_and_cuda_cannot_fall_back(compiler_source, checkpoint, monkeypatch):
    case = compiler_source
    entry, manifest, _ = checkpoint
    monkeypatch.setattr("torch.cuda.is_available", lambda: False)
    cuda = {**entry, "target_id": "dispatch-cuda", "device": "cuda"}
    manifest.write_text(json.dumps([entry, cuda]), encoding="utf-8")
    proofs_by_profile = []
    for approved, status, reason in ((entry, "eligible", None), (cuda, "unavailable", "cuda_unavailable")):
        receipt = body(post(case.client, "/v1/model-versions", registration_request(case, approved)), 202)
        event = body(case.client.get(receipt["status_url"]), 200)
        assert event["status"] == "completed" and event["checkpoint_error"] == reason
        path = f"/v1/model-versions/{receipt['model_version']['id']}/capability-proofs"
        assert case.client.get(path, headers=case.foreign).status_code == 404
        proof, = body(case.client.get(path), 200)
        assert proof["status"] == status and proof.get("reason") == reason
        assert proof["profile"]["device"] == approved.get("device", "cpu")
        assert proof["profile"]["cache_policy"] == "bypass_measurements.v1"
        assert proof["profile"]["worker_digest"] and proof["profile"]["hardware_digest"]
        proofs_by_profile.append(proof)
        assert body(case.client.post(receipt["status_url"] + "/dispatch"), 200) == event
        assert body(case.client.get(path), 200) == [proof]
    first, second = proofs_by_profile
    assert first["artifact_digest"] == second["artifact_digest"]
    assert first["profile_digest"] != second["profile_digest"]
    assert first["execution_id"] != second["execution_id"]


def test_a04_never_accepts_success_without_measurement_provenance(compiler_source, checkpoint):
    case = compiler_source
    entry, _, _ = checkpoint
    _, run_id = enqueue(case, entry)
    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, lambda claim: None).execute(case.tenant, run_id)
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "failed" and run["reason"] == "missing_execution_provenance"
    assert "paired_result" not in run and UUID(run["execution"]["id"])


@pytest.mark.parametrize("compiler_source", [False], indirect=True)
def test_a04_lifecycle_and_operations_are_separately_scoped(compiler_source, checkpoint, monkeypatch):
    from backend.core import capability_probes

    case = compiler_source
    entry, manifest, _ = checkpoint
    entry = {**entry, "operations": ["behavioral", "capture", "intervention"], "rights": ["observe", "instrument"]}
    manifest.write_text(json.dumps([entry]), encoding="utf-8")
    receipt = body(post(case.client, "/v1/model-versions", registration_request(case, entry)), 202)
    version = UUID(receipt["model_version"]["id"])
    url = f"/v1/model-versions/{version}"
    assert {entry["state"] for entry in body(case.client.get(url + "/capability-status"), 200)} == {"registered", "unavailable"}
    measure = capability_probes.execute_probe

    def observe(*args):
        with closing(ControlPlaneStore(case.database)) as store:
            assert store.model_registration_event(case.tenant, version)["probing"]
        assert {entry["state"] for entry in body(case.client.get(url + "/capability-status"), 200)} == {"probing", "unavailable"}
        return measure(*args)

    monkeypatch.setattr(capability_probes, "execute_probe", observe)
    event = body(case.client.post(receipt["status_url"] + "/dispatch"), 200)
    assert event["checkpoint_error"] == "checkpoint_rights_unavailable" and event["runs"] == []
    states = body(case.client.get(url + "/capability-proofs"), 200)
    assert {proof["operation"]: proof["status"] for proof in states} == {
        "behavioral": "eligible", "capture": "eligible", "intervention": "unavailable",
    }
    with closing(ControlPlaneStore(case.database)) as store:
        assert not store.model_registration_event(case.tenant, version)["probing"]


def test_a04_rejects_a_probe_over_the_approved_forward_budget(compiler_source, checkpoint, monkeypatch):
    from backend.core import capability_probes

    case = compiler_source
    entry, manifest, _ = checkpoint
    entry = {**entry, "caps": {"max_forward_passes": 11}}
    manifest.write_text(json.dumps([entry]), encoding="utf-8")
    monkeypatch.setattr(capability_probes, "execute_probe", lambda *_args: pytest.fail("probe exceeds the budget"))
    receipt = body(post(case.client, "/v1/model-versions", registration_request(case, entry)), 202)
    event = body(case.client.get(receipt["status_url"]), 200)
    assert event["checkpoint_error"] == "probe_budget_unavailable" and event["runs"] == []
    proof, = body(case.client.get(f"/v1/model-versions/{receipt['model_version']['id']}/capability-proofs"), 200)
    assert proof["status"] == "unavailable" and proof["measurements"] is None


@pytest.mark.parametrize(("changed", "reason"), [
    ("worker", "checkpoint_runtime_changed"),
    ("proof", "capability_proof_invalid"),
])
def test_a04_rejects_changed_worker_or_proof_before_exposure(compiler_source, checkpoint, monkeypatch, changed, reason):
    case = compiler_source
    entry, _, _ = checkpoint
    _, run_id = enqueue(case, entry)
    if changed == "worker":
        import backend.core.storage as storage

        measure = storage.capability_profile

        def replacement(*args):
            return measure(*args).model_copy(update={"worker_digest": "sha256:" + "0" * 64})

        monkeypatch.setattr(storage, "capability_profile", replacement)
    else:
        with closing(sqlite3.connect(case.database)) as db, db:
            db.execute("UPDATE capability_proofs SET data_json=json_set(data_json, '$.measurements.forward_passes', 0)")
    calls = []
    with closing(ControlPlaneStore(case.database)) as store:
        assert not worker_for(case, store, calls.append).execute(case.tenant, run_id)
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "rejected" and run["reason"] == reason
    assert calls == [] and "execution" not in run
    assert all(row["exposed_at"] is None for row in ledger(case.database)["verification_holdout_reservations"])


@pytest.fixture
def tiny_checkpoint(compiler_source, tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    tokenizers = pytest.importorskip("tokenizers")
    case = compiler_source
    cache = tmp_path / "hub"
    revision = "a" * 40
    snapshot = cache / "models--fixture--capability" / "snapshots" / revision
    vocabulary = {word: i for i, word in enumerate((
        "[UNK]", "The", "capital", "of", "Italy", "France", "Spain", "Germany", "is", "Paris", "Rome",
    ))}
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocabulary, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    transformer_tokenizer = transformers.PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="[UNK]")
    transformer_tokenizer.save_pretrained(snapshot)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(7)
        model = transformers.GPT2LMHeadModel(transformers.GPT2Config(
            vocab_size=len(vocabulary), n_embd=8, n_layer=2, n_head=2, n_positions=32,
        ))
        model.save_pretrained(snapshot)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    monkeypatch.setenv("OMP_NUM_THREADS", "2")
    entry = {
        "target_id": "reference", "tenant_id": str(case.tenant), "family_id": "00000000-0000-0000-0000-000000000015",
        "model_id": "fixture/capability", "revision": revision, "tokenizer_revision": revision,
        "operations": ["behavioral", "capture", "intervention"], "rights": ["observe", "instrument", "intervene"],
        "files": {path.name: file_digest(path) for path in snapshot.iterdir()},
    }
    return entry, snapshot


def test_a04_real_probe_and_paired_worker_ignore_seeded_measurement_caches(
    compiler_source, tiny_checkpoint, tmp_path, monkeypatch,
):
    case = compiler_source
    reference, _ = tiny_checkpoint
    candidate = {**reference, "target_id": "candidate"}
    set_operator_inputs(case, tmp_path, monkeypatch, [reference, candidate])
    cache_seeds = tmp_path / "hub" / "measurement-caches"
    cache_seeds.mkdir()
    for name in ("response", "activation", "score"):
        (cache_seeds / f"{name}.json").write_text('{"value": 9999}', encoding="utf-8")
    run_id = enqueue_pair(case, reference, 2, candidate)
    run = execute_queued(case, run_id)
    assert run["status"] == "succeeded", run
    proofs = body(case.client.get(f"/v1/model-versions/{run['model_version_id']}/capability-proofs"), 200)
    assert {entry["operation"]: entry["measurements"]["forward_passes"] for entry in proofs} == {
        "behavioral": 2, "capture": 3, "intervention": 12,
    }
    assert all(entry["status"] == "eligible" and entry["measurements"]["forward_hooks_restored"] for entry in proofs)
    result = run["paired_result"]
    assert len({branch["worker_receipt_id"] for branch in result["branches"]}) == 3
    for branch in result["branches"]:
        provenance = branch["provenance"]
        assert provenance["execution_id"] == run["execution"]["id"]
        assert provenance["forward_passes"] == 12 and provenance["scored_arms"] == 8
        assert all(provenance[f"{key}_cache_hits"] == 0 for key in ("response", "activation", "score", "kv"))
        assert all(abs(value) < 9999 for value in branch["cells"][0]["scores"].values())
    assert result["branches"][-1]["provenance"]["capability_proof_id"] == run["capability_proof_id"]
    assert all(path.read_text(encoding="utf-8") == '{"value": 9999}' for path in cache_seeds.iterdir())


@pytest.mark.parametrize("reuse", ["cached_score", "key_value_state"])
def test_a04_rejects_cached_scores_without_fresh_forwards(compiler_source, checkpoint, monkeypatch, reuse):
    import backend.core.paired_inference as production

    torch = pytest.importorskip("torch")
    case = compiler_source
    entry, _, _ = checkpoint
    _, run_id = enqueue(case, entry)

    class CachedAdapter:
        model = torch.nn.Identity()

        def clear_hooks(self):
            pass

    def cached_cell(adapter, *_args):
        if reuse == "key_value_state":
            adapter.model(torch.zeros(1), use_cache=True)
        return production.CapitalArmScores(**dict.fromkeys(production.CapitalArmScores.model_fields, 1.0))

    monkeypatch.setattr(production, "_capital_adapter", lambda *_args, **_kwargs: CachedAdapter())
    monkeypatch.setattr(production, "_score_cell", cached_cell)

    def executor(claim):
        candidate = production.LocalCheckpoint(*resolve_registered_checkpoint(
            claim.candidate, entries=operator_checkpoint_registry(),
        ))
        donors = {item_id: "The capital of Spain is" for item_id in claim.matched_controls}
        return production._collect_branch("candidate", candidate, claim, donors)

    with closing(ControlPlaneStore(case.database)) as store:
        assert worker_for(case, store, executor).execute(case.tenant, run_id)
    run = body(case.client.get(f"/v1/verifications/{run_id}"), 200)
    assert run["status"] == "failed" and run["reason"] == "measurement_cache_reuse"
    assert "paired_result" not in run


def test_a04_persists_a_measured_local_derivative_proof(database, compiler_source, tiny_checkpoint, tmp_path, monkeypatch):
    from safetensors.torch import load_file, save_file

    case = compiler_source
    base_entry, base_path = tiny_checkpoint
    base_digest = compute_request_hash(base_entry["files"])
    composition = FineTuneComposition(
        kind="fine_tune", base_artifact_digest=base_digest, recipe_digest=compute_request_hash("fixture weight edit"),
    )
    staged = tmp_path / "staged-derivative"
    shutil.copytree(base_path, staged)
    weights = load_file(staged / "model.safetensors")
    weights["transformer.h.0.mlp.c_proj.bias"][0] += 0.1
    save_file(weights, staged / "model.safetensors", metadata={"format": "pt"})
    inventory = {path.name: file_digest(path) for path in staged.iterdir()}
    revision = "local-sha256-" + composition_artifact_digest(inventory, composition)[7:]
    shutil.copytree(staged, base_path.parent / revision)
    # The base is kept as a lineage input. Only the derived version needs to be probed here.
    derived = {
        **base_entry, "target_id": "derivative", "revision": revision, "files": inventory,
        "composition": composition.model_dump(mode="json"),
    }
    manifest = tmp_path / "derived-registry.json"
    manifest.write_text(json.dumps([base_entry, derived]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    with closing(ControlPlaneStore(case.database)) as original:
        project = original.get_project(case.finding.project_id)
    with closing(ControlPlaneStore(database)) as upgraded:
        upgraded.save_project(project)

    def open_api():
        return TestClient(create_app(
            token_service=case.tokens, db_path=database, artifact_store=ArtifactStore(),
            automatic_registration_dispatch=False, inline_investigation_worker=False,
        ), headers=case.client.headers)

    with open_api() as client:
        base = body(register(client, "reference", project), 202)["model_version"]
        receipt = body(register(client, "derivative", project, [parent(base)]), 202)
        url = f"/v1/model-versions/{receipt['model_version']['id']}"
        assert {entry["state"] for entry in body(client.get(url + "/capability-status"), 200)} == {"registered"}
        assert body(client.post(receipt["status_url"] + "/dispatch"), 200)["checkpoint_error"] is None
        proofs = body(client.get(url + "/capability-proofs"), 200)
        assert len(proofs) == 3 and {proof["status"] for proof in proofs} == {"eligible"}
        assert all(proof["artifact_digest"] == receipt["model_version"]["artifact_digest"] for proof in proofs)
    with open_api() as client:
        assert body(client.get(url + "/capability-proofs"), 200) == proofs
        assert {entry["state"] for entry in body(client.get(url + "/capability-status"), 200)} == {"eligible"}

"""Operator model registry and API/worker fingerprint contracts."""

from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import struct
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import SqliteArtifactStore
from backend.core.investigation_worker import InvestigationWorker
from backend.core.model_registry import file_digest
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigations_api import comparison, save_plan, submit_run, wait_for_run
from backend.tests.test_trained_checkpoint_worker import check_cleanup


def test_operator_registry_scopes_profiles_and_rechecks_worker_fingerprint(tmp_path, monkeypatch, comparison):
    tokenizers = pytest.importorskip("tokenizers")
    tenant, other = uuid4(), uuid4()
    revision = "a" * 40
    cache = tmp_path / "hub"
    snapshot = cache / "models--example--secondary" / "snapshots" / revision
    snapshot.mkdir(parents=True)
    configuration = {"model_type": "qwen2", "hidden_size": 8, "num_hidden_layers": 2,
                     "num_attention_heads": 2, "max_position_embeddings": 32, "vocab_size": 64}
    (snapshot / "config.json").write_text(json.dumps(configuration), encoding="utf-8")
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.save(str(snapshot / "tokenizer.json"))
    header = json.dumps({"example": {"shape": [64], "dtype": "F32", "data_offsets": [0, 256]}}).encode()
    (snapshot / "model.safetensors").write_bytes(struct.pack("<Q", len(header)) + header + bytes(256))
    configuration["max_position_embeddings"] = 128
    (snapshot / "config.json").write_text(json.dumps(configuration), encoding="utf-8")
    base = {
        "target_id": "second-model", "tenant_id": str(tenant), "model_id": "example/secondary",
        "revision": revision, "tokenizer_revision": revision, "operations": ["behavioral"],
        "rights": ["observe"], "files": {entry.name: file_digest(entry) for entry in snapshot.iterdir()},
        "caps": {"max_forward_passes": 64},
    }
    manifest = tmp_path / "models.json"
    manifest.write_text(json.dumps([
        base,
        {**base, "target_id": "stale-tokenizer", "tokenizer_revision": "b" * 40},
        {**base, "target_id": "unsupported-adapter", "adapter": "unregistered"},
        {**base, "target_id": "cuda-unqualified", "device": "cuda"},
        {**base, "target_id": "other-tenant", "tenant_id": str(other)},
    ]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    monkeypatch.setenv("EVALS_FORENSICS_MODEL_REVISION", revision)
    monkeypatch.setenv("EVALS_FORENSICS_TENANT_ID", str(tenant))
    tokens = TokenService(signing_secret="runtime-registry-test-only-secret")
    database = tmp_path / "registry.db"
    artifacts = SqliteArtifactStore(tmp_path / "artifacts.db")
    service = configured_forensics()
    app = create_app(token_service=tokens, db_path=database, artifact_store=artifacts,
                     forensics_service=service, inline_investigation_worker=False)

    def auth(owner):
        return {"Authorization": "Bearer " + tokens.issue_actor_token(owner, uuid4(), Role.DEVELOPER)}

    with TestClient(app, headers=auth(tenant)) as client:
        targets = {item["target_id"]: item for item in client.get("/forensics/targets").json()}
        assert targets.keys() == {"gpt2", "second-model", "stale-tokenizer", "unsupported-adapter", "cuda-unqualified"}
        assert "intervention" not in targets["second-model"]["approved_operations"]
        assert targets["second-model"]["runtime_profile"]["architecture"]["layers"] == 2
        assert "Tokenizer revision differs" in targets["stale-tokenizer"]["unavailable_reason"]
        assert "adapter is unsupported" in targets["unsupported-adapter"]["unavailable_reason"]
        assert "CUDA has no verified execution profile" in targets["cuda-unqualified"]["unavailable_reason"]
        foreign = client.get("/forensics/targets", headers=auth(other)).json()
        assert [item["target_id"] for item in foreign] == ["other-tenant"]

        def create(target):
            return client.post("/investigations", json={"target_id": target, "question": "Compare outputs"},
                               headers={"Idempotency-Key": str(uuid4())})

        assert create("stale-tokenizer").status_code == 403
        assert create("unsupported-adapter").status_code == 403
        assert create("cuda-unqualified").status_code == 403
        response = create("second-model")
        assert response.status_code == 201, response.text
        investigation = response.json()["id"]
        plan = save_plan(client, investigation, comparison)
        assert plan["plan"]["runtime_fingerprint"] == targets["second-model"]["runtime_profile"]["fingerprint"]
        queued = submit_run(client, investigation, plan["version"], key="runtime-probe")
        assert queued.status_code == 202, queued.text
        assert queued.json()["resource_estimate"]["forward_passes"] == 64
        over = save_plan(client, investigation, {**comparison, "seeds": [7, 8], "repetitions": 2})
        rejected = submit_run(client, investigation, over["version"], key="forward-budget-overflow")
        assert rejected.status_code == 409 and "forward passes 128" in rejected.text
        worker_models = configured_forensics()
        worker_target = worker_models.targets["second-model"]
        worker_models.targets["second-model"] = replace(
            worker_target, runtime_profile={**worker_target.runtime_profile, "fingerprint": "sha256:" + "0" * 64},
        )
        try:
            with closing(ControlPlaneStore(database)) as store:
                assert InvestigationWorker(store, artifacts, worker_models, expires_in_days=30).run_once()
        finally:
            worker_models.close()
        run = wait_for_run(client, queued.json()["status_url"], expected_status="failed")
        assert run["observations"] == []
        assert "fingerprint differs" in run["error"]


@pytest.mark.parametrize("model,revision,enable", [
    ("openai-community/gpt2", "607a30d783dfa663caf39e06633721c8d4cfcd7e", "EVALS_TEST_TRAINED_GPT2"),
    ("Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987", "EVALS_TEST_TRAINED_QWEN"),
])
def test_two_trained_cpu_profiles_match_direct_scoring_and_restore_hooks(
    model, revision, enable, tmp_path, monkeypatch, record_property,
):
    if os.environ.get(enable) != "1":
        pytest.skip(f"Set {enable}=1 with the pinned trained cache to enable this CPU case")
    torch = pytest.importorskip("torch")
    cache = Path(os.environ["HF_HUB_CACHE"])
    snapshot = cache / ("models--" + model.replace("/", "--")) / "snapshots" / revision
    names = ("config.json", "generation_config.json", "merges.txt", "model.safetensors",
             "tokenizer_config.json", "tokenizer.json", "vocab.json")
    manifest = tmp_path / "approved-models.json"
    manifest.write_text(json.dumps([{
        "target_id": "reference", "tenant_id": str(uuid4()), "model_id": model, "revision": revision,
        "tokenizer_revision": revision, "operations": ["behavioral", "capture", "intervention"],
        "rights": ["observe", "instrument", "intervene"],
        "files": {name: file_digest(snapshot / name) for name in names},
    }]), encoding="utf-8")
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    with closing(configured_forensics()) as service:
        target = service.targets["reference"]
        assert target.unavailable_reason is None
        adapter = target.adapter_factory(prompt="The capital of Italy is", patch_prompt="The capital of France is")
        assert adapter.device == "cpu" and adapter.dtype == "float32"
        assert adapter.tokens.shape[1] == 5
        assert adapter.describe_selection(3, 3)["donor"]["text"] == " France"
        baseline = adapter.executor(target_token=" Paris")
        before = baseline(seed=7, intervention=None)["score"]
        arms = {kind: baseline(seed=7, intervention={"kind": kind, "layer": 0, "token_index": 3})["score"]
                for kind in ("sham", "patch", "ablate")}
        assert arms["sham"] == pytest.approx(before, abs=1e-7)
        assert all(0 <= score <= 1 for score in arms.values())
        captured = adapter.capture(layers=[0], token_indices=[3])["layer.0"]
        assert len(captured) == 1 and len(captured[0]) == target.runtime_profile["architecture"]["hidden_size"]
        residual = adapter.inspect_prediction(layer=0, position=4, candidate=" Paris")
        assert residual["final_parity"]["valid"] is True
        assert residual["candidate_rank"] >= 1 and residual["top_k"]
        attention = adapter.inspect_attention(layer=0, position=3)
        assert len(attention["heads"]) == target.runtime_profile["architecture"]["attention_heads"]
        assert attention["masked_key_positions"] == [4]
        assert all(sum(head["weights"]) == pytest.approx(1.0) and head["weights"][4] == 0 for head in attention["heads"])

        continuation = " New York"
        token_ids = adapter.tokenizer.encode(continuation, add_special_tokens=False)
        assert len(token_ids) > 1 and adapter.tokenizer.decode(token_ids) == continuation
        assert adapter.tokenizer.encode(adapter.prompt + continuation, add_special_tokens=False) == (
            adapter.tokens[0].tolist() + token_ids
        )
        measured = adapter.executor(target_token=continuation, metric="sequence_log_probability")(
            seed=7, intervention=None,
        )["score"]
        with torch.inference_mode():
            # Match the teacher-forced input shape so different CPU kernels do
            # not confound the independent full-vocabulary normalization.
            prefix = torch.cat((adapter.tokens, torch.tensor([token_ids[:-1]])), dim=1)
            rows = adapter.model(prefix, use_cache=False).logits[0, -len(token_ids):].double()
            direct = sum(float(row[token] - torch.logsumexp(row, dim=0))
                         for row, token in zip(rows, token_ids, strict=True))
        assert measured == pytest.approx(direct, abs=1e-5)
        with pytest.raises(ValueError, match="foil must encode to exactly one token"):
            adapter.executor(target_token=" Paris", foil_token=" New York", metric="candidate_margin")

        check_cleanup(adapter, "recipient")
        adapter.set_inputs(prompt="The capital of France is")
        clean = adapter.executor(target_token=" Paris")(seed=7, intervention=None)["score"]
        measurements = {"model": model, "revision": revision, "device": adapter.device, "dtype": adapter.dtype,
                        "fingerprint": adapter.runtime_fingerprint, "clean": clean, "changed": before,
                        "capture_elements": len(captured[0]), "sequence_log_probability": measured,
                        "direct_log_probability": direct, "final_prediction_parity": residual["final_parity"],
                        "attention_head_count": len(attention["heads"]), **arms}
        record_property("trained_cpu_measurements", json.dumps(measurements, sort_keys=True))

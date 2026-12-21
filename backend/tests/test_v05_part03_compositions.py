"""A03 composition identity, pinned inventory and registration boundaries."""

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import file_digest
from backend.core.storage import ControlPlaneStore
from backend.schemas.entities import Project
from backend.tests.test_investigation_findings import body
from backend.tests.test_v05_part02_lineage import (
    GRAPH_ROWS, PROJECT_VECTOR, VERSIONS, database, parent, postgres, register, snapshot,
)


BASE_FILES = {
    "config.json": b'{"model_type":"gpt2","n_embd":8,"n_positions":16,"n_layer":2,"n_head":2,"vocab_size":8}',
    "tokenizer.json": b"{}",
    "model.safetensors": b"synthetic checkpoint",
}


def digest(label):
    return compute_request_hash(label)


def artifact_digest(files, composition):
    return compute_request_hash(
        files if composition["kind"] == "base" else
        {"schema_version": "model-composition.v1", "files": files, "composition": composition}
    )


def quantization(base):
    return {"kind": "quantized", "base_artifact_digest": base["artifact_digest"], "recipe_digest": digest("recipe"),
            "quantizer": "fixture-int4", "bits": 4, "group_size": 32, "calibration_digest": digest("calibration"),
            "kernel_versions": {"fixture-kernel": "1.0"}}


def stack(base):
    expected = base["artifact_digest"]
    return {"kind": "lora", "base_artifact_digest": expected, "adapters": [
        {"weights_file": f"adapter-{name}.safetensors", "base_artifact_digest": expected, "rank": 1,
         "alpha": 1.0, "targets": ["projection"], "scale": 1.0, "merge_state": "unmerged"}
        for name in ("a", "b")
    ]}


@pytest.fixture
def catalog(database, tmp_path, monkeypatch):
    tenant, family, actor = uuid4(), uuid4(), uuid4()
    project = Project(**PROJECT_VECTOR, id=uuid4(), tenant_id=tenant, owner_id=actor, created_at=datetime.now(timezone.utc))
    with closing(ControlPlaneStore(database)) as store:
        store.save_project(project)
    registry = tmp_path / "registry.json"
    cache = tmp_path / "hub"
    entries = {}
    monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(registry))
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))

    def stage(target, composition, *, updates=None, dtype=None, revision=None, operations=None, tokenizer_revision=None,
              rights=None):
        raw = {**BASE_FILES, **(updates or {})}
        temporary = tmp_path / "staging" / target
        temporary.mkdir(parents=True, exist_ok=True)
        for name, value in raw.items():
            (temporary / name).write_bytes(value)
        files = {name: file_digest(temporary / name) for name in raw}
        derived = "local-sha256-" + artifact_digest(files, composition)[7:]
        revision = revision or ("a" * 40 if composition["kind"] == "base" else derived)
        directory = cache / "models--example--composition" / "snapshots" / revision
        directory.mkdir(parents=True, exist_ok=True)
        for name, value in raw.items():
            (directory / name).write_bytes(value)
        entry = {
            "target_id": target, "tenant_id": str(tenant), "family_id": str(family),
            "model_id": "example/composition", "revision": revision, "tokenizer_revision": tokenizer_revision or "a" * 40,
            "operations": operations if operations is not None else ["behavioral", "intervention"],
            "rights": rights if rights is not None else ["observe", "instrument", "intervene"],
            "files": files, "composition": composition,
        }
        if dtype is not None:
            entry["dtype"] = dtype
        entries[target] = entry
        registry.write_text(json.dumps(list(entries.values())), encoding="utf-8")
        return entry, directory

    def open_client(automatic_registration_dispatch=False, inline_checkpoint_comparison_worker=False):
        tokens = TokenService(signing_secret="a03-composition-registration-test-key")
        headers = {"Authorization": f"Bearer {tokens.issue_actor_token(tenant, actor, Role.DEVELOPER)}"}
        return TestClient(create_app(
            token_service=tokens, db_path=database, artifact_store=ArtifactStore(), inline_investigation_worker=False,
            inline_checkpoint_comparison_worker=inline_checkpoint_comparison_worker,
            automatic_registration_dispatch=automatic_registration_dispatch,
        ), headers=headers)

    stage("base", {"kind": "base"})
    return project, database, stage, open_client


LORA_FILES = {"adapter-a.safetensors": b"2", "adapter-b.safetensors": b"-1"}


def test_a03_registers_all_compositions_and_reopens_frozen_metadata(catalog):
    project, _, stage, open_client = catalog
    with open_client() as client:
        base = body(register(client, "base", project), 202)["model_version"]
        definitions = {
            "fine-tune": ({"kind": "fine_tune", "base_artifact_digest": base["artifact_digest"],
                           "recipe_digest": digest("training recipe")}, {"model.safetensors": b"trained checkpoint"}),
            "quantized": (quantization(base), {"model.safetensors": b"quantized checkpoint"}),
            "lora": (stack(base), LORA_FILES),
        }
        versions = []
        for name, (composition, files) in definitions.items():
            entry, _ = stage(name, composition, updates=files)
            version = body(register(client, name, project, [parent(base)]), 202)["model_version"]
            assert version["composition"] == composition and version["files"] == entry["files"]
            assert version["revision"] == "local-sha256-" + version["artifact_digest"][7:]
            versions.append(version)
        assert base["composition"] == {"kind": "base"}
        assert len({v["id"] for v in [base, *versions]}) == 4
        assert len({v["artifact_digest"] for v in [base, *versions]}) == 4
    with open_client() as client:
        for version in versions:
            assert body(client.get(f"{VERSIONS}/{version['id']}"), 200) == {**version, "parents": [parent(base)]}


def test_a03_order_changes_identity_even_with_identical_additive_output(catalog):
    project, _, stage, open_client = catalog
    with open_client() as client:
        base = body(register(client, "base", project), 202)["model_version"]
        ordered = stack(base)
        reversed_stack = {**ordered, "adapters": ordered["adapters"][::-1]}

        def additive_fixture(composition):
            output = 10
            for adapter in composition["adapters"]:
                # Rank-one fixture with A = 1 and the stored scalar as B.
                output += adapter["scale"] * adapter["alpha"] / adapter["rank"] * int(LORA_FILES[adapter["weights_file"]])
            return output

        assert additive_fixture(ordered) == additive_fixture(reversed_stack) == 11.0
        versions = []
        for name, composition in (("ordered", ordered), ("reversed", reversed_stack)):
            stage(name, composition, updates=LORA_FILES)
            versions.append(body(register(client, name, project, [parent(base)]), 202)["model_version"])
        assert versions[0]["files"] == versions[1]["files"]
        assert versions[0]["artifact_digest"] != versions[1]["artifact_digest"]


@pytest.mark.parametrize("change", [
    "scale", "merge_state", "tokenizer", "special_tokens", "template", "weights", "quantization_recipe", "training_recipe",
])
def test_a03_each_effective_change_has_its_own_content_identity(catalog, change):
    project, _, stage, open_client = catalog
    with open_client() as client:
        base = body(register(client, "base", project), 202)["model_version"]
        if change == "quantization_recipe":
            original, files = quantization(base), {}
        elif change == "training_recipe":
            original = {"kind": "fine_tune", "base_artifact_digest": base["artifact_digest"], "recipe_digest": digest("training")}
            files = {"model.safetensors": b"trained"}
        else:
            original, files = stack(base), LORA_FILES.copy()
        stage("original", original, updates=files)
        first = body(register(client, "original", project, [parent(base)]), 202)["model_version"]
        changed = deepcopy(original)
        if change == "scale":
            changed["adapters"][0]["scale"] = 0.5
        elif change == "merge_state":
            changed["adapters"][0]["merge_state"] = "merged"
        elif change in {"quantization_recipe", "training_recipe"}:
            changed["recipe_digest"] = digest("different recipe")
        else:
            name = {"tokenizer": "tokenizer.json", "special_tokens": "special_tokens_map.json",
                    "template": "chat_template.jinja", "weights": "adapter-a.safetensors"}[change]
            files[name] = b"changed bytes"
        stage("changed", changed, updates=files)
        second = body(register(client, "changed", project, [parent(base)]), 202)["model_version"]
        assert first["artifact_digest"] != second["artifact_digest"]
        assert first["revision"] != second["revision"]


def test_a03_alias_and_precision_do_not_change_content_identity(catalog):
    project, _, stage, open_client = catalog
    with open_client(automatic_registration_dispatch=True) as client:
        original = body(register(client, "base", project), 202)["model_version"]
        lineage = [parent(original, "alias_of")]
        stage("alias", {"kind": "base"})
        alias = body(register(client, "alias", project, lineage), 202)["model_version"]
        assert alias["artifact_digest"] == original["artifact_digest"] and alias["id"] != original["id"]
        stage("alias", {"kind": "base"}, dtype="float16")
        receipt = body(register(client, "alias", project, lineage), 202)
        half = receipt["model_version"]
        assert half["artifact_digest"] == alias["artifact_digest"] and half["revision"] == alias["revision"]
        assert half["id"] != alias["id"] and half["registration_digest"] != alias["registration_digest"]
        assert half["requested_profile"]["dtype"] == "float16" and alias["requested_profile"]["dtype"] == "float32"
        assert body(client.get(receipt["status_url"]), 200)["checkpoint_error"] == "unverified_execution_profile"


def test_a03_rejects_wrong_base_and_substituted_files_without_partial_writes(catalog):
    project, database, stage, open_client = catalog
    with open_client() as client:
        base = body(register(client, "base", project), 202)["model_version"]
        stage("other", {"kind": "base"}, updates={"model.safetensors": b"other weights"}, revision="b" * 40)
        other = body(register(client, "other", project), 202)["model_version"]
        stage("wrong", stack(base), updates=LORA_FILES)
        stage("wrong-weights", stack(base), updates={**LORA_FILES, "model.safetensors": b"undeclared base model"})
        stage("bad-revision", quantization(base), revision="c" * 40)
        payload = quantization(base)
        _, directory = stage("tampered", payload)
        (directory / "model.safetensors").write_bytes(b"replaced weights")
        _, extra = stage("extra", {**payload, "recipe_digest": digest("extra")})
        (extra / "adapter-extra.safetensors").write_bytes(b"unlisted")
        before = snapshot(database, GRAPH_ROWS)
        for target, parents, reason in [
            ("wrong", [parent(other)], "composition_base_mismatch"),
            ("wrong", [], "composition_base_mismatch"),
            ("wrong-weights", [parent(base)], "composition_base_mismatch"),
            ("bad-revision", [parent(base)], "checkpoint_revision_mismatch"),
            ("tampered", [parent(base)], "checkpoint_integrity_unavailable"),
            ("extra", [parent(base)], "checkpoint_integrity_unavailable"),
        ]:
            assert body(register(client, target, project, parents), 409)["error"] == reason
            assert snapshot(database, GRAPH_ROWS) == before


def test_a03_each_adapter_must_pin_the_same_base(catalog):
    project, database, stage, open_client = catalog
    with open_client() as client:
        base = body(register(client, "base", project), 202)["model_version"]
        composition = stack(base)
        composition["adapters"][1]["base_artifact_digest"] = digest("a different base")
        stage("wrong-adapter-base", composition, updates=LORA_FILES)
        before = snapshot(database, GRAPH_ROWS)
        response = register(client, "wrong-adapter-base", project, [parent(base)])
        assert body(response, 503)["error"] == "model_registry_unavailable"
        assert snapshot(database, GRAPH_ROWS) == before


def test_a03_a_typed_base_cannot_hide_quantization_in_its_config(catalog):
    project, database, stage, open_client = catalog
    config = {**json.loads(BASE_FILES["config.json"]), "quantization_config": {"quant_method": "fixture"}}
    stage("quantized-as-base", {"kind": "base"}, updates={"config.json": json.dumps(config).encode()}, revision="b" * 40)
    before = snapshot(database, GRAPH_ROWS)
    with open_client() as client:
        result = register(client, "quantized-as-base", project)
        assert body(result, 409)["error"] == "checkpoint_integrity_unavailable"
    assert snapshot(database, GRAPH_ROWS) == before


def test_a03_unsupported_recipe_is_visible_but_cannot_enter_inference(catalog):
    project, _, stage, open_client = catalog
    with open_client(automatic_registration_dispatch=True) as client:
        base = body(register(client, "base", project), 202)["model_version"]
        recipe = {**quantization(base), "quantizer": "unknown-fixture-format"}
        stage("unknown", recipe)
        receipt = body(register(client, "unknown", project, [parent(base)]), 202)
        version = receipt["model_version"]
        assert body(client.get(f"{VERSIONS}/{version['id']}"), 200)["composition"] == recipe
        event = body(client.get(receipt["status_url"]), 200)
        assert event["checkpoint_error"] == "unverified_quantization" and event["runs"] == []
        target = configured_forensics().targets["unknown"]
        assert target.runtime_profile is None and target.unavailable_reason

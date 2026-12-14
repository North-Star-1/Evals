"""Tests for versioned dataset management, sampling, and forensic experiment templates."""
from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.datasets import (
    DatasetItem,
    DatasetSampleRequest,
    DatasetSpec,
    ForensicTemplateSpec,
    compute_dataset_digest,
    compute_split_counts,
    instantiate_template,
    sample_dataset,
)


def _sample_items() -> list[dict]:
    return [
        {
            "item_id": "item-1",
            "prompt": "The capital of France is",
            "expected_output": " Paris",
            "target_token": " Paris",
            "foil_token": " Lyon",
            "split": "train",
            "tags": ["geography", "factual"],
        },
        {
            "item_id": "item-2",
            "prompt": "The capital of Germany is",
            "expected_output": " Berlin",
            "target_token": " Berlin",
            "foil_token": " Munich",
            "split": "train",
            "tags": ["geography"],
        },
        {
            "item_id": "item-3",
            "prompt": "Water boils at",
            "expected_output": " 100C",
            "target_token": " 100",
            "split": "validation",
            "tags": ["science"],
        },
        {
            "item_id": "item-4",
            "prompt": "2 + 2 equals",
            "expected_output": " 4",
            "target_token": " 4",
            "split": "test",
            "tags": ["math"],
        },
        {
            "item_id": "item-5",
            "prompt": "3 + 5 equals",
            "expected_output": " 8",
            "target_token": " 8",
            "split": "test",
            "tags": ["math", "factual"],
        },
        {
            "item_id": "item-6",
            "prompt": "Calibrate confidence on",
            "expected_output": " yes",
            "split": "calibration",
            "tags": ["calibration"],
        },
    ]


def test_dataset_spec_validation_and_digest():
    items = [DatasetItem.model_validate(item) for item in _sample_items()]
    spec = DatasetSpec(
        dataset_id="geo-math-v1",
        version=1,
        name="Geo & Math Reference",
        description="Versioned test dataset",
        items=items,
    )
    counts = compute_split_counts(spec.items)
    assert counts == {"train": 2, "validation": 1, "test": 2, "calibration": 1}

    digest_a = compute_dataset_digest(spec.dataset_id, spec.version, spec.items)
    digest_b = compute_dataset_digest(spec.dataset_id, spec.version, spec.items)
    assert len(digest_a) == 64
    assert digest_a == digest_b

    # Duplicate item_id rejected
    with pytest.raises(ValueError, match="Duplicate item_id"):
        DatasetSpec(
            dataset_id="dup",
            version=1,
            name="Dup",
            items=[items[0], items[0]],
        )


def test_deterministic_and_stratified_sampling():
    dataset = {
        "dataset_id": "geo-math-v1",
        "version": 1,
        "content_digest": "a" * 64,
        "items": _sample_items(),
    }
    req = DatasetSampleRequest(split="test", limit=1, seed=42)
    res1 = sample_dataset(dataset, req)
    res2 = sample_dataset(dataset, req)
    assert res1["total_matching"] == 2
    assert len(res1["items"]) == 1
    assert res1["items"] == res2["items"]
    assert res1["items"][0]["split"] == "test"

    # Tag filter
    tag_res = sample_dataset(dataset, DatasetSampleRequest(tag="factual", limit=10, seed=7))
    assert tag_res["total_matching"] == 2
    assert {item["item_id"] for item in tag_res["items"]} == {"item-1", "item-5"}

    # Stratified sampling across splits
    strat_res = sample_dataset(
        dataset, DatasetSampleRequest(limit=4, seed=11, stratify_by_split=True)
    )
    assert len(strat_res["items"]) == 4
    splits_present = {item["split"] for item in strat_res["items"]}
    assert len(splits_present) == 4


def test_forensic_template_spec_and_instantiation():
    tmpl = ForensicTemplateSpec(
        template_id="causal-ablation-default",
        version=1,
        name="Causal Ablation Sweep",
        kind="causal_sweep",
        mode="white_box",
        parameters={"layers": [0, 1, 2], "components": ["residual", "attn"], "seed": 7},
        default_dataset_id="geo-math-v1",
        default_dataset_version=1,
        default_split="test",
    )
    tmpl_dict = tmpl.model_dump(mode="json")
    tmpl_dict["content_digest"] = "b" * 64

    plan = instantiate_template(
        tmpl_dict,
        overrides={"layers": [4, 5], "kind": "patch"},
        sampled_items=_sample_items()[:2],
    )
    assert plan["template_id"] == "causal-ablation-default"
    assert plan["template_version"] == 1
    assert plan["kind"] == "causal_sweep"
    assert plan["mode"] == "white_box"
    assert plan["parameters"]["layers"] == [4, 5]
    assert plan["parameters"]["components"] == ["residual", "attn"]
    assert plan["parameters"]["kind"] == "patch"
    assert len(plan["items"]) == 2


def _make_client(tmp_path):
    tenant_a = uuid4()
    tenant_b = uuid4()
    token_svc = TokenService(signing_secret="test-secret-key-32-bytes-minimum!!")
    db_path = tmp_path / "datasets.db"
    app = create_app(db_path=db_path, token_service=token_svc)
    client = TestClient(app)
    tok_a = token_svc.issue_actor_token(tenant_id=tenant_a, actor_id=uuid4(), role=Role.DEVELOPER)
    tok_b = token_svc.issue_actor_token(tenant_id=tenant_b, actor_id=uuid4(), role=Role.DEVELOPER)
    return client, tok_a, tok_b, db_path, token_svc


def test_dataset_api_crud_sampling_isolation_and_persistence(tmp_path):
    client, tok_a, tok_b, db_path, token_svc = _make_client(tmp_path)
    headers_a = {"Authorization": f"Bearer {tok_a}", "Idempotency-Key": "ds-1"}
    headers_b = {"Authorization": f"Bearer {tok_b}"}

    payload = {
        "dataset_id": "pilot-prompts",
        "version": 1,
        "name": "Pilot Prompts",
        "description": "Regression dataset",
        "items": _sample_items(),
    }
    resp = client.post("/datasets", json=payload, headers=headers_a)
    assert resp.status_code == 201
    created = resp.json()
    assert created["dataset_id"] == "pilot-prompts"
    assert created["version"] == 1
    assert created["split_counts"] == {"train": 2, "validation": 1, "test": 2, "calibration": 1}
    assert len(created["content_digest"]) == 64

    # Idempotent replay
    replay = client.post("/datasets", json=payload, headers=headers_a)
    assert replay.status_code == 201
    assert replay.json() == created

    # Immutable version conflict with different payload & new idempotency key
    conflict_payload = {**payload, "name": "Mutated"}
    conflict = client.post(
        "/datasets",
        json=conflict_payload,
        headers={"Authorization": f"Bearer {tok_a}", "Idempotency-Key": "ds-2"},
    )
    assert conflict.status_code == 409

    # List & get with tenant isolation
    listed_a = client.get("/datasets", headers={"Authorization": f"Bearer {tok_a}"})
    assert listed_a.status_code == 200
    assert len(listed_a.json()) == 1
    assert listed_a.json()[0]["item_count"] == 6

    listed_b = client.get("/datasets", headers=headers_b)
    assert listed_b.status_code == 200
    assert listed_b.json() == []

    get_b = client.get("/datasets/pilot-prompts/versions/1", headers=headers_b)
    assert get_b.status_code == 404

    get_split = client.get(
        "/datasets/pilot-prompts/versions/1?split=test",
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert get_split.status_code == 200
    assert len(get_split.json()["items"]) == 2

    # Sample endpoint
    sample_resp = client.post(
        "/datasets/pilot-prompts/versions/1/sample",
        json={"split": "train", "limit": 1, "seed": 9},
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert sample_resp.status_code == 200
    assert len(sample_resp.json()["items"]) == 1
    assert sample_resp.json()["items"][0]["split"] == "train"

    # Restart persistence check
    app2 = create_app(db_path=db_path, token_service=token_svc)
    client2 = TestClient(app2)
    persisted = client2.get(
        "/datasets/pilot-prompts/versions/1",
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert persisted.status_code == 200
    assert persisted.json()["content_digest"] == created["content_digest"]


def test_template_api_crud_instantiate_and_isolation(tmp_path):
    client, tok_a, tok_b, _, _ = _make_client(tmp_path)
    # Register dataset first
    ds_resp = client.post(
        "/datasets",
        json={
            "dataset_id": "pilot-prompts",
            "version": 1,
            "name": "Pilot Prompts",
            "items": _sample_items(),
        },
        headers={"Authorization": f"Bearer {tok_a}", "Idempotency-Key": "ds-init"},
    )
    assert ds_resp.status_code == 201

    tmpl_payload = {
        "template_id": "sweep-residual-v1",
        "version": 1,
        "name": "Residual Sweep",
        "description": "Reusable causal sweep template",
        "kind": "causal_sweep",
        "mode": "white_box",
        "parameters": {"layers": [0, 1], "components": ["residual"], "seed": 5},
        "default_dataset_id": "pilot-prompts",
        "default_dataset_version": 1,
        "default_split": "test",
    }
    resp = client.post(
        "/forensics/templates",
        json=tmpl_payload,
        headers={"Authorization": f"Bearer {tok_a}", "Idempotency-Key": "tmpl-1"},
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["template_id"] == "sweep-residual-v1"
    assert len(created["content_digest"]) == 64

    # Tenant isolation
    assert (
        client.get(
            "/forensics/templates/sweep-residual-v1/versions/1",
            headers={"Authorization": f"Bearer {tok_b}"},
        ).status_code
        == 404
    )

    # Instantiate using bound default dataset + split + parameter override
    inst = client.post(
        "/forensics/templates/sweep-residual-v1/versions/1/instantiate",
        json={
            "overrides": {"layers": [2, 3]},
            "sample": {"limit": 1, "seed": 3},
        },
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert inst.status_code == 200
    body = inst.json()
    assert body["template_id"] == "sweep-residual-v1"
    assert body["parameters"]["layers"] == [2, 3]
    assert body["parameters"]["components"] == ["residual"]
    assert len(body["items"]) == 1
    assert body["items"][0]["split"] == "test"
    assert body["dataset"]["dataset_id"] == "pilot-prompts"

"""Tests for Phase 3 SAE feature explorer (MI2): encoding, L0/reconstruction, co-activation, steering, search, and API."""
from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.sae import (
    SaeFeatureIntervention,
    SaeWeights,
    analyze_sae_activations,
    search_sae_features,
    steer_sae_features,
)


def _identity_sae() -> SaeWeights:
    # d_in = 2, d_sae = 3; features 0 and 1 reconstruct input, feature 2 is inactive
    return SaeWeights(
        d_in=2,
        d_sae=3,
        w_enc=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        b_enc=[0.0, 0.0, -1.0],
        w_dec=[[1.0, 0.0], [0.0, 1.0], [0.0, 0.0]],
        b_dec=[0.0, 0.0],
        center_input=False,
    )


def test_sae_analyze_l0_reconstruction_and_coactivation():
    weights = _identity_sae()
    activations = [
        [2.0, 1.0],  # features 0 & 1 active
        [3.0, 0.0],  # only feature 0 active
        [1.0, 2.0],  # features 0 & 1 active
    ]
    descriptions = {
        0: {"description": "Paris capital feature", "validated": True},
        1: {"description": "Auto-labeled city token", "validated": False},
    }
    report = analyze_sae_activations(
        activations,
        weights,
        top_k=3,
        coactivation_threshold=0.5,
        feature_descriptions=descriptions,
    )
    assert report["l0_mean"] == pytest.approx(5.0 / 3.0)
    assert report["l0_per_token"] == [2, 1, 2]
    assert report["reconstruction"]["mse"] == pytest.approx(0.0)
    assert report["reconstruction"]["cosine_similarity"] == pytest.approx(1.0)
    assert report["reconstruction"]["fvu"] == pytest.approx(0.0)

    top = {item["feature_index"]: item for item in report["top_features"]}
    assert top[0]["description"] == "Paris capital feature"
    assert top[0]["description_status"] == "validated"
    assert top[1]["description_status"] == "auto"

    # Features 0 and 1 co-activate on 2 of 3 tokens (jaccard = 2/3)
    assert len(report["coactivations"]) >= 1
    pair = report["coactivations"][0]
    assert {pair["feature_a"], pair["feature_b"]} == {0, 1}
    assert pair["coactive_tokens"] == 2
    assert pair["jaccard"] == pytest.approx(2.0 / 3.0)


def test_sae_steering_interventions():
    weights = _identity_sae()
    activations = [[2.0, 1.0], [1.0, 3.0]]
    steered = steer_sae_features(
        activations,
        weights,
        interventions=[
            SaeFeatureIntervention(feature_index=0, mode="clamp", value=5.0),
            SaeFeatureIntervention(feature_index=1, mode="scale", value=0.0),
        ],
    )
    assert steered["l0_before"] == 2.0
    assert steered["l0_after"] == 1.0
    assert steered["steered_activations"] == [[5.0, 0.0], [5.0, 0.0]]
    assert steered["delta_l2_mean"] > 0.0


def test_sae_feature_search_auto_vs_validated():
    catalog = {
        0: {"description": "Legal citation header", "validated": True},
        1: {"description": "Legal disclaimer boilerplate", "validated": False},
        2: {"description": "Arithmetic carry digit", "validated": True},
    }
    all_legal = search_sae_features(catalog, "legal", validated_only=False)
    assert [item["feature_index"] for item in all_legal] == [0, 1]

    validated_legal = search_sae_features(catalog, "legal", validated_only=True)
    assert [item["feature_index"] for item in validated_legal] == [0]
    assert validated_legal[0]["description_status"] == "validated"


def test_sae_api_routes(tmp_path):
    tenant_id = uuid4()
    token_svc = TokenService(signing_secret="test-secret-key-32-bytes-minimum!!")
    app = create_app(db_path=tmp_path / "sae.db", token_service=token_svc)
    client = TestClient(app)
    tok = token_svc.issue_actor_token(tenant_id=tenant_id, actor_id=uuid4(), role=Role.DEVELOPER)
    headers = {"Authorization": f"Bearer {tok}"}

    weights = _identity_sae().model_dump(mode="json")
    analyze_resp = client.post(
        "/forensics/sae/analyze",
        json={
            "activations": [[2.0, 1.0], [3.0, 0.0]],
            "weights": weights,
            "top_k": 2,
            "coactivation_threshold": 0.1,
            "feature_descriptions": {
                "0": {"description": "Feature zero", "validated": True}
            },
        },
        headers=headers,
    )
    assert analyze_resp.status_code == 200
    body = analyze_resp.json()
    assert body["l0_mean"] == pytest.approx(1.5)
    assert body["top_features"][0]["feature_index"] == 0

    steer_resp = client.post(
        "/forensics/sae/steer",
        json={
            "activations": [[2.0, 1.0]],
            "weights": weights,
            "interventions": [{"feature_index": 0, "mode": "add", "value": 3.0}],
        },
        headers=headers,
    )
    assert steer_resp.status_code == 200
    assert steer_resp.json()["steered_activations"] == [[5.0, 1.0]]

    search_resp = client.post(
        "/forensics/sae/features/search",
        json={
            "query": "zero",
            "validated_only": True,
            "feature_descriptions": {
                "0": {"description": "Feature zero", "validated": True},
                "1": {"description": "Feature zero unverified", "validated": False},
            },
        },
        headers=headers,
    )
    assert search_resp.status_code == 200
    assert len(search_resp.json()["results"]) == 1
    assert search_resp.json()["results"][0]["feature_index"] == 0
